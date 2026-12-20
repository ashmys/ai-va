import base64
import json
import os
import socket
import sys
import threading
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

import chat
import config
import voice
import ws


class Unit(unittest.TestCase):
    def test_split_sentences(self):
        self.assertEqual(voice.split_sentences("Hello there. How are you?"),
                         ["Hello there.", "How are you?"])
        self.assertEqual(voice.split_sentences("你好！很高兴认识你。最近怎么样？"),
                         ["你好！", "很高兴认识你。", "最近怎么样？"])
        self.assertEqual(voice.split_sentences("This is a short bit"),
                         ["This is a short bit"])
        self.assertGreater(len(voice.split_sentences("word " * 80)), 1)

    def test_detect_lang(self):
        self.assertEqual(voice.detect_lang("Hello, how are you today?"), "en")
        self.assertEqual(voice.detect_lang("你好，今天天气怎么样？"), "zh")
        self.assertEqual(voice.detect_lang("こんにちは、元気ですか。"), "ja")
        self.assertEqual(voice.detect_lang("안녕하세요 반갑습니다"), "ko")
        self.assertEqual(voice.detect_lang("Привет, как дела?"), "ru")
        self.assertEqual(voice.detect_lang("Привіт, як справи?"), "uk")
        self.assertEqual(voice.detect_lang("Hola, ¿cómo estás? Gracias."), "es")
        self.assertEqual(voice.detect_lang("Bonjour, comment allez-vous?"), "fr")

    def test_detect_lang_default_en(self):
        # short/ambiguous input stays English instead of guessing aggressively
        self.assertEqual(voice.detect_lang(""), "en")
        self.assertEqual(voice.detect_lang("test FR"), "en")
        self.assertEqual(voice.detect_lang("ok"), "en")
        self.assertEqual(voice.detect_lang("1234"), "en")
        self.assertEqual(voice.detect_lang("This is the best question about history"), "en")

    def test_detect_lang_strong_words(self):
        # one distinctive word is enough; whole-word matching kills substring hits
        self.assertEqual(voice.detect_lang("gracias"), "es")
        self.assertEqual(voice.detect_lang("bonjour"), "fr")
        self.assertEqual(voice.detect_lang("danke"), "de")
        self.assertEqual(voice.detect_lang("ciao, grazie"), "it")
        self.assertEqual(voice.detect_lang("merci beaucoup"), "fr")
        self.assertEqual(voice.detect_lang("teşekkürler"), "tr")

    def test_chat_store_save_toggle(self):
        import tempfile
        old_dir = config.CHAT_DIR
        old_save = config.CFG.data.get("save_chat", True)
        tmp = Path(tempfile.mkdtemp())
        try:
            config.CHAT_DIR = tmp
            config.CFG.data["save_chat"] = False
            s = chat.Store()
            s.add("user", "hello")
            self.assertEqual(len(list(tmp.glob("*.jsonl"))), 0)  # nothing written
            config.CFG.data["save_chat"] = True
            s2 = chat.Store()
            s2.add("user", "hello again")
            self.assertEqual(len(list(tmp.glob("*.jsonl"))), 1)  # saved
            sessions = chat.list_sessions()
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0]["preview"], "hello again")
            self.assertTrue(s2.open_session(sessions[0]["id"]))
            self.assertEqual(s2.items[0]["text"], "hello again")
            self.assertFalse(s2.open_session("../nope"))
            self.assertEqual(chat.delete_all(), 1)
            self.assertEqual(len(list(tmp.glob("*.jsonl"))), 0)
        finally:
            config.CHAT_DIR = old_dir
            config.CFG.data["save_chat"] = old_save

    def test_clean_transcript(self):
        self.assertEqual(voice.clean_transcript("<|im_start|>assistant\nHi there"),
                         "Hi there")
        self.assertEqual(voice.clean_transcript("user: hello"), "hello")

    def test_pcm_to_wav(self):
        pcm = b"\x00\x01" * 8000
        wav = voice.pcm_to_wav(pcm, 16000)
        got, rate = voice.wav_pcm(wav)
        self.assertEqual(rate, 16000)
        self.assertEqual(got, pcm)

    def test_sliding_window(self):
        store = chat.Store.__new__(chat.Store)
        store.lock = __import__("threading").Lock()
        store.items = []
        for i in range(50):
            store.items.append({"role": "user", "text": "message %d " % i * 20})
            store.items.append({"role": "assistant", "text": "reply %d " % i * 20})
        config.CFG.data["ctx"] = 2048
        msgs = store.messages()
        config.CFG.data["ctx"] = 4096
        self.assertEqual(msgs[0]["role"], "system")
        total = sum(len(m["content"]) for m in msgs[1:])
        self.assertLessEqual(total, chat.budget_chars(2048))
        self.assertGreater(len(msgs), 2)

    def test_budget(self):
        self.assertEqual(chat.budget_chars(4096), int((4096 - 1024) * 2.5))


