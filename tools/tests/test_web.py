"""Web server tests against the simulated firmware."""
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import simport  # noqa: E402
import slicing  # noqa: E402
import webhost  # noqa: E402
from test_host import CUBE, EXPECT  # noqa: E402

TOKEN = "test-token"


class Web(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        simport.build()
        cls.ports = []

        def open_port(name):
            port = simport.SimPort(40)
            cls.ports.append(port)
            return port
        webhost.Handler.service = webhost.PrinterService(open_port, (40, 40, 40))
        webhost.Handler.token = TOKEN
        webhost.Handler.remote_control = False
        cls.server = webhost.Server(("127.0.0.1", 0), webhost.Handler)
        cls.server.sim = True
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        for p in cls.ports:
            p.close()

    def call(self, path, body=None, token=TOKEN, raw=False):
        data = None if body is None else (body if raw else json.dumps(body).encode())
        req = urllib.request.Request(self.base + path, data=data, headers={"X-Token": token})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def state(self):
        return self.call("/api/state")[1]

    def wait(self, check, timeout=60):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            s = self.state()
            if check(s):
                return s
            time.sleep(0.1)
        self.fail(f"timeout, state: { {k: s[k] for k in ('status', 'line', 'printing', 'error')} }")

    def connect(self):
        if not self.state()["connected"]:
            self.assertEqual(self.call("/api/connect", {"port": "sim"})[0], 200)
            self.wait(lambda s: s["connected"])
        self.call("/api/send", {"command": "M999"})
        self.wait(lambda s: s["status"] == "idle" and not s["printing"])

    def test_page_and_token(self):
        with urllib.request.urlopen(self.base + "/") as r:
            page = r.read().decode()
            self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        self.assertIn("緊急停止", page)
        for path in ("/api/state", "/api/path", "/api/ports"):
            self.assertEqual(self.call(path, token="wrong")[0], 403, path)
        self.assertEqual(self.call("/api/abort", {}, token="")[0], 403)
        self.assertEqual(self.call("/api/nothing", {})[0], 404)

    def test_remote_clients_can_only_watch_pause_and_stop(self):
        local = webhost.Handler._local
        webhost.Handler._local = lambda self: False
        try:
            for path in ("/api/connect", "/api/start", "/api/send", "/api/upload", "/api/resume",
                         "/api/disconnect", "/api/slice"):
                self.assertEqual(self.call(path, {})[0], 403, path)
            for path in ("/api/pause", "/api/abort"):
                self.assertEqual(self.call(path, {})[0], 200, path)
            self.assertFalse(self.state()["can_control"])
        finally:
            webhost.Handler._local = local

    def test_rejects_bad_input(self):
        self.assertEqual(self.call("/api/upload?name=a.gcode", b"G28\nG1 X99", raw=True)[0], 400)
        self.assertEqual(self.call("/api/send", {"command": "G1 X1\nG1 X2"})[0], 400)
        self.assertEqual(self.call("/api/send", {"command": ""})[0], 400)

    def test_print_pause_and_finish(self):
        self.connect()
        code, _ = self.call("/api/upload?name=cube.gcode", CUBE.encode(), raw=True)
        self.assertEqual(code, 200)
        path = self.call("/api/path")[1]
        self.assertEqual(len([m for m in path["moves"] if m[7]]), 60)
        self.call("/api/start", {})
        self.wait(lambda s: s["printing"] and s["line"] > 12)
        self.call("/api/pause", {})
        s = self.wait(lambda s: s["paused"])
        time.sleep(1.5)
        held = self.state()["line"]
        self.assertLessEqual(held - s["line"], 1)
        self.call("/api/resume", {})
        s = self.wait(lambda s: not s["printing"], 120)
        self.assertEqual(s["status"], "idle")
        self.assertEqual(s["percent"], 100.0)
        self.assertEqual(self.ports[-1].report()["pos"], EXPECT)
        self.assertEqual(self.ports[-1].report()["set"], 0.0)
        self.wait(lambda s: s["target"] == 0.0, 5)     # shown after the next report
        self.assertTrue(any("print finished" in m for _, m in s["log"]))
        self.assertTrue(s["temps"])

    def test_stop_during_heating(self):
        self.connect()
        self.call("/api/upload?name=cube.gcode", CUBE.encode(), raw=True)
        self.call("/api/start", {})
        self.wait(lambda s: s["printing"] and (s["target"] or 0) > 0)
        t = time.monotonic()
        self.call("/api/abort", {})
        s = self.wait(lambda s: not s["printing"], 5)
        self.assertLess(time.monotonic() - t, 3)
        self.assertEqual(s["status"], "halted")
        r = self.ports[-1].report()
        self.assertEqual((r["pwm"], r["halted"]), (0, 1))

    def slice(self, query, data=b"solid x\nendsolid x\n"):
        code, body = self.call("/api/slice?" + query, data, raw=True)
        if code != 202:
            return code, body
        s = self.wait(lambda s: not s["slicing"], 200)
        return code, s

    def test_slice_with_fake_slicer(self):
        fake = os.path.join(simport._tmp().name, "fake_slicer.py")
        log = fake + ".args"
        with open(fake, "w") as f:
            f.write("import sys,shutil\n"
                    f"open({log!r},'w').write('\\n'.join(sys.argv[1:]))\n"
                    "out=sys.argv[sys.argv.index('--output')+1]\n"
                    "ini=open(sys.argv[sys.argv.index('--load',sys.argv.index('--load')+1)+1]).read()\n"
                    f"open(out,'w').write({CUBE!r}+';'+ini.replace(chr(10),' ')+chr(10)+"
                    "'; estimated printing time (normal mode) = 1m 2s\\n')\n")
        self.server.slicer = [sys.executable, fake]
        try:
            code, s = self.slice("name=cube.stl&quality=fine&strength=strong&material=petg&support=on&fit=1")
            self.assertEqual(code, 202)
            self.assertEqual(s["error"], "")
            self.assertEqual(s["job"]["name"], "cube.gcode")
            self.assertEqual(s["job"]["estimate"], "1m 2s")
            self.assertEqual(s["job"]["moves"], len(self.call("/api/path")[1]["moves"]))
            args = open(log).read().split("\n")
            self.assertIn("--scale-to-fit", args)
            self.assertEqual(args[args.index("--center") + 1], "20,20")
            self.assertTrue(args[-1].endswith("model.stl"))
            for bad in ("name=a.exe", "name=a.stl&quality=ultra", "name=a.stl&support=maybe"):
                self.assertEqual(self.call("/api/slice?" + bad, b"x", raw=True)[0], 400, bad)
            # the slicer failing must leave a readable error
            self.server.slicer = [sys.executable, "-c", "import sys; print('error: object outside'); sys.exit(1)"]
            code, s = self.slice("name=b.stl")
            self.assertIn("outside", s["error"])
        finally:
            self.server.slicer = None
        self.assertEqual(os.listdir(os.path.expanduser("~/.cache/miniprinter")), [])

    @unittest.skipUnless(slicing.find_slicer(), "PrusaSlicer not installed")
    def test_slice_with_prusaslicer(self):
        import struct
        s, faces = 12.0, [(0,1,3),(0,3,2),(4,6,7),(4,7,5),(0,4,5),(0,5,1),(2,3,7),(2,7,6),(0,2,6),(0,6,4),(1,5,7),(1,7,3)]
        v = [(x, y, z) for x in (0, s) for y in (0, s) for z in (0, s)]
        def normal(a, b, c):    # PrusaSlicer rejects files whose normals are all zero
            u = [v[b][i] - v[a][i] for i in range(3)]
            w = [v[c][i] - v[a][i] for i in range(3)]
            return (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
        stl = b"cube".ljust(80) + struct.pack("<I", len(faces)) + b"".join(
            struct.pack("<12fH", *normal(a, b, c), *v[a], *v[b], *v[c], 0) for a, b, c in faces)
        self.server.slicer = slicing.find_slicer()
        try:
            code, st = self.slice("name=c.stl&quality=fast", stl)
            self.assertEqual(st["error"], "")
            self.assertGreater(st["job"]["moves"], 500)
            big = stl.replace(struct.pack("<f", s), struct.pack("<f", 80.0))
            code, st = self.slice("name=big.stl", big)
            self.assertIn("outside", st["error"])
            code, st = self.slice("name=big.stl&fit=1", big)
            self.assertEqual(st["error"], "")
        finally:
            self.server.slicer = None

    def test_status_recovers_after_m999(self):
        self.connect()
        self.call("/api/abort", {})
        self.wait(lambda s: s["status"] == "halted", 5)
        self.call("/api/send", {"command": "M999"})
        self.wait(lambda s: s["status"] == "idle", 5)

    def test_events_stream(self):
        req = urllib.request.Request(self.base + "/api/events?token=" + TOKEN)
        with urllib.request.urlopen(req, timeout=10) as r:
            line = r.readline()
        self.assertTrue(line.startswith(b"data: {"))


if __name__ == "__main__":
    unittest.main()
