"""Settings from config.toml (or the file named in EARSHOT_CONFIG). Without a file the demo backend is used."""

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STT = "mlx-community/whisper-large-v3-turbo"
SILERO = ROOT / "models/silero_ru.pt"        # optional, see download_models.py


@dataclass
class Config:
    backend: str = "demo"               # demo | claude-code | t3
    project: str = "~"                  # the folder the agent works in
    port: int = 8737
    models: list[str] = field(default_factory=lambda: ["opus", "sonnet", "haiku"])
    vocabulary: list[str] = field(default_factory=list)     # names Whisper should know how to spell
    claude_command: str = "claude"
    claude_args: list[str] = field(default_factory=list)
    t3_command: str = "~/.t3/bin/t3"
    t3_database: str = "~/.t3/userdata/statev2.sqlite"
    t3_provider: str = "claudeAgent"


def load(path: Path | None = None) -> Config:
    path = path or Path(os.environ.get("EARSHOT_CONFIG", ROOT / "config.toml"))
    d = tomllib.loads(path.read_text()) if path.exists() else {}
    if unknown := d.keys() - {f.name for f in fields(Config)}:
        raise SystemExit(f"{path}: unknown settings: {', '.join(sorted(unknown))}")
    return Config(**d)
