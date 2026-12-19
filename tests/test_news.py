import asyncio
import json
import sqlite3

import pytest

import server
import t3_news as news
from dialog import nothing_to_say

NOW = 1_800_000_000.0


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "t3.sqlite"
    d = sqlite3.connect(p)
    d.executescript("""
        create table orchestration_v2_projection_threads (thread_id, payload_json, archived_at, deleted_at);
        create table orchestration_v2_projection_runs (run_id, thread_id, status, requested_at, completed_at, payload_json);
        create table orchestration_v2_projection_messages (message_id, thread_id, run_id, role, created_at, payload_json);
        create table orchestration_v2_projection_runtime_requests (runtime_request_id, thread_id, node_id, status, created_at);""")

    def add(tid, start, end, by="user", text="сделай", parent=None, visited=None, status="completed", **extra):
        rid = f"{tid}:{start}"
        t = {"title": tid.upper(), "lineage": {"parentThreadId": parent}, "lastVisitedAt": visited and news.iso(NOW + visited)}
        d.execute("delete from orchestration_v2_projection_threads where thread_id=?", (tid,))
        d.execute("insert into orchestration_v2_projection_threads values (?,?,null,null)", (tid, json.dumps(t)))
        d.execute("insert into orchestration_v2_projection_runs values (?,?,?,?,?,?)",
                  (rid, tid, status, news.iso(NOW + start), end and news.iso(NOW + end), json.dumps({"userMessageId": "u" + rid})))
        for mid, role, body in [("u", "user", {"createdBy": by, "text": text, **extra}), ("a", "assistant", {"text": "готово"})]:
            d.execute("insert into orchestration_v2_projection_messages values (?,?,?,?,?,?)",
                      (mid + rid, tid, rid, role, news.iso(NOW + start), json.dumps(body, ensure_ascii=False)))
        d.commit()
    add.path, add.d = p, d
    return add


def titles(db, skip=()):
    return [(e.title, e.kind) for e in news.poll(NOW, set(skip), db.path)]


def test_only_the_users_work_is_news(db):
    db("mine", -60, 10)
    db("voice", -60, 10, by="agent", text="[голос] запусти тесты")
    db("broken", -60, 10, status="failed")
    db("sync", -60, 10, by="agent", text="[schedule] sync")
    db("stopped", -60, 10, status="cancelled")
    db("child", -60, 10, parent="mine")
    db("compact", -60, 10, text="/compact")
    db("old", -600, -5)
    db("hidden", -60, 10)
    assert titles(db, ["hidden"]) == [("MINE", "done"), ("VOICE", "done"), ("BROKEN", "failed")]


def test_background_task_is_news_only_after_a_recent_message(db):
    db("a", -600, -500)
    db("a", -60, 10, by="agent", text="Background command done", notification={"outcome": "completed"})
    db("b", -60, 10, by="agent", text="Update on pull request", notification={"outcome": "completed"})
    assert titles(db) == [("A", "done")]


def test_thread_that_works_on_is_not_news(db):
    db("a", -60, 10)
    db("a", 12, None, status="running")
    assert titles(db) == []


def test_question(db):
    db("a", -60, None, status="running")
    db.d.execute("insert into orchestration_v2_projection_runtime_requests values ('q','a','n','pending',?)", (news.iso(NOW + 5),))
    db.d.commit()
    e, = news.poll(NOW, set(), db.path)
    assert e.kind == "question" and news.still_news(e, NOW + 60, 999, db.path)
    db.d.execute("update orchestration_v2_projection_runtime_requests set status='resolved'")
    db.d.commit()
    assert not news.still_news(e, NOW + 60, 999, db.path)


@pytest.mark.parametrize("visited,mac_idle,want", [
    (None, 999, True),
    (-5, 999, True),       # looked before it finished
    (11, 999, True),       # the thread is open on the Mac, but nobody touched the Mac since
    (11, 20, False),       # somebody was at the Mac after it finished
    (80, 999, False),      # opened later, from the phone
])
def test_seen(db, visited, mac_idle, want):
    db("a", -60, 10, visited=visited)
    e, = news.poll(NOW, set(), db.path)
    assert news.still_news(e, NOW + 100, mac_idle, db.path) is want


