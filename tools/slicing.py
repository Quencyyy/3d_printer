"""Turns a 3D model into G-code for this printer with the PrusaSlicer command line.

The web page offers a few plain choices; everything machine specific is fixed in
slicer/machine.ini. PrusaSlicer itself must be installed (Flatpak or on PATH).
"""
import os
import re
import shutil
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MACHINE = os.path.join(HERE, "slicer", "machine.ini")
MODEL_TYPES = (".stl", ".3mf", ".obj")
TIMEOUT = 300

# Each choice maps to PrusaSlicer settings. Labels are shown on the web page.
CHOICES = {
    "quality": {
        "fast": ("快速(0.28 mm)", {"layer_height": 0.28, "first_layer_height": 0.28}),
        "normal": ("普通(0.20 mm)", {"layer_height": 0.2, "first_layer_height": 0.2}),
        "fine": ("精細(0.12 mm)", {"layer_height": 0.12, "first_layer_height": 0.2}),
    },
    "strength": {
        "light": ("輕(填充 10%)", {"fill_density": "10%", "perimeters": 2,
                                   "top_solid_layers": 3, "bottom_solid_layers": 3}),
        "normal": ("普通(填充 20%)", {"fill_density": "20%", "perimeters": 2,
                                     "top_solid_layers": 4, "bottom_solid_layers": 3}),
        "strong": ("堅固(填充 40%)", {"fill_density": "40%", "perimeters": 3,
                                     "top_solid_layers": 5, "bottom_solid_layers": 4}),
    },
    "material": {
        "pla": ("PLA(200 °C)", {"temperature": 200, "first_layer_temperature": 205}),
        "petg": ("PETG(235 °C)", {"temperature": 235, "first_layer_temperature": 240}),
    },
    "support": {
        "off": ("不要支撐", {"support_material": 0}),
        "on": ("自動支撐", {"support_material": 1, "support_material_auto": 1}),
    },
}
DEFAULTS = {"quality": "normal", "strength": "normal", "material": "pla", "support": "off"}


class SliceError(Exception):
    pass


def find_slicer():
    """Command prefix for PrusaSlicer, or None when it is not installed."""
    override = os.environ.get("PRUSASLICER")
    if override:
        return override.split()
    for name in ("prusa-slicer", "PrusaSlicer"):
        path = shutil.which(name)
        if path:
            return [path]
    flatpak = shutil.which("flatpak")
    if flatpak and subprocess.run([flatpak, "info", "com.prusa3d.PrusaSlicer"],
                                  capture_output=True).returncode == 0:
        return [flatpak, "run", "--command=prusa-slicer", "com.prusa3d.PrusaSlicer"]
    return None


def choices_for_page():
    return {k: {"default": DEFAULTS[k], "options": [[key, label] for key, (label, _) in v.items()]}
            for k, v in CHOICES.items()}


def settings(options):
    out = {}
    for key, default in DEFAULTS.items():
        value = options.get(key, default)
        if value not in CHOICES[key]:
            raise SliceError(f"unknown {key}: {value}")
        out.update(CHOICES[key][value][1])
    return out


def slice_model(data, filename, options, size, slicer=None):
    """Returns (gcode text, info dict). Raises SliceError with a readable reason."""
    ext = os.path.splitext(filename.lower())[1]
    if ext not in MODEL_TYPES:
        raise SliceError("supported model files: " + ", ".join(MODEL_TYPES))
    slicer = slicer or find_slicer()
    if not slicer:
        raise SliceError("PrusaSlicer is not installed")
    values = settings(options)
    # The Flatpak sandbox can read the home folder but not /tmp
    base = os.path.join(os.path.expanduser("~"), ".cache", "miniprinter")
    os.makedirs(base, exist_ok=True)
    work = tempfile.mkdtemp(prefix="slice-", dir=base)
    try:
        model = os.path.join(work, "model" + ext)
        with open(model, "wb") as f:
            f.write(data)
        choice_ini = os.path.join(work, "choices.ini")
        with open(choice_ini, "w") as f:
            f.writelines(f"{k} = {v}\n" for k, v in values.items())
        out = os.path.join(work, "out.gcode")
        cmd = slicer + ["--export-gcode", "--load", MACHINE, "--load", choice_ini,
                        "--center", f"{size[0] / 2:g},{size[1] / 2:g}", "--output", out]
        if options.get("fit"):
            margin = 8  # 4 mm per side: skirt distance, skirt and perimeter widths
            cmd += ["--scale-to-fit", f"{size[0] - margin:g},{size[1] - margin:g},{size[2] - 1:g}"]
        cmd.append(model)
        try:
            run = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            raise SliceError(f"slicing took longer than {TIMEOUT} s") from None
        if run.returncode != 0 or not os.path.exists(out):
            lines = [l for l in (run.stderr + run.stdout).splitlines()
                     if re.search(r"error|outside|fail|empty", l, re.I)]
            raise SliceError((lines[-1] if lines else "slicer failed").strip()[:300])
        with open(out, encoding="utf-8", errors="replace") as f:
            gcode = f.read()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    info = {}
    m = re.search(r"^; estimated printing time \(normal mode\) = (.+)$", gcode, re.M)
    if m:
        info["estimate"] = m[1].strip()
    m = re.search(r"^; filament used \[mm\] = ([\d.]+)", gcode, re.M)
    if m:
        info["filament_mm"] = float(m[1])
    return gcode, info
