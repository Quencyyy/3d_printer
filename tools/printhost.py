#!/usr/bin/env python3
"""Command line print host for this firmware. Protocol: see PROTOCOL.md.

  printhost.py ports
  printhost.py check part.gcode
  printhost.py send  -p /dev/ttyUSB0 G28 M114
  printhost.py print -p /dev/ttyUSB0 part.gcode --log temps.csv

While printing type p (pause), r (resume) or q (abort) and press Enter.
Ctrl-C aborts at once: heater off and motion stopped.
"""
import argparse
import re
import select
import sys
import time

MAX_LINE = 62           # the AVR receive buffer holds 63 bytes
# Slicer commands with no hardware or feature behind them here: safe to leave out
DROP = {"G21", "G29", "G80", "M17", "M106", "M107", "M115", "M140", "M190", "M201", "M203",
        "M204", "M205", "M413", "M486", "M572", "M593", "M862", "M900"}
# Accepted by the firmware while halted
HALT_OK = {"M84", "M105", "M110", "M114", "M115", "M155", "M999"}
# Handled by this program instead of the firmware
HOST = {"M1", "M73", "M117", "M118", "M600", "M601"}
HINTS = {"G2": "turn off arc fitting in the slicer", "G3": "turn off arc fitting in the slicer",
         "G10": "turn off firmware retraction in the slicer",
         "G11": "turn off firmware retraction in the slicer", "G20": "slice in millimetres"}
KEEP = {"G0", "G1", "G4", "G28", "G90", "G91", "G92", "M0", "M82", "M83", "M84", "M92",
        "M104", "M105", "M109", "M114", "M220", "M221", "M290", "M301", "M400", "M503"}
WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))?")


class GcodeError(Exception):
    pass


class PrinterError(Exception):
    pass


def fmt(value, digits):
    text = f"{value:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


