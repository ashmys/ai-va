import ctypes
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import config

MIN_BUILD = 11960
WIN = sys.platform == "win32"
EXE = ".exe" if WIN else ""
PID_FILE = config.USER / "llama.pid"

STRIP_ENV = {
    "LLAMA_API_KEY",
    "LLAMA_ARG_API_KEY",
    "LLAMA_ARG_API_KEY_FILE",
    "LLAMA_API_KEY_FILE",
}


def clean_subprocess_env(base_env=None):
    """Strip inherited llama.cpp API-key env vars so local llama-server stays unauthenticated."""
    src = os.environ if base_env is None else base_env
    return {k: v for k, v in src.items() if k.upper() not in STRIP_ENV}


BINARY_HELP = {}
HELP_LOCK = threading.Lock()


def _port_open(port, host="127.0.0.1"):
    try:
        with socket.create_connection((host, int(port)), timeout=0.5):
            return True
    except OSError:
        return False


def _find_free_port(host="127.0.0.1"):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def _kill_pid(pid):
    if not pid or pid <= 0:
        return
    if WIN:
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                creationflags=0x08000000)
        except Exception:
            pass
    else:
        try:
            os.killpg(pid, signal.SIGTERM)
        except Exception:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                return
        deadline = time.time() + 3
        while time.time() < deadline:
            try:
                os.kill(pid, 0)
                time.sleep(0.1)
            except OSError:
                return
        try:
            os.killpg(pid, signal.SIGKILL)
        except Exception:
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass


def _is_llama_pid(pid):
    if not pid or pid <= 0:
        return False
    if WIN:
        try:
            out = subprocess.run(
                ["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=5,
                creationflags=0x08000000)
            low = (out.stdout or "").lower()
            return "llama" in low
        except Exception:
            return False
    try:
        cmd = Path("/proc/%d/cmdline" % pid).read_bytes().decode(errors="replace").lower()
        return "llama" in cmd
    except Exception:
        try:
            out = subprocess.run(
                ["ps", "-p", str(pid), "-o", "comm="],
                capture_output=True, text=True, timeout=5)
            return "llama" in (out.stdout or "").lower()
        except Exception:
            return False


def _cleanup_stale_pid():
    try:
        if not PID_FILE.is_file():
            return
        pid = int(PID_FILE.read_text().strip())
    except Exception:
        _clear_pid()
        return
    if _is_llama_pid(pid):
        _kill_pid(pid)
    _clear_pid()


def _write_pid(pid):
    try:
        config.USER.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(pid))
    except Exception:
        pass



_JOB_HANDLE = None


def _attach_kill_on_close_job(pid):
    """On Windows, bind child process to a Job Object that kills it when parent exits."""
    global _JOB_HANDLE
    if not WIN or not pid:
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        if _JOB_HANDLE is None:
            class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", ctypes.c_uint32),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_uint32),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_uint32),
                    ("SchedulingClass", ctypes.c_uint32),
                ]

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [(n, ctypes.c_uint64) for n in (
                    "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
                )]

            class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return False
            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
            if not ok:
                kernel32.CloseHandle(job)
                return False
            _JOB_HANDLE = job

        PROCESS_SET_QUOTA = 0x0100
        PROCESS_TERMINATE = 0x0001
        proc_h = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, int(pid))
        if not proc_h:
            return False
        try:
            return bool(kernel32.AssignProcessToJobObject(_JOB_HANDLE, proc_h))
        finally:
            kernel32.CloseHandle(proc_h)
    except Exception:
        return False


def _cleanup_project_llama_orphans(binary_path):
    """Kill leftover llama-server processes started from this exact binary path."""
    if not binary_path:
        return
    target = str(Path(binary_path).resolve()).lower()
    my_pid = os.getpid()
    if WIN:
        try:
            ps = (
                "Get-CimInstance Win32_Process | "
                "Where-Object { $_.ExecutablePath -and $_.ExecutablePath.ToLower() -eq '"
                + target.replace("'", "''")
                + "' } | Select-Object -ExpandProperty ProcessId"
            )
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=10,
                creationflags=0x08000000)
            for line in (out.stdout or "").splitlines():
                line = line.strip()
                if line.isdigit():
                    pid = int(line)
                    if pid != my_pid:
                        _kill_pid(pid)
        except Exception:
            pass
    else:
        proc_dir = Path("/proc")
        if proc_dir.is_dir():
            for entry in proc_dir.iterdir():
                if not entry.name.isdigit():
                    continue
                pid = int(entry.name)
                if pid == my_pid:
                    continue
                try:
                    exe = str((entry / "exe").resolve()).lower()
                    if exe == target:
                        _kill_pid(pid)
                except Exception:
                    continue

def _clear_pid():
    try:
        if PID_FILE.exists():
            PID_FILE.unlink()
    except Exception:
        pass


def find_binary(cfg):
    cands = []
    if cfg.get("llama_server"):
        cands.append(Path(cfg["llama_server"]))
    cands.append(config.BIN_DIR / ("llama-server" + EXE))
    w = shutil.which("llama-server")
    if w:
        cands.append(Path(w))
    for c in cands:
        if c.is_file():
            return c, "direct"
    w = shutil.which("llama")
    if w:
        return Path(w), "serve"
    return None, None


