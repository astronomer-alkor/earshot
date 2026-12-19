import asyncio
import json
import stat

import pytest

import backends
import config


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(backends, "STATE", tmp_path / "state.json")
    return tmp_path


def fake(path, reply: str, code: int = 0):
    """A command that logs its arguments and input, then prints `reply`."""
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{path}.args'\ncat >> '{path}.in'\ncat <<'END'\n{reply}\nEND\nexit {code}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def ask(agent, text, model="opus"):
    return asyncio.run(agent.ask(text, model))


def test_claude_code_continues_the_session(home):
    cmd = home / "claude"
    agent = backends.ClaudeCode(config.Config(backend="claude-code", project=str(home), claude_args=["--allowedTools", "Read"],
                                              claude_command=fake(cmd, json.dumps({"result": "Привет.", "session_id": "s1"}))))
    assert ask(agent, "[голос] раз") == "Привет." and ask(agent, "[голос] два") == "Привет."
    first, second = (home / "claude.args").read_text().splitlines()
    assert "--resume" not in first and "--allowedTools Read" in first and second.endswith("--resume s1")
    said = (home / "claude.in").read_text()
    assert said.count("Это голосовой чат") == 1 and "{root}" not in said      # the instruction goes only once
    agent.forget()
    ask(agent, "три")
    assert "--resume" not in (home / "claude.args").read_text().splitlines()[-1]


def test_claude_code_error_is_shown(home):
    agent = backends.ClaudeCode(config.Config(backend="claude-code", project=str(home),
                                              claude_command=fake(home / "claude", json.dumps({"is_error": True, "result": "Not logged in"}))))
    with pytest.raises(RuntimeError, match="Not logged in"):
        ask(agent, "раз")


def test_t3_keeps_the_thread_that_asked_a_question(home):
    cmd = home / "t3"
    agent = backends.T3(config.Config(backend="t3", project=str(home), t3_command=fake(cmd, json.dumps({"threadId": "t1"}), 2)))
    with pytest.raises(RuntimeError, match="waiting for your answer"):
        ask(agent, "раз")
    fake(cmd, json.dumps({"threadId": "t1", "reply": "Да."}))
    assert ask(agent, "два") == "Да."
    assert (home / "t3.args").read_text().splitlines()[-1] == "thread send t1 - --wait --json"


def test_changed_instruction_is_sent_again(home, monkeypatch):
    agent = backends.ClaudeCode(config.Config(backend="claude-code", project=str(home),
                                              claude_command=fake(home / "claude", json.dumps({"result": "Да.", "session_id": "s1"}))))
    ask(agent, "раз")
    monkeypatch.setattr(agent, "prompt", lambda: "Новые правила.")
    ask(agent, "два")
    assert "Новые правила.\n---\n\nдва" in (home / "claude.in").read_text()


def test_backends_keep_separate_conversations(home):
    a = backends.T3(config.Config(backend="t3"))
    b = backends.ClaudeCode(config.Config(backend="claude-code"))
    a.save({"opus": "t1"})
    b.save({"opus": "s1"})
    b.forget()
    assert a.state() == {"opus": "t1"} and b.state() == {}


def test_config(tmp_path):
    f = tmp_path / "c.toml"
    assert config.load(f).backend == "demo"
    f.write_text('backend = "t3"\nport = 9000\n')
    assert config.load(f).port == 9000
    f.write_text('bakend = "t3"\n')
    with pytest.raises(SystemExit, match="bakend"):
        config.load(f)


def test_example_config_is_valid():
    assert config.load(config.ROOT / "config.example.toml").backend in backends.BACKENDS
