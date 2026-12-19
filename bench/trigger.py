"""Is the name «Клод» recognised, and do similar words stay quiet?

Synthetic voices, clean and with a low rumble at 5 dB: real street speech will do worse.

  uv run bench/trigger.py
"""

import subprocess
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, ".")
import dialog
import server

YES = ["Клод.", "Клод!", "Клод, какая завтра погода?", "Клод, напомни купить молоко."]
NO = ["Код.", "Код не работает.", "Клад нашли.", "Клади сюда.", "Год назад было лучше.", "Кот пришёл.", "Холодно сегодня.",
      "Лёд.", "Вот.", "Клоун какой-то.", "Клодом я доволен."]

server.load_engines()
rng = np.random.default_rng(2)
stt, tts = [], []
for want, texts in ((True, YES), (False, NO)):
    for t in texts:
        res = []
        for v in server.voices():
            with tempfile.NamedTemporaryFile(suffix=".wav") as f:
                t0 = time.perf_counter()
                f.write(server.tts_pool.submit(server.synth, t, v).result())
                tts.append(time.perf_counter() - t0)
                f.flush()
                a = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", f.name, "-af", "adelay=300,apad=pad_dur=0.6", "-ac", "1",
                                                  "-ar", "16000", "-f", "f32le", "-"], capture_output=True, check=True).stdout, "<f4")
            n = np.cumsum(rng.normal(size=len(a)))
            n -= np.convolve(n, np.ones(300) / 300, "same")
            for snr in (None, 5):
                x = a if snr is None else (a + n / n.std() * a.std() / 10 ** (snr / 20)).astype(np.float32)
                t0 = time.perf_counter()
                h = server.stt_pool.submit(server.transcribe, x).result()
                stt.append(time.perf_counter() - t0)
                res.append(((dialog.after_trigger(h) is not None) == want, h))
        ok = sum(r[0] for r in res)
        print(f"{'call' if want else 'other':5} {t:32} {ok}/{len(res)}", "" if ok == len(res) else sorted({r[1] for r in res if not r[0]}), flush=True)
print(f"median time: speech to text {np.median(stt):.2f} s, text to speech {np.median(tts):.2f} s")
