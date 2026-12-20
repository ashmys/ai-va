import ctypes
import importlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.request
import zipfile

import config
import llama
import kokoro
import models

HF_BASE = "https://huggingface.co/LiquidAI/LFM3-Omni-2B-GGUF/resolve/main/"
MS_BASE = "https://modelscope.cn/models/LiquidAI/LFM3-Omni-2B-GGUF/resolve/master/"
MODEL_FILES = {
    "LFM3-Omni-2B-Q4_K_M.gguf": 1099630080,
    "mmproj-LFM3-Omni-2B-Q8_0.gguf": 506858112,
}

JOBS = {}
JOBS_LOCK = threading.Lock()
_PCT_LINE = [False]  # terminal: a \r progress line is currently open


def _emit(name, msg):
    """Append to the job log (web mode) or print live (CLI mode, no JOBS entry)."""
    with JOBS_LOCK:
        j = JOBS.get(name)
        if j is not None:
            j.setdefault("log", []).append(msg)
        else:
            if _PCT_LINE[0]:
                print()
                _PCT_LINE[0] = False
            print("[ai-va] " + msg, flush=True)


def _emit_pct(name, value):
    """Update job pct (web mode) or redraw a single terminal progress line (CLI)."""
    value = int(value)
    with JOBS_LOCK:
        j = JOBS.get(name)
        if j is not None:
            j["pct"] = value
        else:
            print("\r[ai-va] progress: %3d%%" % value, end="", flush=True)
            _PCT_LINE[0] = value < 100


def nvidia_gpu():
    return config.detect_gpu()


def ram_info():
    """Return system RAM usage in MB using stdlib only."""
    try:
        sysname = platform.system()
        if sysname == "Linux":
            vals = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2 and parts[0].endswith(":"):
                        vals[parts[0][:-1]] = int(parts[1])
            total_kb = vals.get("MemTotal", 0)
            avail_kb = vals.get("MemAvailable", vals.get("MemFree", 0))
            if total_kb > 0:
                total = total_kb // 1024
                free = avail_kb // 1024
                used = max(0, total - free)
                return {"total_mb": total, "used_mb": used, "free_mb": free,
                        "pct": round(used * 100.0 / total, 1)}
        elif sysname == "Windows":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            st = MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                total = int(st.ullTotalPhys // (1024 * 1024))
                free = int(st.ullAvailPhys // (1024 * 1024))
                used = max(0, total - free)
                return {"total_mb": total, "used_mb": used, "free_mb": free,
                        "pct": float(st.dwMemoryLoad)}
        elif sysname == "Darwin":
            total_bytes = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=5).strip())
            total = total_bytes // (1024 * 1024)
            vm = subprocess.check_output(["vm_stat"], text=True, timeout=5)
            page = 4096
            m = re.search(r"page size of (\d+) bytes", vm)
            if m:
                page = int(m.group(1))
            free_pages = 0
            for key in ("Pages free", "Pages speculative"):
                km = re.search(r"%s:\s*(\d+)" % key, vm)
                if km:
                    free_pages += int(km.group(1))
            free = (free_pages * page) // (1024 * 1024)
            used = max(0, total - free)
            return {"total_mb": total, "used_mb": used, "free_mb": free,
                    "pct": round(used * 100.0 / total, 1) if total else 0.0}
    except Exception:
        pass
    return {"total_mb": 0, "used_mb": 0, "free_mb": 0, "pct": 0.0}




def llama_backend(binary):
    """Detect whether the installed llama-server build includes GPU backend libraries."""
    if not binary:
        return "none"
    d = binary.parent
    names = []
    try:
        names = [p.name.lower() for p in d.iterdir() if p.is_file()]
    except Exception:
        return "unknown"
    if any("cuda" in n or "cublas" in n or "cudart" in n for n in names):
        return "cuda"
    if any("rocm" in n or "hip" in n for n in names):
        return "rocm"
    if any("vulkan" in n for n in names):
        return "vulkan"
    try:
        out = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=10)
        low = ((out.stdout or "") + (out.stderr or "")).lower()
        if "cuda" in low:
            return "cuda"
        if "vulkan" in low:
            return "vulkan"
        if "rocm" in low or "hip" in low:
            return "rocm"
    except Exception:
        pass
    return "cpu"

