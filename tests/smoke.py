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



    def test_jsonl_saves_raw_text_alongside_cleaned(self):
        import json
        import tempfile
        old_dir = config.CHAT_DIR
        old_save = config.CFG.data.get("save_chat", True)
        with tempfile.TemporaryDirectory() as td:
            try:
                config.CHAT_DIR = Path(td)
                config.CFG.data["save_chat"] = True
                s = chat.Store()
                raw_u = "language English<asr_text>Hello world</asr_text>"
                clean_u = voice.clean_transcript(raw_u)
                s.add("user", clean_u, raw=raw_u)
                s.add("assistant", "Hi there!", raw="Hi there!")
                lines = [json.loads(line) for line in s.read_raw().splitlines() if line.strip()]
                self.assertEqual(len(lines), 2)
                self.assertEqual(lines[0]["text"], "Hello world")
                self.assertEqual(lines[0]["raw"], raw_u)
                self.assertEqual(lines[1]["text"], "Hi there!")
                self.assertNotIn("raw", lines[1])
                msgs = s.messages()
                self.assertEqual(msgs[1]["content"], "Hello world")
                self.assertNotIn("raw", msgs[1])
            finally:
                config.CHAT_DIR = old_dir
                config.CFG.data["save_chat"] = old_save



    def test_delete_single_session_file(self):
        import tempfile
        old_dir = config.CHAT_DIR
        old_save = config.CFG.data.get("save_chat", True)
        with tempfile.TemporaryDirectory() as td:
            try:
                config.CHAT_DIR = Path(td)
                config.CFG.data["save_chat"] = True
                s = chat.Store()
                s.add("user", "hello")
                sid = s.sid
                self.assertTrue((Path(td) / (sid + ".jsonl")).is_file())
                self.assertTrue(chat.delete_session(sid))
                self.assertFalse((Path(td) / (sid + ".jsonl")).is_file())
                self.assertFalse(chat.delete_session(sid))
            finally:
                config.CHAT_DIR = old_dir
                config.CFG.data["save_chat"] = old_save

    def test_store_persists_lang_and_tps_stats(self):
        import tempfile
        old_dir = config.CHAT_DIR
        old_save = config.CFG.data.get("save_chat", True)
        with tempfile.TemporaryDirectory() as td:
            try:
                config.CHAT_DIR = Path(td)
                config.CFG.data["save_chat"] = True
                s = chat.Store()
                s.add("user", "hello", lang="en")
                s.add("assistant", "hi there", lang="en", tps=123.4, partial=True)
                sid = s.sid
                s2 = chat.Store()
                self.assertTrue(s2.open_session(sid))
                self.assertEqual(s2.items[0].get("lang"), "en")
                self.assertEqual(s2.items[1].get("lang"), "en")
                self.assertAlmostEqual(s2.items[1].get("tps"), 123.4, places=1)
                self.assertTrue(s2.items[1].get("partial"))
            finally:
                config.CHAT_DIR = old_dir
                config.CFG.data["save_chat"] = old_save

    def test_prepare_tts_text_strips_punctuation_artifacts(self):
        self.assertEqual(voice.prepare_tts_text("Hello!!!"), "Hello!")
        self.assertEqual(voice.prepare_tts_text("Really?!"), "Really?")
        self.assertEqual(voice.prepare_tts_text("Wait... okay , fine ."), "Wait. okay, fine.")
        self.assertEqual(voice.prepare_tts_text("**Bold** and `code` — nice,"), "Bold and code, nice")
        self.assertEqual(voice.prepare_tts_text(".,!?"), "")
        self.assertEqual(voice.prepare_tts_text("language English<asr_text>Hi!</asr_text>"), "Hi!")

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