def build_number(path):
    try:
        out = subprocess.run([str(path), "--version"], capture_output=True, text=True, timeout=30)
        m = re.search(r"build (\d+)", (out.stdout or "") + (out.stderr or ""))
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def help_text(path, kind):
    with HELP_LOCK:
        if path in BINARY_HELP:
            return BINARY_HELP[path]
        args = [str(path)] + (["serve"] if kind == "serve" else []) + ["--help"]
        try:
            out = subprocess.run(args, capture_output=True, text=True, timeout=30)
            text = (out.stdout or "") + (out.stderr or "")
        except Exception:
            text = ""
        BINARY_HELP[path] = text
        return text


def has_flag(path, kind, flag):
    """Exact-token match: '--reasoning' must NOT match '--reasoning-format'."""
    return re.search(re.escape(flag) + r"(?![\w-])", help_text(path, kind)) is not None


def flash_attn_args(path, kind):
    """-fa takes different value styles across builds; read its help entry."""
    if not has_flag(path, kind, "-fa") and not has_flag(path, kind, "--flash-attn"):
        return []
    lines = help_text(path, kind).splitlines()
    for i, line in enumerate(lines):
        if "--flash-attn" in line or re.search(r"(?:^|[,\s])-fa(?:[\s,]|$)", line):
            context = line + " " + (lines[i + 1] if i + 1 < len(lines) else "")
            if re.search(r"auto(?![\w-])", context):
                return ["-fa", "auto"]
            if re.search(r"on\s*\|\s*off", context):
                return ["-fa", "on"]
            return ["-fa"]
    return ["-fa"]


def find_model(cfg):
    want = cfg.get("model")
    if want and Path(want).is_file():
        return Path(want)
    files = sorted(config.MODELS_DIR.glob("*.gguf")) if config.MODELS_DIR.is_dir() else []
    files = [f for f in files if not f.name.startswith("mmproj")]
    if not files:
        return None
    for f in files:
        if "LFM3-Omni-2B" in f.name and "Q4_K_M" in f.name:
            return f
    for f in files:
        if "LFM3-Omni" in f.name:
            return f
    return files[0]


def find_mmproj(cfg, model):
    want = cfg.get("mmproj")
    if want and Path(want).is_file():
        return Path(want)
    if not model:
        return None
    files = sorted(model.parent.glob("mmproj*.gguf"))
    if not files:
        return None
    for pick in ("Q8_0", "Q4_K_M", "F16", "BF16"):
        for f in files:
            if pick in f.name:
                return f
    return files[0]


