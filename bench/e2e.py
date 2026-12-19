"""Drive a running server like a client: play WAV files into it in real time and print every event.

  uv run bench/e2e.py '{"trigger": true}' first.wav second.wav
"""

import asyncio
import json
import subprocess
import sys
import time

import aiohttp

sys.path.insert(0, ".")
import config

URL = f"http://localhost:{config.load().port}"
CHUNK = 2048            # bytes, 64 ms


def pcm(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                          capture_output=True, check=True).stdout


async def main(cfg, files):
    async with aiohttp.ClientSession() as s, s.ws_connect(URL + "/ws", origin=URL) as ws:
        t0 = time.time()
        state, ended, chunks = "idle", False, 0

        async def reader():
            nonlocal state, ended, chunks
            async for m in ws:
                if m.type == aiohttp.WSMsgType.BINARY:
                    chunks += 1
                    continue
                d = json.loads(m.data)
                print(f"{time.time() - t0:6.1f}", d, flush=True)
                if d["type"] == "state":
                    state = d["state"]
                if d["type"] == "speech_end":
                    print("       sentences:", chunks)
                    chunks, ended = 0, True
                    await ws.send_json({"type": "played"})

        async def feed(data):
            for i in range(0, len(data), CHUNK):
                await ws.send_bytes(data[i:i + CHUNK])
                await asyncio.sleep(CHUNK / 2 / 16000)

        r = asyncio.create_task(reader())
        await ws.send_json({"type": "config", **cfg})
        await asyncio.sleep(.3)
        if not cfg.get("trigger"):
            await ws.send_json({"type": "press"})
        for f in files:
            ended = False
            await feed(pcm(f))
            t = time.time()
            while not ended and time.time() - t < 60:
                await feed(b"\0" * CHUNK)
        t = time.time()
        while state != "idle" and time.time() - t < 14:
            await feed(b"\0" * CHUNK)
        r.cancel()


asyncio.run(main(json.loads(sys.argv[1]), sys.argv[2:]))
