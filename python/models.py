import re
import shutil
from pathlib import Path
import config

SUBDIRS = ("llm", "stt", "tts", "omni")
QUANT_PREFS = ("Q4_K_M", "Q8_0", "Q5_K_M", "Q6_K", "F16", "BF16")


def ensure_model_dirs():
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    for sub in SUBDIRS:
        (config.MODELS_DIR / sub).mkdir(parents=True, exist_ok=True)


def parse_extra_dirs(raw):
    if isinstance(raw, (list, tuple)):
        items = raw
    elif isinstance(raw, str):
        items = [p.strip() for p in raw.replace("\r", "\n").replace(";", "\n").split("\n")]
    else:
        return []
    out = []
    seen = set()
    for p in items:
        s = str(p or "").strip()
        if not s:
            continue
        norm = str(Path(s).expanduser())
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def classify_gguf(path):
    name = path.name.lower()
    parent = path.parent.name.lower()
    if name.startswith("mmproj"):
        return "mmproj"
    if "haru" in name or "haru" in parent:
        return "a2a"
    if "qwen3-asr" in name or "qwen-asr" in name or "asr" in name or "whisper" in name or parent == "stt":
        return "stt"
    if "chotu" in name or "tts" in name or "kokoro" in name or "piper" in name or parent == "tts":
        return "tts"
    if "lfm3-omni" in name or "omni" in name or parent == "omni":
        return "omni"
    return "llm"


def model_default_sample_rate(path):
    if not path:
        return 16000
    low = str(path).lower()
    if "haru" in low:
        return 24000
    if "chotu" in low:
        return 24000
    return 16000



QUANT_RE = re.compile(r"[-_](?:iq\d+_[a-z0-9]+|q\d+_[a-z0-9_]+|f16|f32|bf16)$", re.I)


def model_family_slug(path):
    stem = Path(path).stem
    if stem.lower().startswith("mmproj-"):
        stem = stem[7:]
    elif stem.lower().startswith("mmproj_"):
        stem = stem[7:]
    elif stem.lower().startswith("mmproj"):
        stem = stem[6:].lstrip("-_")
    stem = QUANT_RE.sub("", stem)
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", stem).strip("-_.").lower()
    return slug or "misc"


def mmproj_matches_model(mmproj_path, model_path):
    if not mmproj_path or not model_path:
        return False
    m_slug = model_family_slug(model_path)
    p_slug = model_family_slug(mmproj_path)
    if m_slug == p_slug:
        return True
    if m_slug and p_slug and (m_slug in p_slug or p_slug in m_slug):
        return True
    return False


def _role_for_mmproj(mmproj_path):
    slug = model_family_slug(mmproj_path)
    return classify_gguf(Path(slug + ".gguf"))


def auto_organize_models(cfg=None):
    ensure_model_dirs()
    moved = []
    root = config.MODELS_DIR
    if not root.is_dir():
        return moved
    flat_files = [f for f in sorted(root.iterdir()) if f.is_file() and f.suffix.lower() in (".gguf", ".onnx", ".bin")]
    for f in flat_files:
        low = f.name.lower()
        if f.suffix.lower() == ".bin":
            if not low.startswith("voices"):
                continue
            target_role = "tts"
            slug = "kokoro-" + low.replace("voices-", "").replace(".bin", "")
        else:
            role = classify_gguf(f)
            target_role = _role_for_mmproj(f) if role == "mmproj" else role
            slug = model_family_slug(f)
        dest_dir = root / target_role / slug
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f.name
        if dest.exists():
            continue
        try:
            shutil.move(str(f), str(dest))
            moved.append({"from": str(f), "to": str(dest), "role": target_role, "folder": slug})
        except OSError:
            continue
    if moved and cfg is not None:
        remap = {str(Path(m["from"]).resolve()).lower(): m["to"] for m in moved}
        patch = {}
        for key in ("model", "llm_model", "mmproj", "asr_model", "asr_mmproj", "tts_model"):
            cur = str(cfg.get(key) or "").strip()
            if cur:
                hit = remap.get(str(Path(cur).resolve()).lower())
                if hit:
                    patch[key] = hit
        if patch:
            cfg.save(patch)
    return moved


def _pick_mmproj(model_path, all_mmprojs):
    matching = [m for m in all_mmprojs if mmproj_matches_model(m, model_path)]
    if not matching:
        return None
    same_dir = [m for m in matching if m.parent == model_path.parent]
    pool = same_dir or matching
    for q in QUANT_PREFS:
        for m in pool:
            if q.lower() in m.name.lower():
                return m
    return pool[0]


def _iter_ggufs(root):
    p = Path(root).expanduser()
    if not p.exists():
        return []
    if p.is_file() and p.suffix.lower() in (".gguf", ".onnx"):
        return [p]
    if not p.is_dir():
        return []
    found = []
    for pattern in ("*.gguf", "*.onnx"):
        for item in sorted(p.rglob(pattern)):
            if item.is_file():
                found.append(item)
    return found