class ModularModelsAndHygiene(unittest.TestCase):
    def test_doc_and_script_line_limits(self):
        root = Path(__file__).resolve().parent.parent
        for name in ("AGENTS.md", "README.md"):
            lines = (root / name).read_text(encoding="utf-8").splitlines()
            self.assertLess(len(lines), 100, f"{name} has {len(lines)} lines (must be < 100)")
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if any(part in {".git", "user_data", "bin", "dist", "__pycache__"} for part in rel.parts):
                continue
            if path.suffix in {".py", ".js", ".css", ".html", ".sh", ".bat"}:
                count = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
                self.assertLess(count, 1000, f"{rel} has {count} lines (must be < 1000)")

    def test_models_recursive_scan_and_classify(self):
        import models
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "stt" / "qwen3-asr-0.6b").mkdir(parents=True)
            (root / "stt" / "qwen3-asr-0.6b" / "Qwen3-ASR-0.6B-Q8_0.gguf").write_bytes(b"a")
            (root / "stt" / "qwen3-asr-0.6b" / "mmproj-Qwen3-ASR-0.6B-Q8_0.gguf").write_bytes(b"b")
            (root / "llm").mkdir(parents=True)
            (root / "llm" / "Qwen3-0.6B-Q8_0.gguf").write_bytes(b"c")
            (root / "omni").mkdir(parents=True)
            (root / "omni" / "Haru-4B-Q4_K_M.gguf").write_bytes(b"d")
            (root / "tts").mkdir(parents=True)
            (root / "tts" / "Chotu-TTS-v0.3-Q4_K_M.gguf").write_bytes(b"e")
            orig = config.MODELS_DIR
            try:
                config.MODELS_DIR = root
                res = models.scan_models(None, extra_dirs=[])
            finally:
                config.MODELS_DIR = orig
            by_name = {e["filename"]: e for e in res["items"]}
            self.assertEqual(by_name["Qwen3-ASR-0.6B-Q8_0.gguf"]["role"], "stt")
            self.assertTrue(by_name["Qwen3-ASR-0.6B-Q8_0.gguf"]["mmproj"].endswith("mmproj-Qwen3-ASR-0.6B-Q8_0.gguf"))
            self.assertEqual(by_name["Qwen3-0.6B-Q8_0.gguf"]["role"], "llm")
            self.assertEqual(by_name["Haru-4B-Q4_K_M.gguf"]["role"], "a2a")
            self.assertEqual(by_name["Haru-4B-Q4_K_M.gguf"]["default_sample_rate"], 24000)
            self.assertEqual(by_name["Chotu-TTS-v0.3-Q4_K_M.gguf"]["role"], "tts")

    def test_audio_input_mode_default(self):
        self.assertEqual(config.DEFAULTS.get("audio_input_mode"), "16khz_mono")
        self.assertEqual(config.DEFAULTS.get("sample_rate"), 16000)
        self.assertEqual(config.DEFAULTS.get("audio_channels"), 1)

    def test_model_specific_settings_roundtrip(self):
        import models
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            orig_file = config.ENV_FILE
            orig_user = config.USER
            try:
                config.USER = Path(td)
                config.ENV_FILE = Path(td) / "settings.json"
                cfg = config.Config()
                models.set_model_settings(cfg, "/tmp/Qwen3-0.6B-Q8_0.gguf", {"temperature": 0.2, "ctx": 8192})
                got = models.get_model_settings(cfg, "/other/Qwen3-0.6B-Q8_0.gguf")
                self.assertEqual(got.get("temperature"), 0.2)
                self.assertEqual(got.get("ctx"), 8192)
            finally:
                config.ENV_FILE = orig_file
                config.USER = orig_user

    def test_haru_detection_and_viz_markers(self):
        import llama
        self.assertTrue(llama.is_haru_model("Haru-4B-Q4_K_M.gguf"))
        self.assertFalse(llama.is_haru_model("Qwen3-0.6B-Q8_0.gguf"))
        vjs = (Path(__file__).resolve().parent.parent / "python" / "web" / "js" / "voice.js").read_text(encoding="utf-8")
        self.assertIn("rgba(130,130,140,", vjs)
        self.assertIn("passed", vjs)



    def test_mmproj_never_mismatches_different_model(self):
        import llama
        import models
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lfm = root / "LFM3-Omni-2B-Q4_K_M.gguf"
            qwen_mm = root / "mmproj-Qwen3-ASR-0.6B-Q8_0.gguf"
            lfm.write_bytes(b"a")
            qwen_mm.write_bytes(b"b")
            orig = config.MODELS_DIR
            try:
                config.MODELS_DIR = root
                self.assertFalse(models.mmproj_matches_model(qwen_mm, lfm))
                self.assertIsNone(llama.find_mmproj({}, lfm))
            finally:
                config.MODELS_DIR = orig

    def test_auto_organize_flat_models_and_remap(self):
        import llama
        import models
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "models"
            root.mkdir()
            lfm = root / "LFM3-Omni-2B-Q4_K_M.gguf"
            lfm_mm = root / "mmproj-LFM3-Omni-2B-Q8_0.gguf"
            qwen_asr = root / "Qwen3-ASR-0.6B-Q8_0.gguf"
            qwen_mm = root / "mmproj-Qwen3-ASR-0.6B-Q8_0.gguf"
            qwen_llm = root / "Qwen3-0.6B-Q8_0.gguf"
            for f in (lfm, lfm_mm, qwen_asr, qwen_mm, qwen_llm):
                f.write_bytes(b"x")
            orig_models = config.MODELS_DIR
            orig_env = config.ENV_FILE
            orig_user = config.USER
            try:
                config.MODELS_DIR = root
                config.USER = Path(td)
                config.ENV_FILE = Path(td) / "settings.json"
                cfg = config.Config()
                cfg.save({"model": str(lfm), "mmproj": str(qwen_mm)})
                moved = models.auto_organize_models(cfg)
                self.assertEqual(len(moved), 5)
                new_lfm = root / "omni" / "lfm3-omni-2b" / "LFM3-Omni-2B-Q4_K_M.gguf"
                new_lfm_mm = root / "omni" / "lfm3-omni-2b" / "mmproj-LFM3-Omni-2B-Q8_0.gguf"
                new_asr = root / "stt" / "qwen3-asr-0.6b" / "Qwen3-ASR-0.6B-Q8_0.gguf"
                new_asr_mm = root / "stt" / "qwen3-asr-0.6b" / "mmproj-Qwen3-ASR-0.6B-Q8_0.gguf"
                new_llm = root / "llm" / "qwen3-0.6b" / "Qwen3-0.6B-Q8_0.gguf"
                for nf in (new_lfm, new_lfm_mm, new_asr, new_asr_mm, new_llm):
                    self.assertTrue(nf.is_file(), f"missing {nf}")
                self.assertEqual(Path(cfg.get("model")), new_lfm)
                self.assertEqual(llama.find_mmproj(cfg, new_lfm), new_lfm_mm)
                self.assertEqual(llama.find_mmproj(cfg, new_asr), new_asr_mm)
            finally:
                config.MODELS_DIR = orig_models
                config.ENV_FILE = orig_env
                config.USER = orig_user



    def test_qwen3_defaults_and_mmproj_requirement(self):
        import models
        import tempfile
        self.assertFalse(models.model_needs_mmproj("Qwen3-0.6B-Q8_0.gguf"))
        self.assertTrue(models.model_needs_mmproj("LFM3-Omni-2B-Q4_K_M.gguf"))
        self.assertTrue(models.model_needs_mmproj("Qwen3-ASR-0.6B-Q8_0.gguf"))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "models"
            (root / "omni" / "lfm3-omni-2b").mkdir(parents=True)
            (root / "omni" / "lfm3-omni-2b" / "LFM3-Omni-2B-Q4_K_M.gguf").write_bytes(b"a")
            (root / "llm" / "qwen3-0.6b").mkdir(parents=True)
            (root / "llm" / "qwen3-0.6b" / "Qwen3-0.6B-Q8_0.gguf").write_bytes(b"b")
            (root / "stt" / "qwen3-asr-0.6b").mkdir(parents=True)
            (root / "stt" / "qwen3-asr-0.6b" / "Qwen3-ASR-0.6B-Q8_0.gguf").write_bytes(b"c")
            (root / "stt" / "qwen3-asr-0.6b" / "mmproj-Qwen3-ASR-0.6B-Q8_0.gguf").write_bytes(b"d")
            orig_m, orig_e, orig_u = config.MODELS_DIR, config.ENV_FILE, config.USER
            try:
                config.MODELS_DIR = root
                config.USER = Path(td)
                config.ENV_FILE = Path(td) / "settings.json"
                cfg = config.Config()
                patch = models.auto_select_defaults(cfg)
                self.assertTrue(patch["llm_model"].endswith("Qwen3-0.6B-Q8_0.gguf"))
                self.assertTrue(patch["asr_model"].endswith("Qwen3-ASR-0.6B-Q8_0.gguf"))
                self.assertTrue(patch["asr_mmproj"].endswith("mmproj-Qwen3-ASR-0.6B-Q8_0.gguf"))
                self.assertEqual(patch["asr_engine"], "qwen3_asr")
            finally:
                config.MODELS_DIR, config.ENV_FILE, config.USER = orig_m, orig_e, orig_u



    def test_kokoro_onnx_organize_and_dual_server(self):
        import kokoro
        import llama
        import models
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "models"
            root.mkdir()
            onnx = root / "kokoro-v1.0.onnx"
            voices = root / "voices-v1.0.bin"
            onnx.write_bytes(b"o")
            voices.write_bytes(b"v")
            orig_m, orig_e, orig_u = config.MODELS_DIR, config.ENV_FILE, config.USER
            try:
                config.MODELS_DIR = root
                config.USER = Path(td)
                config.ENV_FILE = Path(td) / "settings.json"
                cfg = config.Config()
                moved = models.auto_organize_models(cfg)
                self.assertEqual(len(moved), 2)
                patch = models.auto_select_defaults(cfg)
                self.assertEqual(patch.get("tts_engine"), "kokoro")
                self.assertTrue(patch.get("tts_model", "").endswith("kokoro-v1.0.onnx"))
                mp, vp = kokoro.find_kokoro_files(cfg)
                self.assertIsNotNone(mp)
                self.assertIsNotNone(vp)
                self.assertEqual(vp.name, "voices-v1.0.bin")
                llama.init(cfg)
                self.assertNotEqual(llama.get().port, llama.get_asr().port)
                self.assertEqual(llama.get_asr().role, "asr")
            finally:
                config.MODELS_DIR, config.ENV_FILE, config.USER = orig_m, orig_e, orig_u



    def test_clean_transcript_qwen3_asr_tags(self):
        self.assertEqual(
            voice.clean_transcript("language Portuguese<asr_text>o testando três"),
            "o testando três",
        )
        self.assertEqual(
            voice.clean_transcript("language Chinese<asr_text>嗯，这是其中一个未来。"),
            "嗯，这是其中一个未来。",
        )
        self.assertEqual(
            voice.clean_transcript("language English<asr_text>Can you hear me?</asr_text>"),
            "Can you hear me?",
        )



    def test_hot_swap_unload_helpers(self):
        import kokoro
        import llama
        kokoro._INSTANCE = object()
        kokoro._LOADED_PAIR = ("a", "b")
        self.assertTrue(kokoro.is_loaded())
        kokoro.unload()
        self.assertFalse(kokoro.is_loaded())
        self.assertEqual(kokoro._LOADED_PAIR, (None, None))
        class FakeCfg:
            def __init__(self, d): self.d = d
            def get(self, k): return self.d.get(k)
        llama.init(FakeCfg({"llama_port": 8817, "asr_port": 8818, "asr_engine": "lfm3"}))
        stopped = []
        llama.get_asr().stop = lambda: stopped.append(True)
        llama.stop_unused_asr(FakeCfg({"asr_engine": "lfm3", "asr_url": ""}))
        self.assertEqual(stopped, [True])



    def test_kokoro_runtime_install_hook_present(self):
        import doctor
        import kokoro
        self.assertTrue(callable(kokoro.runtime_available))
        self.assertTrue(callable(doctor.start_kokoro_install))
        self.assertIn("kokoro", doctor.progress())
        setup_js = (Path(__file__).resolve().parent.parent / "python" / "web" / "js" / "setup.js").read_text(encoding="utf-8")
        self.assertIn("/api/install/kokoro", setup_js)
        self.assertIn("Install kokoro-onnx", setup_js)



    def test_dual_server_distinct_pid_files(self):
        import llama
        class FakeCfg:
            def __init__(self, d): self.d = d
            def get(self, k): return self.d.get(k)
        llama.init(FakeCfg({"llama_port": 8817, "asr_port": 8818, "asr_engine": "qwen3_asr"}))
        self.assertNotEqual(llama.get().pid_file, llama.get_asr().pid_file)
        self.assertTrue(llama.get().pid_file.name.endswith("llama-llm.pid"))
        self.assertTrue(llama.get_asr().pid_file.name.endswith("llama-asr.pid"))



    def test_cross_model_text_cleanup_for_tts(self):
        self.assertEqual(
            voice.clean_model_text("<|im_start|>assistant\n<think>hmm</think>Hello world!<|im_end|>"),
            "Hello world!",
        )
        self.assertEqual(
            voice.clean_model_text("language English<asr_text>Hi there</s>"),
            "Hi there",
        )
        self.assertEqual(
            voice.clean_model_text("[INST] Assistant: Testing audio. [/INST]"),
            "Testing audio.",
        )



    def test_edit_full_swap_and_tts_proc_ui(self):
        root = Path(__file__).resolve().parent.parent
        chat_js = (root / "python" / "web" / "js" / "chat.js").read_text(encoding="utf-8")
        css = (root / "python" / "web" / "app.css").read_text(encoding="utf-8")
        self.assertIn("tts_state", chat_js)
        self.assertIn("Processing audio for TTS...", chat_js)
        self.assertIn('thread.classList.add("hidden")', chat_js)
        self.assertIn(".tts-proc", css)


if __name__ == "__main__":
    unittest.main(verbosity=2)
