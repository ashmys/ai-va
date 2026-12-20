# AI VA

A local voice assistant that runs entirely on your machine with **no heavy
dependencies**: your system Python (standard library only) and your own
**llama.cpp** install. One small model — **LiquidAI/LFM3-Omni-2B (Q4_K_M)** —
does everything: speech recognition, chat, and speech synthesis, in 23
languages, with a normal chatbot UI that is built for OLED screens.

```
browser mic ──► WebAudio VAD ──► WebSocket ──► python/app.py ──► llama-server (llama.cpp)
                 (interruption)      │              │                 LFM3-Omni-2B Q4_K_M
                                     │              ├─ STT:  /v1/chat/completions + input_audio
                                     │              ├─ LLM:  /v1/chat/completions (streaming)
                                     │              └─ TTS:  /tts  (one wav per sentence)
                               text deltas first ──► bubbles render before audio plays
```

- **No venv, no pip installs, no LiveKit, no model zoo.** The server is pure
  Python stdlib (`http.server` + a small built-in WebSocket). Voice runs in
  the browser (WebAudio) over a plain WebSocket — no RTC stack.
- **One model.** LFM3-Omni-2B is omni-modal: it hears audio and speaks back,
  so STT and TTS need no extra models. `Q4_K_M` is ~1.1 GB.
- **Own window.** `start.bat` opens the UI as a separate app window (Edge or
  Chrome app mode; falls back to a normal tab). Closing that window — or the
  terminal — stops the app **and** llama-server together.
- **GPU first.** When an NVIDIA dGPU is present, `ngl` defaults to 99 (all
  layers on GPU); otherwise it stays on CPU. Override it any time in Settings.
- **History sidebar.** Past sessions are listed on the left: reopen any of
  them, delete everything, or turn saving off (every run then starts a fresh
  session and nothing is written to disk).
- **Sliding context.** The app keeps the conversation in `user_data/chat/`
  and trims it to the context budget every turn; llama.cpp is also started
  with `--context-shift` where the build supports it, so chats are not
  limited by the window.
- **Interruptible.** Talk over the assistant at any time: the browser's
  energy VAD detects your voice mid-sentence, stops playback instantly,
  and cancels generation + synthesis on the server.

## 1. Requirements

| What | Minimum |
|---|---|
| OS | Windows 10/11, Linux, macOS |
| Python | 3.10+ (system python, `python3-venv` not needed) |
| llama.cpp | build 11960 (v0.8.0) or newer — `llama-server` on PATH, in `bin/`, or any path you set |
| RAM / disk | 8 GB RAM, ~1.7 GB disk for the model |
| GPU | optional (`-ngl` layers setting; CPU works for this 2B model) |
| Browser | Chrome / Edge / Firefox (mic permission on `127.0.0.1` needs no HTTPS) |
| Ports | 8090 (UI) and 8817 (llama-server), both loopback |

If llama.cpp or the model is missing, the app shows a setup card and asks
for your confirmation before downloading anything (llama.cpp release build
into `bin/`, or the model into `user_data/models/`). Nothing is installed
without your click.

## 2. Quick start

```bash
./start.sh          # Windows: start.bat
```

Then talk or type in the app window that opens (`http://127.0.0.1:8090`).
Closing the window (or the terminal) shuts down the app and llama-server.

- First run: the setup card lists exactly what is missing. Confirm each step
  (install llama.cpp / download the model / start the server) or do it
  yourself — `./setup.sh` runs the same checks in a terminal.

### Voice mode

- Tap the **mic button** (bottom left of the composer) for continuous
  conversation: talk naturally, the assistant answers per sentence as it
  generates, and you can interrupt mid-sentence just by speaking.
- Tap **mute** (bottom right) to keep text-only replies.
- Type at any time; sending while the assistant speaks interrupts it.
- Your voice is visualized above the chatbox; the assistant's voice below
  the chat.

## 3. How the voice loop works

1. The mic streams 16 kHz PCM to the app only while you are speaking
   (browser-side energy VAD with pre-roll, echo-cancelled capture).
2. End of speech → the app wraps the utterance as WAV → llama-server
   transcribes it (`Perform ASR.` system prompt, language auto-detected).
3. The transcript becomes a chat turn. The LLM answer is streamed as SSE;
   every text delta is pushed to the UI **immediately** (text always
   renders before any audio).
4. The app splits the reply into sentences and synthesizes each one through
   llama-server's `/tts` (`lang` per sentence, `voice` from settings). The
   browser queues and plays them back seamlessly.
5. Speech detected while the assistant talks = barge-in: playback stops,
   in-flight generation and synthesis are aborted, and the mic is already
   listening.

### Languages

Detection is automatic per message and **defaults to English**: scripts (CJK,
Cyrillic, Arabic, Devanagari, Thai, Hebrew, Greek...) are detected exactly,
and Latin-script languages only win on a clear signal (distinctive words,
whole-word matches, accented characters) — ambiguous short input stays `en`.
The model replies in your language and each sentence is spoken with a matching
`lang` code. Override the language in Settings if you want one fixed choice.