class Job:
    """A G-code file reduced to what the firmware supports, checked before sending."""

    def __init__(self, text, size=(40.0, 40.0, 40.0)):
        self.size = dict(zip("XYZ", size))
        self.commands = []
        self.dropped = {}
        self.warnings = []
        self.extruded = 0.0
        self.max_temp = 0.0
        self.low = {a: None for a in "XYZ"}
        self.high = {a: None for a in "XYZ"}
        self._abs = True
        self._abs_e = True
        self._pos = dict.fromkeys("XYZE", 0.0)      # logical
        self._offset = dict.fromkeys("XYZ", 0.0)    # machine = logical + offset
        self._homed = set()
        # (command index, x0, y0, z0, x1, y1, z1, extrudes) in machine coordinates
        self.moves = []
        for number, raw in enumerate(text.splitlines(), 1):
            try:
                self._line(raw)
            except GcodeError as e:
                raise GcodeError(f"line {number}: {e}: {raw.strip()}") from None
        if self.max_temp == 0:
            self._warn("no heating command (M104/M109) found")

    def _warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)

    def _line(self, raw):
        line = re.sub(r"\([^)]*\)", "", raw.split(";", 1)[0]).strip().upper()
        if not line:
            return
        first = re.match(r"([A-Z])\s*(\d+)(?:\.\d+)?", line)
        cmd = first[1] + str(int(first[2])) if first else ""
        if cmd in HOST:
            # '@' commands are executed by print_job(), never sent
            text = raw.split(";", 1)[0].strip()[first.end():].strip()
            kind = {"M73": "progress", "M117": "message", "M118": "message"}.get(cmd, "pause")
            self.commands.append(f"@{kind} {text}".strip())
            return
        if cmd in DROP or cmd == "T0":
            self.dropped[cmd] = self.dropped.get(cmd, 0) + 1
            return
        if cmd.startswith("T"):
            raise GcodeError("only one extruder is available")
        words = WORD.findall(line)
        if not cmd or "".join(w[0] + w[1] for w in words) != re.sub(r"\s+", "", line):
            raise GcodeError("cannot parse")
        if "." in first[0] and cmd[0] == "G":
            raise GcodeError("unsupported motion command")
        if cmd not in KEEP:
            if cmd[0] == "G":
                hint = HINTS.get(cmd)
                raise GcodeError("unsupported motion command" + (f" ({hint})" if hint else ""))
            self.dropped[cmd] = self.dropped.get(cmd, 0) + 1
            self._warn(f"unknown {cmd} skipped")
            return
        args = {}
        for key, value in words[1:]:
            if key in args:
                raise GcodeError(f"duplicate {key}")
            args[key] = float(value) if value else None
        if cmd == "G0" and "E" in args:
            cmd = "G1"      # the firmware's G0 does not extrude
        self._apply(cmd, args)
        out = cmd + "".join(" " + k + ("" if v is None else fmt(v, 5 if k == "E" else 4))
                            for k, v in args.items())
        self.commands.append(out)

    def _apply(self, cmd, args):
        if cmd in ("G0", "G1"):
            if any(v is None for v in args.values()):
                raise GcodeError("missing value")
            if args.get("F", 1) <= 0:
                raise GcodeError("feedrate must be positive")
            start = self._machine()
            for axis in "XYZ":
                if axis in args:
                    self._pos[axis] = args[axis] + (0 if self._abs else self._pos[axis])
                    self._bounds(axis)
            if "E" in args:
                delta = args["E"] - (self._pos["E"] if self._abs_e else 0)
                self._pos["E"] += delta
                self.extruded += delta
            end = self._machine()
            if end != start:
                self.moves.append((len(self.commands),) + start + end +
                                  (args.get("E") is not None and delta > 0,))
        elif cmd == "G90":
            self._abs = True
        elif cmd == "G91":
            self._abs = False
        elif cmd == "M82":
            self._abs_e = True
        elif cmd == "M83":
            self._abs_e = False
        elif cmd == "G28":
            for axis in ([a for a in "XYZ" if a in args] or "XYZ"):
                self._pos[axis] = self._offset[axis] = 0.0
                self._homed.add(axis)
        elif cmd == "G92":
            for axis in (args or "XYZE"):
                value = args.get(axis, 0.0) or 0.0
                if axis in self._offset:
                    self._offset[axis] += self._pos[axis] - value
                if axis in self._pos:
                    self._pos[axis] = value
        elif cmd in ("M104", "M109"):
            temp = args.get("S", args.get("R"))
            if temp is None:
                raise GcodeError("missing temperature")
            if not 0 <= temp <= 280:
                raise GcodeError("temperature outside 0-280")
            self.max_temp = max(self.max_temp, temp)

    def _machine(self):
        return tuple(round(self._pos[a] + self._offset[a], 3) for a in "XYZ")

    def _bounds(self, axis):
        if axis not in self._homed:
            self._warn(f"{axis} moves before G28, position not checked")
            return
        at = self._pos[axis] + self._offset[axis]
        self.low[axis] = at if self.low[axis] is None else min(self.low[axis], at)
        self.high[axis] = at if self.high[axis] is None else max(self.high[axis], at)
        if at < -0.001 or at > self.size[axis] + 0.001:
            raise GcodeError(f"{axis}={at:.3f} outside 0..{self.size[axis]:g}")

    def summary(self):
        out = [f"{len(self.commands)} commands, {self.extruded:.1f} mm filament, "
               f"max {self.max_temp:g} C"]
        out += [f"  {a}: {self.low[a]:.2f} .. {self.high[a]:.2f} (limit {self.size[a]:g})"
                for a in "XYZ" if self.low[a] is not None]
        if self.dropped:
            out.append("  dropped: " + ", ".join(f"{k} x{n}" for k, n in sorted(self.dropped.items())))
        return "\n".join(out + [f"  warning: {w}" for w in self.warnings])


def frame(number, command):
    body = f"N{number} {command}"
    checksum = 0
    for b in body.encode("ascii"):
        checksum ^= b
    line = f"{body}*{checksum}"
    if len(line) > MAX_LINE:
        raise GcodeError(f"line too long: {line}")
    return line.encode("ascii") + b"\n"


