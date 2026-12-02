"""Serial port stand-in that runs the real firmware sources on this PC.

Used by the tests and by `webhost.py --sim`, so the web page can be developed
without a printer. Needs g++.
"""
import atexit
import json
import os
import subprocess
import tempfile
import threading
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))
MAIN = os.path.join(os.path.dirname(TOOLS), "main")
_TMP = None
_BIN = {}


def _tmp():
    global _TMP
    if _TMP is None:
        _TMP = tempfile.TemporaryDirectory(prefix="miniprinter-sim-")
        atexit.register(_TMP.cleanup)
    return _TMP


def build(sanitize=False):
    """Compiles the simulator once per process and returns its path."""
    if sanitize in _BIN:
        return _BIN[sanitize]
    out = os.path.join(_tmp().name, "sim-asan" if sanitize else "sim")
    flags = ["-fsanitize=address,undefined"] if sanitize else []
    subprocess.run(["g++", "-std=gnu++17", "-O1", "-w", "-fpermissive"] + flags +
                   ["-I" + os.path.join(TOOLS, "sim"), "-I" + MAIN, "-o", out,
                    os.path.join(TOOLS, "sim", "sim.cpp")] +
                   [os.path.join(MAIN, f + ".cpp") for f in
                    ("gcode", "motion", "temp_control", "state", "pins")], check=True)
    _BIN[sanitize] = out
    if sanitize:
        _BIN[False] = _BIN.get(False, out)
    return out


class SimPort:
    """Looks like serial.Serial; hooks may damage traffic in either direction."""

    def __init__(self, speed=20, fault=None, check_errors=False):
        self.check_errors = check_errors
        self.report_path = os.path.join(_tmp().name, f"report{time.monotonic_ns()}")
        env = dict(os.environ)
        if fault:
            env["SIM_FAULT"] = fault
        self.proc = subprocess.Popen([build(check_errors), str(speed), self.report_path], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE if check_errors else subprocess.DEVNULL, env=env, bufsize=0)
        self.buf = b""
        self.partial = b""
        self.lock = threading.Lock()
        self.tx_hook = lambda d: d
        self.rx_hook = lambda line: line
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            data = os.read(self.proc.stdout.fileno(), 4096)
            if not data:
                return
            self.partial += data
            *lines, self.partial = self.partial.split(b"\n")
            with self.lock:
                for l in lines:
                    self.buf += self.rx_hook(l + b"\n")

    @property
    def in_waiting(self):
        return len(self.buf)

    def read(self, n=1):
        end = time.monotonic() + 0.02
        while not self.buf and time.monotonic() < end:
            time.sleep(0.0005)
        with self.lock:
            out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def write(self, data):
        data = self.tx_hook(data)
        if data:
            self.proc.stdin.write(data)

    def flush(self):
        pass

    def reset_input_buffer(self):
        with self.lock:
            self.buf = b""

    def report(self):
        time.sleep(0.35)
        with open(self.report_path) as f:
            return json.load(f)

    def close(self):
        if self.proc.poll() is not None and not self.check_errors:
            return
        self.proc.kill()
        self.proc.wait()
        self.proc.stdin.close()
        if not self.check_errors:
            return
        err = self.proc.stderr.read().decode()
        self.proc.stderr.close()
        if self.check_errors:
            assert "ERROR: AddressSanitizer" not in err and "runtime error" not in err, err
