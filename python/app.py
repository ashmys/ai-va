import argparse
import atexit
import json
import mimetypes
import ntpath
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import config
import doctor
import kokoro
import llama
import models
import voice
import ws

WEB = config.ROOT / "python" / "web"
MIME = {"js": "text/javascript", "css": "text/css", "html": "text/html",
        "png": "image/png", "svg": "image/svg+xml", "ico": "image/x-icon"}
WIN = sys.platform == "win32"


def find_browser_candidates(platform_name=None, which_fn=None, isfile_fn=None, env=None):
    plat = platform_name or sys.platform
    which = which_fn or shutil.which
    isfile = isfile_fn or os.path.isfile
    environ = env if env is not None else os.environ
    is_win = plat == "win32"
    is_mac = plat == "darwin"

    local_app = environ.get("LOCALAPPDATA", "") if is_win else ""

    def _win_paths(*rel_paths):
        return [p for p in rel_paths if p]

    if is_win:
        groups = [
            ("app", _win_paths(
                ntpath.join(local_app, r"BraveSoftware\Brave-Browser\Application\brave.exe") if local_app else "",
                r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
            ), ("brave", "brave-browser")),
            ("window", _win_paths(
                r"C:\Program Files\Mozilla Firefox\firefox.exe",
                r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
                ntpath.join(local_app, r"Mozilla Firefox\firefox.exe") if local_app else "",
            ), ("firefox",)),
            ("app", _win_paths(
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                ntpath.join(local_app, r"Google\Chrome\Application\chrome.exe") if local_app else "",
            ), ("chrome", "google-chrome")),
            ("app", _win_paths(
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                ntpath.join(local_app, r"Microsoft\Edge\Application\msedge.exe") if local_app else "",
            ), ("msedge", "microsoft-edge")),
        ]
    elif is_mac:
        groups = [
            ("app", ["/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"], ("brave-browser", "brave")),
            ("window", ["/Applications/Firefox.app/Contents/MacOS/firefox"], ("firefox",)),
            ("app", ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"], ("google-chrome", "chrome")),
            ("app", ["/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"], ("microsoft-edge", "msedge")),
        ]
    else:
        groups = [
            ("app", [], ("brave-browser", "brave")),
            ("window", [], ("firefox",)),
            ("app", [], ("google-chrome", "chrome", "chromium", "chromium-browser")),
            ("app", [], ("microsoft-edge", "msedge")),
        ]

    cands = []
    seen = set()
    for mode, paths, names in groups:
        for p in paths:
            if p not in seen and isfile(p):
                seen.add(p)
                cands.append((p, mode))
        for name in names:
            w = which(name)
            if w and w not in seen:
                seen.add(w)
                cands.append((w, mode))
    return cands


def browser_launch_args(exe, mode, url, maximized=True, bounds=None):
    if mode == "app":
        args = [exe, "--app=" + url]
        if maximized:
            # Passing --window-size/--window-position alongside --start-maximized causes Chromium to ignore maximizing.
            args.append("--start-maximized")
            return args
        if isinstance(bounds, dict):
            w, h = bounds.get("w"), bounds.get("h")
            x, y = bounds.get("x"), bounds.get("y")
            if isinstance(w, int) and isinstance(h, int) and w >= 400 and h >= 300:
                args.append("--window-size=%d,%d" % (w, h))
            if isinstance(x, int) and isinstance(y, int):
                args.append("--window-position=%d,%d" % (x, y))
        return args
    return [exe, "--new-window", url]


def _win_maximize_app_window(title_substr="AI VA", timeout=10):
    if not WIN:
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        SW_MAXIMIZE = 3
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        deadline = time.time() + timeout
        found = []

        def _cb(hwnd, lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value == title_substr or buf.value.startswith(title_substr + " "):
                found.append(hwnd)
                return False
            return True

        while time.time() < deadline and not found:
            user32.EnumWindows(EnumWindowsProc(_cb), 0)
            if found:
                user32.ShowWindow(found[0], SW_MAXIMIZE)
                return
            time.sleep(0.3)
    except Exception:
        pass


def open_app_window(url):
    maximized = bool(config.CFG.get("start_maximized"))
    bounds = {
        "x": config.CFG.get("window_x"),
        "y": config.CFG.get("window_y"),
        "w": config.CFG.get("window_w"),
        "h": config.CFG.get("window_h"),
    }
    for exe, mode in find_browser_candidates():
        cmd = browser_launch_args(exe, mode, url, maximized=maximized, bounds=bounds)
        try:
            subprocess.Popen(cmd,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x08000000 if WIN else 0)
            if maximized and WIN:
                threading.Thread(target=_win_maximize_app_window, daemon=True).start()
            return True
        except Exception:
            continue
    try:
        return webbrowser.open(url)
    except Exception:
        return False


def file_response(path):
    data = path.read_bytes()
    mime = MIME.get(path.suffix[1:].lower()) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    return 200, mime, data


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _models_payload(self):
        cfg = config.CFG
        data = models.scan_models(cfg)
        active_llm = llama.find_model(cfg)
        data["active"] = {
            "llm_model": str(cfg.get("llm_model") or cfg.get("model") or (active_llm or "")),
            "asr_model": str(cfg.get("asr_model") or ""),
            "asr_mmproj": str(cfg.get("asr_mmproj") or ""),
            "tts_model": str(cfg.get("tts_model") or ""),
            "asr_engine": str(cfg.get("asr_engine") or "lfm3"),
            "tts_engine": str(cfg.get("tts_engine") or "lfm3"),
            "a2a_enabled": bool(cfg.get("a2a_enabled")),
            "audio_input_mode": str(cfg.get("audio_input_mode") or "16khz_mono"),
        }
        return data

    def read_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        if route == "/ws":
            return self.ws_upgrade()
        if route == "/api/status":
            return self.send_json(doctor.checks())
        if route == "/api/install/progress":
            return self.send_json(doctor.progress())
        if route == "/api/settings":
            cfg = config.CFG
            return self.send_json({k: cfg.get(k) for k in config.DEFAULTS})
        if route == "/api/device/profiles":
            return self.send_json(config.device_profiles())
        if route == "/api/models":
            return self.send_json(self._models_payload())
        if route == "/api/models/settings":
            qs = urllib.parse.parse_qs(parsed.query)
            mpath = (qs.get("model") or [str(config.CFG.get("llm_model") or config.CFG.get("model") or "")])[0]
            return self.send_json({"model": mpath, "key": models.model_settings_key(mpath),
                                   "settings": models.get_model_settings(config.CFG, mpath)})
        if route == "/api/health":
            return self.send_json({"ok": True})
        if route.startswith("/static/"):
            path = (WEB / route[len("/static/"):]).resolve()
            if not str(path).startswith(str(WEB.resolve())) or not path.is_file():
                return self.send_json({"error": "not found"}, 404)
            code, mime, data = file_response(path)
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            return
        if route == "/" or route == "/index.html":
            code, mime, data = file_response(WEB / "index.html")
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            return
        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        route = urllib.parse.urlparse(self.path).path
        if route == "/api/settings":
            body = self.read_body()
            prev = {k: config.CFG.get(k) for k in (
                "llm_model", "model", "asr_engine", "asr_model", "asr_url",
                "tts_engine", "tts_model", "ctx", "ngl", "llama_server", "base_url",
            )}
            config.CFG.save(body)
            llm_changed = any(config.CFG.get(k) != prev[k] for k in ("llm_model", "model", "ctx", "ngl", "llama_server", "base_url"))
            asr_changed = any(config.CFG.get(k) != prev[k] for k in ("asr_engine", "asr_model", "asr_url", "ngl", "llama_server"))
            tts_changed = any(config.CFG.get(k) != prev[k] for k in ("tts_engine", "tts_model"))
            if tts_changed and (str(config.CFG.get("tts_engine") or "").lower() != "kokoro" or config.CFG.get("tts_model") != prev["tts_model"]):
                kokoro.unload()
            if asr_changed and llama.get_asr() is not None:
                llama.stop_unused_asr(config.CFG)
                if str(config.CFG.get("asr_engine") or "").lower() == "qwen3_asr" and not str(config.CFG.get("asr_url") or "").strip():
                    threading.Thread(target=llama.get_asr().restart, daemon=True).start()
            if llm_changed and llama.get() is not None:
                threading.Thread(target=llama.get().restart, daemon=True).start()
            return self.send_json({"saved": True, "restarted": {"llm": llm_changed, "asr": asr_changed, "tts": tts_changed}})
        if route == "/api/window":
            body = self.read_body()
            patch = {}
            if isinstance(body.get("window_maximized"), bool):
                patch["window_maximized"] = body["window_maximized"]
            for k in ("window_x", "window_y", "window_w", "window_h"):
                v = body.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    patch[k] = int(v)
            if patch:
                config.CFG.save(patch)
            return self.send_json({"saved": bool(patch)})
        if route == "/api/install/llamacpp":
            return self.send_json(doctor.start_llamacpp_install())
        if route == "/api/install/model":
            return self.send_json(doctor.start_model_install())
        if route == "/api/install/kokoro":
            return self.send_json(doctor.start_kokoro_install())
        if route == "/api/install/auto":
            return self.send_json(doctor.start_auto_install())
        if route == "/api/llama/restart":
            srv = llama.get()
            threading.Thread(target=srv.restart, daemon=True).start()
            return self.send_json({"restarting": True})
        if route == "/api/llama/start":
            threading.Thread(target=llama.get().start, daemon=True).start()
            if str(config.CFG.get("asr_engine") or "").lower() == "qwen3_asr" and not str(config.CFG.get("asr_url") or "").strip():
                threading.Thread(target=llama.get_asr().start, daemon=True).start()
            return self.send_json({"starting": True})
        if route == "/api/models/organize":
            moved = models.auto_organize_models(config.CFG)
            return self.send_json({"ok": True, "moved": moved, "models": self._models_payload()})
        if route == "/api/models/scan":
            body = self.read_body()
            extra = body.get("model_dirs")
            if extra is not None:
                dirs = models.parse_extra_dirs(extra)
                config.CFG.save({"model_dirs": dirs})
            return self.send_json(self._models_payload())
        if route == "/api/models/select":
            body = self.read_body()
            role = str(body.get("role") or "llm").lower()
            path = str(body.get("path") or "").strip()
            engine = str(body.get("engine") or "").strip()
            patch = {}
            restart = False
            if role in ("llm", "omni", "a2a"):
                if path:
                    patch["llm_model"] = path
                    patch["model"] = path
                    if role == "a2a" or llama.is_haru_model(path):
                        patch["a2a_enabled"] = True
                        patch["asr_engine"] = "haru_a2a"
                    else:
                        patch["a2a_enabled"] = False
                        if config.CFG.get("asr_engine") == "haru_a2a":
                            patch["asr_engine"] = "lfm3"
                    restart = True
            elif role == "stt":
                if engine:
                    patch["asr_engine"] = engine
                if path:
                    patch["asr_model"] = path
                    if "qwen3-asr" in path.lower() or "qwen-asr" in path.lower():
                        patch["asr_engine"] = "qwen3_asr"
                        for e in models.scan_models(config.CFG)["items"]:
                            if e["path"] == path and e.get("mmproj"):
                                patch["asr_mmproj"] = e["mmproj"]
                                break
            elif role == "tts":
                if engine:
                    patch["tts_engine"] = engine
                if path:
                    patch["tts_model"] = path
                    pl = path.lower()
                    if "kokoro" in pl:
                        patch["tts_engine"] = "kokoro"
                    elif "chotu" in pl:
                        patch["tts_engine"] = "chotu"
            if patch:
                config.CFG.save(patch)
            if role == "tts" and (str(config.CFG.get("tts_engine") or "").lower() != "kokoro" or path):
                kokoro.unload()
            if role in ("llm", "omni", "a2a"):
                llama.stop_unused_asr(config.CFG)
            if restart and llama.get() is not None:
                threading.Thread(target=llama.get().restart, daemon=True).start()
            if role == "stt" and llama.get_asr() is not None:
                llama.stop_unused_asr(config.CFG)
                if str(config.CFG.get("asr_engine") or "").lower() == "qwen3_asr" and not str(config.CFG.get("asr_url") or "").strip():
                    threading.Thread(target=llama.get_asr().restart, daemon=True).start()
            return self.send_json({"ok": True, "restarting": restart, "patch": patch, "models": self._models_payload()})
        if route == "/api/models/settings":
            body = self.read_body()
            mpath = str(body.get("model") or config.CFG.get("llm_model") or config.CFG.get("model") or "")
            patch = body.get("settings") if isinstance(body.get("settings"), dict) else {}
            saved = models.set_model_settings(config.CFG, mpath, patch)
            if any(k in patch for k in ("ctx", "ngl", "mmproj")):
                active = str(config.CFG.get("llm_model") or config.CFG.get("model") or "")
                if active and models.model_settings_key(active) == models.model_settings_key(mpath) and llama.get() is not None:
                    threading.Thread(target=llama.get().restart, daemon=True).start()
            return self.send_json({"ok": True, "model": mpath, "key": models.model_settings_key(mpath), "settings": saved})
        self.send_json({"error": "not found"}, 404)

    def ws_upgrade(self):
        key = self.headers.get("Sec-WebSocket-Key")
        if not key or "websocket" not in (self.headers.get("Upgrade") or "").lower():
            return self.send_json({"error": "websocket upgrade required"}, 400)
        self.connection.sendall(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + ws.accept_key(key).encode() + b"\r\n\r\n")
        pre = b""
        try:
            old = self.connection.gettimeout()
            self.connection.settimeout(0.05)
            pre = self.rfile.peek(65536) or b""
            if pre:
                self.rfile.read(len(pre))
            self.connection.settimeout(old)
        except Exception:
            try:
                self.connection.settimeout(None)
            except Exception:
                pass
        conn = ws.WSConn(self.connection, prefill=pre)
        session = voice.Session(conn, config.CFG)
        self.close_connection = True
        session.run()
        print("[ws] session ended", file=sys.stderr, flush=True)


def run_server(port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    return srv


def shutdown_all(httpd=None):
    print("[ai-va] app window closed - shutting down", flush=True)
    try:
        llama.get().stop()
    except Exception:
        pass
    try:
        if llama.get_asr():
            llama.get_asr().stop()
    except Exception:
        pass
    if httpd is not None:
        try:
            httpd.shutdown()
        except Exception:
            pass
    os._exit(0)


def presence_watchdog(httpd):
    while not voice.ever_connected():
        time.sleep(1)
    while True:
        if voice.active_clients() > 0:
            time.sleep(2)
            continue
        for _ in range(3):
            if voice.active_clients() > 0:
                break
            time.sleep(1)
        else:
            shutdown_all(httpd)


_CTRL_HANDLER = None


def _install_signal_handlers(httpd=None):
    global _CTRL_HANDLER

    def _handle(signum, frame):
        shutdown_all(httpd)

    for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle)
            except Exception:
                pass

    if WIN and _CTRL_HANDLER is None:
        try:
            import ctypes
            handler_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

            def _console_ctrl(event):
                if event in (0, 1, 2, 5, 6):
                    try:
                        llama.get().stop()
                    except Exception:
                        pass
                return 0

            _CTRL_HANDLER = handler_type(_console_ctrl)
            ctypes.windll.kernel32.SetConsoleCtrlHandler(_CTRL_HANDLER, True)
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doctor", action="store_true", help="terminal dependency check and setup")
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--port", type=int)
    args = ap.parse_args()

    if args.port:
        config.CFG.save({"port": args.port})
    port = int(config.CFG.get("port"))

    moved = models.auto_organize_models(config.CFG)
    for m in moved:
        print('[models] organized %s -> %s' % (Path(m['from']).name, m['to']), flush=True)
    picked = models.auto_select_defaults(config.CFG)
    if picked:
        summary = []
        for k, v in picked.items():
            s = str(v)
            summary.append("%s=%s" % (k, Path(s).name if ("/" in s or "\\" in s) else s))
        print("[models] auto-selected defaults: " + ", ".join(summary), flush=True)
    llama.init(config.CFG)
    atexit.register(llama.get().stop)
    _install_signal_handlers()

    if args.doctor:
        llama.get().start()
        return doctor_cli()

    try:
        srv = run_server(port)
    except OSError as e:
        print("[ai-va] port %d is already in use (%s)." % (port, e), file=sys.stderr)
        print("[ai-va] close the other AI VA background process or pass --port <num>.", file=sys.stderr)
        return 1

    _install_signal_handlers(srv)
    threading.Thread(target=llama.get().start, daemon=True).start()
    if str(config.CFG.get("asr_engine") or "").lower() == "qwen3_asr" and not str(config.CFG.get("asr_url") or "").strip():
        threading.Thread(target=llama.get_asr().start, daemon=True).start()
    threading.Thread(target=presence_watchdog, args=(srv,), daemon=True).start()
    url = "http://127.0.0.1:%d" % port
    print("[ai-va] UI:      " + url)
    print("[config] settings: " + str(config.ENV_FILE))
    _m = llama.find_model(config.CFG)
    print("[ai-va] model:   %s via llama.cpp on :%d" % (_m.name if _m else "none", llama.get().port))
    if config.detect_gpu():
        print("[ai-va] gpu:     %s (GPU layers auto-set to %d)" % (
            config.gpu_name() or "NVIDIA GPU", config.CFG.get("ngl")))
    if llama.get().last_error:
        print("[ai-va] notice:  " + llama.get().last_error)
    print("[ai-va] open the page to check setup, talk or type")
    print("[ai-va] closing the app window (or the terminal) stops everything")
    if config.CFG.get("auto_open") and not args.no_open:
        threading.Thread(target=open_app_window, args=(url,), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        llama.get().stop()


def doctor_cli():
    st = doctor.checks()
    print("[ai-va] dependency check")
    print("  python      : %s" % st["python"]["version"])
    gpu = st.get("gpu") or {}
    print("  gpu         : %s%s" % (gpu.get("name") or "none (CPU)",
                                   " - GPU layers %d" % config.CFG.get("ngl") if gpu.get("ok") else ""))
    llama_bin = st["llamacpp"]
    print("  llama.cpp   : %s (build %d, need %d+)" % (
        llama_bin["path"] or "not found", llama_bin["build"], llama_bin["needs_build"]))
    print("  chat model  : %s" % (st["model"]["path"] or "not found"))
    print("  audio proj. : %s" % (st["mmproj"]["path"] or "not found"))
    print("  llama-server: %s" % ("up" if st["server"]["up"] else "down"))
    if st["ready"]:
        print("[ai-va] all set. start with: python app.py")
        return 0
    print()
    if not llama_bin["found"] or llama_bin["build"] < llama_bin["needs_build"]:
        if input("download llama.cpp into bin/? [y/N] ").strip().lower() in ("y", "yes"):
            try:
                doctor.install_llamacpp("cli")
            except Exception as e:
                print("[ai-va] llama.cpp install failed: %s" % e)
    if not st["model"]["ok"]:
        if input("download LFM3-Omni-2B Q4_K_M (1.1 GB) + audio projector (0.5 GB)? [y/N] ").strip().lower() in ("y", "yes"):
            try:
                doctor.install_model("cli")
            except Exception as e:
                print("[ai-va] model download failed: %s" % e)
    st = doctor.checks()
    print()
    print("[ai-va] status")
    print("  llama.cpp   : %s (build %d)" % (st["llamacpp"]["path"] or "not found", st["llamacpp"]["build"]))
    print("  chat model  : %s" % (st["model"]["path"] or "not found"))
    print("  audio proj. : %s" % (st["mmproj"]["path"] or "not found"))
    line = "up" if st["server"]["up"] else "down"
    if not st["server"]["up"] and st["server"].get("error"):
        line += " (%s)" % st["server"]["error"]
    print("  llama-server: %s" % line)
    if st["ready"]:
        print("[ai-va] all set. start with: python app.py")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main() or 0)
