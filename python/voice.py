import array
import base64
import io
import json
import queue
import re
import sys
import threading
import time
import urllib.request
import wave

import chat
import llama
import kokoro
import models

LATIN_HINTS = {
    "en": {"s": [], "w": ["the", "you", "and", "is", "what", "how", "hello", "please",
                          "thanks", "this", "that", "with", "have", "are", "can", "would",
                          "about", "just", "know", "want"], "a": []},
    "es": {"s": ["gracias", "hola", "usted", "buenos"],
           "w": ["que", "los", "las", "una", "para", "como", "pero", "por", "con",
                 "muy", "qué", "cómo", "está", "es", "de", "en"], "a": ["ñ", "¿", "¡"]},
    "fr": {"s": ["bonjour", "bonsoir", "merci", "oui"],
           "w": ["les", "des", "une", "vous", "est", "pour", "dans", "avec", "pas",
                 "je", "nous", "ce", "que", "quoi", "comment", "ça", "de", "en"],
           "a": ["é", "è", "ç", "ê", "à", "ù", "ô"]},
    "de": {"s": ["danke", "hallo", "bitte", "guten", "tschüss"],
           "w": ["und", "die", "der", "das", "ist", "ich", "mit", "auch", "nicht",
                 "ein", "eine", "wie", "es", "geht", "mir"], "a": ["ä", "ö", "ü", "ß"]},
    "it": {"s": ["ciao", "grazie", "buongiorno", "prego", "scusi"],
           "w": ["che", "sono", "non", "per", "con", "una", "come", "questo", "quello",
                 "anche", "è"], "a": ["à", "è", "ì", "ò", "ù"]},
    "pt": {"s": ["obrigado", "obrigada", "olá"],
           "w": ["não", "você", "uma", "para", "com", "muito", "porque", "está", "é",
                 "eu", "que", "por", "bem", "de"], "a": ["ã", "õ", "ç", "â", "ê"]},
    "nl": {"s": ["hallo", "dank", "dankjewel", "goedemorgen"],
           "w": ["het", "een", "van", "niet", "dat", "de", "en", "zijn", "ik", "met"],
           "a": []},
    "pl": {"s": ["cześć", "dziękuję", "dzień", "proszę", "dobry"],
           "w": ["jest", "się", "nie", "dla", "jak", "tak", "ale"],
           "a": ["ł", "ą", "ę", "ś", "ż", "ć", "ń"]},
    "tr": {"s": ["merhaba", "teşekkür", "teşekkürler", "evet", "hayır"],
           "w": ["bir", "için", "değil", "nasıl", "ben", "sen", "ve", "çok", "var"],
           "a": ["ş", "ğ", "ı"]},
    "id": {"s": ["terima", "kasih", "selamat"],
           "w": ["yang", "tidak", "dengan", "untuk", "adalah", "saya", "dan", "itu",
                 "ini", "apa"], "a": []},
    "vi": {"s": ["xin", "cảm", "ơn"],
           "w": ["không", "của", "và", "được", "là", "người", "những", "đây", "đó",
                 "gì"], "a": ["đ", "ơ", "ư"]},
}

SCRIPTS = [
    ("ko", re.compile(r"[\uac00-\ud7af]")),
    ("ja", re.compile(r"[\u3040-\u30ff]")),
    ("zh", re.compile(r"[\u4e00-\u9fff]")),
    ("uk", re.compile(r"[\u0400-\u04ff]")),
    ("ru", re.compile(r"[\u0400-\u04ff]")),
    ("ar", re.compile(r"[\u0600-\u06ff]")),
    ("he", re.compile(r"[\u0590-\u05ff]")),
    ("hi", re.compile(r"[\u0900-\u097f]")),
    ("th", re.compile(r"[\u0e00-\u0e7f]")),
    ("el", re.compile(r"[\u0370-\u03ff]")),
    ("bn", re.compile(r"[\u0980-\u09ff]")),
    ("ta", re.compile(r"[\u0b80-\u0bff]")),
]

SENTENCE_END = ".!?;:"
SENTENCE_CJK = "。！？；：、"
SENTENCE_TAIL = "\"'”’)】」»"


def detect_lang(text):
    if not text:
        return "en"
    for code, rx in SCRIPTS[:3]:
        if rx.search(text):
            if code == "zh" and SCRIPTS[1][1].search(text):
                return "ja"
            return code
    for code, rx in SCRIPTS[3:]:
        if rx.search(text):
            if code == "uk":
                return "uk" if re.search(r"[ііїє]", text) else "ru"
            return code
    low = text.lower()
    words = re.findall(r"[^\W\d_]+", low, re.UNICODE)
    if not words:
        return "en"
    scores = {}
    for code, hints in LATIN_HINTS.items():
        s = 2 * sum(words.count(w) for w in hints["s"])
        s += sum(words.count(w) for w in hints["w"])
        s += min(sum(low.count(c) for c in hints["a"]), 3)
        scores[code] = s
    best = max(scores, key=lambda c: scores[c])
    if best != "en" and scores[best] >= 2 and scores[best] > scores.get("en", 0):
        return best
    return "en"


