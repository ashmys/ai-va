# Models Organization & Notes

AI VA recursively scans `user_data/models/` and any extra folders listed in `model_dirs` (Settings -> Model & System -> Extra model directories).

## Recommended folder layout

```
user_data/models/
  llm/
    qwen3-0.6b/Qwen3-0.6B-Q8_0.gguf
  stt/
    qwen3-asr-0.6b/
      Qwen3-ASR-0.6B-Q8_0.gguf
      mmproj-Qwen3-ASR-0.6B-Q8_0.gguf
  tts/
    chotu-tts-v0.3/Chotu-TTS-v0.3-Q4_K_M.gguf
  omni/
    lfm3-omni-2b/
      LFM3-Omni-2B-Q4_K_M.gguf
      mmproj-LFM3-Omni-2B-Q8_0.gguf
    haru-4b/
      Haru-4B-Q4_K_M.gguf
```

## Notes per model family

- **Qwen3-ASR-0.6B**: Needs both the text GGUF and matching `mmproj-Qwen3-ASR-0.6B-Q8_0.gguf`. The scanner auto-pairs `mmproj*.gguf` in the same folder. Run on a separate `llama-server` URL (`asr_url`) or select as your active local STT model.
- **Qwen3-0.6B**: Standard chat GGUF. Pair with `qwen3_asr` for STT and `chotu` / `kokoro` for TTS.
- **Haru-4B (audio-to-audio)**: Built on Qwen3.5-4B with a 24 kHz continuous audio head. Selecting a `Haru` model or `asr_engine: "haru_a2a"` switches to direct single-model A2A turns (`/v1/chat/completions` with `modalities: ["text", "audio"]`), streaming generated text deltas immediately to the chat UI while queueing audio chunks. Upstream notes that 8-bit+ quantizations are more stable than 4-bit, and some builds require `speech.cpp` or a Haru-enabled `llama.cpp` build.
- **Chotu-TTS v0.3**: Used when `tts_engine: "chotu"` and detected/selected language is English (`en*`). Point `chotu_url` to a running Chotu/TTS server (e.g., `audio.cpp` or TTS-enabled `llama-server`), or leave blank to use the local managed server `/tts` endpoint.