def scan_models(cfg=None, extra_dirs=None):
    roots = [config.MODELS_DIR]
    if extra_dirs is not None:
        roots.extend(Path(d) for d in parse_extra_dirs(extra_dirs))
    elif cfg is not None:
        roots.extend(Path(d) for d in parse_extra_dirs(cfg.get("model_dirs")))

    seen = set()
    all_files = []
    for r in roots:
        for f in _iter_ggufs(r):
            key = str(f.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            all_files.append(f)

    mmprojs = [f for f in all_files if classify_gguf(f) == "mmproj"]
    entries = []
    for f in all_files:
        role = classify_gguf(f)
        if role == "mmproj":
            continue
        pair = _pick_mmproj(f, mmprojs)
        try:
            size = f.stat().st_size
        except OSError:
            size = 0
        try:
            rel = str(f.relative_to(config.MODELS_DIR))
        except ValueError:
            rel = str(f)
        voices = ""
        if role == "tts" and f.suffix.lower() == ".onnx":
            vcands = sorted(f.parent.glob("voices*.bin"))
            if not vcands:
                vcands = sorted(config.MODELS_DIR.rglob("voices*.bin")) if config.MODELS_DIR.is_dir() else []
            if vcands:
                voices = str(vcands[0])
        entries.append({
            "id": f.name,
            "name": f.stem,
            "filename": f.name,
            "path": str(f),
            "rel": rel,
            "folder": f.parent.name,
            "role": role,
            "size": size,
            "mmproj": str(pair) if pair else "",
            "voices": voices,
            "default_sample_rate": model_default_sample_rate(f),
        })

    grouped = {"llm": [], "omni": [], "a2a": [], "stt": [], "tts": []}
    for e in entries:
        grouped.setdefault(e["role"], []).append(e)
    return {
        "models_dir": str(config.MODELS_DIR),
        "subdirs": list(SUBDIRS),
        "extra_dirs": parse_extra_dirs(extra_dirs if extra_dirs is not None else (cfg.get("model_dirs") if cfg else [])),
        "items": entries,
        "mmprojs": [str(m) for m in mmprojs],
        "grouped": grouped,
    }


def resolve_role_model(cfg, role):
    key_map = {
        "llm": ("llm_model", "model"),
        "stt": ("asr_model",),
        "tts": ("tts_model",),
    }
    for k in key_map.get(role, ("model",)):
        want = str(cfg.get(k) or "").strip()
        if want and Path(want).is_file():
            return Path(want)
    scanned = scan_models(cfg)
    items = scanned["items"]
    if role == "llm":
        for e in items:
            if "qwen3-0.6b-q8_0" in e["filename"].lower():
                return Path(e["path"])
        for e in items:
            if "lfm3-omni-2b" in e["filename"].lower() and "q4_k_m" in e["filename"].lower():
                return Path(e["path"])
        for e in items:
            if e["role"] in ("llm", "omni", "a2a") and e["filename"].lower().endswith(".gguf"):
                return Path(e["path"])
    elif role == "stt":
        for e in items:
            if "qwen3-asr-0.6b-q8_0" in e["filename"].lower():
                return Path(e["path"])
        for e in items:
            if e["role"] == "stt":
                return Path(e["path"])
    else:
        for e in items:
            if "kokoro" in e["filename"].lower() and e["filename"].lower().endswith(".onnx"):
                return Path(e["path"])
        for e in items:
            if "chotu" in e["filename"].lower():
                return Path(e["path"])
        for e in items:
            if e["role"] == role:
                return Path(e["path"])
    return None


def model_settings_key(model_path):
    if not model_path:
        return ""
    return Path(str(model_path)).name


def get_model_settings(cfg, model_path):
    all_ms = cfg.get("model_settings")
    if not isinstance(all_ms, dict):
        return {}
    key = model_settings_key(model_path)
    full = str(model_path or "")
    entry = all_ms.get(key) or all_ms.get(full)
    return dict(entry) if isinstance(entry, dict) else {}


def set_model_settings(cfg, model_path, patch):
    key = model_settings_key(model_path)
    if not key or not isinstance(patch, dict):
        return {}
    all_ms = dict(cfg.get("model_settings") or {})
    cur = dict(all_ms.get(key) or {})
    allowed = (
        "temperature", "top_k", "repeat_penalty", "max_tokens",
        "ctx", "ngl", "audio_input_mode", "system_prompt",
        "mmproj", "tts_voice", "tts_temp", "tts_repeat_penalty",
    )
    for k, v in patch.items():
        if k in allowed:
            cur[k] = v
    all_ms[key] = cur
    cfg.save({"model_settings": all_ms})
    return cur


def model_needs_mmproj(model_path):
    if not model_path:
        return False
    role = classify_gguf(Path(model_path))
    low = Path(model_path).name.lower()
    if role == "omni" or "lfm3-omni" in low:
        return True
    if role == "stt" and ("qwen3-asr" in low or "qwen-asr" in low):
        return True
    return False


def auto_select_defaults(cfg):
    scanned = scan_models(cfg)
    items = scanned["items"]
    patch = {}
    if not str(cfg.get("llm_model") or "").strip() and not str(cfg.get("model") or "").strip():
        llm = resolve_role_model(cfg, "llm")
        if llm:
            patch["llm_model"] = str(llm)
            patch["model"] = str(llm)
    if not str(cfg.get("asr_model") or "").strip():
        stt = resolve_role_model(cfg, "stt")
        if stt:
            patch["asr_model"] = str(stt)
            patch["asr_engine"] = "qwen3_asr" if "qwen" in stt.name.lower() else "lfm3"
            for e in items:
                if e["path"] == str(stt) and e.get("mmproj"):
                    patch["asr_mmproj"] = e["mmproj"]
                    break
    if not str(cfg.get("tts_model") or "").strip():
        tts = resolve_role_model(cfg, "tts")
        if tts:
            patch["tts_model"] = str(tts)
            tlow = tts.name.lower()
            if "kokoro" in tlow:
                patch["tts_engine"] = "kokoro"
            elif "chotu" in tlow:
                patch["tts_engine"] = "chotu"
    if patch:
        cfg.save(patch)
    return patch