ABBREV = {"mr", "mrs", "ms", "dr", "st", "jr", "sr", "vs", "etc", "no", "fig",
          "approx", "prof", "capt", "lt", "col", "sgt", "gen", "sen", "rep",
          "rev", "inc", "ltd", "dept", "ave", "blvd", "ft", "al", "op", "cit"}


def _is_abbrev(buf):
    i = len(buf) - 2
    j = i
    while j >= 0 and buf[j].isalpha():
        j -= 1
    word = buf[j + 1:i + 1].lower()
    return len(word) == 1 or word in ABBREV


def split_sentences(text, max_len=240):
    out = []
    buf = ""
    for ch in text:
        buf += ch
        boundary = ch in SENTENCE_END or ch in SENTENCE_CJK
        if ch == "." and len(buf) >= 2 and (buf[-2].isdigit() or _is_abbrev(buf)):
            boundary = False
        if boundary:
            out.append(buf.strip())
            buf = ""
        elif len(buf) >= max_len and (ch == " " or ch in SENTENCE_CJK):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return [s for s in out if s]


CLOSEST_TTS_LANG = {
    "ms": "id",
    "jv": "id",
    "su": "id",
    "tl": "id",
    "fil": "id",
    "yue": "zh",
    "uk": "ru",
    "be": "ru",
    "bg": "ru",
    "cs": "pl",
    "sk": "pl",
    "da": "nl",
    "sv": "nl",
    "nb": "nl",
    "no": "nl",
    "ca": "es",
    "gl": "pt",
    "ro": "it",
    "he": "ar",
    "ur": "hi",
    "bn": "hi",
    "ta": "hi",
    "el": "it",
}


def resolve_tts_lang(detected_lang, cfg):
    lang = CLOSEST_TTS_LANG.get(detected_lang, detected_lang)
    accent = str(cfg.get("tts_accent") or "auto-us").strip()
    if accent == "auto-gb":
        return "en-GB" if lang == "en" else lang
    if accent == "auto-us":
        return "en-US" if lang == "en" else lang
    return accent


def clean_model_text(text):
    t = text or ""
    t = re.sub(r"[\ufeff\u200b-\u200f\u0000-\u0008\u000b\u000c\u000e-\u001f]", "", t)
    if "<asr_text>" in t.lower():
        t = re.split(r"<asr_text>", t, flags=re.I)[-1]
        t = re.sub(r"</asr_text>", "", t, flags=re.I)
    t = re.sub(r"<think>.*?</think>", "", t, flags=re.I | re.S)
    t = re.sub(r"<think>.*$", "", t, flags=re.I | re.S)
    t = re.sub(r"<\|[^>]*\|>", "", t)
    t = re.sub(r"<\|[^>\s]*$", "", t)
    t = re.sub(r"</?(?:s|im_start|im_end|asr_text|eot_id|begin_of_text|end_of_text|start_header_id|end_header_id|start_of_turn|end_of_turn)>", "", t, flags=re.I)
    t = re.sub(r"<<?/?SYS>>?", "", t, flags=re.I)
    t = re.sub(r"\[/?INST\]", "", t, flags=re.I)
    t = re.sub(r"^\s*language\s+[A-Za-z\-]+(?:\s*[:\-])?\s*", "", t, flags=re.I)
    t = re.sub(r"^\s*(?:assistant|ai|model|user|system)\s*[:\-]\s*", "", t, flags=re.I)
    t = re.sub(r"(?m)^\s*(?:assistant|ai|model|user|system)\s*[:\-]\s*", "", t, flags=re.I)
    t = re.sub(r"^\s*(?:assistant|user|system)\s*[\n:]+\s*", "", t, flags=re.I)
    t = re.sub(r"\s*(?:assistant|user|system)\s*:?\s*$", "", t, flags=re.I)
    return re.sub(r"[ \t]{2,}", " ", t).strip()


def clean_transcript(text):
    return clean_model_text(text)


