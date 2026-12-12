"""Check built line interfaces and splitters (G.992.1 A.4, Annex E) from
bench measurements.

`splitter.py` evaluates A.4 and Annex E on reference circuit models. This
module evaluates the same checks on a built device, from data a lab
collects:

- Metallic frequency responses as Touchstone v1 files from a network
  analyser: the splitter's low-pass path as a 2-port (`.s2p`, port 1 the
  line port, port 2 the POTS/PSTN or TELE port, xDSL port open), and an
  ATU-x line interface as a 1-port (`.s1p`) at the U interface.
- Meter readings: DC resistance, capacitance at 25 Hz, capacitance to
  ground, insulation resistance.
- Longitudinal balance (LCL) per frequency, from a balance test set wired
  as Figures A.4, E.10, E.11, as {Hz: dB}.

The ZHP loads of Figure E.4 are reference networks, not the device under
test, so the checks add them analytically, as they do for the models.
Nothing is extrapolated: a check whose frequency lies outside the sweep
raises ValueError naming it.

    python3 measured.py manifest.json

runs the checks a JSON manifest describes (see `load`) and exits nonzero
on any failure.
"""
from dataclasses import dataclass, field
import bisect
import json
import math
import os
import sys

import spectrum_readings
import splitter as sp
import splitter_readings as readings

UNITS = {"HZ": 1.0, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}


# --- Touchstone v1 ------------------------------------------------------------------

def parse_touchstone(text, ports):
    """(frequencies in Hz, S matrices as row lists, reference ohms).

    Supports S parameters in RI, MA or DB format at any frequency unit. A
    2-port's data lines are S11 S21 S12 S22, Touchstone v1's order.
    """
    unit, fmt, z0, seen_option = "GHZ", "MA", 50.0, False
    numbers = []
    for raw in text.splitlines():
        line = raw.split("!", 1)[0].strip()
        if not line:
            continue
        if line.startswith("#"):
            if seen_option:
                continue            # v1: only the first option line counts.
            seen_option = True
            tokens = line[1:].upper().split()
            i = 0
            while i < len(tokens):
                t = tokens[i]
                if t in UNITS:
                    unit = t
                elif t in ("RI", "MA", "DB"):
                    fmt = t
                elif t == "R":
                    if i + 1 == len(tokens):
                        raise ValueError("missing reference impedance after R")
                    z0 = float(tokens[i + 1])
                    if not math.isfinite(z0) or z0 <= 0:
                        raise ValueError("reference impedance must be finite and positive")
                    i += 1
                elif t != "S":
                    raise ValueError(f"only S parameters are supported, not {t}")
                i += 1
            continue
        numbers.extend(float(x) for x in line.split())
    per_point = 1 + 2 * ports * ports
    if not numbers or len(numbers) % per_point:
        raise ValueError(f"data is not whole {ports}-port points")
    freqs, mats = [], []
    for i in range(0, len(numbers), per_point):
        row = numbers[i:i + per_point]
        hz = row[0] * UNITS[unit]
        if not math.isfinite(hz) or hz < 0:
            raise ValueError("invalid sweep frequency")
        if not all(math.isfinite(x) for x in row[1:]):
            raise ValueError(f"non-finite S parameter at {hz:g} Hz")
        values = []
        for a, b in zip(row[1::2], row[2::2]):
            if fmt == "RI":
                values.append(complex(a, b))
            else:
                mag = a if fmt == "MA" else 10 ** (a / 20)
                values.append(mag * complex(math.cos(math.radians(b)), math.sin(math.radians(b))))
        if ports == 2:
            s11, s21, s12, s22 = values
            values = [[s11, s12], [s21, s22]]
        else:
            values = [values]
        freqs.append(hz)
        mats.append(values)
    if any(b <= a for a, b in zip(freqs, freqs[1:])):
        raise ValueError("frequencies must increase")
    return freqs, mats, z0


def format_touchstone(freqs, mats, z0=50.0, comment=""):
    """Touchstone v1 text (Hz, RI) for S matrices from `abcd_to_s` or `z_to_s`."""
    lines = [f"! {c}" for c in comment.splitlines()] + [f"# HZ S RI R {z0:g}"]
    for f, m in zip(freqs, mats):
        if len(m) == 2:
            values = (m[0][0], m[1][0], m[0][1], m[1][1])
        else:
            values = (m[0][0],)
        lines.append(" ".join([f"{f:.6g}"] + [f"{v.real:.12g} {v.imag:.12g}" for v in values]))
    return "\n".join(lines) + "\n"


def s_to_abcd(s, z0):
    (s11, s12), (s21, s22) = s
    d = 2 * s21
    return (((1 + s11) * (1 - s22) + s12 * s21) / d,
            z0 * ((1 + s11) * (1 + s22) - s12 * s21) / d,
            ((1 - s11) * (1 - s22) - s12 * s21) / (d * z0),
            ((1 - s11) * (1 + s22) + s12 * s21) / d)