class WsFrame(unittest.TestCase):
    def test_roundtrip(self):
        a, b = socket.socketpair()
        ca = ws.WSConn(a)
        cb = ws.WSConn(b)
        ca.send_text("hello")
        ca.send_bytes(b"\x01\x02\x03")
        ca.send_frame(ws.OP_TEXT, "x" * 70000)
        kind, payload = cb.recv()
        self.assertEqual((kind, payload), ("text", b"hello"))
        kind, payload = cb.recv()
        self.assertEqual((kind, payload), ("bytes", b"\x01\x02\x03"))
        kind, payload = cb.recv()
        self.assertEqual((kind, payload), ("text", b"x" * 70000))
        ca.close()
        with self.assertRaises(ws.Closed):
            cb.recv()
        cb.close()


class Client:
    def __init__(self, base):
        host = base.split("//")[1].rsplit(":", 1)[0]
        port = int(base.rsplit(":", 1)[1])
        s = socket.create_connection((host, port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall(("GET /ws HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\n"
                   "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                   "Sec-WebSocket-Version: 13\r\n\r\n" % (base, key)).encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += s.recv(4096)
        assert b"101" in buf.split(b"\r\n")[0], buf
        self.conn = ws.WSConn(s)
        self.msgs = []
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        while self.conn.open:
            try:
                kind, payload = self.conn.recv()
            except Exception:
                break
            if kind == "text":
                try:
                    self.msgs.append(json.loads(payload.decode()))
                except Exception:
                    pass

    def wait(self, want, timeout=180):
        deadline = time.time() + timeout
        seen = []
        while time.time() < deadline:
            for m in self.msgs:
                if m.get("type") == want and m not in seen:
                    seen.append(m)
                    return m
            time.sleep(0.05)
        return None


class Live(unittest.TestCase):
    def setUp(self):
        self.base = os.environ.get("AI_VA_BASE")
        if not self.base:
            self.skipTest("set AI_VA_BASE=http://127.0.0.1:8090 for live tests")

    def test_pages(self):
        for path in ("/", "/static/app.css", "/static/js/chat.js", "/api/status"):
            with urllib.request.urlopen(self.base + path, timeout=10) as r:
                self.assertEqual(r.status, 200)

    def test_ws_text_turn(self):
        c = Client(self.base)
        ready = c.wait("ready", 15)
        self.assertIsNotNone(ready, "no ready message")
        self.assertTrue(isinstance(ready.get("history"), list))
        c.conn.send_text(json.dumps({"type": "chat", "text": "Reply with exactly: OK"}))
        turn = c.wait("turn", 60)
        self.assertIsNotNone(turn, "no turn message")
        done = c.wait("done", 180)
        self.assertIsNotNone(done, "no done message")
        text = "".join(m.get("delta", "") for m in c.msgs if m.get("type") == "text")
        self.assertIn("OK", text)
        c.conn.close()

    def test_ws_voice_turn(self):
        wav = Path(os.environ.get("AI_VA_WAV", "/tmp/tts1.wav"))
        if not wav.exists():
            self.skipTest("set AI_VA_WAV to a wav file")
        pcm, _ = voice.wav_pcm(wav.read_bytes())
        c = Client(self.base)
        self.assertIsNotNone(c.wait("ready", 15), "no ready message")
        step = 16000  # 0.5 s chunks
        c.conn.send_text(json.dumps({"type": "vad", "on": True}))
        for i in range(0, len(pcm), step):
            c.conn.send_bytes(pcm[i:i + step])
            time.sleep(0.02)
        c.conn.send_text(json.dumps({"type": "vad", "on": False}))
        user = c.wait("user", 120)
        self.assertIsNotNone(user, "no transcript message")
        done = c.wait("done", 300)
        self.assertIsNotNone(done, "no done message")
        audio = [m for m in c.msgs if m.get("type") == "audio"]
        self.assertGreater(len(audio), 0, "no audio sent")
        for m in audio:
            raw = base64.b64decode(m["data"])
            self.assertEqual(raw[:4], b"RIFF", "audio is not wav")
        c.conn.close()

    def test_interrupt(self):
        c = Client(self.base)
        self.assertIsNotNone(c.wait("ready", 15), "no ready message")
        c.conn.send_text(json.dumps({"type": "chat", "text": "Count from 1 to 100 slowly."}))
        c.wait("text", 120)
        c.conn.send_text(json.dumps({"type": "interrupt"}))
        gone = c.wait("interrupted", 20)
        self.assertIsNotNone(gone, "no interrupted ack")
        c.conn.close()



class RegressionFixes(unittest.TestCase):
    def test_browser_order_windows(self):
        import app
        available = {
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files\Mozilla Firefox\firefox.exe",
            r"C:\Users\u\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe",
        }
        cands = app.find_browser_candidates(
            platform_name="win32",
            which_fn=lambda n: None,
            isfile_fn=lambda p: p in available,
            env={"LOCALAPPDATA": r"C:\Users\u\AppData\Local"},
        )
        self.assertEqual(
            [mode for _, mode in cands],
            ["app", "window", "app", "app"],
        )
        import ntpath
        names = [ntpath.basename(p).lower() for p, _ in cands]
        self.assertEqual(names, ["brave.exe", "firefox.exe", "chrome.exe", "msedge.exe"])

    def test_browser_order_linux(self):
        import app
        bins = {
            "microsoft-edge": "/usr/bin/microsoft-edge",
            "google-chrome": "/usr/bin/google-chrome",
            "firefox": "/usr/bin/firefox",
            "brave-browser": "/usr/bin/brave-browser",
        }
        cands = app.find_browser_candidates(
            platform_name="linux",
            which_fn=lambda n: bins.get(n),
            isfile_fn=lambda p: False,
            env={},
        )
        self.assertEqual(
            cands,
            [
                ("/usr/bin/brave-browser", "app"),
                ("/usr/bin/firefox", "window"),
                ("/usr/bin/google-chrome", "app"),
                ("/usr/bin/microsoft-edge", "app"),
            ],
        )

    def test_auth_headers_local_vs_external(self):
        import llama
        old_srv = llama.SRV
        old_key = config.CFG.data.get("api_key", "")
        old_base = config.CFG.data.get("base_url", "")
        try:
            config.CFG.data["api_key"] = "secret-key"
            config.CFG.data["base_url"] = "   "
            srv = llama.init(config.CFG)
            self.assertFalse(srv.external())
            self.assertNotIn("Authorization", llama.auth_headers())

            config.CFG.data["base_url"] = "http://127.0.0.1:9999"
            srv = llama.init(config.CFG)
            self.assertTrue(srv.external())
            self.assertEqual(llama.auth_headers()["Authorization"], "Bearer secret-key")
        finally:
            llama.SRV = old_srv
            config.CFG.data["api_key"] = old_key
            config.CFG.data["base_url"] = old_base

    def test_busy_llama_port_picks_free_port(self):
        import llama
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            busy_port = busy.getsockname()[1]
            old_port = config.CFG.data.get("llama_port", 8817)
            old_base = config.CFG.data.get("base_url", "")
            try:
                config.CFG.data["llama_port"] = busy_port
                config.CFG.data["base_url"] = ""
                srv = llama.Server(config.CFG)
                orig_find = llama.find_binary
                llama.find_binary = lambda cfg: (None, None)
                try:
                    srv.start()
                finally:
                    llama.find_binary = orig_find
                self.assertNotEqual(srv.port, busy_port)
            finally:
                config.CFG.data["llama_port"] = old_port
                config.CFG.data["base_url"] = old_base

    def test_start_maximized_launch_args(self):
        import app
        self.assertEqual(
            app.browser_launch_args("brave", "app", "http://127.0.0.1:8090", maximized=True),
            ["brave", "--app=http://127.0.0.1:8090", "--start-maximized"],
        )
        self.assertEqual(
            app.browser_launch_args("brave", "app", "http://127.0.0.1:8090", maximized=False,
                                    bounds={"x": 100, "y": 50, "w": 1280, "h": 800}),
            ["brave", "--app=http://127.0.0.1:8090", "--window-size=1280,800", "--window-position=100,50"],
        )
        self.assertEqual(
            app.browser_launch_args("brave", "app", "http://127.0.0.1:8090", maximized=False),
            ["brave", "--app=http://127.0.0.1:8090"],
        )
        self.assertEqual(
            app.browser_launch_args("firefox", "window", "http://127.0.0.1:8090", maximized=True),
            ["firefox", "--new-window", "http://127.0.0.1:8090"],
        )

    def test_doctor_checks_telemetry(self):
        import doctor
        st = doctor.checks()
        self.assertIn("ram", st)
        self.assertIn("total_mb", st["ram"])
        self.assertIn("gpu", st)
        self.assertIn("backend", st["gpu"])
        self.assertIn("subprocess", st)
        self.assertIn("running", st["subprocess"])
        self.assertTrue(config.DEFAULTS["start_maximized"])
        self.assertFalse(config.DEFAULTS["auto_setup"])

    def test_store_starts_fresh_on_open(self):
        import tempfile
        old_dir = config.CHAT_DIR
        old_save = config.CFG.data.get("save_chat", True)
        tmp = Path(tempfile.mkdtemp())
        try:
            config.CHAT_DIR = tmp
            config.CFG.data["save_chat"] = True
            s1 = chat.Store()
            s1.add("user", "old message")
            s2 = chat.Store()
            self.assertEqual(s2.items, [])
            self.assertEqual(len(chat.list_sessions()), 1)
        finally:
            config.CHAT_DIR = old_dir
            config.CFG.data["save_chat"] = old_save

    def test_clean_subprocess_env_strips_llama_api_key(self):
        import llama
        env = {
            "PATH": "/usr/bin",
            "LLAMA_API_KEY": "stray-key",
            "llama_arg_api_key": "stray-key-2",
            "LLAMA_ARG_API_KEY_FILE": "/tmp/keys.txt",
            "LLAMA_API_KEY_FILE": "/tmp/keys2.txt",
            "HOME": "/home/user",
        }
        cleaned = llama.clean_subprocess_env(env)
        self.assertEqual(cleaned, {"PATH": "/usr/bin", "HOME": "/home/user"})

    def test_phonetic_tts_fallback(self):
        cfg_us = {"tts_accent": "auto-us"}
        cfg_gb = {"tts_accent": "auto-gb"}
        self.assertEqual(voice.resolve_tts_lang("en", cfg_us), "en-US")
        self.assertEqual(voice.resolve_tts_lang("en", cfg_gb), "en-GB")
        self.assertEqual(voice.resolve_tts_lang("ms", cfg_us), "id")
        self.assertEqual(voice.resolve_tts_lang("yue", cfg_us), "zh")
        self.assertEqual(voice.resolve_tts_lang("uk", cfg_us), "ru")

    def test_chat_store_edit(self):
        import tempfile
        old_dir = config.CHAT_DIR
        old_save = config.CFG.data.get("save_chat", True)
        tmp = Path(tempfile.mkdtemp())
        try:
            config.CHAT_DIR = tmp
            config.CFG.data["save_chat"] = True
            s = chat.Store()
            s.add("user", "first")
            s.add("assistant", "second")
            self.assertTrue(s.edit(0, "first edited"))
            self.assertEqual(s.items[0]["text"], "first edited")
            reloaded = chat.Store._read(s.path)
            self.assertEqual(reloaded[0]["text"], "first edited")
            self.assertEqual(reloaded[1]["text"], "second")
        finally:
            config.CHAT_DIR = old_dir
            config.CFG.data["save_chat"] = old_save


    def test_llama_optimized_launch_args(self):
        import llama
        old_help = llama.BINARY_HELP.copy()
        fake = Path("/fake/llama-server")
        llama.BINARY_HELP[fake] = (
            "--n-gpu-layers N\n"
            "--flash-attn [on|off]\n"
            "--parallel N\n"
            "--context-shift\n"
            "--cache-type-k TYPE\n"
            "--cache-type-v TYPE\n"
        )
        try:
            args = llama.build_launch_args(fake, "direct", Path("/m.gguf"), Path("/mm.gguf"), 8817,
                                           {"ctx": 8192, "ngl": 99})
            self.assertIn("--n-gpu-layers", args)
            self.assertEqual(args[args.index("--n-gpu-layers") + 1], "99")
            self.assertIn("--flash-attn", args)
            self.assertEqual(args[args.index("--flash-attn") + 1], "on")
            self.assertIn("--parallel", args)
            self.assertEqual(args[args.index("--parallel") + 1], "1")
            self.assertIn("--context-shift", args)
            self.assertEqual(args[args.index("--cache-type-k") + 1], "q8_0")
            self.assertEqual(args[args.index("--cache-type-v") + 1], "q8_0")
        finally:
            llama.BINARY_HELP.clear()
            llama.BINARY_HELP.update(old_help)

    def test_start_maximized_ignores_bounds(self):
        import app
        self.assertEqual(
            app.browser_launch_args("brave", "app", "http://127.0.0.1:8090", maximized=True,
                                    bounds={"x": 100, "y": 50, "w": 1280, "h": 800}),
            ["brave", "--app=http://127.0.0.1:8090", "--start-maximized"],
        )

    def test_normalize_pcm_boosts_quiet_speech(self):
        import array
        quiet = array.array("h", [500, -500, 1000, -1000]).tobytes()
        boosted = voice.normalize_pcm(quiet)
        out = array.array("h")
        out.frombytes(boosted)
        self.assertGreater(max(abs(s) for s in out), 4000)
        silent = array.array("h", [10, -10, 5, -5]).tobytes()
        self.assertEqual(voice.normalize_pcm(silent), silent)

    def test_new_defaults(self):
        self.assertTrue(config.DEFAULTS["wait_for_ai_voice"])
        self.assertFalse(config.DEFAULTS["voice_input"])
        self.assertTrue(config.DEFAULTS["window_maximized"])
        self.assertEqual(config.DEFAULTS["mic_threshold"], 0.25)
        self.assertEqual(config.DEFAULTS["config_profile"], "optimized")

    def test_device_profiles(self):
        profs = config.device_profiles()
        self.assertIn("device", profs)
        self.assertIn("default", profs)
        self.assertIn("optimized", profs)
        self.assertEqual(profs["default"]["ctx"], 4096)
        self.assertEqual(profs["default"]["ngl"], 0)
        self.assertGreaterEqual(profs["optimized"]["ctx"], 4096)

    def test_chat_store_temp_persist_false(self):
        import tempfile
        old_dir = config.CHAT_DIR
        old_save = config.CFG.data.get("save_chat", True)
        tmp = Path(tempfile.mkdtemp())
        try:
            config.CHAT_DIR = tmp
            config.CFG.data["save_chat"] = True
            s = chat.Store()
            s.add("user", "temp message", persist=False)
            s.edit(0, "temp edited", persist=False)
            self.assertEqual(len(list(tmp.glob("*.jsonl"))), 0)
            self.assertEqual(s.items[0]["text"], "temp edited")
        finally:
            config.CHAT_DIR = old_dir
            config.CFG.data["save_chat"] = old_save

    def test_dsp_js_present(self):
        dsp_path = ROOT / "python" / "web" / "js" / "dsp.js"
        self.assertTrue(dsp_path.exists())
        src = dsp_path.read_text(encoding="utf-8")
        self.assertIn("makeBiquadHPF", src)
        self.assertIn("makeSpectralSubtractor", src)
        self.assertIn("makeAdaptiveGate", src)
        self.assertNotIn("//", src)
        self.assertNotIn("/*", src)

    def test_dsp_defaults(self):
        self.assertFalse(config.DEFAULTS["dsp_enabled"])
        self.assertTrue(config.DEFAULTS["dsp_hpf"])
        self.assertTrue(config.DEFAULTS["dsp_spectral"])
        self.assertTrue(config.DEFAULTS["dsp_gate"])

    def test_store_raw_jsonl_edit(self):
        import tempfile
        old_dir = config.CHAT_DIR
        old_save = config.CFG.data.get("save_chat", True)
        tmp = Path(tempfile.mkdtemp())
        try:
            config.CHAT_DIR = tmp
            config.CFG.data["save_chat"] = True
            s = chat.Store()
            s.add("user", "hi")
            raw = s.read_raw()
            self.assertIn('"hi"', raw)
            bad_ok, bad_err = s.save_raw("{not json")
            self.assertFalse(bad_ok)
            self.assertTrue(bad_err)
            ok, err = s.save_raw('{"role":"user","text":"edited"}\n{"role":"assistant","text":"reply"}\n')
            self.assertTrue(ok, err)
            self.assertEqual(len(s.items), 2)
            self.assertEqual(s.items[0]["text"], "edited")
            self.assertEqual(s.items[1]["text"], "reply")
        finally:
            config.CHAT_DIR = old_dir
            config.CFG.data["save_chat"] = old_save

    def test_object_pool_reuse(self):
        pool = chat.ObjectPool(dict, max_size=4)
        a = pool.acquire()
        a["role"] = "user"
        pool.release(a)
        b = pool.acquire()
        self.assertIs(a, b)
        self.assertEqual(b, {})

if __name__ == "__main__":
    unittest.main(verbosity=2)
