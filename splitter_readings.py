"""G.992.1 Annex E lab results in engineering units, independent of the circuit model."""
import math


def number(value, key):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{key}: expected a finite reading")
    return value


def band(manifest, key, start, stop):
    """All measured points in the band, with measured endpoints required.

    Do not extrapolate, or skip narrow failures between test frequencies.
    """
    table = manifest[key]
    if not isinstance(table, dict):
        raise ValueError(f"{key}: expected a frequency-to-reading object")
    samples = {}
    for name, reading in table.items():
        hz = float(name)
        if not math.isfinite(hz) or hz <= 0 or hz in samples:
            raise ValueError(f"{key}: invalid or duplicate frequency {name}")
        samples[hz] = number(reading, key)
    for hz in (start, stop):
        if hz not in samples:
            raise ValueError(f"{key}: missing {hz} Hz measurement")
    return {f: x for f, x in samples.items() if start <= f <= stop}


def distortion(m):
    """Positive rejection in dB relative to received level, null loop, –9 dBm."""
    return [(f"IM{order} rejection (dB)", number(m[key], key), minimum, None)
            for order, key, minimum in ((2, "im2_rejection_db", 57), (3, "im3_rejection_db", 60))]


def one_port(m):
    """E.2.3.2.2, Figure E.12. The CO splitter, ATU-C and line card together."""
    samples = band(m, "balance_db", 200, 3200)
    return [("Test circuit balance (dB)", number(m["calibration_db"], "calibration_db"), 71, None),
            ("Applied voltage (V p-p)", number(m["voltage_vpp"], "voltage_vpp"), 0, 3),
            ("Bias (mA)", number(m["bias_ma"], "bias_ma"), 25, 25),
            ("One-port balance (dB)", min(samples.values()), above(52), None)]


# Keep the common inclusive (name, reading, minimum, maximum) interface.
class StrictLimit(float):
    """Nearest accepted float, marked for display as a strict comparison."""


def above(limit):
    return StrictLimit(math.nextafter(float(limit), math.inf))


def below(limit):
    return StrictLimit(math.nextafter(float(limit), -math.inf))


def japan(m):
    """E.4.2 and E.4.3, measurements for one end and one set of test conditions."""
    if m["end"] not in ("CO", "R"):
        raise ValueError("E.4 end must be CO or R")
    caps = {"splitter": 250, "integrated": 285, "modem": 35}
    config = m["configuration"]
    if config not in caps:
        raise ValueError("expected splitter, integrated or modem")
    cap = number(m["capacitance_nf"], "capacitance_nf")
    checks = [("E.4.2.6.1 L1-L2 (nF)", cap, 0, caps[config])]
    if config == "modem":
        return checks  # Only the modem input capacitance allowance applies.
    checks += [
        ("E.4.2.4 DC resistance (ohm)", number(m["dc_resistance_ohm"], "DC resistance"), 0, 40),
        ("E.4.2.5.1 L1-L2 isolation (MΩ)", number(m["isolation_mohm"], "isolation"), 10, None),
        ("E.4.2.5.2 ground isolation (MΩ)", number(m["ground_mohm"], "ground"), 10, None),
        ("E.4.2.6.2 ground (nF)", number(m["capacitance_to_ground_nf"], "ground nF"), 0, below(1)),
    ]
    loss = band(m, "insertion_db", 200, 4000)
    if 1000 not in loss:
        raise ValueError("insertion_db: missing 1000 Hz reference")
    ref = loss[1000]
    checks.append(("E.4.3.1.1 insertion at 1 kHz (dB)", ref, -1, 1))
    for start, stop, limit in ((200, 3400, 1), (3400, 4000, 1.5)):
        variation = band(m, "insertion_db", start, stop)
        peak = max(abs(x - ref) for x in variation.values())
        checks.append((f"E.4.3.1.2 variation {start}-{stop} Hz (dB)", peak, None, below(limit)))
    for start, stop, limit in ((600, 3200, 200), (200, 4000, 250)):
        delay = band(m, "added_delay_us", start, stop)
        spread = max(delay.values()) - min(delay.values())
        checks.append((f"E.4.3.1.3 delay spread {start}-{stop} Hz (µs)", spread, None, limit))
    for start, stop, minimum in ((200, 1500, 11), (1500, 2000, 10), (2000, 3400, 9)):
        rl = band(m, "return_loss_db", start, stop)
        checks.append((f"E.4.3.1.4 return loss {start}-{stop} Hz (dB)", min(rl.values()), minimum, None))
    checks.extend(distortion(m))
    balance = band(m, "balance_db", 200, 3400)
    checks.append(("E.4.3.1.6 balance at 50 mA (dB)", min(balance.values()), above(58), None))
    for start, stop, minimum in ((25000, 300000, 65), (300000, 1104000, 55)):
        attenuation = band(m, "attenuation_db", start, stop)
        checks.append((f"E.4.3.3.1 attenuation {start}-{stop} Hz (dB)",
                       min(attenuation.values()), above(minimum), None))
    load = band(m, "loading_db", 25000, 1104000)
    checks.append(("E.4.3.3.2 loading (dB)", max(load.values()), None, below(.35)))
    return checks
