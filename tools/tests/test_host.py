"""Runs the print host against the real firmware sources compiled for the PC.

    python3 -m unittest discover -s tools/tests -v        (needs g++)
"""
import json
import os
import random
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
MAIN = os.path.join(os.path.dirname(TOOLS), "main")
sys.path.insert(0, TOOLS)
import printhost as ph  # noqa: E402


def setUpModule():
    global TMP, SIM
    TMP = tempfile.TemporaryDirectory()
    SIM = os.path.join(TMP.name, "sim")
    subprocess.run(["g++", "-std=gnu++17", "-O1", "-w", "-fpermissive", "-fsanitize=address,undefined",
                    "-I" + os.path.join(TOOLS, "sim"), "-I" + MAIN, "-o", SIM,
                    os.path.join(TOOLS, "sim", "sim.cpp")] +
                   [os.path.join(MAIN, f + ".cpp") for f in
                    ("gcode", "motion", "temp_control", "state", "pins")], check=True)


def tearDownModule():
    TMP.cleanup()


class SimPort:
    """Looks like serial.Serial; hooks may damage traffic in either direction."""

    def __init__(self, speed=20, fault=None):
        self.report_path = os.path.join(TMP.name, f"report{time.monotonic_ns()}")
        env = dict(os.environ)
        if fault:
            env["SIM_FAULT"] = fault
        self.proc = subprocess.Popen([SIM, str(speed), self.report_path], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, bufsize=0)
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
        self.proc.kill()
        self.proc.wait()
        err = self.proc.stderr.read().decode()
        self.proc.stdin.close()
        self.proc.stderr.close()
        assert "ERROR: AddressSanitizer" not in err and "runtime error" not in err, err


class Base(unittest.TestCase):
    def start(self, speed=20, fault=None):
        self.port = SimPort(speed, fault)
        self.addCleanup(self.port.close)
        self.messages = []
        p = ph.Printer(self.port, on_message=self.messages.append)
        p.connect()
        return p

    def raw(self, data, wait=0.4):
        self.port.reset_input_buffer()
        self.port.proc.stdin.write(data)
        time.sleep(wait)
        out = self.port.buf.decode()
        self.port.reset_input_buffer()
        return [l for l in out.split("\r\n") if l and " S:" not in l]


