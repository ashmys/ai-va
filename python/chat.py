import json
import threading
import time

import config

SYSTEM = ("You are AI VA, a helpful, context-aware voice assistant running locally on the user's machine. "
          "Pay close attention to the conversation history so short follow-ups like 'try it' or 'do that' "
          "refer directly to the previous turn. "
          "Reply in the same language as the user's message by default, unless the user asks you to "
          "switch to, translate into, speak, or output in another language — in that case, immediately "
          "answer in the requested target language instead of just saying you can. "
          "Your replies are spoken aloud: use plain conversational text only, "
          "no markdown, no lists, no emoji. Length: {length}.")

LENGTH = {
    "short": "usually 1-3 short sentences unless more detail is clearly needed",
    "normal": "a few sentences unless more detail is clearly needed",
    "long": "as much detail as needed",
}


class ObjectPool:
    def __init__(self, factory, max_size=256):
        self._factory = factory
        self._max = max_size
        self._free = []
        self._lock = threading.Lock()

    def acquire(self):
        with self._lock:
            if self._free:
                return self._free.pop()
        return self._factory()

    def release(self, obj):
        if isinstance(obj, dict):
            obj.clear()
        with self._lock:
            if len(self._free) < self._max:
                self._free.append(obj)

    def release_all(self, items):
        if not items:
            return
        with self._lock:
            for obj in items:
                if isinstance(obj, dict):
                    obj.clear()
                if len(self._free) < self._max:
                    self._free.append(obj)


_MSG_POOL = ObjectPool(dict, max_size=512)
_META_POOL = ObjectPool(dict, max_size=128)


def chars_per_token():
    return 2.5


def budget_chars(ctx):
    usable = max(512, int(ctx) - 1024)
    return int(usable * chars_per_token())


def _safe_name(sid):
    return "".join(c for c in str(sid) if c.isalnum() or c in "-_") or "session"


def _scan_session_meta(path):
    count = 0
    preview = ""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("role") in ("user", "assistant") and rec.get("text"):
                    if not preview:
                        preview = str(rec["text"])[:72]
                    count += 1
    except Exception:
        return 0, ""
    return count, preview


def list_sessions(limit=60):
    out = []
    pool_buf = []
    try:
        files = [p for p in config.CHAT_DIR.glob("*.jsonl") if p.is_file()]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files[:limit]:
            count, preview = _scan_session_meta(p)
            if count <= 0:
                continue
            entry = _META_POOL.acquire()
            entry["id"] = p.stem
            entry["time"] = int(p.stat().st_mtime)
            entry["count"] = count
            entry["preview"] = preview
            pool_buf.append(entry)
        for e in pool_buf:
            out.append({"id": e["id"], "time": e["time"], "count": e["count"], "preview": e["preview"]})
    except Exception:
        pass
    finally:
        _META_POOL.release_all(pool_buf)
    return out


def delete_session(sid):
    name = _safe_name(sid)
    if not name:
        return False
    p = config.CHAT_DIR / (name + ".jsonl")
    try:
        if p.is_file():
            p.unlink()
            return True
    except Exception:
        return False
    return False


def delete_all():
    n = 0
    try:
        for p in config.CHAT_DIR.glob("*.jsonl"):
            try:
                p.unlink()
                n += 1
            except Exception:
                pass
    except Exception:
        pass
    return n