def abcd_to_s(m, z0):
    a, b, c, d = m
    den = a + b / z0 + c * z0 + d
    return [[(a + b / z0 - c * z0 - d) / den, 2 * (a * d - b * c) / den],
            [2 / den, (-a + b / z0 - c * z0 + d) / den]]


def z_to_s(z, z0):
    return [[(z - z0) / (z + z0)]]


class Sweep:
    """Measured S parameters, linearly interpolated between sweep points."""

    def __init__(self, freqs, mats, z0, name="sweep"):
        self.freqs, self.mats, self.z0, self.name = list(freqs), mats, z0, name

    @classmethod
    def read(cls, path, ports):
        with open(path) as fh:
            return cls(*parse_touchstone(fh.read(), ports), name=os.path.basename(path))

    def s(self, f):
        fs = self.freqs
        if not fs[0] <= f <= fs[-1]:
            raise ValueError(f"{self.name}: {f:g} Hz is outside the sweep "
                             f"({fs[0]:g}-{fs[-1]:g} Hz)")
        i = min(bisect.bisect_right(fs, f), len(fs) - 1)
        if fs[i - 1] == f or i == 0:
            return self.mats[max(i - 1, 0)]
        t = (f - fs[i - 1]) / (fs[i] - fs[i - 1])
        lo, hi = self.mats[i - 1], self.mats[i]
        return [[a + (b - a) * t for a, b in zip(ra, rb)] for ra, rb in zip(lo, hi)]


def table_value(table, f, name):
    """{Hz: dB} reading at f, straight on log frequency between readings."""
    if not isinstance(table, dict):
        raise ValueError(f"{name}: expected a frequency-to-dB mapping")
    if not table:
        raise ValueError(f"{name}: no readings")
    points = sorted((float(k), float(v)) for k, v in table.items())
    if any(not math.isfinite(hz) or hz <= 0 or not math.isfinite(db) for hz, db in points):
        raise ValueError(f"{name}: expected positive finite Hz and finite dB")
    if any(a[0] == b[0] for a, b in zip(points, points[1:])):
        raise ValueError(f"{name}: duplicate frequency")
    if not points[0][0] <= f <= points[-1][0]:
        raise ValueError(f"{name}: no reading covers {f:g} Hz "
                         f"({points[0][0]:g}-{points[-1][0]:g} Hz)")
    for (f0, v0), (f1, v1) in zip(points, points[1:] + points[-1:]):
        if f0 == f:
            return v0
        if f0 < f < f1:
            return v0 + (v1 - v0) * math.log(f / f0) / math.log(f1 / f0)
    return points[-1][1]


# --- Measured devices -------------------------------------------------------------------

@dataclass
class MeasuredSplitter:
    """A built splitter in place of `splitter.Splitter` in e2_checks/e1_checks."""
    lpf_sweep: Sweep                  # Line port to POTS/PSTN/TELE port, xDSL port open.
    dc_resistance_ohm: float          # E.1.5, E.2.2: tip plus ring, line port to POTS port.
    capacitance_f: float = None       # E.2.3.3.1: tip to ring at 25 Hz, other ports open.
    ground_capacitance_f: float = None    # E.2.3.3.2.
    balance: dict = field(default_factory=dict)   # E.2.3.2.1 (Figures E.10/E.11), Hz: dB.
    lcl: dict = field(default_factory=dict)       # E.1.8, Hz: dB.
    isolation_earth_mohm: float = None            # E.1.5 branch to earth.
    blocking: float = 0.0             # Per-leg xDSL-port blocking capacitance (CO).
    measured = True

    def lpf(self, f):
        return s_to_abcd(self.lpf_sweep.s(f), self.lpf_sweep.z0)

    def dc_resistance(self):
        return self.dc_resistance_ohm

    def capacitance(self):
        return _required(self.capacitance_f, "capacitance at 25 Hz")

    def stray_to_ground(self):
        return _required(self.ground_capacitance_f, "capacitance to ground")

    def balance_db(self, f):
        return table_value(self.balance, f, "longitudinal balance")

    def lcl_db(self, f):
        return table_value(self.lcl, f, "LCL")


@dataclass
class MeasuredInterface:
    """A built ATU-x line interface in place of `splitter.AtuInterface` in a4_checks."""
    z_sweep: Sweep                     # 1-port at the U interface.
    dc_resistance_ohm: float           # A.4.1, tip to ring at DC.
    balance: dict = field(default_factory=dict)   # A.4.3.1 (Figure A.4), Hz: dB.
    measured = True

    def impedance(self, f):
        (s11,), = self.z_sweep.s(f)
        z0 = self.z_sweep.z0
        return z0 * (1 + s11) / (1 - s11)

    def dc_resistance(self):
        return self.dc_resistance_ohm

    def two_port(self, f):
        return sp.shunt(1 / self.impedance(f))

    def balance_db(self, f):
        return table_value(self.balance, f, "longitudinal balance")


def _required(value, name):
    if value is None:
        raise ValueError(f"no {name} reading")
    return value


# --- Manifests ----------------------------------------------------------------------------

