"""Offline D50 14-POTS tone-8 measurement experiment on signed PCM."""
import argparse
from cmath import exp
from math import log2, tau
from pathlib import Path
from struct import unpack


def log2q8(value):
    """0x1b6e8, dropping all but the first eight fractional mantissa bits."""
    if value <= 0:
        raise ValueError("no power to measure")
    exponent = value.bit_length() - 1
    index = (value << 8 >> exponent) - 256
    return 256 * exponent + int(256 * log2(1 + index / 256))


def reverb_gain_request(samples, previous=6):
    """Later CREVERB1 nominal update, excluding retry and oscillation handling."""
    if len(samples) != 512 or not 0 <= previous <= 37:
        raise ValueError("expected 512 samples and gain in 0..37 dB")
    energy = sum(x*x for x in samples)
    step = ((0x2700 - log2q8(energy)) * 3) >> 8
    return min(37, max(0, previous + step - 17))


def tone_power(re, im):
    """0xcad8, saturated high halves and separate shifts after squaring."""
    def component(x):
        high = min(32767, max(-32768, x >> 8))
        return high * high >> 1
    return component(re) + component(im)


def loop_feet(power, gain):
    """0x9f80 with the tone-8 calibration pair from 14-POTS 3 50 0."""
    corrected = log2q8(power) - 85 * gain - 0xE00
    return min(30000, max(0, 11668 - ((corrected * 1132) >> 8)))


def activation_gain(power, gain=18):
    """C_ACTMON starts at 18 dB. C_T1ACT substate 3 can clear it."""
    return 0 if power > 0x9C4000 else gain


def bin_value(block, tone):
    """Reference DFT of one tone with assumed 1/N scaling after << 9."""
    size = len(block)
    if size not in (64, 128):
        raise ValueError("expected a 64 or 128 point block")
    value = sum(x * exp(-1j * tau * tone * i / size) for i, x in enumerate(block))
    value *= 512 // size
    return complex(round(value.real), round(value.imag))


def bin_power(block, tone=8):
    value = bin_value(block, tone)
    return tone_power(int(value.real), int(value.imag))


def replay(samples, gain, size=64):
    """Aligned blocks at fixed applied gain. Assume a 1/N FFT after << 9."""
    if size not in (64, 128) or len(samples) < 512 or len(samples) % size:
        raise ValueError("need at least 512 samples in complete 64 or 128 point blocks")
    if not 0 <= gain <= 37:
        raise ValueError("expected applied gain in 0..37 dB")
    average = 0
    for start in range(0, len(samples), size):
        block = samples[start:start + size]
        power = bin_power(block)
        average += (power - average) >> 5
    return average, loop_feet(average, gain) if average else None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pcm", type=Path, help="mono signed little-endian 16-bit samples")
    parser.add_argument("--gain", type=int, required=True, help="applied gain in dB")
    parser.add_argument("--size", choices=(64, 128), type=int, default=64)
    args = parser.parse_args()
    raw = args.pcm.read_bytes()
    if len(raw) % 2:
        parser.error("incomplete PCM sample")
    samples = unpack(f"<{len(raw)//2}h", raw)
    try:
        power, feet = replay(samples, args.gain, args.size)
        request = activation_gain(bin_power(samples[:args.size]), args.gain)
    except ValueError as error:
        parser.error(str(error))
    print(f"first_block_state3_gain_db={request} tone8_power={power} estimated_feet={feet}")
