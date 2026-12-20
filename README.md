# Earshot

Talk to a coding agent through your headphones. An iPhone app sends your voice to your own Mac, where Whisper recognises it, Claude Code or a T3 Code thread answers, and Silero reads the answer back.

It is a personal project, built around one set-up: an Apple silicon Mac, an iPhone, Marshall headphones, and conversations in Russian.

<img src="docs/demo.gif" width="270" alt="A conversation in the app, played four times faster"> <img src="docs/question.png" width="270" alt="The app is speaking a reply"> <img src="docs/file.png" width="270" alt="A screenshot sent by the agent">

The demo runs in the simulator at 4× speed. Claude Code answers for real, the tea shop project is invented, and the questions are synthesised speech. In English:

> — Did the tests pass?<br>
> — No, one of four failed: at exactly fifty euros shipping should be free, but you are charged four ninety. The code says “greater” instead of “greater or equal”. Fix it?<br>
> — Yes, fix it and run the tests again.<br>
> — Fixed, all four tests pass now. I have not committed the change.<br>
> — Show me the screenshot of the checkout page.

## How it works

```
 iPhone app / browser page                     Mac: server.py
┌──────────────────────────┐   WebSocket   ┌─────────────────────────────────────────┐
│ microphone, 16 kHz PCM   │ ────────────► │ Silero VAD    where does a phrase end   │
│                          │               │ Whisper (MLX) what was said             │
│ headphones               │ ◄──────────── │ backend       Claude Code, T3 Code, demo│
│                          │ WAV, sentence │ Silero TTS    text to speech            │
└──────────────────────────┘  by sentence  └─────────────────────────────────────────┘
```

The client only records, plays and shows the state. The server makes every decision and keeps one state machine per client: `idle → listening → thinking → speaking → listening`.

Things that took the most work:

- **Wake word without a separate model.** While idle, the server transcribes short phrases and checks whether they start with «Клод» (Claude), allowing for the ways Whisper misspells it. See `dialog.py`.
- **Music.** iOS does not let a background app open the microphone over another app's music unless it looks like a call. The app either keeps the iPhone's microphone open beside the music and only lowers the volume, or shows the conversation as a CallKit call. See `Audio.swift` and `Call.swift`.
- **Lost connections.** A reply the phone did not confirm as played is spoken again after it reconnects, and only once. `bench/reconnect.py` checks this on a running server.
- **The agent speaks first.** With the T3 Code backend the server notices when another thread finishes or asks a question while nobody is at the Mac, and tells you in your headphones.
- **The M button.** Marshall headphones announce its presses over Bluetooth LE, so a double press starts and ends a conversation from the pocket. The app only listens and writes nothing to the headphones. Tested with the Monitor III A.N.C. only.
- **Russian speech.** Silero skips digits and Latin letters, so `tts_text.py` spells them out first. `stress.txt` fixes wrong stresses.

## Run it

You need an Apple silicon Mac with macOS 14.4 or later, [uv](https://docs.astral.sh/uv/) and about 4 GB of disk space.

```sh
git clone https://github.com/astronomer-alkor/earshot && cd earshot
uv sync
uv run download_models.py     # Whisper and Silero, 1.8 GB; read "Licenses" below first
uv run server.py              # then open http://localhost:8737
```

Say «Клод, привет». Without a config the `demo` backend repeats what it heard, so you can check the sound before connecting an agent.

### Connect an agent

```sh
cp config.example.toml config.toml
```

| `backend` | Needs | Notes |
|---|---|---|
| `demo` | nothing | Repeats your words. |
| `claude-code` | [Claude Code](https://claude.com/claude-code), signed in | Starts `claude -p` for every phrase and resumes the session. Tools that need permission are refused unless you allow them in `claude_args`. |
| `t3` | [T3 Code](https://github.com/pingdotgg/t3code), running, with its `t3` command | Keeps a thread per model. The only backend that speaks first; for that it reads T3's internal SQLite database, so a T3 update may break it. |

To add another backend, subclass `Backend` in `backends.py` and implement `run`: text in, text out. The instruction for the agent is in `voice_prompt.md`.

### iPhone

You need Xcode, [XcodeGen](https://github.com/yonaskolb/XcodeGen) and [Tailscale](https://tailscale.com) on both devices.

1. In `ios/project.yml` replace `com.example` (twice) with your own prefix and set `DEVELOPMENT_TEAM`.
2. `cd ios && xcodegen && open Earshot.xcodeproj`, then run it on the phone.
3. Let the phone reach the server. Only these two paths are exposed, and only inside your tailnet:
   ```sh
   tailscale serve --bg --set-path /ws http://localhost:8737/ws
   tailscale serve --bg --set-path /file http://localhost:8737/file
   ```
4. Open `http://localhost:8737/pair` on the Mac and scan the code with the phone's camera. The app shows the address it is about to pair with: agree only if the page on the Mac shows the same one.

## Privacy and access

- Audio is processed on the Mac and is not saved. The recognised text goes to the agent, so with Claude Code it goes to Anthropic.
- The server listens on localhost. The phone needs the key from the QR code; the browser page works only on the Mac itself.
- **Whoever has the key can talk to your agent**, with every permission you gave it. Speech recognition makes mistakes, so think twice before allowing anything that cannot be undone.
- The server log contains titles of T3 threads and the names of your headphones.

## Limits

- Russian only: the prompt, the wake word, the text normalisation and the Silero voice. The interface is in English.
- The server runs only on a Mac: MLX, CoreAudio and `say`.
- Replies are not streamed. Speech starts after the agent has finished, and the agent takes most of the wait: replies in the demo took 11 to 23 seconds.
- On an M4 Pro a short phrase takes about 0.6 s to recognise and 0.05 s to synthesise (medians of `bench/trigger.py`).
- In the same benchmark, with synthetic voices and added rumble, the name was recognised 48 times out of 48. Ten of eleven other phrases never triggered it. The eleventh, a lone «Код» ("code"), did 8 times out of 12: Whisper hears «Кот», which is accepted as a misheard name. Real speech in a street will do worse; there is no benchmark for that.
- You cannot interrupt by voice, only with a tap or a button.
- The tests cover the conversation logic, backends, access rules and T3 events with fake audio and fake agents. Of the iOS app only the check of pairing links has automated tests.

## Tests

```sh
uv run pytest                 # needs swiftc, from Xcode or its command line tools
uv run bench/trigger.py       # needs the models and ffmpeg
```

For the simulator, a Debug build takes `EARSHOT_PAIR` (a pairing link) and `EARSHOT_PCM` (a raw 16 kHz mono int16 file used instead of the microphone; playback is muted).

## Licenses

The code is under the [MIT License](LICENSE). The models are downloaded separately and have their own terms:

- **Silero TTS** (`v5_6_ru`): [CC BY-NC-SA 4.0](https://github.com/snakers4/silero-models/blob/master/LICENSE), so **no commercial use**. Without it (`download_models.py --no-silero`) the server speaks with Milena, a voice built into macOS.
- **Whisper large-v3-turbo**: MIT, by OpenAI, converted to MLX by mlx-community.
- **Silero VAD**: MIT, installed as a Python package.

Python dependencies are under permissive licenses, except `num2words` (LGPL) and `certifi` and `tqdm` (MPL).

Not affiliated with Anthropic, T3 Code, Marshall or Silero. Built with the help of Claude Code.