def gpu_info():
    info = {
        "ok": config.detect_gpu(),
        "name": config.gpu_name() or "",
        "backend": config.gpu_backend(),
        "util_pct": None,
        "vram_used_mb": None,
        "vram_total_mb": None,
    }
    if info["backend"] == "cuda" and shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5)
            line = (out.stdout or "").strip().splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 4:
                info["name"] = info["name"] or parts[0]
                info["util_pct"] = int(float(parts[1]))
                info["vram_used_mb"] = int(float(parts[2]))
                info["vram_total_mb"] = int(float(parts[3]))
        except Exception:
            pass
    return info


def latest_build_tag():
    try:
        html = urllib.request.urlopen(
            "https://github.com/ggml-org/llama.cpp/releases", timeout=30).read().decode(errors="replace")
        m = re.search(r"/releases/tag/(b\d+)", html)
        return m.group(1) if m else None
    except Exception:
        return None


def asset_names(tag):
    sysname = platform.system()
    machine = platform.machine().lower()
    arm = "arm64" in machine or "aarch64" in machine
    if sysname == "Windows":
        if nvidia_gpu():
            return ["llama-%s-bin-win-cuda-12.4-x64.zip" % tag,
                    "cudart-llama-bin-win-cuda-12.4-x64.zip"]
        return ["llama-%s-bin-win-cpu-x64.zip" % tag]
    if sysname == "Linux":
        if nvidia_gpu():
            return ["llama-%s-bin-ubuntu-cuda-12.8-x64.tar.gz" % tag,
                    "cudart-llama-%s-bin-ubuntu-cuda-12.8-x64.tar.gz" % tag]
        return ["llama-%s-bin-ubuntu-arm64.tar.gz" % tag if arm
                else "llama-%s-bin-ubuntu-x64.tar.gz" % tag]
    if sysname == "Darwin":
        return ["llama-%s-bin-macos-arm64.tar.gz" % tag]
    return None


def checks():
    cfg = config.CFG
    external = bool(str(cfg.get("base_url") or "").strip())
    binary, kind = llama.find_binary(cfg)
    build = llama.build_number(binary) if binary else 0
    model = llama.find_model(cfg)
    mmproj = llama.find_mmproj(cfg, model)
    srv = llama.get()
    up = bool(srv and srv.status().get("up"))
    llama_ok = external or bool(binary and (not build or build >= llama.MIN_BUILD))
    backend = llama_backend(binary) if (binary and not external) else ("external" if external else "none")
    ginfo = gpu_info()
    gpu_mismatch = bool(not external and ginfo["ok"] and backend == "cpu")
    ginfo["llama_backend"] = backend
    ginfo["ngl"] = int(cfg.get("ngl") or 0)
    ginfo["mismatch"] = gpu_mismatch
    scanned = models.scan_models(cfg)
    stt_model = models.resolve_role_model(cfg, "stt")
    tts_model = models.resolve_role_model(cfg, "tts")
    stt_mmproj = llama.find_mmproj(cfg, stt_model) if stt_model else None
    mmproj_required = bool(model) and models.model_needs_mmproj(model) and not external
    model_ok = bool(model) or external
    mmproj_ok = (bool(mmproj) or not mmproj_required) or external
    return {
        "python": {"ok": True, "version": platform.python_version()},
        "llamacpp": {
            "ok": llama_ok,
            "external": external,
            "found": bool(binary),
            "path": str(binary) if binary else ("external server" if external else ""),
            "build": build,
            "needs_build": llama.MIN_BUILD,
            "backend": backend,
        },
        "model": {
            "ok": model_ok,
            "path": str(model) if model else ("external server" if external else ""),
            "name": model.name if model else "",
            "size": model.stat().st_size if model else 0,
            "needs_mmproj": mmproj_required,
        },
        "mmproj": {
            "ok": mmproj_ok,
            "required": mmproj_required,
            "path": str(mmproj) if mmproj else ("external server" if external else ""),
            "name": mmproj.name if mmproj else "",
        },
        "stt": {
            "ok": bool(stt_model) or (bool(model) and not models.model_needs_mmproj(model)) or external,
            "found": bool(stt_model),
            "path": str(stt_model) if stt_model else "",
            "name": stt_model.name if stt_model else "",
            "mmproj": str(stt_mmproj) if stt_mmproj else "",
            "engine": str(cfg.get("asr_engine") or "lfm3"),
        },
        "tts": {
            "ok": bool(tts_model) or bool(model) or external,
            "found": bool(tts_model),
            "path": str(tts_model) if tts_model else "",
            "name": tts_model.name if tts_model else "",
            "engine": str(cfg.get("tts_engine") or "lfm3"),
            "runtime_ok": kokoro.runtime_available() if str(cfg.get("tts_engine") or "").lower() == "kokoro" else True,
            "runtime_needed": bool(
                str(cfg.get("tts_engine") or "").lower() == "kokoro"
                and kokoro.find_kokoro_files(cfg)[0]
                and not kokoro.runtime_available()
            ),
            "install_cmd": '"%s" -m pip install kokoro-onnx' % sys.executable,
            "global_cmd": "pip install kokoro-onnx",
        },
        "installed_count": len(scanned.get("items", [])),
        "server": {"up": up, "url": srv.url() if srv else "", "error": srv.last_error if srv else ""},
        "gpu": ginfo,
        "ram": ram_info(),
        "subprocess": srv.proc_info() if srv else {"running": False, "pid": None, "port": int(cfg.get("llama_port")), "external": external, "url": "", "error": ""},
        "ready": bool(llama_ok and model_ok and mmproj_ok and up),
    }


