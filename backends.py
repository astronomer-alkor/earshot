"""What answers the user. A backend takes the recognised words and returns the text to say.

To add one, subclass Backend, implement `run` and put it into BACKENDS. `news` is optional: it lets the agent
speak first, see T3.
"""

import asyncio
import hashlib
import json
import subprocess
from pathlib import Path

import t3_news
from config import ROOT, Config

STATE = ROOT / "state.json"
NOTES = {"{root}": str(ROOT)}       # what may stand in a prompt


class NoReply(RuntimeError):
    """The message was delivered, but there is nothing to say. The conversation must not be lost."""

    def __init__(self, text: str, conversation: str | None):
        super().__init__(text)
        self.conversation = conversation


class Backend:
    prompts = ("voice_prompt.md",)  # goes into the first message of a conversation
    has_news = False

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.models = tuple(cfg.models)
        self.project = str(Path(cfg.project).expanduser())

    async def run(self, text: str, model: str, conversation: str | None) -> tuple[str, str | None]:
        """Send `text` and wait. `conversation` is None the first time; returns the reply and the conversation's id."""
        raise NotImplementedError

    async def ask(self, text: str, model: str) -> str:
        """One conversation per model, created on first use. It is remembered between restarts."""
        state = self.state()
        conversation, prompt = state.get(model), self.prompt()
        version = hashlib.sha256(prompt.encode()).hexdigest()[:12]
        if not conversation:
            text = f"{prompt}\n---\n\n{text}" if prompt else text
        elif state.get("prompt") != version:
            text = f"Инструкция голосового чата обновилась, действует эта:\n\n{prompt}\n---\n\n{text}"
        try:
            reply, conversation = await self.run(text, model, conversation)
            if not reply:
                raise NoReply("empty reply", conversation)
        except NoReply as e:
            conversation = e.conversation
            raise
        finally:
            if conversation:
                self.save({**state, model: conversation, "prompt": version})
        return reply

    def prompt(self) -> str:
        text = "\n".join((ROOT / p).read_text() for p in self.prompts)
        for k, v in NOTES.items():
            text = text.replace(k, v)
        return text

    def state(self) -> dict:
        return (json.loads(STATE.read_text()) if STATE.exists() else {}).get(self.cfg.backend, {})

    def save(self, state: dict) -> None:
        everything = json.loads(STATE.read_text()) if STATE.exists() else {}
        STATE.write_text(json.dumps({**everything, self.cfg.backend: state}))

    def forget(self) -> None:
        """The next phrase starts a new conversation."""
        self.save({})


class Demo(Backend):
    prompts = ()
    models = ("demo",)

    def __init__(self, cfg: Config):
        super().__init__(cfg)
        self.models = Demo.models

    async def run(self, text, model, conversation):
        await asyncio.sleep(1)
        return f"Я услышал: {text.removeprefix(t3_news.VOICE).strip()}\nЭто демонстрация, агент не подключён.", None


async def execute(*args: str, stdin: str, cwd: str | None = None) -> tuple[int, str, str]:
    p = await asyncio.create_subprocess_exec(*args, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = await p.communicate(stdin.encode())
    except asyncio.CancelledError:          # interrupted by the user
        if p.returncode is None:
            p.kill()
        raise
    return p.returncode, out.decode(), err.decode()


def parse(out: str, err: str, who: str) -> dict:
    try:
        d = json.loads(out)
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise RuntimeError((err or out)[:300] or f"{who} did not answer")
    return d


class ClaudeCode(Backend):
    """`claude -p`, resumed by session id. A new process for every phrase, so each reply pays its start."""

    async def run(self, text, model, conversation):
        args = [str(Path(self.cfg.claude_command).expanduser()), "-p", "--output-format", "json", "--model", model, *self.cfg.claude_args]
        if conversation:
            args += ["--resume", conversation]
        _, out, err = await execute(*args, stdin=text, cwd=self.project)
        d = parse(out, err, "Claude Code")
        if d.get("is_error"):
            raise RuntimeError(str(d.get("result") or d.get("subtype"))[:300])
        return d.get("result") or "", d.get("session_id") or conversation


class T3(Backend):
    """A thread in T3 Code, through its command line. Also reports what other threads finished or ask."""

    prompts = ("voice_prompt.md", "voice_prompt_t3.md")
    has_news = True

    def __init__(self, cfg: Config):
        super().__init__(cfg)
        self.command = str(Path(cfg.t3_command).expanduser())
        self.db = Path(cfg.t3_database).expanduser()

    async def run(self, text, model, conversation):
        args = ["send", conversation, "-"] if conversation else \
            ["start", self.project, "-", "--title", "Voice", "--provider", self.cfg.t3_provider, "--model", model]
        code, out, err = await execute(self.command, "thread", *args, "--wait", "--json", stdin=text)
        d = parse(out, err, "T3 Code")
        conversation = conversation or d.get("threadId")
        if not d.get("reply"):
            raise NoReply(d.get("error") or ("The agent is waiting for your answer in T3 Code" if code == 2 else "empty reply"), conversation)
        return d["reply"], conversation

    def news(self, since: float) -> list[t3_news.Event]:
        mine = {v for k, v in self.state().items() if k != "prompt"}
        return t3_news.poll(since, mine, self.db)

    def still_news(self, e: t3_news.Event, now: float, idle: float) -> bool:
        return t3_news.still_news(e, now, idle, self.db)

    async def paused(self, e: t3_news.Event) -> bool:
        """The thread waits for its own background work, so it has not finished yet."""
        _, out, err = await execute(self.command, "thread", "show", e.thread, "--messages", "1", "--json", stdin="")
        return t3_news.background_work(parse(out, err, "T3 Code")["thread"])


BACKENDS = {"demo": Demo, "claude-code": ClaudeCode, "t3": T3}


def make(cfg: Config) -> Backend:
    if cfg.backend not in BACKENDS:
        raise SystemExit(f"Unknown backend {cfg.backend!r}, choose one of: {', '.join(BACKENDS)}")
    return BACKENDS[cfg.backend](cfg)
