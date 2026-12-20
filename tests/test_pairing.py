"""Pairing links: what the phone accepts, and which address it shows. Runs the app's own Swift code on the Mac."""

import asyncio
import json
import re
import subprocess
from urllib.parse import urlencode

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import server

MAIN = """
import Foundation
for l in CommandLine.arguments.dropFirst(2) {
    print(URL(string: l).flatMap { Pairing($0, local: CommandLine.arguments[1] == "debug") }.map { "\\($0.host) \\($0.url) \\($0.token)" } ?? "-")
}
"""


@pytest.fixture(scope="module")
def parse(tmp_path_factory):
    d = tmp_path_factory.mktemp("swift")
    (d / "main.swift").write_text(MAIN)
    subprocess.run(["swiftc", str(server.ROOT / "ios/Sources/Pairing.swift"), str(d / "main.swift"), "-o", str(d / "parse")], check=True)
    return lambda link, build="release": subprocess.run([str(d / "parse"), build, link], capture_output=True, text=True, check=True).stdout.strip()


def link(url, token="k"):
    return "earshot://pair?" + urlencode({"url": url, "token": token})


@pytest.mark.parametrize("url,host", [
    ("wss://mac.tail1.ts.net/ws", "mac.tail1.ts.net"),
    ("wss://mac.tail1.ts.net:8443/ws", "mac.tail1.ts.net:8443"),
    ("wss://mac.tail1.ts.net@evil.example/ws", None),       # looks like the Mac, leads elsewhere
    ("wss://mac.tail1.ts.net:x@evil.example/ws", None),
    ("wss://mac.tail1.ts.net%2Fws.evil.example/ws", None),  # a slash inside the name
    ("wss://mac.tail1.ts.net%0A%0A.evil.example/ws", None),    # line breaks push the rest out of sight
    ("wss://mac.tail1.ts.net%E2%80%AE.evil.example/ws", None), # reverses the text after it
    ("wss://m%D0%B0c.tail1.ts.net/ws", None),               # a Cyrillic letter
    ("wss://m\u0430c.tail1.ts.net/ws", "xn--mc-7kc.tail1.ts.net"),     # the same letter, visible
    ("ws://mac.tail1.ts.net/ws", None),                     # not encrypted
    ("ws://localhost:8737/ws", None),                       # only a debug build
    ("https://mac.tail1.ts.net/ws", None),
    ("wss:///ws", None),
    ("wss://:80/ws", None),
    ("", None),
])
def test_address(parse, url, host):
    shown = parse(link(url))
    assert shown.split()[0] == host if host else shown == "-"


def test_local_server_only_in_a_debug_build(parse):
    assert parse(link("ws://localhost:8737/ws"), "debug").startswith("localhost:8737 ")
    assert parse(link("ws://localhost.evil.example/ws"), "debug") == "-"


def test_incomplete_or_ambiguous_link(parse):
    good = link("wss://mac.tail1.ts.net/ws")
    assert parse(good + "&url=wss%3A%2F%2Fevil.example%2Fws") == "-" and parse(good + "&token=other") == "-"
    assert parse("earshot://pair?url=wss%3A%2F%2Fmac.tail1.ts.net%2Fws") == "-" and parse(link("wss://mac.tail1.ts.net/ws", "")) == "-"


def test_the_code_on_the_mac_is_accepted_and_shows_the_same_address(parse, tmp_path, monkeypatch):
    status = tmp_path / "tailscale"
    status.write_text("#!/bin/sh\necho '" + json.dumps({"BackendState": "Running", "Self": {"DNSName": "mac.tail1.ts.net."}}) + "'\n")
    status.chmod(0o755)
    monkeypatch.setattr(server, "TAILSCALE", str(status))
    monkeypatch.setattr(server, "TOKEN", tmp_path / "token")
    links = []
    make = server.segno.make
    monkeypatch.setattr(server.segno, "make", lambda text, **k: links.append(text) or make(text, **k))

    async def go():
        app = web.Application()
        app.add_routes([web.get("/pair", server.pair)])
        async with TestClient(TestServer(app)) as c:
            async with c.get("/pair", headers={"Host": f"localhost:{server.PORT}"}) as r:
                page = await r.text()
            async with c.get("/pair", headers={"Host": f"localhost:{server.PORT}", "X-Forwarded-For": "100.64.0.9"}) as r:
                assert r.status == 403      # the page holds the key
            return page
    page = asyncio.run(go())
    host, url, token = parse(links[0]).split()
    assert (host, url, token) == ("mac.tail1.ts.net", "wss://mac.tail1.ts.net/ws", server.token())
    assert re.search(r"<b>(.*?)</b>", page)[1] == host