## 4. Configuration (`user_data/settings.json`)

| Key | Default | Meaning |
|---|---|---|
| `port` | `8090` | Web UI / API port |
| `auto_open` | `true` | Open the app window on start |
| `llama_server` | *(empty)* | Path to `llama-server`/`llama`; empty = `bin/` then PATH |
| `base_url` | *(empty)* | External llama-server URL; empty = the app starts its own |
| `api_key` | *(empty)* | Bearer key sent to that server when it requires one |
| `llama_port` | `8817` | Port for the managed llama-server |
| `model` | *(empty)* | GGUF path; empty = newest in `user_data/models` (prefers LFM3-Omni Q4_K_M) |
| `mmproj` | *(empty)* | Audio/vision projector path; empty = beside the model |
| `ctx` | `4096` | Context size; the history budget derives from it |
| `ngl` | `99` with NVIDIA dGPU, else `0` | Layers offloaded to GPU |
| `tts_voice` | `female` | `female` / `male` |
| `lang` | `auto` | TTS/ASR language override (`auto` = detect per message, English default) |
| `style` | `short` | Reply length: `short` / `normal` / `long` |
| `save_chat` | `true` | `false` = runs start a fresh session and nothing is written to disk |
| `echo_cancel` / `noise_suppress` / `auto_gain` | `true` | Browser capture processing |

Chat history: `user_data/chat/*.jsonl` — reopen sessions from the left
sidebar, **Delete all** wipes them, and the sidebar's *save history on disk*
toggle controls `save_chat`. The newest session reopens on launch; *New chat*
starts a fresh file. Models: `user_data/models/`. Binaries installed from the
app: `bin/`. All of it is user data — safe across updates.

## 5. Architecture

```
start.sh / start.bat
  └─ python/app.py          stdlib HTTP server + WebSocket (RFC6455 in ws.py)
       ├─ python/web/       single-page UI: no build step, no framework, no CDN
       ├─ python/chat.py    session history, sliding context budget, persistence
       ├─ python/voice.py   voice session: VAD events, STT, streaming LLM,
       │                    sentence splitter, language detection, TTS queue
       ├─ python/llama.py   llama.cpp discovery, managed child, REST calls
       ├─ python/doctor.py  dependency checks + opt-in installers (with progress)
       └─ python/config.py  user_data/settings.json
```

Every module stays small and stdlib-only. The browser side is plain ES6
loaded as static files.

**HTTP API**: `GET /api/status` (dependency report) · `GET/POST /api/settings` ·
`POST /api/install/llamacpp` · `POST /api/install/model` · `GET /api/install/progress` ·
`POST /api/llama/start` / `POST /api/llama/restart` · `GET /api/health` ·
`WS /ws` (voice + chat protocol: JSON events + binary PCM).

## 6. Troubleshooting

- **llama.cpp won't start** — the setup card and `python app.py --doctor`
  now show llama-server's own error output (last stderr lines). Most common
  causes: a build too old for LFM3-Omni (needs b11960/v0.8.0+), missing CUDA
  DLLs (exit code 0xC0000135 — install the full/cudart package), or another
  llama-server already holding port 8817 (change `llama_port` or kill it).
- **"Invalid API Key"** — something on the endpoint requires a key: if you
  filled *External llama-server URL*, put its key in Settings → *API key*;
  if not, a stale llama-server from an earlier experiment is still holding
  the port — kill it or change `llama_port`.
- **Setup card keeps asking for llama.cpp** — the app looks at Settings →
  *llama.cpp binary*, then `bin/`, then your PATH. If your build is older
  than b11960 (v0.8.0) LFM3-Omni will not load; install a fresh build from
  the setup card (it goes to `bin/` and never touches your global install).
- **No sound** — check the mute button in the composer; Chrome on
  `127.0.0.1` plays without HTTPS. On another device use a port-forward or
  an HTTPS proxy — browsers only expose the mic on localhost or HTTPS.
- **It interrupts itself** — keep *echo cancel* enabled (Settings); the
  barge-in VAD listens on the echo-cancelled mic signal.
- **Replies cut off mid-sentence** — you spoke over the assistant (barge-in),
  or the model was interrupted; the bubble ends with a dash.
- **Wrong language spoken** — set *Language* in Settings to a fixed value,
  or keep `auto`: per-sentence detection follows the reply text and falls
  back to English when unsure.
- **Slow first reply** — the model load takes a while on CPU; the status dot
  shows when llama-server is up. GPU users: *GPU layers* auto-defaults to 99
  when an NVIDIA dGPU is detected; set 0 to force CPU.
- **The app closed itself** — that is the linked lifetime: when the last app
  window is closed the whole app shuts down (a few seconds grace covers a
  page refresh). Run with `--no-open` and don't connect a browser to keep it
  running headless.
- **Port already in use** — change `port` / `llama_port` in
  `user_data/settings.json`, or run `python3 python/app.py --port 8100`.

## 7. Tests

```bash
python3 tests/smoke.py                                    # unit tests
AI_VA_BASE=http://127.0.0.1:8090 python3 tests/smoke.py   # + live loop (needs the app running)
```