def job(name):
    with JOBS_LOCK:
        return JOBS.get(name)


def set_job(name, **fields):
    with JOBS_LOCK:
        j = JOBS.setdefault(name, {})
        j.update(fields)
        return j


def start_job(name, fn):
    with JOBS_LOCK:
        j = JOBS.get(name)
        if j and j.get("running"):
            return {"running": True, "already": True}
        JOBS[name] = {"running": True, "done": False, "error": "", "log": [], "pct": 0}
    threading.Thread(target=_run_job, args=(name, fn), daemon=True).start()
    return JOBS[name]


def _run_job(name, fn):
    try:
        fn(name)
        set_job(name, running=False, done=True)
        set_job(name, pct=100)
    except Exception as e:
        set_job(name, running=False, done=False, error=str(e))


def fetch_to(url, dest, on_progress, resume=True):
    dest = str(dest)
    tmp = dest + ".part"
    done = os.path.getsize(tmp) if resume and os.path.exists(tmp) else 0
    headers = {"Range": "bytes=%d-" % done} if done else {}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "ab" if done else "wb") as f:
        total = int(r.headers.get("Content-Length", 0)) + done
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            on_progress(done, total)
    os.replace(tmp, dest)


def install_llamacpp(name):
    log = lambda msg: _emit(name, msg)
    tag = latest_build_tag()
    if not tag:
        raise RuntimeError("could not reach github to find the latest llama.cpp build")
    assets = asset_names(tag)
    if not assets:
        raise RuntimeError("unsupported platform: %s / %s" % (platform.system(), platform.machine()))
    log("latest llama.cpp build: " + tag)
    config.BIN_DIR.mkdir(parents=True, exist_ok=True)
    for i, asset in enumerate(assets):
        dest = config.BIN_DIR / asset
        if not dest.exists():
            urls = ["https://github.com/ggml-org/llama.cpp/releases/download/%s/%s" % (tag, asset)]
            fetch_hf_or_mirror(urls, dest, lambda d, t, i=i, n=len(assets):
                               _emit_pct(name, (i + d / max(t, 1)) * 100 / n))
        log("downloaded " + asset)
        _emit_pct(name, (i + 1) * 60 / len(assets))
        if asset.endswith(".zip"):
            with zipfile.ZipFile(dest) as z:
                z.extractall(config.BIN_DIR)
        else:
            with tarfile.open(dest) as t:
                t.extractall(config.BIN_DIR)
    sub = config.BIN_DIR / ("llama-" + tag)
    dirs = [sub] if sub.is_dir() else [d for d in config.BIN_DIR.iterdir() if d.is_dir()]
    for d in dirs:
        for f in sorted(d.iterdir()):
            dest = config.BIN_DIR / f.name
            if dest.exists():
                if dest.is_dir():
                    shutil.rmtree(dest)
                else:
                    dest.unlink()
            shutil.move(str(f), str(dest))
        try:
            d.rmdir()
        except OSError:
            pass
    for f in config.BIN_DIR.iterdir():
        if f.is_file() and not f.name.endswith((".zip", ".tar.gz")):
            f.chmod(0o755)
    binary, kind = llama.find_binary(config.CFG)
    if not binary:
        raise RuntimeError("installed but llama-server still not found in bin/")
    log("installed " + str(binary))