class Store:
    _lock = threading.Lock()
    _current = None

    @classmethod
    def open(cls):
        with cls._lock:
            if cls._current is None:
                cls._current = cls()
            return cls._current

    def __init__(self):
        self.lock = threading.Lock()
        self.sid = time.strftime("%Y%m%d-%H%M%S")
        self.items = []
        config.CHAT_DIR.mkdir(parents=True, exist_ok=True)
        self.path = config.CHAT_DIR / (self.sid + ".jsonl")

    @staticmethod
    def _iter_read(path):
        try:
            with path.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if rec.get("role") in ("user", "assistant") and rec.get("text"):
                        obj = _MSG_POOL.acquire()
                        obj["role"] = rec["role"]
                        obj["text"] = rec["text"]
                        if rec.get("raw") is not None:
                            obj["raw"] = rec["raw"]
                        if rec.get("lang"):
                            obj["lang"] = str(rec["lang"])
                        if isinstance(rec.get("tps"), (int, float)):
                            obj["tps"] = float(rec["tps"])
                        if rec.get("partial"):
                            obj["partial"] = True
                        yield obj
        except Exception:
            return

    @staticmethod
    def _read(path):
        return list(Store._iter_read(path))

    def _release_items(self):
        old = self.items
        self.items = []
        _MSG_POOL.release_all(old)

    def _load_last(self):
        try:
            files = [p for p in config.CHAT_DIR.glob("*.jsonl") if p.is_file()]
            if not files:
                return
            newest = max(files, key=lambda p: p.stat().st_mtime)
            if time.time() - newest.stat().st_mtime > 86400:
                return
            self._release_items()
            self.sid = newest.stem
            self.path = newest
            self.items = self._read(newest)
        except Exception:
            self._release_items()

    def add(self, role, text, persist=True, raw=None, lang=None, tps=None, partial=False):
        with self.lock:
            obj = _MSG_POOL.acquire()
            obj["role"] = role
            obj["text"] = text
            if raw is not None and raw != text:
                obj["raw"] = raw
            if lang:
                obj["lang"] = str(lang)
            if isinstance(tps, (int, float)) and tps > 0:
                obj["tps"] = round(float(tps), 1)
            if partial:
                obj["partial"] = True
            self.items.append(obj)
            if not persist or not config.CFG.get("save_chat"):
                return
            try:
                rec = {"t": int(time.time()), "role": role, "text": text}
                if raw is not None and raw != text:
                    rec["raw"] = raw
                if obj.get("lang"):
                    rec["lang"] = obj["lang"]
                if obj.get("tps"):
                    rec["tps"] = obj["tps"]
                if obj.get("partial"):
                    rec["partial"] = True
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    f.flush()
            except Exception:
                pass

    def edit(self, idx, text, persist=True):
        with self.lock:
            if idx < 0 or idx >= len(self.items):
                return False
            self.items[idx]["text"] = text
            if not persist or not config.CFG.get("save_chat"):
                return True
            try:
                with self.path.open("w", encoding="utf-8") as f:
                    for it in self.items:
                        rec = {"t": int(time.time()), "role": it["role"], "text": it["text"]}
                        if it.get("raw") is not None and it.get("raw") != it["text"]:
                            rec["raw"] = it["raw"]
                        if it.get("lang"):
                            rec["lang"] = it["lang"]
                        if it.get("tps"):
                            rec["tps"] = it["tps"]
                        if it.get("partial"):
                            rec["partial"] = True
                        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    f.flush()
            except Exception:
                pass
            return True

    def read_raw(self):
        with self.lock:
            if self.path.is_file():
                try:
                    return self.path.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    pass
            lines = []
            now = int(time.time())
            for it in self.items:
                rec = {"t": now, "role": it["role"], "text": it["text"]}
                if it.get("raw") is not None and it.get("raw") != it["text"]:
                    rec["raw"] = it["raw"]
                lines.append(json.dumps(rec, ensure_ascii=False))
            return ("\n".join(lines) + "\n") if lines else ""

    def save_raw(self, raw_text, persist=True):
        parsed = []
        now = int(time.time())
        raw_lines = (raw_text or "").splitlines()
        out_lines = []
        for idx, line in enumerate(raw_lines, 1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                rec = json.loads(stripped)
            except Exception as e:
                return False, "line %d: invalid JSON (%s)" % (idx, str(e))
            if not isinstance(rec, dict):
                return False, "line %d: expected JSON object" % idx
            role = rec.get("role")
            text = rec.get("text")
            if role not in ("user", "assistant"):
                return False, "line %d: role must be 'user' or 'assistant'" % idx
            if not isinstance(text, str) or not text.strip():
                return False, "line %d: text must be a non-empty string" % idx
            if "t" not in rec:
                rec["t"] = now
            obj = _MSG_POOL.acquire()
            obj["role"] = role
            obj["text"] = text
            if rec.get("raw") is not None and rec.get("raw") != text:
                obj["raw"] = rec["raw"]
            if rec.get("lang"):
                obj["lang"] = str(rec["lang"])
            if isinstance(rec.get("tps"), (int, float)) and rec["tps"] > 0:
                obj["tps"] = round(float(rec["tps"]), 1)
            if rec.get("partial"):
                obj["partial"] = True
            parsed.append(obj)
            out_lines.append(json.dumps(rec, ensure_ascii=False))
        with self.lock:
            self._release_items()
            self.items = parsed
            if persist and config.CFG.get("save_chat"):
                try:
                    content = ("\n".join(out_lines) + "\n") if out_lines else ""
                    self.path.write_text(content, encoding="utf-8")
                except Exception as e:
                    return False, str(e)
        return True, ""

    def reset(self):
        with self.lock:
            self._release_items()
            self.sid = time.strftime("%Y%m%d-%H%M%S")
            self.path = config.CHAT_DIR / (self.sid + ".jsonl")

    def open_session(self, sid):
        with self.lock:
            p = config.CHAT_DIR / (_safe_name(sid) + ".jsonl")
            if not p.is_file():
                return False
            self._release_items()
            self.sid = p.stem
            self.path = p
            self.items = list(self._iter_read(p))
            return True

    def messages(self):
        cfg = config.CFG
        style = cfg.get("style")
        system = {"role": "system",
                  "content": SYSTEM.format(length=LENGTH.get(style, LENGTH["short"]))}
        budget = budget_chars(cfg.get("ctx"))
        picked = []
        used = 0
        for item in reversed(self.items):
            cost = len(item["text"]) + 24
            if picked and used + cost > budget:
                break
            picked.append({"role": item["role"], "content": item["text"]})
            used += cost
        picked.reverse()
        return [system] + picked
