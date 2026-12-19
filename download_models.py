"""Download the speech models: Whisper (speech to text) and Silero (Russian text to speech), about 1.8 GB.

  uv run download_models.py              both
  uv run download_models.py --no-silero  without Silero: the server speaks with the macOS voice Milena

They are not part of this repository and have their own licenses. Silero TTS is CC BY-NC-SA 4.0: no commercial use.
"""

import hashlib
import sys
import urllib.request

from huggingface_hub import snapshot_download

from config import SILERO, STT

URL = "https://models.silero.ai/models/tts/ru/v5_6_ru.pt"
# the file is a pickle, that is, code: load only the one this project was tested with
SHA256 = "04cc9b1d08ce38bcaa9d02c488d80d3e6806d17f7eaa7c95982f36a3cbf50b2e"


def silero() -> None:
    if not SILERO.exists():
        SILERO.parent.mkdir(exist_ok=True)
        part = SILERO.with_suffix(".part")
        urllib.request.urlretrieve(URL, part)
        if hashlib.sha256(part.read_bytes()).hexdigest() != SHA256:
            part.unlink()
            raise SystemExit("The Silero model has changed on its server. Not saved.")
        part.rename(SILERO)
    print("Silero:", SILERO, "(CC BY-NC-SA 4.0, non-commercial)")


if __name__ == "__main__":
    print("Whisper:", snapshot_download(STT))
    if "--no-silero" not in sys.argv:
        silero()