class Protocol(Base):
    def start_raw(self):
        self.port = SimPort(20)
        self.addCleanup(self.port.close)
        time.sleep(0.3)

    def test_every_line_gets_exactly_one_ok(self):
        self.start_raw()
        for cmd in ("G21", "M107", "T0", "; only a comment", "M104", "M290 E0", "M221 S0", "M220 S0",
                    "G28 ; home all axes", "G28", "G92 E0", "M105", "M114", "M115", "M503",
                    "G4 P100", "M109 S0", "M110 N-1", "G90", "G1 X5 F1200", "M155 S0", "XYZZY"):
            out = self.raw(cmd.encode() + b"\n", 0.5)
            self.assertEqual(sum(l.startswith(("ok", "!!")) for l in out), 1, (cmd, out))

    def test_comment_does_not_select_axes(self):
        self.start_raw()
        self.raw(b"G28 ; home all axes\n", 1.0)
        self.assertEqual(self.port.report()["pos"][:3], [0, 0, 0])

    def test_exponent_is_not_part_of_a_number(self):
        self.start_raw()
        self.raw(b"G28\n", 0.8)
        self.raw(b"G1 X1E5 F1200\n", 0.8)
        self.assertEqual(self.port.report()["pos"][0], 25)

    def test_damaged_lines_never_execute(self):
        p = self.start()
        good = ph.frame(p.number + 1, "G1 X7 F1200").rstrip(b"\n")
        rnd = random.Random(1)
        for _ in range(300):
            bad = bytearray(good)
            i = rnd.randrange(len(bad))
            mode = rnd.randrange(3)
            if mode == 0:
                bad[i] ^= 1 << rnd.randrange(7)
            elif mode == 1:
                del bad[i]
            else:
                bad.insert(i, rnd.randrange(32, 127))
            bad = bytes(bad).replace(b"\x18", b"?")
            if bad.upper().split() == good.upper().split():
                continue
            self.port.proc.stdin.write(bad + b"\n")
            time.sleep(0.003)
        time.sleep(0.5)
        self.assertEqual(self.port.report()["pulses"], [0, 0, 0, 0])

    def test_duplicate_line_runs_once(self):
        p = self.start()
        line = ph.frame(p.number + 1, "G1 X2 F1200")
        self.raw(line, 0.6)
        out = self.raw(line, 0.6)
        self.assertEqual(out, [f"ok N{p.number + 1}"])
        self.assertEqual(self.port.report()["pulses"][0], 50)

    def test_overlong_line_is_rejected(self):
        self.start_raw()
        out = self.raw(b"G1 X5 " + b"9" * 300 + b"\n")
        self.assertTrue(out[0].startswith("rs"), out)
        self.assertEqual(self.port.report()["pulses"][0], 0)

    def test_abort_during_move_heat_and_dwell(self):
        for cmd in ("G1 X400 F600", "M109 S200", "G4 S100"):
            self.start_raw()
            self.raw(cmd.encode() + b"\n", 0.3)
            out = self.raw(b"\x18")
            self.assertEqual(out, ["!! ABORTED"], cmd)
            before = self.port.report()
            self.assertEqual((before["pwm"], before["set"], before["halted"]), (0, 0, 1))
            self.assertEqual(self.port.report()["pulses"], before["pulses"])
            self.assertEqual(self.raw(b"G1 X1\n"), ["!! HALTED"])
            self.assertEqual(self.raw(b"M999\n"), ["ok"])

    def test_m112_while_busy(self):
        self.start_raw()
        self.raw(b"M109 S200\n", 0.2)
        self.assertEqual(self.raw(b"M112\n"), ["!! ABORTED"])

    def test_failed_homing_stops_before_z(self):
        self.port = SimPort(50, "endstop")
        self.addCleanup(self.port.close)
        time.sleep(0.2)
        out = self.raw(b"G28\n", 2.0)
        self.assertIn("!! HOMING_FAILED", out)
        self.assertEqual(self.port.report()["pulses"][1:3], [0, 0])

    def test_unsupported_motion_halts(self):
        for g in (b"G2 X1 Y1 I1\n", b"G20\n"):
            self.start_raw()
            self.assertEqual(self.raw(g), ["!! UNSUPPORTED_G"])

    def test_host_disappears(self):
        self.port = SimPort(400)
        self.addCleanup(self.port.close)
        time.sleep(0.2)
        out = self.raw(b"M104 S100\n", 3.5)
        self.assertIn("!! HOST_TIMEOUT", out)
        self.assertEqual(self.port.report()["pwm"], 0)


CUBE = """G21
G90
M82
G28 ; home all axes
M104 S200
M109 S200
G92 E0
G1 Z2 F1000
""" + "\n".join(f"G1 X{2 + i % 2 * 4} Y{2 + i // 2 % 2 * 4} E{(i + 1) * 0.4:.2f} F2400"
                for i in range(60)) + "\nM107\nM104 S0\nG1 X10 Y10 F3000\n"
EXPECT = [250, 250, 50, 600]


