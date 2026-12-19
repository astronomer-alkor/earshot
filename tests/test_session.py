import asyncio
import json
import pytest
import server


class Phone:
    closed = False

    def __init__(self): self.got = []
    async def send_str(self, s): self.got.append(json.loads(s))
    async def send_bytes(self, b): self.got.append({"type": "wav"})


@pytest.mark.parametrize("state", ["listening", "thinking", "speaking"])
def test_m_button_ends_the_conversation_for_good(state, monkeypatch):
    async def slow(text, model):
        await asyncio.sleep(0.05)
        return "Ответ."

    async def go():
        monkeypatch.setattr(server.agent, "ask", slow)
        monkeypatch.setattr(server, "voice_thread", asyncio.Lock())
        monkeypatch.setattr(server, "engines", {"tts": type("T", (), {"speakers": ["eugene"]})})
        s = server.Session(ws := Phone())
        s.live, s.state, s.parts = True, state, ["начало"]
        if state == "thinking":
            s.task = asyncio.create_task(s.turn(None, 0, "вопрос"))
            await asyncio.sleep(0.01)
        if state == "speaking":
            s.undelivered = ("Ответ.", server.time.monotonic())
        await s.command({"type": "enough"})
        await s.command({"type": "config", "live": False, "news": True})
        await asyncio.sleep(0.15)
        assert s.state == "idle" and not s.undelivered and not s.parts
        assert not [m for m in ws.got if m["type"] in ("ring", "reply", "wav", "error")]
    asyncio.run(go())
