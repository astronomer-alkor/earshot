"""What other T3 Code threads finished or ask, read from T3's own database (read-only).

T3 has no command that reports this, so the tables of statev2.sqlite are read directly. If an update of T3
renames them, `poll` raises, the server logs it and goes on without news.
"""

import json
import re
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

VOICE = "[голос]"           # work started by voice carries this mark, so its end is news too
TALKED_S = 12 * 3600        # a background task's end is news only where the user wrote this recently
EXPIRES_S = 40 * 60
AWAY_S = 90                 # the Mac untouched this long: nobody is at it


@dataclass
class Event:
    key: str
    thread: str
    title: str
    at: float               # unix time it happened
    asked: str              # what the user wanted there
    text: str               # the thread's last words, or its question
    kind: str               # done | failed | question


def stamp(iso: str | None) -> float:
    return datetime.fromisoformat(iso).timestamp() if iso else 0.0


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(t % 1 * 1000):03d}Z"


def from_user(m: dict) -> bool:
    return m.get("createdBy") == "user" or str(m.get("text", "")).startswith(VOICE)


def poll(since: float, skip: set[str], db: Path) -> list[Event]:
    """Events after `since`, in threads other than `skip`."""
    d = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
    try:
        return [*_runs(d, since, skip), *_questions(d, since, skip)]
    finally:
        d.close()


def _thread(d, tid: str) -> dict | None:
    r = d.execute("select payload_json from orchestration_v2_projection_threads where thread_id=? and archived_at is null and deleted_at is null", (tid,)).fetchone()
    t = json.loads(r[0]) if r else None
    return None if t is None or (t.get("lineage") or {}).get("parentThreadId") else t


def _asked(d, tid: str) -> tuple[str, float]:
    """The user's last message in the thread and its time."""
    for text, at in d.execute("""select json_extract(payload_json,'$.text'), created_at from orchestration_v2_projection_messages
            where thread_id=? and role='user' and (json_extract(payload_json,'$.createdBy')='user' or json_extract(payload_json,'$.text') like ?)
            order by created_at desc limit 1""", (tid, VOICE + "%")):
        return text or "", stamp(at)
    return "", 0.0


def _runs(d, since, skip):
    rows = d.execute("""select r.run_id, r.thread_id, r.status, r.completed_at, r.requested_at, m.payload_json
        from orchestration_v2_projection_runs r left join orchestration_v2_projection_messages m
          on m.message_id = json_extract(r.payload_json,'$.userMessageId')
        where r.completed_at > ? and r.status in ('completed','failed') order by r.completed_at""", (iso(since),)).fetchall()
    for rid, tid, status, done, requested, m in rows:
        m = json.loads(m) if m else {}
        # mail, schedules and other threads write as agent/mcp: nobody waits for that work
        if tid in skip or not (from_user(m) or m.get("notification")) or str(m.get("text", "")).startswith("/"):
            continue
        t = _thread(d, tid)
        if not t or d.execute("select 1 from orchestration_v2_projection_runs where thread_id=? and requested_at>?", (tid, requested)).fetchone():
            continue                # already working on the next message
        asked, at = _asked(d, tid)
        if stamp(done) - at > TALKED_S:
            continue
        last = d.execute("""select json_extract(payload_json,'$.text') from orchestration_v2_projection_messages
            where run_id=? and role='assistant' order by created_at desc limit 1""", (rid,)).fetchone()
        yield Event(rid, tid, t["title"], stamp(done), asked, (last and last[0]) or "", "failed" if status == "failed" else "done")


def _questions(d, since, skip):
    for rid, tid, at, node in d.execute("""select runtime_request_id, thread_id, created_at, node_id
            from orchestration_v2_projection_runtime_requests where status='pending' and created_at > ?""", (iso(since),)).fetchall():
        t = None if tid in skip else _thread(d, tid)
        if t:
            yield Event(rid, tid, t["title"], stamp(at), _asked(d, tid)[0], "", "question")


def still_news(e: Event, now: float, mac_idle: float, db: Path) -> bool:
    """False once it was seen, answered, or is too old."""
    if now - e.at > EXPIRES_S:
        return False
    d = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
    try:
        t = _thread(d, e.thread)
        if not t:
            return False
        if e.kind == "question":
            r = d.execute("select status from orchestration_v2_projection_runtime_requests where runtime_request_id=?", (e.key,)).fetchone()
            if not r or r[0] != "pending":
                return False
        elif d.execute("select 1 from orchestration_v2_projection_runs where thread_id=? and requested_at>?", (e.thread, iso(e.at))).fetchone():
            return False
        seen = stamp(t.get("lastVisitedAt"))
        # a thread left open on the Mac is marked as visited by itself the moment it finishes
        return not (seen > e.at and (seen - e.at > 60 or now - mac_idle > e.at))
    finally:
        d.close()


def mac_idle() -> float:
    """Seconds since the Mac's keyboard or mouse was touched."""
    out = subprocess.run(["ioreg", "-c", "IOHIDSystem", "-r", "-d", "1"], capture_output=True, text=True, timeout=5).stdout
    m = re.search(r'"HIDIdleTime" = (\d+)', out)
    return int(m[1]) / 1e9 if m else 0.0


def background_work(thread: dict) -> bool:
    """From `t3 thread show --json`: the thread only paused and will go on by itself."""
    return bool(thread.get("activeRunId") or thread.get("pendingBackgroundTasks") or thread.get("blockedOnThreadWait") or thread.get("snoozed"))


def brief(e: Event) -> str:
    """The message for the voice thread, which turns it into a phrase or two."""
    what = {"done": "закончил ход", "failed": "остановился с ошибкой", "question": "задал вопрос и ждёт ответа"}[e.kind]
    tail = e.text if len(e.text) <= 5000 else e.text[:1500] + "\n…\n" + e.text[-3500:]
    return (f"[событие] Тред «{e.title}» (`{e.thread}`) {what}.\n\nПоследнее, о чём пользователь там просил:\n<просьба>\n{e.asked[:700]}\n</просьба>\n\n"
            + (f"Его ответ:\n<ответ>\n{tail}\n</ответ>" if tail else "Вопрос прочитай сам: `t3 thread show`."))
