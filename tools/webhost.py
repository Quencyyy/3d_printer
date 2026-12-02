#!/usr/bin/env python3
"""Web page for the printer: connect, upload, print, watch the path and temperatures.

  webhost.py                      serve on http://127.0.0.1:8765
  webhost.py --sim                use the simulated firmware instead of a printer
  webhost.py --host 0.0.0.0       also reachable from other computers (view, pause, stop)

The address printed at start contains an access token; every request needs it.
Requests from other computers may only look, pause and stop. Starting a print,
heating and manual commands need someone at this computer, unless
--allow-remote-control is given.
"""
import argparse
import collections
import ipaddress
import json
import os
import queue
import re
import secrets
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import printhost as ph  # noqa: E402
import slicing  # noqa: E402

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
MAX_UPLOAD = 30 * 1024 * 1024
LOCAL_ONLY = {"/api/connect", "/api/disconnect", "/api/upload", "/api/start",
              "/api/resume", "/api/send", "/api/slice"}
ANYONE = {"/api/pause", "/api/abort"}


class Stop(Exception):
    pass


class PrinterService:
    """Owns the serial port. All printer traffic runs on one worker thread."""

    def __init__(self, open_port, size):
        self.open_port = open_port
        self.size = size
        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)
        self.version = 0
        self.tasks = queue.Queue()
        self.port = None
        self.printer = None
        self.job = None
        self.job_name = ""
        self.path_json = b'{"moves":[]}'
        self.state = {
            "connected": False, "port": "", "status": "disconnected", "error": "",
            "temp": None, "target": None, "firmware": "",
            "job": None, "line": 0, "total": 0, "percent": 0.0, "message": "",
            "printing": False, "paused": False, "started": None, "resends": 0,
            "slicing": False,
            "temps": [], "log": [],
        }
        self.temps = collections.deque(maxlen=900)
        self.log = collections.deque(maxlen=200)
        self.pause_requested = False
        self.abort_requested = False
        threading.Thread(target=self._worker, daemon=True).start()

    # ----- state shared with the web handlers -----

    def update(self, **values):
        with self.changed:
            self.state.update(values)
            self.version += 1
            self.changed.notify_all()

    def add_log(self, text):
        with self.changed:
            self.log.append([round(time.time(), 1), text])
            self.version += 1
            self.changed.notify_all()

    def snapshot(self):
        with self.lock:
            out = dict(self.state)
            out["temps"] = list(self.temps)
            out["log"] = list(self.log)
            return self.version, out

    def wait_change(self, version, timeout):
        with self.changed:
            self.changed.wait_for(lambda: self.version != version, timeout)

    # ----- requests -----

    def submit(self, *task):
        self.tasks.put(task)

    def load_job(self, name, text):
        if self.state["printing"]:
            raise ValueError("a print is running")
        job = ph.Job(text, self.size)      # raises GcodeError on problems
        moves = [[m[0]] + list(m[1:7]) + [1 if m[7] else 0] for m in job.moves]
        self.job, self.job_name = job, name
        self.path_json = json.dumps({"moves": moves, "size": self.size}).encode()
        self.update(job={"name": name, "summary": job.summary(), "commands": len(job.commands),
                         "moves": len(moves), "filament": round(job.extruded, 1),
                         "max_temp": job.max_temp, "warnings": job.warnings},
                    line=0, total=len(job.commands), percent=0.0, message="", error="")

    def slice(self, data, name, options, slicer):
        """Slices in the background; the result replaces the loaded file."""
        with self.lock:
            if self.state["slicing"]:
                raise ValueError("already slicing")
            if self.state["printing"]:
                raise ValueError("a print is running")
            self.state["slicing"] = True
        self.update(error="", message="")
        self.add_log(f"slicing {name}")

        def run():
            try:
                gcode, info = slicing.slice_model(data, name, options, self.size, slicer)
                self.load_job(os.path.splitext(name)[0] + ".gcode", gcode)
                with self.lock:
                    self.state["job"]["estimate"] = info.get("estimate", "")
                self.add_log("sliced" + (f", slicer estimate {info['estimate']}" if "estimate" in info else ""))
            except (slicing.SliceError, ph.GcodeError, ValueError) as e:
                self.update(error=f"slicing failed: {e}")
                self.add_log(f"slicing failed: {e}")
            finally:
                self.update(slicing=False)
        threading.Thread(target=run, daemon=True).start()

    def pause(self):
        if self.state["printing"]:
            self.pause_requested = True
            self.update(paused=True)

    def resume(self):
        self.pause_requested = False
        self.update(paused=False)

    def abort(self):
        """Realtime stop, written from the request thread so it never waits in line."""
        self.abort_requested = True
        self.pause_requested = False
        port = self.port
        if port is not None:
            try:
                port.write(b"\x18")
                port.flush()
            except Exception as e:
                self.add_log(f"STOP NOT DELIVERED ({e}): switch the printer off!")
        self.add_log("stop requested")

    # ----- worker thread -----

    def _worker(self):
        while True:
            try:
                task = self.tasks.get(timeout=0.2)
            except queue.Empty:
                task = None
            try:
                if task is None:
                    self._idle()
                elif task[0] == "connect":
                    self._connect(task[1])
                elif task[0] == "disconnect":
                    self._close("disconnected")
                elif task[0] == "send":
                    self._manual(task[1])
                elif task[0] == "start":
                    self._print()
            except Exception as e:
                self.add_log(f"error: {e}")
                if isinstance(e, (OSError, ph.PrinterError)) and "connection lost" in str(e):
                    self._close("connection lost")

    def _poll(self):
        p = self.printer
        if p.temp is not None:
            with self.lock:
                if not self.temps or time.time() - self.temps[-1][0] >= 1:
                    self.temps.append([round(time.time(), 1), p.temp, p.target])
        status = self.state["status"]
        if p.state == "halted":
            status = "halted"
        elif status == "halted" and p.state:
            status = "idle"     # the firmware reports it is running again (M999)
        self.update(temp=p.temp, target=p.target, resends=p.resends, status=status)
        if self.abort_requested:
            raise Stop()

    def _connect(self, name):
        self._close("disconnected")
        self.update(status="connecting", port=name, error="")
        try:
            self.port = self.open_port(name)
            p = ph.Printer(self.port, on_message=self.add_log)
            p.on_poll = self._poll
            self.printer = p
            p.connect()
            fw = p.send("M115")
            self.abort_requested = False
            self.update(connected=True, status="idle", firmware=" ".join(fw))
            self.add_log(f"connected to {name}")
        except Exception as e:
            self._close("disconnected")
            self.update(error=str(e))
            raise

    def _close(self, status):
        if self.port is not None:
            try:
                self.port.close()
            except Exception:
                pass
        self.port = self.printer = None
        self.update(connected=False, status=status, printing=False, paused=False)

    def _idle(self):
        """Reads automatic reports while nothing is running."""
        p = self.printer
        if p is None:
            return
        for line in p._read_lines():
            if line.startswith("!!"):
                self.add_log(line)
            elif line.startswith("start"):
                self.add_log("printer restarted")
                self._close("printer restarted, connect again")
                return
            elif p._status(line) is None and line and not line.startswith("ok"):
                self.add_log(line[5:] if line.startswith("echo:") else line)
        self.abort_requested = False
        self._poll()

    def _require(self):
        if self.printer is None:
            raise ph.PrinterError("not connected")

    def _manual(self, command):
        self._require()
        self.abort_requested = False
        self.add_log("> " + command)
        try:
            for line in self.printer.send(command):
                self.add_log(line)
        except Stop:
            self.add_log("stopped")
        except ph.PrinterError as e:
            self.add_log(f"!! {e}")

    def _print(self):
        self._require()
        job = self.job
        if job is None:
            raise ph.PrinterError("no file loaded")
        p = self.printer
        self.abort_requested = self.pause_requested = False
        total = len(job.commands)
        m73 = sum(c.startswith("@progress") for c in job.commands) > 2
        self.update(printing=True, paused=False, status="printing", started=time.time(),
                    line=0, percent=0.0, error="", message="")
        self.add_log(f"print started: {self.job_name}")
        result = "finished"
        try:
            for i, command in enumerate(job.commands):
                if command.startswith("@"):
                    kind, _, text = command.partition(" ")
                    if kind == "@message":
                        self.update(message=text)
                        self.add_log(text)
                    elif kind == "@progress" and m73:
                        m = re.search(r"P(\d+)", text.upper())
                        if m:
                            self.update(percent=float(m[1]))
                    elif kind == "@pause":
                        self.pause()
                        self.add_log("the file requests a pause")
                else:
                    for line in p.send(command):
                        self.add_log(line)
                self.update(line=i + 1, percent=self.state["percent"] if m73 else 100 * (i + 1) / total)
                while self.pause_requested:
                    p.send("G4 P500")   # keeps the link and the host timeout alive
                if self.abort_requested:
                    raise Stop()
            self.update(percent=100.0)
        except Stop:
            result = "stopped"
        except ph.PrinterError as e:
            result = f"failed: {e}"
            self.update(error=str(e))
        finally:
            # Never leave the heater on, whatever happened
            if result == "finished":
                try:
                    p.send("M104 S0")
                except Exception:
                    result = "finished, heater state unknown"
            else:
                self.abort()
            self.abort_requested = self.pause_requested = False
            self.update(printing=False, paused=False, message="",
                        status="idle" if result == "finished" else "halted")
            self.add_log(f"print {result}")


