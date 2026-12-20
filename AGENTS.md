# AGENTS.md

Rules and task state for humans and AI agents working on AI VA. Keep this file and `README.md` under 100 lines.

## Hard constraints
1. **Stdlib only backend** (`python/`), zero pip installs. Vanilla ES6 frontend (`python/web/`), zero bundlers/CDNs.
2. **File size limits**: `AGENTS.md` and `README.md` < 100 lines; every other script < 1000 lines (split by domain if larger).
3. **Minimal comments**: keep comments only for non-obvious protocol quirks or upstream bugs.
4. **Release zip rule**: after each session/iteration, package a clean `.zip` via `python3 scripts/package_release.py` (excludes `.git`, `LICENSE*`, `user_data/`, `bin/`, `dist/`, caches).
5. **Docs sync**: run `python3 scripts/gen_docs.py` after route, module, or WS changes to regenerate `docs/ARCHITECTURE.md` and `docs/API_MAP.md`.
6. **Preserve data & invariants**: keep `user_data/settings.json` unknown keys intact, never delete past `user_data/chat/*.jsonl`, stream text deltas before/independently of audio (including in A2A mode), keep instant barge-in, and surface STT/LLM/TTS errors in chat.

## Prioritized tasks

### P0 - Core & Hygiene (done)
- [x] `scripts/package_release.py`: reusable clean `.zip` packager (no `.git`, `LICENSE*`, `user_data/`, `bin/`).
- [x] `scripts/gen_docs.py`: autogenerates `docs/ARCHITECTURE.md` and `docs/API_MAP.md`.
- [x] Trim `AGENTS.md` and `README.md` under 100 lines; add `docs/MODELS.md`.

### P1 - Models, Switching & Per-Model Settings (done)
- [x] `python/models.py`: organized `user_data/models/{llm,stt,tts,omni}/`, recursive scan, extra `model_dirs`.
- [x] Per-role selection (`llm_model`, `asr_model`, `tts_model`) + `/api/models`, `/api/models/scan`, `/api/models/select`.
- [x] Per-model settings (`/api/models/settings` stored in `settings.json` -> `model_settings`).
- [x] Chatbox quick model-switch button & popover beside Send (`python/web/js/model_picker.js`).

### P2 - Audio Pipeline & Engines (done)
- [x] Audio input mode: `16khz_mono` (default), `model_default`, `hardware_default` + WS `audio_cfg`.
- [x] Single-line mic visualization: white = passed audio, gray = cut by DSP/noise gate/trim.
- [x] Qwen3-ASR (`Qwen3-ASR-0.6B-Q8_0.gguf` + `mmproj-Qwen3-ASR-0.6B-Q8_0.gguf`) support.
- [x] Haru-4B direct 1-model audio-to-audio path (`a2a_turn`) with live text delta rendering.
- [x] Chotu-TTS v0.3 (`en` only, fast small GGUF) support via `tts_engine: "chotu"`.

### P3 - Next Iteration / Verify on Live Hardware
- [ ] Verify exact `llama-server` flags for Haru-4B GGUF Q4_K_M & Chotu-TTS v0.3 GGUF on target GPU.
- [ ] Add live integration test with local `Qwen3-ASR-0.6B-Q8_0.gguf` and `Qwen3-0.6B-Q8_0.gguf`.
- [ ] Optional: per-model download helper inside setup card for Qwen3-ASR / Haru-4B / Chotu-TTS.

## Saved project info
- User models already downloaded: `Qwen3-ASR-0.6B-Q8_0.gguf`, `mmproj-Qwen3-ASR-0.6B-Q8_0.gguf`, `Qwen3-0.6B-Q8_0.gguf` (+ others in external directories).
- Target optional models: `Jayanth-MKV/Haru-4B-GGUF` (Q4_K_M audio-to-audio, 24 kHz default), `remixerdec/Chotu-TTS-v0.3-GGUF` (Q4_K_M English TTS).
- Note: Haru-4B upstream recommends 8-bit+ for best text stability and `speech.cpp` if `llama.cpp` build lacks audio head support; Chotu-TTS may require `audio.cpp` or a TTS-enabled `llama-server` build.

## Commands
```bash
./start.sh                       # run app on http://127.0.0.1:8090
python3 tests/smoke.py           # unit tests
python3 scripts/gen_docs.py      # regenerate docs/ARCHITECTURE.md & docs/API_MAP.md
python3 scripts/package_release.py  # build clean copy-paste .zip in dist/
```