class Printing(Base):
    def check(self, p):
        ph.print_job(p, ph.Job(CUBE), progress=False)
        r = self.port.report()
        self.assertEqual(r["pos"], EXPECT)
        self.assertEqual(r["pwm"], 0)

    def test_clean(self):
        p = self.start()
        self.check(p)
        self.assertEqual(p.resends, 0)

    def test_noise_from_host(self):
        p = self.start()
        rnd = random.Random(2)

        def damage(d):
            if rnd.random() < 0.2 and len(d) > 4:
                i = rnd.randrange(len(d) - 1)
                d = d[:i] + bytes([rnd.choice(b"0123456789XYZE#?\n")]) + d[i + 1:]
            return d
        self.port.tx_hook = damage
        self.check(p)
        self.assertGreater(p.resends, 3)

    def test_lost_lines(self):
        p = self.start()
        rnd = random.Random(3)
        self.port.tx_hook = lambda d: b"" if rnd.random() < 0.1 else d
        self.check(p)
        self.assertGreater(p.resends, 1)

    def test_lost_and_damaged_answers(self):
        p = self.start()
        rnd = random.Random(4)

        def hook(line):
            x = rnd.random()
            if x < 0.08:
                return b""
            if x < 0.16:
                return line[rnd.randrange(len(line)):]
            return line
        self.port.rx_hook = hook
        self.check(p)
        self.assertGreater(p.resends, 1)

    def test_slicer_host_commands_and_free_replies(self):
        p = self.start()
        self.port.rx_hook = lambda l: b"Anything the firmware wants to say\r\n" + l
        ph.print_job(p, ph.Job("M117 Hello\nM73 P10\nM107\nG28\nG1 X1 F1200"), progress=False)
        self.assertIn("Hello", self.messages)
        self.assertIn("Anything the firmware wants to say", self.messages)
        self.assertEqual(self.port.report()["pos"][0], 25)

    def test_sensor_falls_out(self):
        p = self.start(60, "sensor")
        with self.assertRaisesRegex(ph.PrinterError, "HEATER_FAULT"):
            p.send("M109 S200")
            for _ in range(500):
                p.send("G4 S1")
        r = self.port.report()
        self.assertEqual(r["pwm"], 0)
        self.assertEqual(self.raw(b"\x18")[:1], ["!! ABORTED"])

    def test_firmware_dies(self):
        p = self.start()
        p.SILENCE = 1.5
        self.port.proc.send_signal(signal.SIGSTOP)
        with self.assertRaisesRegex(ph.PrinterError, "connection lost"):
            p.send("G4 S1")
        self.port.proc.send_signal(signal.SIGCONT)

    def test_unexpected_restart(self):
        p = self.start()
        self.port.buf += b"start MiniPrinter PROTO:1\r\n"
        with self.assertRaisesRegex(ph.PrinterError, "restarted"):
            p.send("G4 S1")

    def test_abort_while_busy(self):
        p = self.start()
        t = time.monotonic()

        def poll():
            if time.monotonic() - t > 0.5:
                raise KeyboardInterrupt
        p.on_poll = poll
        with self.assertRaises(KeyboardInterrupt):
            p.send("M109 S200")
        self.assertTrue(p.abort())
        self.assertEqual(self.port.report()["pwm"], 0)

    def test_recover_from_halt_with_the_tool(self):
        p = self.start()
        self.assertTrue(p.abort())
        q = ph.Printer(self.port, on_message=self.messages.append)
        q.connect()
        q.send("M999")
        q.send("G1 X1 F1200")
        self.assertEqual(self.port.report()["halted"], 0)

    def test_reconnect_after_host_crash(self):
        p = self.start()
        p.send("G90")
        q = ph.Printer(self.port, on_message=self.messages.append)
        q.connect()
        self.assertEqual(q.send("M114"), ["X:0.00 Y:0.00 Z:0.00 E:0.00"])