def prepare_tts_text(text):
    """Normalize cleaned model text so neural TTS (LFM3/Kokoro/Chotu) skips punctuation noises."""
    t = clean_model_text(text)
    if not t:
        return ""
    # Strip markdown links [label](url) -> label, and bare URLs
    t = re.sub(r"\[([^\]]+)\]\((?:https?://|www\.)[^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    # Strip inline markdown/formatting chars that neural TTS can vocalize
    t = re.sub(r"[`*_~]+", "", t)
    t = re.sub(r"(?m)^\s*#{1,6}\s+", "", t)
    t = re.sub(r"(?m)^\s*[-*•]+\s+", "", t)
    # Normalize fancy punctuation / ellipsis / dashes to clean single forms
    t = t.replace("…", ".").replace("—", ", ").replace("–", ", ")
    t = t.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    # Remove spaces before punctuation
    t = re.sub(r"\s+([,.;:!?、。！？；：])", r"\1", t)
    # Collapse repeated / stacked punctuation that causes TTS clicks or extra sounds
    t = re.sub(r"[!?！？]*[?？][!?！？]*", "?", t)
    t = re.sub(r"[!！]{2,}", "!", t)
    t = re.sub(r"\.{2,}", ".", t)
    t = re.sub(r"。{2,}", "。", t)
    t = re.sub(r"[,，]{2,}", ",", t)
    t = re.sub(r"[;:；：]{2,}", ";", t)
    t = re.sub(r"[,;:]+\s*([.!?。！？])", r"\1", t)
    # Strip stray leading punctuation and dangling trailing commas/colons/dashes
    t = re.sub(r"^[\s,.;:!?、。！？；：\-]+", "", t)
    t = re.sub(r"[,;:\-\s]+$", "", t)
    t = re.sub(r"[ \t]{2,}", " ", t).strip()
    # Skip chunks with no spoken characters (punctuation-only)
    if not re.search(r"[\w\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af\u0400-\u04ff\u0600-\u06ff\u0900-\u097f\u0e00-\u0e7f]", t, re.UNICODE):
        return ""
    return t


def normalize_pcm(pcm, target_peak=0.75, max_gain=6.0):
    if not pcm or len(pcm) < 4:
        return pcm
    samples = array.array("h")
    usable = len(pcm) - (len(pcm) % 2)
    samples.frombytes(pcm[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    peak = 0
    for s in samples:
        a = -s if s < 0 else s
        if a > peak:
            peak = a
    if peak < 180:
        return pcm
    desired = int(32767 * target_peak)
    if peak >= desired:
        return pcm
    gain = min(max_gain, desired / float(peak))
    if gain <= 1.05:
        return pcm
    out = array.array("h", (max(-32768, min(32767, int(s * gain))) for s in samples))
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


def pcm_to_wav(pcm, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def wav_pcm(wav_bytes):
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        return w.readframes(w.getnframes()), w.getframerate()


STYLE_HINT = {
    "short": "1-3 short sentences",
    "normal": "a few sentences",
    "long": "as much detail as needed",
}

CLIENT_LOCK = threading.Lock()
_ACTIVE = 0
_CONNECTED_ONCE = False


def client_connected():
    global _ACTIVE, _CONNECTED_ONCE
    with CLIENT_LOCK:
        _ACTIVE += 1
        _CONNECTED_ONCE = True


def client_disconnected():
    global _ACTIVE
    with CLIENT_LOCK:
        _ACTIVE = max(0, _ACTIVE - 1)


def active_clients():
    with CLIENT_LOCK:
        return _ACTIVE


def ever_connected():
    with CLIENT_LOCK:
        return _CONNECTED_ONCE


def api_key_hint(msg):
    low = (msg or "").lower()
    if "api key" in low or "unauthorized" in low or "forbidden" in low:
        return " - set the matching API key in Settings, or clear the external server URL"
    return ""


class Session:
    def __init__(self, conn, cfg):
        self.conn = conn
        self.cfg = cfg
        self.hist = chat.Store.open()
        self.gen = 0
        self.gen_lock = threading.Lock()
        self.utter = bytearray()
        self.collect = False
        self.turn_seq = 0
        self.tts_q = queue.Queue()
        self.tts_thread = None
        self.stop_tts = None
        self.tts_resp = None
        self.llm_resp = None
        self.last_lang = "en"
        self.last_raw_user = None
        self.temp_chat = False
        self.sample_rate = int(self.cfg.get("sample_rate") or 16000)

    def send(self, obj):
        try:
            self.conn.send_text(json.dumps(obj, ensure_ascii=False))
        except Exception as e:
            print("[ws] send failed:", repr(e), file=sys.stderr, flush=True)

    def bump(self):
        with self.gen_lock:
            self.gen += 1
            return self.gen

    def stale(self, gen):
        return gen != self.gen

    def run(self):
        client_connected()
        try:
            self.send({"type": "ready", "history": [], "settings": {
                "voice": self.cfg.get("tts_voice"), "lang": self.cfg.get("lang"),
                "style": self.cfg.get("style"),
                "save_chat": bool(self.cfg.get("save_chat")),
                "echo_cancel": self.cfg.get("echo_cancel") is not False,
                "noise_suppress": self.cfg.get("noise_suppress") is not False,
                "auto_gain": self.cfg.get("auto_gain") is not False,
                "dsp_enabled": bool(self.cfg.get("dsp_enabled")),
                "dsp_hpf": self.cfg.get("dsp_hpf") is not False,
                "dsp_spectral": self.cfg.get("dsp_spectral") is not False,
                "dsp_gate": self.cfg.get("dsp_gate") is not False,
                "voice_input": bool(self.cfg.get("voice_input")),
                "wait_for_ai_voice": self.cfg.get("wait_for_ai_voice") is not False,
                "mic_threshold": float(self.cfg.get("mic_threshold") if self.cfg.get("mic_threshold") is not None else 0.25),
                "config_profile": str(self.cfg.get("config_profile") or "optimized"),
                "audio_input_mode": str(self.cfg.get("audio_input_mode") or "16khz_mono"),
                "asr_engine": str(self.cfg.get("asr_engine") or "lfm3"),
                "tts_engine": str(self.cfg.get("tts_engine") or "lfm3"),
                "a2a_enabled": bool(self.cfg.get("a2a_enabled")),
                "llm_model": str(self.cfg.get("llm_model") or self.cfg.get("model") or ""),
                "asr_model": str(self.cfg.get("asr_model") or ""),
                "tts_model": str(self.cfg.get("tts_model") or "")}})
            if self.hist.items:
                self.stream_history()
            self.send_sessions()
            while self.conn.open:
                try:
                    msg = self.conn.recv()
                except Exception:
                    break
                kind, payload = msg
                if kind == "bytes":
                    if self.collect:
                        self.utter += payload
                        if len(self.utter) > max(16000, self.sample_rate) * 2 * 25:
                            self.end_utterance()
                    continue
                try:
                    data = json.loads(payload.decode())
                except Exception:
                    continue
                t = data.get("type")
                if t == "vad":
                    if data.get("on"):
                        self.collect = True
                        self.utter = bytearray()
                    elif self.collect:
                        self.end_utterance()
                elif t == "chat":
                    self.bump()
                    threading.Thread(target=self.turn, args=(data.get("text", ""), None),
                                     daemon=True).start()
                elif t == "interrupt":
                    self.interrupt()
                elif t == "new":
                    self.bump()
                    self.temp_chat = bool(data.get("temp"))
                    self.hist.reset()
                    self.send({"type": "history", "history": [], "temp": self.temp_chat})
                    self.send_sessions()
                elif t == "sessions":
                    self.send_sessions()
                elif t == "open_session":
                    self.bump()
                    self.temp_chat = False
                    if self.hist.open_session(data.get("id")):
                        self.stream_history()
                    self.send_sessions()
                elif t == "delete_session":
                    sid = data.get("id")
                    if sid:
                        was_cur = chat._safe_name(sid) == self.hist.sid
                        chat.delete_session(sid)
                        if was_cur:
                            self.bump()
                            self.hist.reset()
                            self.temp_chat = False
                            self.send({"type": "history", "history": [], "temp": False})
                    self.send_sessions()
                elif t == "delete_sessions":
                    self.bump()
                    self.hist.reset()
                    chat.delete_all()
                    self.send({"type": "history", "history": []})
                    self.send_sessions()
                elif t == "set_save":
                    self.cfg.save({"save_chat": bool(data.get("on"))})
                    self.send_sessions()
                elif t == "edit_msg":
                    idx = data.get("index")
                    new_text = str(data.get("text") or "").strip()
                    if isinstance(idx, int) and new_text and self.hist.edit(idx, new_text, persist=not self.temp_chat):
                        self.stream_history()
                elif t == "get_session_raw":
                    self.send({"type": "session_raw", "id": self.hist.sid, "raw": self.hist.read_raw()})
                elif t == "save_session_raw":
                    self.bump()
                    ok, err = self.hist.save_raw(data.get("raw", ""), persist=not self.temp_chat)
                    if ok:
                        self.stream_history()
                        self.send_sessions()
                        self.send({"type": "session_raw_saved", "ok": True})
                    else:
                        self.send({"type": "session_raw_saved", "ok": False, "error": err})
                elif t == "tts_play":
                    play_text = str(data.get("text") or "").strip()
                    play_lang = str(data.get("lang") or "").strip() or None
                    play_key = data.get("key")
                    if not play_key and data.get("index") is not None:
                        play_key = "b" + str(data.get("index"))
                    play_text = prepare_tts_text(play_text)
                    if play_text:
                        self.interrupt()
                        gen = self.gen
                        q = queue.Queue()
                        self.tts_q = q
                        self.stop_tts = threading.Event()
                        if not play_lang:
                            play_lang = self.cfg.get("lang")
                            if play_lang == "auto":
                                play_lang = detect_lang(play_text)
                        q.put((play_text, play_lang))
                        q.put(None)
                        self.tts_thread = threading.Thread(target=self.tts_worker, args=(gen, play_key, q), daemon=True)
                        self.tts_thread.start()
                elif t == "audio_cfg":
                    sr = data.get("sample_rate")
                    if isinstance(sr, (int, float)) and 8000 <= int(sr) <= 96000:
                        self.sample_rate = int(sr)
                elif t == "bye":
                    break
        finally:
            client_disconnected()
            self.bump()

    def stream_history(self, chunk_size=16):
        self.send({"type": "history_begin", "id": self.hist.sid, "temp": self.temp_chat})
        items = list(self.hist.items)
        for i in range(0, len(items), chunk_size):
            self.send({"type": "history_chunk", "items": items[i:i + chunk_size]})
        self.send({"type": "history_end", "id": self.hist.sid, "temp": self.temp_chat})

    def send_sessions(self):
        self.send({"type": "sessions", "sessions": chat.list_sessions(), "temp": self.temp_chat,
                   "current": self.hist.sid,
                   "save": bool(self.cfg.get("save_chat"))})

    def _is_a2a_mode(self):
        asr = str(self.cfg.get("asr_engine") or "lfm3").lower()
        llm_path = str(self.cfg.get("llm_model") or self.cfg.get("model") or "")
        return bool(self.cfg.get("a2a_enabled")) or asr == "haru_a2a" or llama.is_haru_model(llm_path)

    def _active_rate(self):
        mode = str(self.cfg.get("audio_input_mode") or "16khz_mono").lower()
        if mode == "16khz_mono":
            return 16000
        if mode == "model_default":
            return models.model_default_sample_rate(self.cfg.get("llm_model") or self.cfg.get("model") or "")
        return self.sample_rate or 16000

    def end_utterance(self):
        self.collect = False
        pcm = bytes(self.utter)
        self.utter = bytearray()
        rate = self._active_rate()
        min_bytes = int(rate * 2 * 0.3)
        if len(pcm) < min_bytes:
            self.send({"type": "stt_state", "state": "idle"})
            return
        if self._is_a2a_mode():
            self.bump()
            gen = self.gen
            self.send({"type": "stt_state", "state": "transcribing"})
            threading.Thread(target=self.a2a_turn, args=(pcm, gen, rate), daemon=True).start()
            return
        self.send({"type": "stt_state", "state": "transcribing"})
        threading.Thread(target=self.transcribe_only, args=(pcm,), daemon=True).start()

    def a2a_turn(self, pcm, gen, rate=24000):
        try:
            pcm = normalize_pcm(pcm)
            wav = pcm_to_wav(pcm, rate=rate)
            b64 = base64.b64encode(wav).decode()
            self.turn_seq += 1
            turn_id = self.turn_seq
            self.send({"type": "stt_state", "state": "idle"})
            self.send({"type": "user", "text": "[audio]", "lang": self.last_lang})
            self.send({"type": "turn", "id": turn_id})
            hist = [
            {"role": m["role"], "content": clean_model_text(m["content"]) if isinstance(m.get("content"), str) else m.get("content")}
            for m in self.hist.messages()
        ]
            hist.append({"role": "user", "content": [
                {"type": "input_audio", "input_audio": {"data": b64, "format": "wav"}}
            ]})
            ms = models.get_model_settings(self.cfg, self.cfg.get("llm_model") or self.cfg.get("model") or "")
            payload = {
                "messages": hist,
                "modalities": ["text", "audio"],
                "stream": True,
                "temperature": float(ms.get("temperature", 0.4)),
                "top_k": int(ms.get("top_k", 50)),
                "repeat_penalty": float(ms.get("repeat_penalty", 1.1)),
                "max_tokens": int(ms.get("max_tokens", 240 if self.cfg.get("style") == "short" else 700)),
            }
            full = ""
            t0 = time.monotonic()
            tps = None
            audio_chunks = []
            for ev in llama.stream_llm(
                llama.get().url(),
                payload,
                on_open=lambda r: setattr(self, "llm_resp", r),
            ):
                if self.stale(gen):
                    return
                timings = ev.get("timings")
                if isinstance(timings, dict) and timings.get("predicted_per_second"):
                    tps = float(timings["predicted_per_second"])
                choices = ev.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta", {})
                piece = delta.get("content") or ""
                if piece:
                    full += piece
                    self.send({"type": "text", "delta": piece})
                aud = delta.get("audio") or {}
                if isinstance(aud, dict):
                    if aud.get("transcript") and not piece:
                        t_piece = aud["transcript"]
                        full += t_piece
                        self.send({"type": "text", "delta": t_piece})
                    if aud.get("data"):
                        audio_chunks.append(aud["data"])
            self.llm_resp = None
            elapsed = max(0.05, time.monotonic() - t0)
            if tps is None:
                tps = max(1.0, len(full) / 3.5) / elapsed
            reply_lang = detect_lang(full) if full else self.last_lang
            self.hist.add("user", "[audio]", persist=not self.temp_chat)
            if full:
                raw_full = full
                full = clean_model_text(raw_full)
                self.hist.add("assistant", full, persist=not self.temp_chat, raw=raw_full, lang=reply_lang, tps=tps)
            self.send({"type": "done", "id": turn_id, "lang": reply_lang, "tps": round(tps, 1), "a2a": True})
            for chunk_b64 in audio_chunks:
                if self.stale(gen):
                    return
                self.send({"type": "audio", "data": chunk_b64, "turn_id": turn_id})
        except Exception as e:
            self.llm_resp = None
            if not self.stale(gen):
                msg = llama.error_text(e)
                self.send({"type": "error", "message": "audio-to-audio failed: %s%s" % (msg, api_key_hint(msg))})

    def transcribe_only(self, pcm):
        try:
            pcm = normalize_pcm(pcm)
            wav = pcm_to_wav(pcm, rate=self._active_rate())
            b64 = base64.b64encode(wav).decode()
            asr_engine = str(self.cfg.get("asr_engine") or "lfm3").lower()
            msgs = [{"role": "user", "content": [
                {"type": "input_audio", "input_audio": {"data": b64, "format": "wav"}}]}]
            if asr_engine != "qwen3_asr":
                sys_prompt = "Perform ASR." if self.cfg.get("lang") == "auto" \
                    else "Perform ASR in %s." % self.cfg.get("lang")
                msgs.insert(0, {"role": "system", "content": sys_prompt})
            payload = {"messages": msgs, "temperature": 0, "stream": False}
            if asr_engine == "qwen3_asr":
                asr_url = str(self.cfg.get("asr_url") or "").strip().rstrip("/")
                asr_srv = llama.get_asr()
                if not asr_url and asr_srv is not None:
                    self.send({"type": "stt_state", "state": "starting ASR..."})
                    if not asr_srv.ensure_started(timeout=120):
                        self.send({"type": "stt_state", "state": "idle"})
                        self.send({"type": "error", "message": "Qwen3-ASR failed to start: " + (asr_srv.last_error or "unknown error")})
                        return
                asr_base = asr_url or (asr_srv.url() if asr_srv else (llama.get().url() if llama.get() else ""))
                if self.cfg.get("asr_model"):
                    payload["model"] = str(self.cfg.get("asr_model"))
            else:
                asr_base = llama.get().url() if llama.get() else ""
            try:
                if asr_engine == "qwen3_asr":
                    print("[qwen3-asr] POST " + asr_base + "/v1/chat/completions", flush=True)
                    req = urllib.request.Request(
                        asr_base + "/v1/chat/completions",
                        json.dumps(payload).encode(),
                        llama.auth_headers({"Content-Type": "application/json"}))
                    with urllib.request.urlopen(req, timeout=300) as r:
                        d = json.loads(r.read())
                else:
                    d = llama.get_json(asr_base + "/v1/chat/completions", payload, 300)
                text = d["choices"][0]["message"]["content"]
            except Exception as e:
                msg = llama.error_text(e)
                self.send({"type": "stt_state", "state": "idle"})
                self.send({"type": "error",
                           "message": "speech recognition failed (%s via %s): %s%s" % (asr_engine, asr_base, msg, api_key_hint(msg))})
                return
            self.last_raw_user = text
            text = clean_transcript(text)
            if not text:
                self.send({"type": "stt_state", "state": "idle"})
                return
            lang = detect_lang(text)
            self.last_lang = lang
            self.send({"type": "stt_result", "text": text, "lang": lang})
        except Exception as e:
            self.send({"type": "stt_state", "state": "idle"})
            self.send({"type": "error", "message": str(e)})

    def interrupt(self):
        self.bump()
        self.drain_tts()
        for attr in ("tts_resp", "llm_resp"):
            r = getattr(self, attr, None)
            setattr(self, attr, None)
            if r:
                try:
                    r.close()
                except Exception:
                    pass
        self.send({"type": "interrupted"})

    def drain_tts(self):
        while True:
            try:
                self.tts_q.get_nowait()
                if self.stop_tts:
                    self.stop_tts.set()
            except queue.Empty:
                break

    def turn(self, text, pcm):
        gen = self.gen
        try:
            raw_user = None
            if pcm is not None:
                pcm = normalize_pcm(pcm)
                wav = pcm_to_wav(pcm, rate=self._active_rate())
                b64 = base64.b64encode(wav).decode()
                asr_engine = str(self.cfg.get("asr_engine") or "lfm3").lower()
                msgs = [{"role": "user", "content": [
                    {"type": "input_audio", "input_audio": {"data": b64, "format": "wav"}}]}]
                if asr_engine != "qwen3_asr":
                    sys_prompt = "Perform ASR." if self.cfg.get("lang") == "auto" \
                        else "Perform ASR in %s." % self.cfg.get("lang")
                    msgs.insert(0, {"role": "system", "content": sys_prompt})
                payload = {"messages": msgs, "temperature": 0, "stream": False}
                if asr_engine == "qwen3_asr":
                    asr_srv = llama.get_asr()
                    asr_base = str(self.cfg.get("asr_url") or "").strip().rstrip("/") or (asr_srv.url() if asr_srv else (llama.get().url() if llama.get() else ""))
                else:
                    asr_base = llama.get().url() if llama.get() else ""
                try:
                    d = llama.get_json(asr_base + "/v1/chat/completions", payload, 300)
                    text = d["choices"][0]["message"]["content"]
                except Exception as e:
                    msg = llama.error_text(e)
                    self.send({"type": "error",
                               "message": "speech recognition failed (%s via %s): %s%s" % (asr_engine, asr_base, msg, api_key_hint(msg))})
                    return
                raw_user = text
                self.last_raw_user = None
                text = clean_transcript(text)
                if not text:
                    return
            else:
                raw_user = self.last_raw_user
                self.last_raw_user = None
            if not text:
                return
            lang = detect_lang(text)
            self.last_lang = lang
            self.send({"type": "user", "text": text, "lang": lang})
            self.hist.add("user", text, persist=not self.temp_chat, raw=raw_user, lang=lang)
            self.turn_seq += 1
            self.send({"type": "turn", "id": self.turn_seq})
            self.speak_reply(gen, self.turn_seq)
        except Exception as e:
            self.send({"type": "error", "message": str(e)})

    def speak_reply(self, gen, turn_id):
        hist = self.hist.messages()
        ms = models.get_model_settings(self.cfg, self.cfg.get("llm_model") or self.cfg.get("model") or "")
        default_max = 160 if self.cfg.get("style") == "short" else 700
        payload = {
            "messages": hist,
            "stream": True,
            "temperature": float(ms.get("temperature", 0.4)),
            "top_k": int(ms.get("top_k", 50)),
            "repeat_penalty": float(ms.get("repeat_penalty", 1.1)),
            "max_tokens": int(ms.get("max_tokens", default_max)),
        }
        tts_mode = str(self.cfg.get("tts_mode") or "full").lower()
        buf = ""
        full = ""
        pending_tts = []
        t0 = time.monotonic()
        tps = None
        comp_tokens = None
        self.tts_thread = None
        self.stop_tts = threading.Event()
        try:
            llm_srv = llama.get()
            if llm_srv is not None and not llm_srv.ensure_started(timeout=90):
                self.send({"type": "error", "message": "the model failed to start: " + (llm_srv.last_error or "server is down")})
                self.send({"type": "done", "id": turn_id, "partial": True, "lang": self.last_lang, "tps": 0.0})
                return
            for ev in llama.stream_llm(
                llama.get().url(),
                payload,
                on_open=lambda r: setattr(self, "llm_resp", r),
            ):
                if self.stale(gen):
                    return
                timings = ev.get("timings")
                if isinstance(timings, dict) and timings.get("predicted_per_second"):
                    tps = float(timings["predicted_per_second"])
                usage = ev.get("usage")
                if isinstance(usage, dict) and usage.get("completion_tokens"):
                    comp_tokens = int(usage["completion_tokens"])
                choices = ev.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta", {})
                piece = delta.get("content") or ""
                if not piece:
                    continue
                full += piece
                buf += piece
                self.send({"type": "text", "delta": piece})
                if tts_mode == "sentence":
                    for sent in split_sentences(buf):
                        if self.stale(gen):
                            return
                        s_lang = self.cfg.get("lang")
                        if s_lang == "auto":
                            s_lang = detect_lang(sent)
                        pending_tts.append((sent, s_lang))
                        buf = ""
            self.llm_resp = None
            elapsed = max(0.05, time.monotonic() - t0)
            if tps is None:
                est_tokens = comp_tokens if comp_tokens else max(1.0, len(full) / 3.5)
                tps = est_tokens / elapsed
            reply_lang = self.cfg.get("lang")
            if reply_lang == "auto":
                reply_lang = detect_lang(full)
            if not self.stale(gen):
                if tts_mode == "full" and full.strip():
                    pending_tts.append((full.strip(), reply_lang))
                elif tts_mode == "sentence" and buf.strip():
                    pending_tts.append((buf.strip(), reply_lang))
            raw_full = full
            full = clean_model_text(raw_full)
            self.hist.add("assistant", full, persist=not self.temp_chat, raw=raw_full, lang=reply_lang, tps=tps)
            self.send({"type": "done", "id": turn_id, "lang": reply_lang, "tps": round(tps, 1), "text": full})
        except Exception as e:
            self.llm_resp = None
            if self.stale(gen):
                return
            msg = llama.error_text(e)
            hint = api_key_hint(msg)
            if full:
                elapsed = max(0.05, time.monotonic() - t0)
                est_tps = round((comp_tokens if comp_tokens else max(1.0, len(full) / 3.5)) / elapsed, 1)
                reply_lang = self.cfg.get("lang")
                if reply_lang == "auto":
                    reply_lang = detect_lang(full)
                raw_full = full
                full = clean_model_text(raw_full)
                self.hist.add("assistant", full, persist=not self.temp_chat, raw=raw_full, lang=reply_lang, tps=est_tps, partial=True)
                self.send({"type": "done", "id": turn_id, "partial": True, "lang": reply_lang, "tps": est_tps, "text": full})
                self.send({"type": "error", "message": "reply stopped early: " + msg + hint})
            else:
                src = llama.get().url() if llama.get() else ""
                self.send({"type": "error", "message": "the model failed (%s): %s%s" % (src, msg, hint)})
        finally:
            self.llm_resp = None
            if tts_mode != "off" and pending_tts and not self.stale(gen):
                q = queue.Queue()
                self.tts_q = q
                for item in pending_tts:
                    q.put(item)
                q.put(None)
                self.tts_thread = threading.Thread(
                    target=self.tts_worker, args=(gen, turn_id, q), daemon=True)
                self.tts_thread.start()

    def tts_worker(self, gen, msg_id=None, q=None):
        work_q = q if q is not None else self.tts_q
        while True:
            item = work_q.get()
            if item is None:
                break
            if self.stale(gen):
                continue
            if isinstance(item, tuple):
                sent, lang = item
            else:
                sent = item
                lang = self.cfg.get("lang")
                if lang == "auto":
                    lang = detect_lang(sent)
            sent = prepare_tts_text(sent)
            if not sent:
                continue
            try:
                temp = float(self.cfg.get("tts_temp"))
            except Exception:
                temp = 0.4
            try:
                rep = float(self.cfg.get("tts_repeat_penalty"))
            except Exception:
                rep = 1.2
            tts_engine = str(self.cfg.get("tts_engine") or "lfm3").lower()
            tts_lang = resolve_tts_lang(lang, self.cfg)
            r = None
            if not self.stale(gen):
                self.send({"type": "tts_state", "state": "generating", "turn_id": msg_id})
            try:
                ms_tts = models.get_model_settings(self.cfg, self.cfg.get("tts_model") or "")
                eff_temp = float(ms_tts.get("tts_temp", temp))
                eff_rep = float(ms_tts.get("tts_repeat_penalty", rep))
                eff_voice = ms_tts.get("tts_voice", self.cfg.get("tts_voice"))
                if tts_engine == "chotu" and str(tts_lang).lower().startswith("en"):
                    c_base = str(self.cfg.get("chotu_url") or "").strip().rstrip("/") or (llama.get().url() if llama.get() else "")
                    body = {
                        "input": sent,
                        "lang": "en",
                        "voice": eff_voice,
                        "temperature": eff_temp,
                        "repeat_penalty": eff_rep,
                        "response_format": "wav",
                    }
                    if self.cfg.get("tts_model"):
                        body["model"] = str(self.cfg.get("tts_model"))
                    print("[chotu-tts] POST " + c_base + "/tts", flush=True)
                    req = urllib.request.Request(
                        c_base + "/tts", json.dumps(body).encode(),
                        llama.auth_headers({"Content-Type": "application/json"}))
                    with llama.COMPUTE_LOCK:
                        if self.stale(gen):
                            continue
                        r = urllib.request.urlopen(req, timeout=300)
                        self.tts_resp = r
                        wav = r.read()
                        self.tts_resp = None
                elif tts_engine == "kokoro":
                    k_voice = str(self.cfg.get("kokoro_voice") or "af_heart").strip()
                    wav = kokoro.synthesize(
                        sent, self.cfg, voice=k_voice, lang=tts_lang,
                        timeout=300, on_open=lambda resp: setattr(self, "tts_resp", resp),
                    )
                    self.tts_resp = None
                else:
                    body = {"input": sent, "lang": tts_lang, "voice": self.cfg.get("tts_voice"),
                            "temperature": temp, "repeat_penalty": rep}
                    req = urllib.request.Request(
                        llama.get().url() + "/tts", json.dumps(body).encode(),
                        llama.auth_headers({"Content-Type": "application/json"}))
                    with llama.COMPUTE_LOCK:
                        if self.stale(gen):
                            continue
                        r = urllib.request.urlopen(req, timeout=300)
                        self.tts_resp = r
                        wav = r.read()
                        self.tts_resp = None
                if not self.stale(gen):
                    msg = {"type": "audio", "data": base64.b64encode(wav).decode()}
                    if msg_id is not None:
                        msg["turn_id"] = msg_id
                    self.send(msg)
            except Exception as e:
                if not self.stale(gen):
                    msg = llama.error_text(e)
                    self.send({"type": "error",
                               "message": "speech synthesis failed (%s): %s%s" % (tts_engine, msg, api_key_hint(msg))})
            finally:
                if r:
                    try:
                        r.close()
                    except Exception:
                        pass
                if not self.stale(gen):
                    self.send({"type": "tts_state", "state": "idle", "turn_id": msg_id})
            if self.stop_tts and self.stop_tts.is_set():
                break