class Server:
    def __init__(self, cfg):
        self.cfg = cfg
        self.proc = None
        self.lock = threading.Lock()
        self.last_error = ""
        self.props = None
        self._tail = []
        self.port = int(self.cfg.get("llama_port"))

    @property
    def base(self):
        return "http://127.0.0.1:%d" % int(self.port)

    def external(self):
        return bool(str(self.cfg.get("base_url") or "").strip())

    def url(self):
        return str(self.cfg.get("base_url") or "").strip().rstrip("/") if self.external() else self.base

    def status(self):
        try:
            req = urllib.request.Request(self.url() + "/health", headers=auth_headers())
            d = json.loads(urllib.request.urlopen(req, timeout=3).read())
            if d.get("status") != "ok":
                return {"up": False}
            if self.external():
                try:
                    mreq = urllib.request.Request(self.url() + "/v1/models", headers=auth_headers())
                    urllib.request.urlopen(mreq, timeout=3).close()
                except urllib.error.HTTPError as e:
                    if e.code in (401, 403):
                        return {"up": False, "error": error_text(e)}
                except Exception:
                    pass
            return {"up": True}
        except Exception as e:
            return {"up": False, "error": str(e)}

    def start(self):
        with self.lock:
            if self.external():
                self.last_error = "using external server URL (%s) - clear it in Settings to start local llama.cpp" % self.url()
                print("[llama] " + self.last_error, file=sys.stderr, flush=True)
                return
            if self.proc and self.proc.poll() is None:
                return
            self.last_error = ""
            self.props = None
            _cleanup_stale_pid()
            wanted_port = int(self.cfg.get("llama_port"))
            if _port_open(wanted_port):
                # Avoid talking to an unrelated or API-key-protected process on the default port.
                self.port = _find_free_port()
            else:
                self.port = wanted_port
            binary, kind = find_binary(self.cfg)
            if not binary:
                self.last_error = "llama-server not found - open the app and run the setup steps"
                return
            _cleanup_project_llama_orphans(binary)
            if _port_open(wanted_port):
                self.port = _find_free_port()
            else:
                self.port = wanted_port
            build = build_number(binary)
            if build and build < MIN_BUILD:
                self.last_error = (
                    "llama.cpp build %d is too old for LFM3-Omni-2B (needs %d+). "
                    "Install a newer build from inside the app." % (build, MIN_BUILD)
                )
                return
            model = find_model(self.cfg)
            if not model:
                self.last_error = "no chat model found - download LFM3-Omni-2B (Q4_K_M) from the app"
                return
            mmproj = find_mmproj(self.cfg, model)
            args = [str(binary)] + (["serve"] if kind == "serve" else [])
            args += ["-m", str(model), "--port", str(self.port),
                     "--host", "127.0.0.1", "--ctx-size", str(self.cfg.get("ctx")),
                     "-ngl", str(self.cfg.get("ngl"))]
            if mmproj:
                args += ["-mm", str(mmproj)]
            if has_flag(binary, kind, "--context-shift"):
                args += ["--context-shift"]
            elif has_flag(binary, kind, "--no-context-shift"):
                pass  # this build keeps context shift on by default
            if has_flag(binary, kind, "--reasoning-budget"):
                args += ["--reasoning-budget", "0"]
            elif has_flag(binary, kind, "--reasoning"):
                args += ["--reasoning", "off"]
            args += flash_attn_args(binary, kind)
            try:
                popen_kw = {
                    "cwd": str(binary.parent),
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.PIPE,
                    "env": clean_subprocess_env(),
                }
                if WIN:
                    popen_kw["creationflags"] = 0x08000000
                else:
                    popen_kw["start_new_session"] = True
                self.proc = subprocess.Popen(args, **popen_kw)
                _write_pid(self.proc.pid)
                _attach_kill_on_close_job(self.proc.pid)
            except Exception as e:
                self.last_error = str(e)
                return
            self._tail = []
            threading.Thread(target=self._drain, args=(self.proc,), daemon=True).start()
            deadline = time.time() + 300
            while time.time() < deadline:
                if self.proc.poll() is not None:
                    self.last_error = self._exit_hint()
                    _clear_pid()
                    return
                if self.status().get("up"):
                    if self.proc.poll() is not None:
                        self.last_error = self._exit_hint()
                        _clear_pid()
                    return
                time.sleep(0.5)
            self.last_error = "llama-server did not answer within 300s"
            if self._tail:
                self.last_error += "\n" + self._tail_text()

    def _drain(self, proc):
        """Stream labeled child logs to the terminal and keep the last lines for error hints."""
        try:
            for raw in iter(proc.stderr.readline, b""):
                line = raw.decode(errors="replace").rstrip()
                if line:
                    print("[llama-server] " + line, flush=True)
                    self._tail.append(line)
                    del self._tail[:-12]
        except Exception:
            pass

    def _tail_text(self, n=6):
        return "\n".join(self._tail[-n:])

    def _exit_hint(self):
        code = self.proc.returncode if self.proc else 0
        msg = "llama-server exited with code %s" % code
        if code == -1073741515:
            msg += " (0xC0000135: a DLL is missing - install the full/cudart llama.cpp package)"
        tail = self._tail_text()
        if tail:
            msg += "\n" + tail
        return msg

    def stop(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                pid = self.proc.pid
                try:
                    if WIN:
                        _kill_pid(pid)
                    else:
                        _kill_pid(pid)
                        self.proc.wait(timeout=5)
                except Exception:
                    _kill_pid(pid)
            self.proc = None
            _clear_pid()

    def proc_info(self):
        running = bool(self.proc and self.proc.poll() is None)
        return {
            "running": running,
            "pid": self.proc.pid if running else None,
            "port": self.port,
            "external": self.external(),
            "url": self.url(),
            "error": self.last_error,
        }

    def restart(self):
        self.stop()
        time.sleep(0.5)
        self.start()

    def capabilities(self):
        if self.props is None:
            try:
                req = urllib.request.Request(self.url() + "/props", headers=auth_headers())
                self.props = json.loads(urllib.request.urlopen(req, timeout=10).read())
            except Exception:
                self.props = {}
        return self.props


SRV = None


def init(cfg):
    global SRV
    SRV = Server(cfg)
    return SRV


def get():
    return SRV


def get_json(url, payload, timeout=180):
    req = urllib.request.Request(
        url, json.dumps(payload).encode(), auth_headers({"Content-Type": "application/json"}))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def stream_llm(url, payload, timeout=300):
    req = urllib.request.Request(
        url + "/v1/chat/completions", json.dumps(payload).encode(),
        auth_headers({"Content-Type": "application/json"}))
    r = urllib.request.urlopen(req, timeout=timeout)
    try:
        for raw in r:
            line = raw.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            try:
                yield json.loads(data)
            except Exception:
                continue
    finally:
        r.close()


def tts(url, payload, timeout=300):
    req = urllib.request.Request(
        url + "/tts", json.dumps(payload).encode(), auth_headers({"Content-Type": "application/json"}))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def auth_headers(extra=None):
    """Attach the user's API key only for external servers."""
    h = dict(extra or {})
    if SRV is not None and not SRV.external():
        return h
    key = str(config.CFG.get("api_key") or "").strip()
    if key:
        h["Authorization"] = "Bearer " + key
    return h


def error_text(e):
    try:
        body = e.read().decode(errors="replace")
        d = json.loads(body)
        return d.get("error", {}).get("message") or str(body)[:300]
    except Exception:
        return str(e)