def test_expires(db):
    db("a", -60, 10)
    e, = news.poll(NOW, set(), db.path)
    assert not news.still_news(e, NOW + news.EXPIRES_S + 60, 9999, db.path)


def test_silence_mark():
    assert nothing_to_say("[[молчу]]") and not nothing_to_say("Бэкенд закончил.")


class Phone:
    closed = False

    def __init__(self):
        self.got = []

    async def send_str(self, s):
        self.got.append(json.loads(s))

    async def send_bytes(self, b):
        self.got.append({"type": "wav"})

    async def close(self):
        self.closed = True

    def take(self):
        got, self.got = [d["type"] + (":" + d["state"] if "state" in d else "") for d in self.got if d["type"] != "timing"], []
        return got


@pytest.fixture
def speech(monkeypatch):
    monkeypatch.setattr(server, "synth", lambda text, voice: b"wav")
    monkeypatch.setattr(server, "voices", lambda: ["eugene"])


def cfg(live, on=True):
    return {"type": "config", "live": live, "news": on}


def test_rings_then_speaks_then_goes_quiet(speech):
    async def go():
        p = Phone()
        s = server.Session(p, by_key=True)
        await s.attach(p)
        await s.command(cfg(False))
        assert p.take() == []                                   # nothing disturbs the music
        await s.deliver("Бэкенд закончил. Мержить?", {}, 0)
        assert p.take() == ["ring"]
        await s.command(cfg(True)); await s.task
        assert p.take() == ["reply", "state:speaking", "wav", "wav", "speech_end"]
        await s.command({"type": "played"})
        assert p.take() == ["state:listening"]
        await s.command(cfg(False)); await s.command(cfg(True))
        assert p.take() == ["state:idle"]                       # not said twice
    asyncio.run(go())


def test_long_answer_comes_back_with_a_ring(speech, monkeypatch):
    async def go():
        ready = asyncio.Event()

        async def ask(text, model):
            await ready.wait()
            return "Вот ответ."
        monkeypatch.setattr(server.agent, "ask", ask)
        p = Phone()
        s = server.Session(p, by_key=True)
        await s.attach(p)
        await s.command(cfg(True))
        s.task = asyncio.create_task(s.turn(None, 0, "вопрос"))
        await asyncio.sleep(0.01)
        await s.command(cfg(False))                             # the music plays while Claude works
        p.take()
        ready.set(); await s.task
        assert p.take() == ["ring"]
        await s.command(cfg(True)); await s.task
        assert "wav" in p.take()
    asyncio.run(go())


def test_ring_lost_with_the_connection_is_repeated(speech):
    async def go():
        p = Phone()
        s = server.Session(p, by_key=True)
        await s.attach(p); await s.command(cfg(False))
        p.closed = True
        await s.deliver("Готово.", {}, 0)
        q = Phone()
        await s.attach(q); await s.command(cfg(False))
        assert q.take() == ["ring"]
        await s.command(cfg(False))
        assert q.take() == []
    asyncio.run(go())


def test_words_to_somebody_else_get_no_answer(speech, monkeypatch):
    async def go():
        async def ask(text, model):
            return "[[молчу]]"
        monkeypatch.setattr(server.agent, "ask", ask)
        p = Phone()
        s = server.Session(p, by_key=True)
        await s.attach(p); await s.command(cfg(True)); p.take()
        await s.turn(None, 0, "Смотри, собаки спят")
        assert p.take() == ["state:thinking", "user", "state:idle"] and not s.undelivered
    asyncio.run(go())


def test_answer_that_meets_the_closing_call_is_not_lost(speech):
    async def go():
        for waits, want in (True, ["ring"]), (False, []):
            p = Phone()
            s = server.Session(p, by_key=True)
            await s.attach(p); await s.command(cfg(True))
            await s.deliver("Вот ответ.", {}, 0); p.take()
            await s.command(cfg(False) | {"waits": waits})
            assert p.take() == want
    asyncio.run(go())