class Motion(Base):
    def hot(self):
        p = self.start(60)
        p.send("M109 S200")
        self.base = self.port.report()["pos"][3]
        return p

    def extrude(self, p, commands):
        for c in commands:
            p.send(c)
        return self.port.report()["pos"][3] - self.base

    def test_short_segments_do_not_lose_filament(self):
        for mode in ("M82", "M83"):
            p = self.hot()
            p.send(mode)
            p.send("G92 X0 E0")
            e = [0.015, 0.033, 0.008]
            total, cmds = 0.0, []
            for i in range(300):
                total += e[i % 3]
                value = total if mode == "M82" else e[i % 3]
                cmds.append(f"G1 X{(i % 2) * 0.4:.3f} E{value:.5f} F2400")
            self.assertLessEqual(abs(self.extrude(p, cmds) - total * 25), 1, mode)

    def test_flow_multiplier_absolute(self):
        p = self.hot()
        got = self.extrude(p, ["G92 E0", "M221 S50"] + [f"G1 E{i + 1} F1200" for i in range(20)])
        self.assertLessEqual(abs(got - 250), 1)
        self.assertIn("E:20.00", p.send("M114")[0])

    def test_xy_does_not_drift(self):
        p = self.start(60)
        for i in range(150):
            p.send(f"G1 X{0.333 * (i + 1):.3f} Y{0.017 * (i + 1):.3f} F2400")
        p.send("G1 X0 Y0")
        self.assertEqual(self.port.report()["pos"][:2], [100, 100])

    def timed(self, p, cmd):
        a = self.port.report()["us"]
        t = time.monotonic()
        p.send(cmd)
        return time.monotonic() - t

    def test_speed(self):
        # real-time simulation: durations are those of the firmware
        for cmd, want in (("G1 X20 F1200", 1.0), ("G1 X22 F60", 2.0), ("G1 X23.2 F30", 2.4),
                          ("G1 X43.2 Y20 F1200", 1.41), ("G1 X83.2 F30000", 1.1)):
            if cmd == "G1 X20 F1200":
                p = self.start(1)
                p.send("G92 X0 Y0")
            self.assertAlmostEqual(self.timed(p, cmd), want, delta=0.12, msg=cmd)

    def test_homing_touches_twice(self):
        p = self.start()
        p.send("G28 X")
        r = self.port.report()
        self.assertEqual(r["pos"][0], 0)
        self.assertGreater(r["pulses"][0], 100)
        p.send("G28 X")     # already on the endstop: must release and touch again
        self.assertGreater(self.port.report()["pulses"][0], r["pulses"][0])

    def test_motors_hold_while_heating_then_release(self):
        p = self.start(100)
        p.send("G28")
        p.send("M104 S60")
        p.send("G4 S1")
        time.sleep(2)       # 200 s virtual
        self.assertEqual(self.port.report()["motors"], 1)
        p.send("M104 S0")
        time.sleep(1.6)
        self.assertEqual(self.port.report()["motors"], 0)

    def test_single_m73_is_ignored(self):
        self.assertEqual(ph.Job("M73 P0\nG28").commands[0], "@progress P0")


class Files(unittest.TestCase):
    def job(self, text):
        return ph.Job(text)

    def test_cleanup(self):
        j = self.job("; x\nM106 S255\nM190 S60\nT0\nM117 Hello world\nM104 S200 ; hot\nG28\ng1x1.50000y2 e.5\n")
        self.assertEqual(j.commands, ["@message Hello world", "M104 S200", "G28", "G1 X1.5 Y2 E0.5"])

    def test_rejects(self):
        for text in ("G20", "G2 X1 Y1 I1", "G28\nG1 X41", "G28\nG1 X-1", "G28\nG91\nG1 X30\nG1 X30",
                     "G28\nG92 X30\nG1 X80", "M104 S300", "M104", "G1 X", "G1 X1 X2", "G1 F0",
                     "G1 X1..2", "G1 XNAN", "T1", "G10", "G1.5 X1"):
            with self.assertRaises(ph.GcodeError, msg=text):
                self.job(text)

    def test_prusaslicer_header_and_footer(self):
        j = self.job("M73 P0 R12\nM201 X1000 Y1000\nM862.3 P \"MK3\"\nG29\nM117 Layer 1/5: ok!\n"
                     "G28\nG0 X1 E1\nM600\nM106 S85.5\nM73 P50")
        self.assertEqual(j.commands, ["@progress P0 R12", "@message Layer 1/5: ok!", "G28",
                                      "G1 X1 E1", "@pause", "@progress P50"])

    def test_g92_shifts_limits(self):
        self.job("G28\nG1 Z0.2\nG92 Z0\nG1 Z39.8")
        with self.assertRaises(ph.GcodeError):
            self.job("G28\nG1 Z0.2\nG92 Z0\nG1 Z39.9")

    def test_extrusion_total(self):
        self.assertAlmostEqual(self.job("M82\nG1 E5\nG92 E0\nG1 E3\nM83\nG1 E-1\nG1 E2").extruded, 9)

    def test_unhomed_warning(self):
        self.assertTrue(any("before G28" in w for w in self.job("G1 X500").warnings))

    def test_line_fits_receive_buffer(self):
        self.assertLessEqual(len(ph.frame(99999, "G1 X12.345 Y12.345 Z12.345 E1234.56789 F12000")), 63)

    def test_number_format(self):
        self.assertEqual([ph.fmt(v, 4) for v in (100, 0, -0.00001, 1.5, 200)], ["100", "0", "0", "1.5", "200"])


if __name__ == "__main__":
    unittest.main()
