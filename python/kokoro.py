import importlib.util
import io
import json
import urllib.request
import wave
from pathlib import Path

import models

_INSTANCE = None
_LOADED_PAIR = (None, None)


def find_kokoro_files(cfg):
    want = str(cfg.get("tts_model") or "").strip()
    model_path = Path(want) if (want and want.lower().endswith(".onnx") and Path(want).is_file()) else None
    voices_path = None
    if not model_path:
        for e in models.scan_models(cfg).get("items", []):
            if e.get("role") == "tts" and "kokoro" in e["filename"].lower() and e["filename"].lower().endswith(".onnx"):
                model_path = Path(e["path"])
                if e.get("voices"):
                    voices_path = Path(e["voices"])
                break
    if model_path and not voices_path:
        for cand in sorted(model_path.parent.glob("voices*.bin")):
            voices_path = cand
            break
    if model_path and not voices_path and models.config.MODELS_DIR.is_dir():
        for cand in sorted(models.config.MODELS_DIR.rglob("voices*.bin")):
            voices_path = cand
            break
    return model_path, voices_path


def _pcm_float_to_wav(samples, sample_rate):
    import array
    pcm = array.array("h")
    for x in samples:
        v = -1.0 if x < -1.0 else (1.0 if x > 1.0 else float(x))
        pcm.append(int(v * 32767))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def _try_local_onnx(text, cfg, voice, lang):
    global _INSTANCE, _LOADED_PAIR
    model_path, voices_path = find_kokoro_files(cfg)
    if not model_path or not voices_path:
        return None, "kokoro-v1.0.onnx and voices-v1.0.bin not found under user_data/models/tts/"
    try:
        import importlib
        importlib.invalidate_caches()
        from kokoro_onnx import Kokoro
    except ImportError:
        return None, (
            "found %s locally, but no Kokoro runtime is available. "
            "Either start a Kokoro HTTP server at %s or run: pip install kokoro-onnx"
            % (model_path.name, str(cfg.get("kokoro_url") or "http://127.0.0.1:8880"))
        )
    pair = (str(model_path), str(voices_path))
    if _INSTANCE is None or _LOADED_PAIR != pair:
        unload()
        _INSTANCE = Kokoro(str(model_path), str(voices_path))
        _LOADED_PAIR = pair
    k_lang = "en-us"
    low = str(lang or "en").lower()
    if low.startswith("en-gb"):
        k_lang = "en-gb"
    elif low.startswith("ja"):
        k_lang = "ja"
    elif low.startswith("zh"):
        k_lang = "cmn"
    elif low.startswith("fr"):
        k_lang = "fr-fr"
    elif low.startswith("es"):
        k_lang = "es"
    elif low.startswith("it"):
        k_lang = "it"
    elif low.startswith("pt"):
        k_lang = "pt-br"
    elif low.startswith("hi"):
        k_lang = "hi"
    samples, sr = _INSTANCE.create(text, voice=voice, speed=1.0, lang=k_lang)
    return _pcm_float_to_wav(samples, sr), None


def synthesize(text, cfg, voice=None, lang="en-US", timeout=300, on_open=None):
    k_voice = str(voice or cfg.get("kokoro_voice") or "af_heart").strip()
    k_base = str(cfg.get("kokoro_url") or "").strip().rstrip("/")
    local_err = None
    model_path, voices_path = find_kokoro_files(cfg)
    if model_path and voices_path:
        wav, local_err = _try_local_onnx(text, cfg, k_voice, lang)
        if wav:
            return wav
    if k_base:
        body = {"model": "kokoro", "input": text, "voice": k_voice, "response_format": "wav"}
        req = urllib.request.Request(
            k_base + "/v1/audio/speech",
            json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        try:
            r = urllib.request.urlopen(req, timeout=timeout)
            if on_open:
                on_open(r)
            try:
                return r.read()
            finally:
                r.close()
        except Exception as http_err:
            if local_err:
                raise RuntimeError(local_err + " (also tried " + k_base + ": " + str(http_err) + ")")
            raise
    raise RuntimeError(local_err or "Kokoro TTS not configured")


def unload():
    global _INSTANCE, _LOADED_PAIR
    _INSTANCE = None
    _LOADED_PAIR = (None, None)


def is_loaded():
    return _INSTANCE is not None


def runtime_available():
    return importlib.util.find_spec("kokoro_onnx") is not None
