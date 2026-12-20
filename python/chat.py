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


def chars_per_token():
    return 2.5


def budget_chars(ctx):
    usable = max(512, int(ctx) - 1024)
    return int(usable * chars_per_token())


def _safe_name(sid):
    return "".join(c for c in str(sid) if c.isalnum() or c in "-_") or "session"


def list_sessions(limit=60):
    """Metadata for the history sidebar, newest first. Empty files are skipped."""
    out = []
    try:
        files = [p for p in config.CHAT_DIR.glob("*.jsonl") if p.is_file()]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files[:limit]:
            items = Store._read(p)
            if not items:
                continue
            out.append({"id": p.stem, "time": int(p.stat().st_mtime),
                        "count": len(items), "preview": items[0]["text"][:72]})
    except Exception:
        pass
    return out


def delete_all():
    """Remove every saved session from disk."""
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
        # always start a fresh session on open; saved sessions stay accessible in history

    @staticmethod
    def _read(path):
        items = []
        try:
            with path.open() as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if rec.get("role") in ("user", "assistant") and rec.get("text"):
                        items.append({"role": rec["role"], "text": rec["text"]})
        except Exception:
            pass
        return items

    def _load_last(self):
        try:
            files = [p for p in config.CHAT_DIR.glob("*.jsonl") if p.is_file()]
            if not files:
                return
            newest = max(files, key=lambda p: p.stat().st_mtime)
            if time.time() - newest.stat().st_mtime > 86400:
                return
            self.sid = newest.stem
            self.path = newest
            self.items = self._read(newest)
        except Exception:
            self.items = []

    def add(self, role, text):
        with self.lock:
            self.items.append({"role": role, "text": text})
            if not config.CFG.get("save_chat"):
                return
            try:
                with self.path.open("a") as f:
                    f.write(json.dumps({"t": int(time.time()), "role": role,
                                        "text": text}, ensure_ascii=False) + "\n")
                    f.flush()
            except Exception:
                pass

    def edit(self, idx, text):
        with self.lock:
            if idx < 0 or idx >= len(self.items):
                return False
            self.items[idx]["text"] = text
            if not config.CFG.get("save_chat"):
                return True
            try:
                with self.path.open("w", encoding="utf-8") as f:
                    for it in self.items:
                        f.write(json.dumps({"t": int(time.time()), "role": it["role"],
                                            "text": it["text"]}, ensure_ascii=False) + "\n")
                    f.flush()
            except Exception:
                pass
            return True

    def reset(self):
        with self.lock:
            self.sid = time.strftime("%Y%m%d-%H%M%S")
            self.path = config.CHAT_DIR / (self.sid + ".jsonl")
            self.items = []

    def open_session(self, sid):
        """Switch the active session to a saved one (for the history sidebar)."""
        with self.lock:
            p = config.CHAT_DIR / (_safe_name(sid) + ".jsonl")
            if not p.is_file():
                return False
            items = self._read(p)
            self.sid = p.stem
            self.path = p
            self.items = items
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
