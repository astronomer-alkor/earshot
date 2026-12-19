"""The phone loses the connection while the agent thinks: the reply must be spoken after it returns, once.

Run the server with the demo backend, then: uv run bench/reconnect.py phrase.wav   (a phrase that starts with «Клод»)
"""

import asyncio
import json
import subprocess
import sys

import aiohttp

sys.path.insert(0, ".")
import config

URL = f"http://localhost:{config.load().port}/ws"
KEY = {"Authorization": f"Bearer {(config.ROOT / 'token.txt').read_text().strip()}"}
PCM = subprocess.run(["ffmpeg", "-v", "error", "-i", sys.argv[1], "-af", "apad=pad_dur=5", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                     capture_output=True, check=True).stdout


async def until(ws, what, timeout=15):
    seen, wav = [], 0

    async def go():
        nonlocal wav
        async for m in ws:
            if m.type == aiohttp.WSMsgType.BINARY:
                wav += 1
                continue
            d = json.loads(m.data)
            seen.append(d.get("state") or d["type"])
            if what in (d["type"], d.get("state")):
                return
    await asyncio.wait_for(go(), timeout)
    print("  ", seen, "sentences:", wav)


async def feed(ws):
    for i in range(0, len(PCM), 2048):
        await ws.send_bytes(PCM[i:i + 2048])
        await asyncio.sleep(.064)       # real time


async def main():
    async with aiohttp.ClientSession() as s:
        ws = await s.ws_connect(URL, headers=KEY)
        await ws.send_json({"type": "config", "live": True})
        f = asyncio.create_task(feed(ws))
        await until(ws, "thinking")
        f.cancel()
        await ws.close()
        print("dropped while thinking; back after the reply is ready")
        await asyncio.sleep(5)
        ws = await s.ws_connect(URL, headers=KEY)
        await ws.send_json({"type": "config", "live": True})
        await until(ws, "speech_end")
        await ws.close()
        print("dropped before it was played; back again")
        await asyncio.sleep(1)
        ws = await s.ws_connect(URL, headers=KEY)
        await ws.send_json({"type": "config", "live": True})
        await until(ws, "speech_end")
        await ws.send_json({"type": "played"})
        await until(ws, "listening")
        await ws.close()
        print("played; back again: must be silent")
        ws = await s.ws_connect(URL, headers=KEY)
        await ws.send_json({"type": "config", "live": True})
        try:
            await until(ws, "speech_end", 4)
            print("REPEATED")
        except asyncio.TimeoutError:
            print("   silent, ok")
        await ws.close()


asyncio.run(main())
