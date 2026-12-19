"""Who may talk to the agent: the page on this computer and the paired phone, nobody else."""

import asyncio

import pytest
from aiohttp import WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

import server

LOCAL = {"Host": f"localhost:{server.PORT}", "Origin": f"http://localhost:{server.PORT}"}


@pytest.mark.parametrize("headers,allowed", [
    (LOCAL, True),
    ({"Authorization": "Bearer secret", "X-Forwarded-For": "100.64.0.1"}, True),
    ({}, False),
    ({"Authorization": "Bearer wrong"}, False),
    (LOCAL | {"Origin": "https://example.com"}, False),             # a page on another site
    (LOCAL | {"Host": "evil.example"}, False),                      # DNS rebinding
    (LOCAL | {"X-Forwarded-For": "100.64.0.1"}, False),             # a forged Origin from the tailnet
])
def test_socket(headers, allowed, tmp_path, monkeypatch):
    (tmp_path / "token").write_text("secret")
    monkeypatch.setattr(server, "TOKEN", tmp_path / "token")
    monkeypatch.setattr(server, "voices", lambda: ["eugene"])
    monkeypatch.setattr(server, "phone", None)

    async def go():
        app = web.Application()
        app.add_routes([web.get("/ws", server.ws_handler)])
        async with TestClient(TestServer(app)) as c:
            try:
                async with c.ws_connect("/ws", headers=headers) as ws:
                    return (await ws.receive_json())["type"] == "hello"
            except WSServerHandshakeError as e:
                assert e.status == 403
                return False
    assert asyncio.run(go()) is allowed