def fetch_hf_or_mirror(urls, dest, on_progress):
    last = None
    for u in urls:
        try:
            fetch_to(u, dest, on_progress)
            return
        except Exception as e:
            last = e
    raise RuntimeError("download failed (%s)" % last)


def install_model(name):
    log = lambda msg: _emit(name, msg)
    target_dir = config.MODELS_DIR / "omni" / "lfm3-omni-2b"
    target_dir.mkdir(parents=True, exist_ok=True)
    total = len(MODEL_FILES)
    for i, (fname, size) in enumerate(MODEL_FILES.items()):
        existing = [p for p in config.MODELS_DIR.rglob(fname) if p.is_file() and p.stat().st_size >= size * 0.999]
        if existing:
            log("already present: " + str(existing[0]))
            continue
        dest = target_dir / fname
        log("downloading " + fname)
        urls = [HF_BASE + fname, MS_BASE + fname]
        base = i * 100 / total
        span = 100 / total
        fetch_hf_or_mirror(
            urls, dest,
            lambda d, t, base=base, span=span: _emit_pct(name, base + min(d / max(size, 1), 1) * span))
        log("saved " + fname)
    llama.get().restart()


def install_auto(name):
    log = lambda msg: _emit(name, msg)
    cfg = config.CFG
    if config.detect_gpu() and int(cfg.get("ngl") or 0) == 0:
        cfg.save({"ngl": 99})
        log("GPU detected (%s) - set GPU layers to 99" % (config.gpu_name() or config.gpu_backend()))
    st = checks()
    if not st["llamacpp"]["ok"] or st["gpu"].get("mismatch"):
        if st["gpu"].get("mismatch"):
            log("auto setup: GPU detected but llama.cpp build is CPU-only - installing GPU build...")
        else:
            log("auto setup: installing llama.cpp...")
        install_llamacpp(name)
        _emit_pct(name, 45)
    st = checks()
    if not (st["model"]["ok"] and st["mmproj"]["ok"]):
        log("auto setup: downloading model...")
        install_model(name)
    srv = llama.get()
    if srv and not srv.status().get("up"):
        log("auto setup: starting llama-server...")
        srv.restart()
        if srv.last_error:
            raise RuntimeError(srv.last_error)
    _emit_pct(name, 100)
    log("auto setup complete")


def start_llamacpp_install():
    return start_job("llamacpp", install_llamacpp)


def start_model_install():
    return start_job("model", install_model)


def install_kokoro(name):
    log = lambda msg: _emit(name, msg)
    log("installing kokoro-onnx with " + sys.executable)
    _emit_pct(name, 10)
    cmd = [sys.executable, "-m", "pip", "install", "kokoro-onnx"]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        creationflags=0x08000000 if platform.system() == "Windows" else 0,
    )
    pct = 15
    for line in iter(proc.stdout.readline, ""):
        s = line.strip()
        if s:
            log(s)
            pct = min(95, pct + 5)
            _emit_pct(name, pct)
    code = proc.wait()
    if code != 0:
        raise RuntimeError("pip install kokoro-onnx exited with code %d" % code)
    importlib.invalidate_caches()
    if not kokoro.runtime_available():
        raise RuntimeError(
            "kokoro-onnx installed, but cannot be imported yet. "
            "Try pasting in your terminal: " + ('"%s" -m pip install kokoro-onnx' % sys.executable)
            + " (or globally: pip install kokoro-onnx), then restart the app."
        )
    _emit_pct(name, 100)
    log("kokoro-onnx installed")


def start_kokoro_install():
    return start_job("kokoro", install_kokoro)


def start_auto_install():
    return start_job("auto", install_auto)


def progress():
    with JOBS_LOCK:
        return {
            "llamacpp": dict(JOBS.get("llamacpp", {})),
            "model": dict(JOBS.get("model", {})),
            "kokoro": dict(JOBS.get("kokoro", {})),
            "auto": dict(JOBS.get("auto", {})),
        }
