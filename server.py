"""Voice server: microphone audio in over WebSocket, an agent answers, speech goes back.

  uv run server.py        then open http://localhost:8737

The browser page and the iPhone app speak the same protocol:
  browser: only from this computer, checked by Host and Origin; iPhone: Authorization: Bearer <token.txt>
  client -> binary int16 mono 16 kHz audio, {"type": press|config|played|new_thread|voice_test}
  server -> {"type": state|user|heard|reply|file|timing|error|hello}, binary WAV (one per sentence)
  files the agent links in a reply are announced as {"type": file} and fetched from /file/<id>
  The iPhone stays connected between conversations (config "live": false). When there is something to say, the
  server sends {"type": ring}; the phone stops the music, opens the microphone and answers with "live": true.
Listens on localhost only; the phone comes through `tailscale serve`, which exposes only /ws and /file.
This server records nothing: audio lives in memory until the phrase is recognised.
"""

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

os.environ.setdefault("HF_HUB_OFFLINE", "1")   # the Whisper model is already on disk

import numpy as np
import segno
from aiohttp import WSMsgType, web

import backends
import config
import mac_mic
import t3_news
from config import ROOT, SILERO, STT
from dialog import FRAME, RATE, Endpointer, after_trigger, before_stop_word, attachments, clean, farewell, nothing_to_say, sentences
from tts_text import speakable

