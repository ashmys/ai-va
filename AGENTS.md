# AGENTS.md

Rules for humans and AI agents changing AI VA. Read fully before editing.

## Code style (enforced in review)

1. **No comments unless necessary.** Code must read on its own. Keep a
   comment only when the *why* is genuinely non-obvious: protocol quirks,
   workarounds for upstream bugs, tricky math. Docstrings follow the same
   rule.
2. **Naming: short whole words.** Python keeps snake_case, JS keeps
   camelCase, CSS keeps lowercase-hyphen, settings keys stay lowercase
   snake in JSON.
3. No commented-out code. Delete it; git remembers.
4. **Stdlib only on the server.** No pip dependencies, no venv: the whole
   backend must run on a bare system Python 3.10+. The browser side has no
   bundler, no framework, no CDN scripts: ES6 files loaded from /static.

## Project layout

One concern per module, nothing over a thousand lines.

```
python/app.py        HTTP server (http.server) + route table + WS upgrade
python/ws.py         minimal RFC6455 WebSocket over sockets
python/llama.py      llama.cpp binary discovery, managed child, REST/SSE/TTS calls
python/voice.py      voice session: VAD events, ASR turn, streaming LLM,
                     sentence split, language detect, per-sentence TTS queue
python/chat.py       history store, sliding context budget, jsonl persistence
python/doctor.py     dependency checks + opt-in install jobs with progress
python/config.py     user_data/settings.json (single settings store)
python/web/          UI: index.html, app.css, js/{core,voice,chat,setup,settings,main}.js
tests/smoke.py       unit tests + live loop tests (AI_VA_BASE=...)
```

## Behaviors that must not regress

- The server never imports anything outside the standard library, and the
  web UI never loads anything from the network. Offline after setup.
- Nothing downloads without an explicit user confirmation: the setup card
  asks before installing llama.cpp or the model; `doctor_cli` asks in the
  terminal. Installer artifacts go to `bin/` and `user_data/models/` only.
- Assistant text streams to the UI before and independently of audio: text
  deltas are sent as they arrive from the SSE stream, TTS is per sentence.
- Barge-in must stay instant: the browser stops playback locally and sends
  `interrupt`; the server bumps the generation, drains the TTS queue, and
  closes in-flight TTS responses.
- Sliding context: `chat.Store.messages()` trims history to
  `budget_chars(ctx)` every turn; never send unbounded history upstream.
- Language handling: ASR without a fixed language, replies in the user's
  language, per-sentence TTS `lang` from `voice.detect_lang`.
- Transcript cleanup (`voice.clean_transcript`) strips chat-template
  artifacts before text reaches the conversation.
- `user_data/settings.json` is the single settings store; unknown keys are
  preserved on save. Chat log lives in `user_data/chat/*.jsonl`; *New chat*
  never deletes past files.
- Errors from STT/LLM/TTS must reach the chat panel as error bubbles, never
  die silently in logs.
- llama.cpp needs build 11960+ for LFM3-Omni; `llama.Server.start` checks
  and reports, and only passes flags found in the binary's `--help`.

## Commands

```bash
./start.sh                # run everything, open http://127.0.0.1:8090
./setup.sh                # terminal dependency check + opt-in installs
python3 tests/smoke.py    # unit tests
AI_VA_BASE=http://127.0.0.1:8090 python3 tests/smoke.py   # + live loop
```

New features need a matching section in `tests/smoke.py`; fixes need a
regression check there.

## Patch hygiene

- Keep diffs minimal: no drive-by reformatting.
- Keep files under a thousand lines.
- Update `README.md` when settings keys, endpoints, or setup steps change.
