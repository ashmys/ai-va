import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USER = ROOT / "user_data"
CHAT_DIR = USER / "chat"
MODELS_DIR = USER / "models"
BIN_DIR = ROOT / "bin"
ENV_FILE = USER / "settings.json"

_GPU = None
_GPU_NAME = None
_GPU_BACKEND = None


def _probe_nvidia():
    if not shutil.which("nvidia-smi"):
        return False, ""
    try:
        out = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=10)
        text = (out.stdout or "").strip()
        if not text:
            return False, ""
        first = text.split("\n")[0].strip()
        m = re.match(r"GPU\s*\d+:\s*([^(,]+)", first)
        return True, (m.group(1).strip() if m else first) or "NVIDIA GPU"
    except Exception:
        return False, ""


def _probe_other_gpu():
    if shutil.which("rocm-smi"):
        try:
            out = subprocess.run(["rocm-smi", "--showproductname"], capture_output=True, text=True, timeout=10)
            for line in (out.stdout or "").splitlines():
                if "Card series" in line or "AMD" in line:
                    return True, line.split(":")[-1].strip() or "AMD GPU", "rocm"
        except Exception:
            pass
    if shutil.which("vulkaninfo"):
        try:
            out = subprocess.run(["vulkaninfo", "--summary"], capture_output=True, text=True, timeout=10)
            for line in (out.stdout or "").splitlines():
                if "deviceName" in line:
                    name = line.split("=", 1)[-1].strip()
                    if name and "llvmpipe" not in name.lower():
                        return True, name, "vulkan"
        except Exception:
            pass
    return False, "", "cpu"


def _init_gpu():
    global _GPU, _GPU_NAME, _GPU_BACKEND
    if _GPU is not None:
        return
    ok, name = _probe_nvidia()
    if ok:
        _GPU, _GPU_NAME, _GPU_BACKEND = True, name, "cuda"
        return
    ok, name, backend = _probe_other_gpu()
    _GPU, _GPU_NAME, _GPU_BACKEND = ok, name, backend


def detect_gpu():
    _init_gpu()
    return _GPU


def gpu_name():
    _init_gpu()
    return _GPU_NAME or ""


def gpu_backend():
    _init_gpu()
    return _GPU_BACKEND or "cpu"


def _total_ram_mb():
    try:
        import ctypes, platform
        sysname = platform.system()
        if sysname == "Linux":
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) // 1024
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
                return int(st.ullTotalPhys // (1024 * 1024))
        elif sysname == "Darwin":
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=5).strip()
            return int(out) // (1024 * 1024)
    except Exception:
        pass
    return 0


def recommended_ctx():
    mb = _total_ram_mb()
    if mb >= 14000:
        return 32768
    if mb >= 8000:
        return 16384
    if mb >= 5000:
        return 8192
    return 4096


DEFAULTS = {
    "port": 8090,
    "auto_open": True,
    "start_maximized": True,
    "window_maximized": True,
    "window_x": None,
    "window_y": None,
    "window_w": None,
    "window_h": None,
    "auto_setup": False,
    "llama_server": "",
    "base_url": "",
    "api_key": "",
    "llama_port": 8817,
    "asr_port": 8818,
    "model": "",
    "mmproj": "",
    "ctx": recommended_ctx(),
    "ngl": 99 if detect_gpu() else 0,
    "tts_voice": "female",
    "tts_accent": "auto-us",
    "tts_mode": "full",
    "tts_temp": 0.4,
    "tts_repeat_penalty": 1.2,
    "model_dirs": [],
    "llm_model": "",
    "asr_model": "",
    "asr_mmproj": "",
    "tts_model": "",
    "a2a_enabled": False,
    "model_settings": {},
    "audio_input_mode": "16khz_mono",
    "sample_rate": 16000,
    "audio_channels": 1,
    "asr_engine": "lfm3",
    "asr_url": "",
    "tts_engine": "lfm3",
    "chotu_url": "",
    "kokoro_url": "http://127.0.0.1:8880",
    "kokoro_voice": "af_heart",
    "lang": "auto",
    "style": "short",
    "save_chat": True,
    "echo_cancel": True,
    "noise_suppress": True,
    "auto_gain": True,
    "dsp_enabled": False,
    "dsp_hpf": True,
    "dsp_spectral": True,
    "dsp_gate": True,
    "voice_input": False,
    "wait_for_ai_voice": True,
    "mic_threshold": 0.25,
    "config_profile": "optimized",
}


def device_profiles():
    has_gpu = detect_gpu()
    ram_mb = _total_ram_mb()
    rec_ctx = recommended_ctx()
    default_profile = {
        "ctx": 4096,
        "ngl": 0,
        "style": "short",
        "tts_mode": "full",
        "mic_threshold": 0.25,
        "wait_for_ai_voice": True,
        "echo_cancel": True,
        "noise_suppress": True,
        "auto_gain": True,
        "dsp_enabled": False,
        "dsp_hpf": True,
        "dsp_spectral": True,
        "dsp_gate": True,
    }
    optimized_profile = {
        "ctx": rec_ctx,
        "ngl": 99 if has_gpu else 0,
        "style": "short",
        "tts_mode": "sentence" if has_gpu else "full",
        "mic_threshold": 0.25,
        "wait_for_ai_voice": True,
        "echo_cancel": True,
        "noise_suppress": True,
        "auto_gain": True,
        "dsp_enabled": False,
        "dsp_hpf": True,
        "dsp_spectral": True,
        "dsp_gate": True,
    }
    return {
        "device": {
            "gpu": has_gpu,
            "gpu_name": gpu_name(),
            "gpu_backend": gpu_backend(),
            "ram_mb": ram_mb,
            "recommended_ctx": rec_ctx,
        },
        "default": default_profile,
        "optimized": optimized_profile,
    }


class Config:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = dict(DEFAULTS)
        self.load()
        if not ENV_FILE.is_file():
            self.save({})

    def load(self):
        try:
            saved = json.loads(ENV_FILE.read_text())
            self.data = dict(DEFAULTS)
            if isinstance(saved, dict):
                self.data.update(saved)
        except Exception:
            self.data = dict(DEFAULTS)

    def save(self, patch):
        with self.lock:
            for k, v in patch.items():
                self.data[k] = v
            USER.mkdir(parents=True, exist_ok=True)
            tmp = ENV_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            os.replace(tmp, ENV_FILE)
        return self.data

    def get(self, key):
        return self.data.get(key, DEFAULTS.get(key))


CFG = Config()