CONFIG = config.load()
agent = backends.make(CONFIG)
PORT = CONFIG.port
ORIGINS = {f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"}
TAILSCALE = shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
# no «Клод» here: with it in the prompt Whisper hears «код» as «Клод»
HINT = "Разговор по-русски. Айфон, наушники, пул-реквест."
STRESS = ROOT / "stress.txt"                   # stress fixes, read on every sentence
MILENA = "milena"                # the voice built into macOS, used next to Silero or instead of it
TTS_RATE = 24000
TOKEN = ROOT / "token.txt"        # the phone's key; created on first start
KEEP_REPLY_S = 600                # a reply the phone lost with the connection is spoken again within this time
FOLLOW_UP_S = 6                  # the microphone stays open this long after a reply
ANSWER_S = 10                    # and this long when the reply ends with a question, or after a press
NEWS_EVERY_S = 4
STOP_WORD_WAIT_S = 30             # with the stop word on, pauses up to this long are fine

# one thread per engine: MLX, the VAD state and Silero are not safe to share between threads
stt_pool, vad_pool, tts_pool = (ThreadPoolExecutor(1) for _ in range(3))
engines: dict = {}


def load_engines() -> None:
    def vad():
        from silero_vad import load_silero_vad
        engines["vad"] = load_silero_vad(onnx=False)

    def tts():
        import torch
        if SILERO.exists():
            engines["tts"] = torch.package.PackageImporter(str(SILERO)).load_pickle("tts_models", "model")
        if "Milena" in subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout:
            engines["milena"] = True
        if not voices():
            raise SystemExit("No voice: run `uv run download_models.py`, or add the voice Milena in the macOS settings")
        synth("Проверка.", voices()[0])

    for f in [vad_pool.submit(vad), tts_pool.submit(tts), stt_pool.submit(transcribe, np.zeros(RATE, np.float32))]:
        f.result()


def speech_prob(frame: np.ndarray) -> float:
    import torch
    with torch.no_grad():
        return float(engines["vad"](torch.from_numpy(frame), RATE))


def hint() -> str:
    names = [x for x in CONFIG.vocabulary if not re.search("клод|claude", x, re.I)]
    return (HINT + " " + ", ".join(names))[:400]


def transcribe(audio: np.ndarray) -> str:
    import mlx_whisper
    r = mlx_whisper.transcribe(audio, path_or_hf_repo=STT, language="ru",
                               condition_on_previous_text=False, initial_prompt=hint())
    return clean([s["text"] for s in r["segments"] if s["no_speech_prob"] < 0.8])


def stressed(text: str) -> str:
    """Put the stresses from stress.txt (one word form per line, «+» before the stressed vowel) into the text."""
    for w in STRESS.read_text().split() if STRESS.exists() else []:
        if "+" in w:
            i = w.index("+")
            text = re.sub(rf"(?<![\w+]){re.escape(w.replace('+', ''))}(?!\w)", lambda m: m[0][:i] + "+" + m[0][i:], text, flags=re.I)
    return text


def synth(text: str, voice: str) -> bytes:
    if voice == MILENA:
        with tempfile.NamedTemporaryFile(suffix=".wav") as f:
            subprocess.run(["say", "-v", "Milena", "-o", f.name, f"--data-format=LEI16@{TTS_RATE}"],
                           input=text, text=True, check=True, timeout=30)
            return Path(f.name).read_bytes()
    pcm = engines["tts"].apply_tts(text=stressed(text[:900]), speaker=voice, sample_rate=TTS_RATE).numpy()
    buf = BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, TTS_RATE, 0, "NONE", ""))
        w.writeframes((np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def voices() -> list[str]:
    silero = [s for s in engines["tts"].speakers if s != "random"] if "tts" in engines else []
    silero.sort(key=lambda s: s != "eugene")            # the first one is the default
    return silero + [MILENA] * ("milena" in engines)


files: dict[str, Path] = {}        # what the agent attached: random-looking id -> file


def publish(path: str) -> dict:
    """Let the phone fetch this file. The same version of a file keeps its id, so a repeated reply adds no copy."""
    p = Path(path).expanduser()
    if not p.is_file():
        p = Path(re.sub(r":\d+$", "", str(p)))      # «file.py:42»
    if not p.is_file():
        return {"type": "error", "text": f"File not found: {p.name}"}
    st = p.stat()
    fid = hmac.new(token().encode(), f"{p}\0{st.st_mtime_ns}".encode(), hashlib.sha256).hexdigest()[:32]
    files[fid] = p
    return {"type": "file", "id": fid, "name": p.name, "size": st.st_size}


class Session:
    """One connected client. idle -> listening -> thinking -> speaking -> listening (follow-up) -> idle."""

    def __init__(self, ws, by_key: bool = False):
        self.ws = ws
        self.state = "idle"
        self.cfg = {"voice": voices()[0], "model": agent.models[0], "silence": 1.2, "trigger": True, "stop_word": False}
        self.ep = Endpointer()
        self.buf = np.zeros(0, np.float32)
        self.parts: list[str] = []      # phrases waiting for the stop word
        self.heard_at = 0.0             # last moment with speech, for the follow-up timeout
        self.task: asyncio.Task | None = None
        self.checks: set[asyncio.Task] = set()
        self.ending = False             # the agent understood that the conversation is over: the phone closes the microphone
        self.undelivered: tuple[str, float] | None = None   # reply not confirmed as played, and when it came
        self.patience = ANSWER_S        # how long to wait for the user's words
        self.live = not by_key          # the phone has its microphone open; a page always does
        self.news = False               # the phone is ready to ring
        self.reconnected = False

    async def send(self, **d):
        if not self.ws.closed:
            try:
                await self.ws.send_str(json.dumps(d, ensure_ascii=False))
            except ConnectionError:
                pass                        # closing right now; a lost reply is kept in `undelivered`

    async def send_reply(self, reply: str) -> str:
        """Show the reply and its files; returns what to say aloud."""
        reply, self.ending = farewell(reply)
        self.patience = ANSWER_S if reply.rstrip().endswith("?") else FOLLOW_UP_S
        text, paths = attachments(reply)
        text = text or ("Пока!" if self.ending else "Готово, отправил на экран.")
        await self.send(type="reply", text=text)
        for p in paths:
            await self.send(**publish(p))
        return text

    async def attach(self, ws):
        """The phone is back after a lost connection. Its first config says whether a conversation is on."""
        old, self.ws = self.ws, ws
        self.live = self.news = False
        self.reconnected = True
        if old is not ws and not old.closed:
            await old.close()

    async def set_live(self, on: bool, waits: bool = False):
        """The phone opened its microphone (or reconnected with it open), or closed it.

        `waits`: it closed only to give the sound back to the music, the answer is still wanted."""
        if on == self.live:
            return
        self.live = on
        if not on:                      # a question being answered goes on, see `deliver`
            if self.state != "thinking":
                if self.task:
                    self.task.cancel()
                if self.state == "speaking" and not waits:
                    self.undelivered, self.ending = None, False     # hung up on: do not start over
                self.parts, self.state = [], "idle"
                self.ep.reset()
                if waits and self.undelivered_fresh():
                    await self.send(type="ring")        # the answer came at the very moment the phone gave up waiting
        elif self.state == "thinking":
            await self.send(type="state", state="thinking")
        elif self.undelivered_fresh():
            if self.task:
                self.task.cancel()
            now = time.monotonic()
            self.task = asyncio.create_task(self.say(await self.send_reply(self.undelivered[0]), {}, now, now))
        else:
            await self.close_dialog()

    async def deliver(self, reply: str, timing: dict, t0: float):
        """Say the reply, or ring first when the phone has given the sound back to the music."""
        now = time.monotonic()
        self.undelivered = (reply, now)
        if self.live:
            return await self.say(await self.send_reply(reply), timing, t0, now)
        self.state = "idle"
        await self.send(type="ring")

    def undelivered_fresh(self) -> bool:
        return bool(self.undelivered) and time.monotonic() - self.undelivered[1] < KEEP_REPLY_S

    async def set_state(self, s: str):
        self.state = s
        self.ep.reset()
        self.heard_at = time.monotonic()
        await self.send(type="state", state=s)

    async def close_dialog(self):
        self.parts = []
        await self.set_state("idle")

    async def press(self):
        """The headphone button: start talking, finish the phrase, or interrupt the reply."""
        self.patience = ANSWER_S
        if self.state == "idle":
            await self.set_state("listening")
        elif self.state == "listening":
            frames = self.ep.flush()
            if frames or self.parts:
                self.start_turn(frames)
            else:
                await self.close_dialog()
        else:
            # cancelling stops our waiting and the voice; T3 Code still finishes the reply in its thread
            if self.task:
                self.task.cancel()
            self.undelivered, self.ending = None, False
            await self.set_state("listening")

    async def enough(self):
        """Ended with the M button: be silent and do not ring with the answer either."""
        if self.task:
            self.task.cancel()
        self.undelivered, self.ending = None, False
        await self.close_dialog()

    def start_turn(self, frames):
        self.task = asyncio.create_task(self.turn(frames, time.monotonic()))

    async def audio(self, data: bytes):
        if self.state not in ("idle", "listening") or (self.state == "idle" and not self.cfg["trigger"]):
            self.buf = self.buf[:0]
            return
        self.buf = np.concatenate([self.buf, np.frombuffer(data, "<i2").astype(np.float32) / 32768])
        loop = asyncio.get_running_loop()
        while len(self.buf) >= FRAME:
            frame, self.buf = self.buf[:FRAME].copy(), self.buf[FRAME:]
            prob = await loop.run_in_executor(vad_pool, speech_prob, frame)
            self.ep.silence = 0.6 if self.state == "idle" else self.cfg["silence"]
            frames = self.ep.push(frame, prob)
            if self.ep.voiced and not self.ep.quiet:
                self.heard_at = time.monotonic()
            if frames and self.state == "idle":
                self.background(self.check_trigger(frames, time.monotonic()))
            elif frames and self.cfg["stop_word"]:
                self.background(self.check_stop_word(frames, time.monotonic()))
            elif frames:
                self.start_turn(frames)
                return
        quiet = time.monotonic() - self.heard_at
        if self.state == "listening" and not (self.task and not self.task.done()):
            if self.parts and not self.ep.voiced and quiet > (STOP_WORD_WAIT_S if self.cfg["stop_word"] else self.cfg["silence"]):
                self.start_turn(None)      # said all after «Клод», or forgot the stop word: send what was said, lose nothing
            elif not self.parts and quiet > self.patience:
                await self.close_dialog()

    def background(self, coro):
        t = asyncio.create_task(coro)
        self.checks.add(t)
        t.add_done_callback(self.checks.discard)

    async def check_stop_word(self, frames, t0: float):
        text = await self.stt(frames)          # one recognition thread, so phrases stay in order
        if self.state != "listening":
            return
        done = before_stop_word(text)
        if done is not None:
            self.task = asyncio.create_task(self.turn(None, t0, done))
        elif text:
            self.parts.append(text)
            await self.send(type="heard", text=text, trigger=False)

    async def check_trigger(self, frames, t0: float):
        text = await self.stt(frames)
        rest = after_trigger(text)
        await self.send(type="heard", text=text, trigger=rest is not None)
        if rest is None or self.state != "idle":
            return
        done = before_stop_word(rest) if self.cfg["stop_word"] else None
        if done is not None:
            self.task = asyncio.create_task(self.turn(None, t0, done))
            return
        # the name was checked after a short pause: keep the text and let the sentence go on,
        # without resetting the endpointer, which may already hold the next words
        self.parts = [rest] if rest else []
        if not rest:
            self.heard_at, self.patience = time.monotonic(), ANSWER_S
        self.state = "listening"
        await self.send(type="state", state="listening")

    async def stt(self, frames) -> str:
        return await asyncio.get_running_loop().run_in_executor(stt_pool, transcribe, np.concatenate(frames))

    async def turn(self, frames, t0: float, text: str | None = None):
        """One exchange: phrase (audio `frames`, or already recognised `text`) -> agent -> speech."""
        try:
            await self.set_state("thinking")
            t_stt = time.monotonic()
            if text is None:
                text = await self.stt(frames) if frames else ""
                if self.cfg["stop_word"]:
                    cut = before_stop_word(text)
                    text = text if cut is None else cut
                t_stt = time.monotonic()
            text = " ".join([*self.parts, text]).strip()
            self.parts = []
            if not text:
                return await self.set_state("listening")
            await self.send(type="user", text=text)
            async with voice_thread:
                reply = await agent.ask(f"{t3_news.VOICE} {text}", self.cfg["model"])
            if nothing_to_say(reply):           # said to somebody else: wait for the name again
                return await self.close_dialog()
            await self.deliver(reply, {"stt": t_stt - t0, "llm": time.monotonic() - t_stt}, t0)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            await self.send(type="error", text=str(e)[:300])
            await self.set_state("listening" if self.live else "idle")

    async def say(self, text: str, timing: dict | None = None, t0: float = 0, t_llm: float = 0):
        """Speak sentence by sentence; without `timing` it is a voice test, not a reply."""
        loop = asyncio.get_running_loop()
        parts = [p for s in sentences(text) if (p := speakable(s))]
        await self.set_state("speaking")
        for i, p in enumerate(parts):
            wav = await loop.run_in_executor(tts_pool, synth, p, self.cfg["voice"])
            if self.ws.closed or not self.live:
                return                      # the phone is gone; set_live() speaks the reply again
            await self.ws.send_bytes(wav)
            if i == 0 and timing is not None:
                now = time.monotonic()
                # the pause the user feels also includes the silence we waited for
                await self.send(type="timing", **{k: round(v, 2) for k, v in timing.items()},
                                tts=round(now - t_llm, 2), total=round(now - t0, 2), silence=self.cfg["silence"])
        end = self.ending and timing is not None
        await self.send(type="speech_end", test=timing is None, end=end)
        if end:
            self.undelivered = None         # the phone hangs up now: do not say goodbye again next time

    async def command(self, d: dict):
        kind = d.get("type")
        if kind == "press":
            await self.press()
        elif kind == "enough":
            await self.enough()
        elif kind == "played" and self.state == "speaking":
            self.undelivered = None
            await self.set_state("idle" if d.get("test") or self.ending else "listening")
            self.ending = False
        elif kind == "diag":
            print(time.strftime("%X"), "phone:", str(d.get("text"))[:900], flush=True)
        elif kind == "new_thread":
            agent.forget()
        elif kind == "voice_test" and self.state == "idle":
            self.task = asyncio.create_task(self.say("Привет, это мой голос. Так я буду тебе отвечать."))
        elif kind == "config":
            if d.get("voice") in voices():
                self.cfg["voice"] = d["voice"]
            if d.get("model") in agent.models:
                self.cfg["model"] = d["model"]
            if isinstance(d.get("silence"), (int, float)):
                self.cfg["silence"] = min(4.0, max(0.5, float(d["silence"])))
            for k in ("trigger", "stop_word"):
                if isinstance(d.get(k), bool):
                    self.cfg[k] = d[k]
            self.news = d.get("news") is True
            await self.set_live(d.get("live", True), d.get("waits") is True)
            if self.reconnected and self.news and not self.live and self.state == "idle" and self.undelivered_fresh():
                await self.send(type="ring")            # the first ring was lost with the connection
            self.reconnected = False
        elif kind == "declined":
            self.undelivered, self.ending = None, False


phone: Session | None = None       # survives reconnects, unlike the browser's sessions
voice_thread = asyncio.Lock()      # one message at a time: an answer must not go to another question


async def watch_news(_app=None):
    """Tell the phone when another session finishes or asks something, once nobody is at the Mac."""
    since, queue, told = time.time(), {}, set()
    broken = False
    while True:
        await asyncio.sleep(NEWS_EVERY_S)
        try:
            now = time.time()
            # a little overlap: a run is written a moment after the time it carries
            for e in await asyncio.to_thread(agent.news, since - 30):
                if e.key not in told:
                    queue[e.thread] = e
            since = now
            broken = False
            if not queue:
                continue
            idle = await asyncio.to_thread(t3_news.mac_idle)
            for e in list(queue.values()):
                if not await asyncio.to_thread(agent.still_news, e, now, idle):
                    del queue[e.thread]
                    told.add(e.key)
            s = phone
            if not queue or idle < t3_news.AWAY_S or not s or not s.news or s.ws.closed or s.state != "idle" or s.undelivered_fresh():
                continue
            if await asyncio.to_thread(mac_mic.listeners):
                continue                    # a call on the Mac: the phone knows nothing about it
            e = min(queue.values(), key=lambda x: x.at)
            if e.kind != "question" and await agent.paused(e):
                continue
            del queue[e.thread]
            told.add(e.key)
            print(time.strftime("%X"), f"news: {e.kind}, {e.title}", flush=True)
            async with voice_thread:
                reply = await agent.ask(t3_news.brief(e), s.cfg["model"])
            if nothing_to_say(reply):
                print(time.strftime("%X"), "news: nothing to say", flush=True)
                continue
            while s.state != "idle":            # a conversation started meanwhile
                await asyncio.sleep(1)
            s.task = asyncio.create_task(s.deliver(reply, {}, time.monotonic()))
        except Exception as e:
            if not broken:
                print(time.strftime("%X"), "news failed:", repr(e)[:400], flush=True)
            broken = True


async def start_news(app):
    if agent.has_news:
        app["news"] = asyncio.create_task(watch_news())


def token() -> str:
    if not TOKEN.exists():
        TOKEN.touch(mode=0o600)
        TOKEN.write_text(secrets.token_urlsafe(32))
    return TOKEN.read_text().strip()


def has_key(req: web.Request) -> bool:
    return hmac.compare_digest(req.headers.get("Authorization", "").encode(), f"Bearer {token()}".encode())


def is_local(req: web.Request) -> bool:
    """Opened on this computer, not through `tailscale serve`: that one also connects from localhost, and Host and
    Origin can be forged there, but it always adds X-Forwarded-For."""
    return req.host in (f"localhost:{PORT}", f"127.0.0.1:{PORT}") and "X-Forwarded-For" not in req.headers


async def file(req: web.Request):
    """A file the agent attached to a reply. Nothing else on the Mac can be fetched."""
    if not has_key(req) and not is_local(req):
        raise web.HTTPForbidden()
    p = files.get(req.match_info["id"])
    if not p or not p.is_file():
        raise web.HTTPNotFound()
    # always a download: an attached HTML page must not run with this page's rights
    return web.FileResponse(p, headers={"Content-Disposition": "attachment", "X-Content-Type-Options": "nosniff"})


async def ws_handler(req: web.Request):
    global phone
    by_key = has_key(req)
    # a page on another site could otherwise open this socket and talk to the agent
    if not by_key and not (is_local(req) and req.headers.get("Origin") in ORIGINS):
        raise web.HTTPForbidden()
    ws = web.WebSocketResponse(max_msg_size=1 << 20, heartbeat=20)
    await ws.prepare(req)
    s = phone if by_key and phone else Session(ws, by_key)
    await ws.send_str(json.dumps({"type": "hello", "voices": voices(), "models": agent.models, "config": s.cfg}))
    if by_key:
        phone = s
        await s.attach(ws)
        print(time.strftime("%X"), "phone connected", flush=True)
    async for m in ws:
        if m.type == WSMsgType.BINARY:
            await s.audio(m.data)
        elif m.type == WSMsgType.TEXT:
            await s.command(json.loads(m.data))
    if by_key:
        print(time.strftime("%X"), "phone disconnected" if s.ws is ws else "old connection closed", flush=True)
    elif s.task:
        s.task.cancel()
    return ws


async def pair(req: web.Request):
    """QR code for the iPhone app. Holds the key, so it is shown only on this Mac."""
    if not is_local(req):
        raise web.HTTPForbidden()
    p = await asyncio.create_subprocess_exec(TAILSCALE, "status", "--json", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    info = json.loads((await p.communicate())[0] or b"{}")
    name = (info.get("Self") or {}).get("DNSName", "").rstrip(".")
    if info.get("BackendState") != "Running" or not name:
        return web.Response(text="Tailscale is off on this Mac: turn it on and reload the page.")
    link = f"earshot://pair?{urlencode({'url': f'wss://{name}/ws', 'token': token()})}"
    return web.Response(text="<!doctype html><meta charset=utf-8><title>Pair iPhone</title><body style='font:18px system-ui;"
                        "text-align:center;padding:40px;background:#fff;color:#222'><p>Scan with the iPhone camera. The app must already be installed.</p>"
                        f"<p>It will ask about this address: <b>{name}</b></p>"
                        + segno.make(link, error="m").svg_inline(scale=6), content_type="text/html", headers={"Cache-Control": "no-store"})


async def index(_):
    return web.FileResponse(ROOT / "index.html", headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    print(f"Backend: {CONFIG.backend}. Loading models…", flush=True)
    load_engines()
    app = web.Application()
    app.add_routes([web.get("/", index), web.get("/ws", ws_handler), web.get("/pair", pair), web.get("/file/{id}", file)])
    app.on_startup.append(start_news)
    print(f"Ready: http://localhost:{PORT}", flush=True)
    web.run_app(app, host="127.0.0.1", port=PORT, print=None)