def load(manifest, base="."):
    """(title, checks) for a manifest dict. Paths are relative to `base`.

    {"check": "E.2", "end": "R" or "CO", "lpf": "lpf.s2p",
     "dc_resistance_ohm": 9.5, "capacitance_nf": 52, "capacitance_to_ground_nf": 0.3,
     "blocking_nf": 0, "balance_db": {"200": 71, "500": 70, ...}}

    {"check": "E.1", "lpf": "lpf.s2p", "dc_resistance_ohm": 9.5,
     "isolation_branch_earth_mohm": 500, "lcl_db": {"15": 55, ...},
     "impedances": ["Zcomplex(1)"]}

    {"check": "E.2.1.7", "end": "CO", "dc_ua": {"-60": 0, "30": 0, "45": 76}}
    {"check": "E.2.1.7", "end": "R", "dc_ua": {"-60": 0, "60": 0},
     "ac_hz": 20, "ac_peak_ua": {"5": 0, "50": 1180}}

    {"check": "A.4", "role": "ATU-R", "interface": "atu.s1p",
     "dc_resistance_ohm": 9e9, "balance_db": {"30000": 52, ...}}

    E.1 places the reference ATU-R of Figure E.4 on the xDSL port, as the
    model checks do.
    """
    path = lambda key: os.path.join(base, manifest[key])
    kind = manifest["check"]
    for key, value in manifest.items():
        if key.endswith(("_ohm", "_mohm", "_nf")) and value is not None:
            if isinstance(value, bool) or not math.isfinite(value) or value < 0:
                raise ValueError(f"{key} must be finite and nonnegative")
    if kind == "PSD":
        checks = spectrum_readings.checks(manifest)
        return f"Annex {manifest['annex']} ATU-{manifest['side']} steady-state spectrum", checks
    if kind == "E.4":
        checks = readings.japan(manifest)
        return f"E.4 {manifest['end']} {manifest['configuration']}", checks
    if kind == "E.2.3.2.2":
        return "E.2 CO one-port balance", readings.one_port(manifest)
    if kind == "E.2.3.1.6":
        return "E.2 intermodulation", readings.distortion(manifest)
    if kind == "E.2.1.7":
        name = "CO" if manifest["end"] == "CO" else "remote"
        return f"E.2.1.7 {name} maintenance test signature", sp.signature_reading_checks(manifest)
    nf = lambda key: manifest[key] * 1e-9 if manifest.get(key) is not None else None
    if kind in ("E.1", "E.2"):
        device = MeasuredSplitter(
            Sweep.read(path("lpf"), 2), manifest["dc_resistance_ohm"],
            capacitance_f=nf("capacitance_nf"), ground_capacitance_f=nf("capacitance_to_ground_nf"),
            balance=manifest.get("balance_db", {}), lcl=manifest.get("lcl_db", {}),
            isolation_earth_mohm=manifest.get("isolation_branch_earth_mohm"),
            blocking=nf("blocking_nf") or 0.0)
        if kind == "E.2":
            end = manifest["end"]
            if end not in ("CO", "R"):
                raise ValueError("E.2 end must be CO or R")
            return f"E.2 {'CO' if end == 'CO' else 'remote'} splitter", sp.e2_checks(end, device)
        return "E.1 splitter", sp.e1_checks(device, sp.ZHP_R,
                                            tuple(manifest.get("impedances", ["Zcomplex(1)"])))
    if kind == "A.4":
        device = MeasuredInterface(Sweep.read(path("interface"), 1), manifest["dc_resistance_ohm"],
                                   balance=manifest.get("balance_db", {}))
        return f"A.4 {manifest['role']}", sp.a4_checks(device, manifest["role"])
    raise ValueError(f"unknown check {kind!r}")


def limit_label(value, lower):
    if value is None:
        return ""
    # Avoid rounding strict Annex E limits back to inclusive limits in the report.
    strict = isinstance(value, readings.StrictLimit)
    op = (">" if lower else "<") + ("" if strict else "=")
    return f"{op} {value:g}"


def report(title, checks):
    lines = [title]
    failed = 0
    for check in checks:
        name, value, low, high = check
        limits = " ".join(s for s in (limit_label(low, True), limit_label(high, False)) if s)
        passed = not math.isnan(value) and sp.margin(check) >= 0
        failed += not passed
        lines.append(f"  {'ok  ' if passed else 'FAIL'} {name}: {value:.4g} ({limits})")
    lines.append(f"  {len(checks) - failed} of {len(checks)} checks met")
    return "\n".join(lines), failed


def main(argv):
    if len(argv) != 1:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        print("usage: python3 measured.py manifest.json", file=sys.stderr)
        return 2
    try:
        with open(argv[0]) as fh:
            manifest = json.load(fh)
        if not isinstance(manifest, dict):
            raise ValueError("expected a JSON manifest object")
        text, failed = report(*load(manifest, os.path.dirname(os.path.abspath(argv[0]))))
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
        print(f"{argv[0]}: {exc}", file=sys.stderr)
        return 2
    print(text)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