class Handler(BaseHTTPRequestHandler):
    server_version = "MiniPrinter"
    service = None
    token = ""
    remote_control = False

    def log_message(self, fmt, *args):
        pass

    def _local(self):
        try:
            return ipaddress.ip_address(self.client_address[0]).is_loopback
        except ValueError:
            return False

    def _send(self, code, body=b"", kind="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self, query):
        given = self.headers.get("X-Token") or (query.get("token") or [""])[0]
        return secrets.compare_digest(given.encode(), self.token.encode())

    def do_GET(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path in ("/", "/index.html"):
            with open(os.path.join(WEB, "index.html"), "rb") as f:
                page = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "script-src 'self' 'unsafe-inline'; img-src 'self' data:")
            self.end_headers()
            self.wfile.write(page)
            return
        if not self._authorised(query):
            return self._send(HTTPStatus.FORBIDDEN, {"error": "missing or wrong token"})
        if url.path == "/api/state":
            _, state = self.service.snapshot()
            state["can_control"] = self._local() or self.remote_control
            return self._send(200, state)
        if url.path == "/api/path":
            return self._send(200, self.service.path_json)
        if url.path == "/api/ports":
            try:
                from serial.tools import list_ports
                # Legacy ports without hardware report "n/a"; USB adapters first
                ports = sorted(({"device": p.device, "description": p.description}
                                for p in list_ports.comports() if p.description != "n/a"),
                               key=lambda p: "USB" not in p["device"] and "ACM" not in p["device"])
            except Exception:
                ports = []
            if self.server.sim:
                ports.insert(0, {"device": "sim", "description": "simulated firmware"})
            return self._send(200, ports)
        if url.path == "/api/slice-options":
            return self._send(200, {"available": self.server.slicer is not None,
                                    "types": slicing.MODEL_TYPES,
                                    "choices": slicing.choices_for_page()})
        if url.path == "/api/events":
            return self._events()
        self._send(404, {"error": "not found"})

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        version = -1
        control = self._local() or self.remote_control
        try:
            while True:
                self.service.wait_change(version, 15)
                version, state = self.service.snapshot()
                state["can_control"] = control
                self.wfile.write(b"data: " + json.dumps(state).encode() + b"\n\n")
                self.wfile.flush()
                time.sleep(0.25)    # at most four updates per second
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        url = urlparse(self.path)
        if not self._authorised(parse_qs(url.query)):
            return self._send(HTTPStatus.FORBIDDEN, {"error": "missing or wrong token"})
        if url.path in LOCAL_ONLY and not (self._local() or self.remote_control):
            return self._send(HTTPStatus.FORBIDDEN,
                              {"error": "only allowed at the printer's computer"})
        if url.path not in LOCAL_ONLY | ANYONE:
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD:
            return self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "file too large"})
        body = self.rfile.read(length)
        s = self.service
        try:
            if url.path == "/api/upload":
                name = (parse_qs(url.query).get("name") or ["upload.gcode"])[0][:120]
                s.load_job(name, body.decode("utf-8", "replace"))
                return self._send(200, {"ok": True})
            if url.path == "/api/slice":
                if self.server.slicer is None:
                    raise ValueError("PrusaSlicer is not installed")
                q = parse_qs(url.query)
                name = (q.get("name") or ["model.stl"])[0][:120]
                if os.path.splitext(name.lower())[1] not in slicing.MODEL_TYPES:
                    raise ValueError("supported model files: " + ", ".join(slicing.MODEL_TYPES))
                options = {k: q[k][0] for k in slicing.DEFAULTS if k in q}
                options["fit"] = (q.get("fit") or ["0"])[0] == "1"
                slicing.settings(options)      # reject unknown choices now
                s.slice(body, name, options, self.server.slicer)
                return self._send(202, {"ok": True})
            data = json.loads(body or b"{}")
            if url.path == "/api/connect":
                s.submit("connect", str(data.get("port", "")))
            elif url.path == "/api/disconnect":
                s.abort()
                s.submit("disconnect")
            elif url.path == "/api/start":
                if s.state["printing"]:
                    raise ValueError("already printing")
                s.submit("start")
            elif url.path == "/api/pause":
                s.pause()
            elif url.path == "/api/resume":
                s.resume()
            elif url.path == "/api/abort":
                s.abort()
            elif url.path == "/api/send":
                command = str(data.get("command", "")).strip().upper()
                if not command or len(command) > 50 or not re.fullmatch(r"[A-Z0-9 .\-]+", command):
                    raise ValueError("invalid command")
                if s.state["printing"]:
                    raise ValueError("a print is running")
                s.submit("send", command)
            return self._send(200, {"ok": True})
        except (ValueError, ph.GcodeError, slicing.SliceError) as e:
            return self._send(HTTPStatus.BAD_REQUEST, {"error": str(e)})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    sim = False
    slicer = None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--sim", action="store_true", help="offer a simulated printer")
    ap.add_argument("--sim-speed", type=float, default=1.0, help="virtual seconds per second")
    ap.add_argument("--size", nargs=3, type=float, default=(40, 40, 40), metavar=("X", "Y", "Z"))
    ap.add_argument("--token", default=os.environ.get("PRINTER_TOKEN"),
                    help="access token (default: random, or $PRINTER_TOKEN)")
    ap.add_argument("--allow-remote-control", action="store_true",
                    help="let other computers start prints and heat (not recommended)")
    args = ap.parse_args(argv)

    def open_port(name):
        if name == "sim":
            if not args.sim:
                raise ph.PrinterError("start with --sim to use the simulator")
            import simport
            return simport.SimPort(args.sim_speed)
        return ph.open_port(name)

    Handler.service = PrinterService(open_port, tuple(args.size))
    Handler.token = args.token or secrets.token_urlsafe(16)
    Handler.remote_control = args.allow_remote_control
    try:
        server = Server((args.host, args.port), Handler)
    except OSError as e:
        print(f"error: cannot listen on port {args.port} ({e.strerror}); try --port 8766",
              file=sys.stderr)
        return 2
    server.sim = args.sim
    server.slicer = slicing.find_slicer()
    print("slicer: " + (" ".join(server.slicer) if server.slicer else "not found, G-code upload only"),
          flush=True)
    shown = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    print(f"open http://{shown}:{server.server_address[1]}/?token={Handler.token}", flush=True)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("reachable from other computers: they can watch, pause and stop"
              + (" and also start prints" if args.allow_remote_control else ""), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        Handler.service.abort()
        time.sleep(0.3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