class Printer:
    SILENCE = 10.0      # no data at all: connection lost
    RESEND_WAIT = 1.5   # two idle reports after this long mean the line was lost
    MAX_RESENDS = 20

    def __init__(self, port, log=None, verbose=False, on_message=print):
        self.port = port
        self.log = log
        self.verbose = verbose
        self.on_message = on_message
        self.on_poll = lambda: None
        self.number = 0
        self.temp = self.target = None
        self.state = ""
        self.resends = 0
        self._rx = b""

    def _read_lines(self):
        data = self.port.read(max(1, self.port.in_waiting))
        self._rx += data
        *lines, self._rx = self._rx.split(b"\n")
        if len(self._rx) > 4096:
            self._rx = b""
        return [l.decode("ascii", "replace").strip() for l in lines]

    def connect(self, timeout=8.0):
        """Opening the port normally resets the board; otherwise ask who is there."""
        deadline = time.monotonic() + timeout
        asked = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            for line in self._read_lines():
                if "PROTO:1" in line:
                    self._sync()
                    return
                if line.startswith("start"):
                    raise PrinterError("firmware does not speak PROTO:1")
            if time.monotonic() > asked:
                asked = time.monotonic() + 1.0
                # A strict session left over from a crashed host needs a numbered reset
                self.port.write(b"\n" + frame(0, "M110 N0") + b"M115\n")
        raise PrinterError("no answer from the printer")

    def _sync(self):
        time.sleep(0.2)
        self.port.reset_input_buffer()
        self._rx = b""
        self.number = 0
        for attempt in range(5):
            self.port.write(b"\n" + frame(0, "M110 N0 P1"))
            end = time.monotonic() + 1.0
            while time.monotonic() < end:
                for line in self._read_lines():
                    if re.fullmatch(r"ok N0", line):
                        self.send("M155 S1")
                        return
        raise PrinterError("could not synchronise line numbers")

    def _status(self, line):
        m = re.search(r"T:(-?[\d.]+) /(-?[\d.]+)", line)
        if m:
            try:
                self.temp, self.target = float(m[1]), float(m[2])
            except ValueError:
                return None
        m = re.fullmatch(r"T:\S+ /\S+ S:(\w+) N(-?\d+)", line)
        if not m:
            return None
        self.state = m[1]
        if self.log:
            self.log.write(f"{time.time():.1f},{self.temp},{self.target},{m[1]}\n")
            self.log.flush()
        return m[1], int(m[2])

    def send(self, command):
        """Send one command and wait until the firmware has completed it."""
        self.number += 1
        data = frame(self.number, command)
        self.port.write(data)
        if self.verbose:
            print(">", command)
        sent = heard = time.monotonic()
        idle = tries = 0
        output = []

        def resend(reason):
            nonlocal sent, idle, tries
            tries += 1
            self.resends += 1
            if tries > self.MAX_RESENDS:
                raise PrinterError(f"line {self.number} failed repeatedly ({reason})")
            self.port.write(b"\n" + data)   # newline flushes a damaged partial line
            sent, idle = time.monotonic(), 0

        while True:
            self.on_poll()
            for line in self._read_lines():
                if not line:
                    continue
                heard = time.monotonic()
                if self.verbose:
                    print("<", line)
                if line.startswith("!!"):
                    raise PrinterError(line[2:].strip() or "halted")
                if line.startswith("start"):
                    raise PrinterError("printer restarted unexpectedly")
                m = re.match(r"ok N(-?\d+)(?: |$)", line)
                if m:
                    self._status(line)
                    if int(m[1]) == self.number:
                        if line[m.end():].strip():
                            output.append(line[m.end():].strip())
                        return output
                    continue
                m = re.fullmatch(r"rs N(-?\d+)", line)
                if m:
                    wanted = int(m[1])
                    if wanted not in (self.number, self.number + 1):
                        raise PrinterError(f"line numbers out of step: {line}")
                    if time.monotonic() - sent > 0.05 or tries == 0:
                        resend("checksum")
                    continue
                status = self._status(line)
                if status:
                    if status[0] == "halted" and command.split()[0] not in HALT_OK:
                        raise PrinterError("printer is halted (M999 to continue)")
                    # Idle although our line should be running: line or ok was lost
                    if status[0] == "idle" and time.monotonic() - sent > 0.3:
                        idle += 1
                        if idle >= 2:
                            resend("no answer")
                    continue
                if line.startswith("echo:"):
                    self.on_message(line[5:])
                else:
                    output.append(line)
            now = time.monotonic()
            if self.state == "" and now - sent > self.RESEND_WAIT:
                resend("no answer")     # reports are not running yet
            if now - heard > self.SILENCE:
                raise PrinterError("connection lost (no data)")

    def abort(self):
        """Realtime stop: heater off, motion stopped. Works while busy."""
        try:
            self.port.write(b"\x18")
            self.port.flush()
        except Exception as e:
            self.on_message(f"ABORT NOT DELIVERED ({e}): switch the printer off!")
            return False
        end = time.monotonic() + 3.0
        try:
            while time.monotonic() < end:
                for line in self._read_lines():
                    if line.startswith("!!") or "S:halted" in line:
                        return True
        except Exception:
            pass
        self.on_message("ABORT NOT CONFIRMED: check the heater and switch the printer off!")
        return False


class Console:
    """Reads p/r/q from the terminal without blocking."""

    def __init__(self):
        self.active = sys.stdin.isatty()
        self.paused = False

    def poll(self):
        while self.active and select.select([sys.stdin], [], [], 0)[0]:
            line = sys.stdin.readline()
            if not line:
                self.active = False
                return
            key = line.strip().lower()
            if key == "q":
                raise KeyboardInterrupt
            if key == "p" and not self.paused:
                self.paused = True
                print("pausing after the current command (heater stays on), r to resume")
            elif key == "r" and self.paused:
                self.paused = False
                print("resuming")


def print_job(printer, job, console=None, progress=True):
    start = shown = time.monotonic()
    total = len(job.commands)
    percent = None
    # A single M73 (often just "P0" in a start block) is not a usable progress
    use_m73 = sum(c.startswith("@progress") for c in job.commands) > 2
    if console:
        printer.on_poll = console.poll
    for i, command in enumerate(job.commands):
        if command.startswith("@"):
            kind, _, text = command.partition(" ")
            if kind == "@message":
                printer.on_message(text)
            elif kind == "@progress":
                m = re.search(r"P(\d+)", text.upper())
                percent = float(m[1]) if m else percent
            elif console and console.active:
                console.paused = True
                printer.on_message("file requests a pause, r to continue")
            else:
                printer.send("M0")      # nobody at the keyboard: wait for the button
        else:
            # Free-form firmware output is shown, it never disturbs the protocol
            for line in printer.send(command):
                printer.on_message(line)
        while console and console.paused:
            printer.send("G4 P500")     # keeps errors visible and the host timeout quiet
        now = time.monotonic()
        if progress and now - shown >= 2:
            shown = now
            done = 100 * (i + 1) / total if percent is None or not use_m73 else percent
            print(f"{done:5.1f}%  {i + 1}/{total}  "
                  f"T {printer.temp}/{printer.target}  resends {printer.resends}", flush=True)
    return time.monotonic() - start


def open_port(name, baud=115200):
    import serial
    return serial.Serial(name, baud, timeout=0.02, write_timeout=5, exclusive=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("ports", help="list serial ports")
    for name in ("check", "print"):
        p = sub.add_parser(name)
        p.add_argument("file")
        p.add_argument("--size", nargs=3, type=float, default=(40, 40, 40), metavar=("X", "Y", "Z"),
                       help="travel in mm (default 40 40 40)")
        if name == "print":
            p.add_argument("--log", help="write temperatures to this CSV file")
            p.add_argument("-p", "--port", required=True)
            p.add_argument("-v", "--verbose", action="store_true")
    p = sub.add_parser("send", help="send single commands")
    p.add_argument("-p", "--port", required=True)
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("command", nargs="+")
    args = ap.parse_args(argv)

    if args.action == "ports":
        from serial.tools import list_ports
        for p in list_ports.comports():
            print(p.device, p.description)
        return 0

    job = None
    if args.action in ("check", "print"):
        try:
            with open(args.file, encoding="utf-8", errors="replace") as f:
                job = Job(f.read(), args.size)
        except (OSError, GcodeError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        print(job.summary())
        if args.action == "check":
            return 0

    log = None
    try:
        port = open_port(args.port)
        if job and args.log:
            log = open(args.log, "w")
            log.write("time,temp,target,state\n")
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    printer = Printer(port, log, args.verbose)
    try:
        printer.connect()
        if job:
            seconds = print_job(printer, job, Console())
            print(f"done in {seconds / 60:.1f} min, {printer.resends} resends")
            printer.send("M105")    # refresh the target temperature
            if printer.target:
                print("note: the file left the heater on, switching it off")
        else:
            for command in args.command:
                for line in printer.send(command.upper()):
                    print(line)
        if job:
            printer.send("M104 S0")
        return 0
    except BaseException as e:
        # Whatever went wrong, never leave the heater on
        stopped = printer.abort()
        what = "aborted" if isinstance(e, KeyboardInterrupt) else f"error: {e}"
        print(f"{what}; " + ("heater off, printer halted (M999 to continue)" if stopped
                             else "STOP NOT CONFIRMED"), file=sys.stderr)
        if not isinstance(e, (Exception, KeyboardInterrupt)):
            raise
        return 1
    finally:
        if log:
            log.close()
        port.close()


if __name__ == "__main__":
    sys.exit(main())
