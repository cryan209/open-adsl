"""Optional cross-checks: Nokia M-series Thumb code versus native Rust DSP kernels.

Set NOKIA_ROM_DIR to the archived mrouter directory and install Unicorn 2.1.
No modem, driver installation or network access is needed.
"""
from array import array
import ctypes
import math
import os
from pathlib import Path
import random
from struct import pack, unpack, unpack_from
import unittest

import bitloading
from bitloading import Entry, UNITY
import dmt
import gdmt_data
import gdmt_init
import gdmt_messages
import psd
import trellis


ROM_DIR = os.environ.get('NOKIA_ROM_DIR')


def f32(value):
    return unpack('<f', pack('<f', value))[0]


def qam_scale(width):
    """Convert unit-power QAM to the Nokia scale table's coordinate convention."""
    return gdmt_data.constellation(width)[2] * (1 << ((width - 1) // 2))


def rust_trellis(lib, table, stream):
    """Read the decoder's actual bit count, not the Python planner's capacity."""
    groups, x, y, gains, divisors, _ = trellis._plan(table, None)
    n = len(groups)
    c = gdmt_data._constellations()
    addr = dmt.address
    points = array('d', [0.0]) * (4 * n)
    data = stream.to_bytes((stream.bit_length() + 7) // 8, 'little')
    if lib.oa_trellis_encode(c, n, addr(x), addr(y), addr(gains), data, len(data), addr(points)):
        raise AssertionError('Rust encoder failed to terminate')
    decoded = ctypes.create_string_buffer(4 * n)
    count = lib.oa_trellis_decode(c, n, addr(x), addr(y), addr(points), addr(divisors), decoded)
    return count, int.from_bytes(decoded.raw, 'little')


@unittest.skipUnless(ROM_DIR, 'set NOKIA_ROM_DIR to run the Nokia/Rust comparison')
class NokiaRust(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.nokia_m1122 import Channel, modem_images
        cls.lib = dmt.native()
        if cls.lib is None:
            raise RuntimeError('build and enable the native Rust DSP library; no Python fallback')
        images = {}
        for name in ('1-Gx1x2210.R09', 'Gx1x2230.R04'):
            images.update(modem_images((Path(ROM_DIR) / name).read_bytes()))
        if set(images) != {'early_1', 'late_1', 'slot_2'}:
            raise ValueError('expected both slot-1 generations and slot 2')
        cls.guests = [Channel(image, slot) for slot, image in images.items()]

    def test_native_bigi_thresholds(self):
        # Compare the complete first-pass carrier records, including the exact
        # thresholds where a strict comparison differs from a rounded SNR gap.
        sweep = range(961)  # 0..60 dB in 1/16 dB steps
        for guest in self.guests:
            for gain in range(-288, 145, 8):
                self.assertEqual(guest.message_gain(gain), round(UNITY * 10 ** (gain / 320)))
            for active in (False, True):
                guest.capability(active)
                for coding in range(3):
                    thresholds = unpack_from('<15h', guest.image, guest.table(coding, 0))
                    results = []
                    for start in range(0, len(sweep), 255):
                        results.extend(guest.load_tones(sweep[start:start + 255], coding_gain=coding))
                    for snr, actual in zip(sweep, results):
                        eligible = (b for b in range(2, 15) if snr > thresholds[b] + 96 + 8)
                        width = max(eligible, default=0)
                        needed = thresholds[width] + 96 - snr
                        gain = max(-40, 8 * math.ceil(needed / 8)) if width else 0
                        expected = (width, gain, snr + gain - thresholds[width])
                        self.assertEqual(actual, expected, (guest.slot, active, coding, snr))
                    if coding == 2:
                        # Different policies: quantify the difference, don't demand equality.
                        policy = bitloading.coding(active)
                        model = [bitloading.tone_bits(s / 16, gap_db=policy['gap_db'], max_bits=14)
                                 for s in sweep]
                        differences = sum(b != r[0] for b, r in zip(model, results))
                        self.assertEqual(differences, 375 if active else 54)

    def test_bigi_through_rust_dmt(self):
        self.assertIsNotNone(dmt.native_float_fft(512))
        # Measure a known synthetic probe symbol after a frequency-selective
        # channel. Neither the allocation nor its Q3.9 gain is supplied by Rust.
        tones = [k for k in range(32, 256) if k != 64]
        channel = {k: 10 ** (-(k - 32) / 100) * complex(0.8, 0.6) for k in tones}
        probe = {k: channel[k] * (1 + 1j) for k in tones}
        noise = {k: 0.001 * (1 - 1j) * (12 if 100 <= k <= 110 else 1) for k in tones}
        samples = dmt.synthesize({k: probe[k] + noise[k] for k in tones}, 1.0, 512)
        received = dmt.spectrum(samples)
        snrs = [None] * 255
        for k in tones:
            snrs[k - 1] = round(320 * math.log10(abs(probe[k] / (received[k] - probe[k]))))
        self.assertEqual((max(s for s in snrs if s is not None), snrs[99]), (960, 397))
        # Known timing and flat upstream response for the R-B&G exchange.
        carriers = gdmt_init.R_MSG_CARRIERS
        sent = gdmt_init.byte_bins(0, carriers)
        eq = gdmt_init.Equalizer({k: z / 64 for k, z in sent.items()}, sent, list(sent))
        capacities = {(False, 0): (1647, 211, 1647), (False, 1): (1708, 215, 1708),
                      (False, 2): (1414, 195, 1414), (True, 0): (1916, 223, 1800),
                      (True, 1): (1941, 223, 1825), (True, 2): (1770, 223, 1654)}
        for active in (False, True):
            for coding in range(3):
                reference = None
                for guest in self.guests:
                    guest.capability(active)
                    rows, frame = guest.bigi(snrs, coding_gain=coding)
                    expected = [Entry(b, round(UNITY * 10 ** (gain / 320))) if s is not None else Entry()
                                for s, (b, gain, _) in zip(snrs, rows)]
                    expected[63] = Entry(0, UNITY)
                    self.assertEqual(len(frame), 512)
                    received_frame = bytes(eq.byte(gdmt_init.r_byte(octet), carriers) for octet in frame)
                    self.assertEqual(received_frame, frame)
                    bits = gdmt_messages.bytes_to_bits(received_frame)
                    payload = gdmt_messages.bits_to_bytes(gdmt_messages.check_crc(bits, 'R-B&G'))
                    self.assertEqual(payload, bitloading.encode('r', expected))
                    bits[0] ^= 1
                    with self.assertRaises(gdmt_messages.MessageError):
                        gdmt_messages.check_crc(bits, 'R-B&G')
                    if reference is None:
                        reference = payload
                    self.assertEqual(payload, reference)
                    # Use the modem's packed octets, not the expected entries.
                    table = bitloading.decode('r', payload)
                    gross = sum(row.bits for row in table)
                    loaded = sum(row.bits > 0 for row in table)
                    capacity = guest.payload(gross, loaded)
                    self.assertEqual((gross, loaded, capacity), capacities[active, coding])
                    self.assertEqual(table[63], Entry(0, UNITY))  # pilot restored by the modem
                    # This first pass has not normalized gains for check_down_table.
                    mean_gain = round(sum(row.gain for row in table if row.bits) / loaded)
                    self.assertNotEqual(mean_gain, table[63].gain)
                    if not active:
                        self.assertEqual(table[-1], Entry(0, UNITY))  # eligible but unloaded
                    stream = random.Random(1122 + coding).getrandbits(capacity)
                    points = (trellis.encode_bits if active else gdmt_data.map_bits)(stream, table)
                    bins = {k: points.get(k, 0j) * channel[k] + noise[k] for k in tones}
                    waveform = dmt.synthesize(bins, 1.0, 512)
                    rx = gdmt_data.QamMonitoredReceiver(512, table, {k: 1 / channel[k] for k in tones}, tones)
                    self.assertTrue(rx.native_ok)
                    sliced, recovered, _ = rx(waveform)
                    result = trellis.decode_bits(recovered, table) if active else sliced
                    self.assertEqual(result, stream, (guest.slot, active, coding))

    def test_native_full_loader(self):
        # The complete loader: BiGi first pass, then power redistribution under
        # a 20 dBm budget at -40 dBm/Hz. The 2210 and slot-2 code is identical;
        # 2230 adds a 12 dB margin above bin 190 and a 1.5 dB power boost.
        rng = random.Random(3248)
        snrs = [None] * 255
        for k in range(32, 256):
            if k != 64:
                snrs[k - 1] = min(960, max(0, round(16 * (55 - 0.15 * (k - 32) + rng.gauss(0, 2)))))
        totals = {'early': {(False, 0): 1926, (False, 1): 1996, (False, 2): 1675,
                            (True, 0): 2209, (True, 1): 2235, (True, 2): 2039},
                  'late': {(False, 0): 1814, (False, 1): 1881, (False, 2): 1562,
                           (True, 0): 2095, (True, 1): 2120, (True, 2): 1929}}
        pilots = {'early': {(False, 0): 511, (False, 1): 511, (False, 2): 511,
                            (True, 0): 511, (True, 1): 512, (True, 2): 512},
                  'late': {(False, 0): 521, (False, 1): 522, (False, 2): 523,
                           (True, 0): 522, (True, 1): 522, (True, 2): 521}}
        boosted = False
        for active in (False, True):
            for coding in range(3):
                rows = {}
                for guest in self.guests:
                    guest.capability(active)
                    late = guest.slot == 'late_1'
                    thresholds = unpack_from('<15h', guest.image, guest.table(coding, 0))
                    status, result, reports, log = guest.bit_load(snrs, coding_gain=coding)
                    rows[guest.slot] = result
                    self.assertEqual(status, 1, (guest.slot, active, coding))
                    self.assertFalse([m for m in log if 'bits' in m], log)
                    loaded = [(k, s, r) for k, (s, r) in enumerate(zip(snrs, result), 1) if r[0]]
                    total = sum(r[0] for _, _, r in loaded)
                    self.assertEqual(reports[0][:2], (total, len(loaded)))
                    self.assertEqual(total, totals['late' if late else 'early'][active, coding])
                    self.assertTrue(all(s is not None for _, s, _ in loaded))
                    for k, snr, (bits, gain, residual) in loaded:
                        self.assertEqual(residual, snr + gain - thresholds[bits])
                        self.assertTrue(gain % 8 == 0 and -40 <= gain <= 40, gain)
                        self.assertGreaterEqual(residual, 192 if late and k > 190 else 96, k)
                    # Redistribution is power limited: many tones still have SNR
                    # for another bit within +2.5 dB.
                    spare = sum(r[0] < 14 and s + 40 - thresholds[max(2, r[0] + 1)] >= 96
                                for s, r in zip(snrs, result) if s is not None)
                    self.assertGreater(spare, 40)
                    # Pack the final rows with the modem's own B&G code. With bin 64
                    # inactive it writes a unity pilot; G.992.1 7.11.1.2 wants
                    # g64 = gsync. The full run's final allocator gives it -0.5 dB.
                    _, frame = guest.bigi(snrs, coding_gain=coding, rows=result)
                    bits = gdmt_messages.bytes_to_bits(frame)
                    table = bitloading.decode('r', gdmt_messages.bits_to_bytes(
                        gdmt_messages.check_crc(bits, 'R-B&G')))
                    expected = [Entry(b, round(UNITY * 10 ** (g / 320))) if s is not None else Entry()
                                for s, (b, g, _) in zip(snrs, result)]
                    expected[63] = Entry(0, UNITY)
                    self.assertEqual(list(table), expected)
                    self.assertTrue(all(e.bits != 1 and e.bits <= 14 for e in table))
                    # gsync is the RMS loaded gain (A.1.2.3.4). 2210 keeps mean power at
                    # unity, so its pilot is at most one code off; 2230's boost is not.
                    gsync = round(psd.gsync(table) * UNITY)
                    self.assertEqual(gsync, pilots['late' if late else 'early'][active, coding])
                    self.assertEqual(table[63] == Entry(0, gsync), gsync == UNITY)
                    power = sum(10 ** (gain / 160) for _, _, (_, gain, _) in loaded)
                    if late:
                        self.assertLessEqual(power, len(loaded) * 10 ** (24 / 160))
                        boosted |= power > len(loaded)
                    else:
                        self.assertLessEqual(power, len(loaded))
                        first = guest.load_tones(snrs, coding_gain=coding)
                        self.assertGreater(total, sum(r[0] for r in first) + 100)
                self.assertEqual(rows['early_1'], rows['slot_2'])
                self.assertNotEqual(rows['early_1'], rows['late_1'])
        self.assertTrue(boosted)

    def test_trellis_payload(self):
        rng = random.Random(1122)
        for guest in self.guests:
            guest.capability(True)
        for loaded in range(4, 256):
            for widths in ([8] * loaded, [rng.randrange(2, 15) for _ in range(loaded)]):
                gross = sum(widths)
                counts = [guest.payload(gross, loaded) for guest in self.guests]
                self.assertEqual(counts, [counts[0]] * 3)
                # Set the highest expected bit so loss of a partial byte is visible.
                stream = rng.getrandbits(counts[0]) | (1 << (counts[0] - 1))
                table = [Entry(width, UNITY) for width in widths]
                count, result = rust_trellis(self.lib, table, stream)
                self.assertEqual(count, counts[0], (loaded, gross))
                self.assertEqual(result, stream, (loaded, gross))

    def test_swapped_tones_through_rust_dmt(self):
        # Four six-tone batches; each adjacent pair trades a bit, keeping the
        # trellis payload constant. This is a synthetic line, not a SACHEM FFT.
        self.assertIsNotNone(dmt.native_float_fft(512))
        tones = tuple(range(37, 61))
        channel = {k: complex(0.5 + k / 128, (k - 48) / 64) for k in tones}
        old = dict(zip(tones, (b for w in range(2, 14) for b in (w, w + 1))))
        for guest in self.guests:
            guest.capability(True)
            rng = random.Random(2230)
            widths = old.copy()
            stale_errors = 0
            eq = {k: qam_scale(widths[k]) / channel[k] for k in tones}
            for start in range(0, len(tones), 6):
                stale = eq.copy()
                for i, k in enumerate(tones[start:start + 6]):
                    step = 1 if i % 2 == 0 else -1
                    eq[k] = guest.feq_step(widths[k], step, eq[k])
                    widths[k] += step
                table = [Entry(widths[k], UNITY) if k in widths else Entry() for k in range(1, 256)]
                receiver = gdmt_data.QamMonitoredReceiver(512, table, eq, tones)
                control = gdmt_data.QamMonitoredReceiver(512, table, stale, tones)
                self.assertTrue(receiver.native_ok and control.native_ok)
                capacity = guest.payload(sum(widths.values()), len(tones))
                for _ in range(8):
                    stream = rng.getrandbits(capacity)
                    points = trellis.encode_bits(stream, table)
                    # Express the received bins in the guest's lattice units.
                    bins = {k: points[k] * channel[k] / qam_scale(widths[k]) for k in tones}
                    samples = array('d', dmt.synthesize(bins, 1.0, 512))
                    updated = receiver(samples)[1]
                    unchanged = control(samples)[1]
                    self.assertLess(max(abs(updated[k] / points[k] - 1) for k in tones), 1e-6)
                    self.assertGreater(max(abs(unchanged[k] / points[k] - 1) for k in tones), 0.1)
                    self.assertEqual(trellis.decode_bits(updated, table), stream, (guest.slot, start))
                    stale_errors += trellis.decode_bits(unchanged, table) != stream
            # Low-order QAM can tolerate a stale gain without a decision error.
            self.assertGreater(stale_errors, 0, guest.slot)

    def test_qam_and_bit_swap(self):
        # Map every label, then read the smallest axis magnitude (one lattice unit).
        # Rust consumes the project's shared constellation table, not the Nokia data.
        scales = {}
        offsets = {'early_1': 0x390b4, 'late_1': 0x3fc60, 'slot_2': 0x27e8c}
        for width in range(2, 15):
            count = 1 << width
            table = [Entry(width, UNITY)] * count
            order = list(range(1, count + 1))
            # Pack in groups of eight labels to avoid quadratic big-integer shifts.
            stream = int.from_bytes(b''.join(
                sum((start + i) << (width * i) for i in range(min(8, count))).to_bytes(width, 'little')
                for start in range(0, count, 8)), 'little')
            points = gdmt_data.map_bits(stream, table, order)
            self.assertEqual(len(set(points.values())), count)
            unit = min(abs(z.real) for z in points.values())
            scale = scales[width] = f32(unit * (1 << ((width - 1) // 2)))
            for guest in self.guests:
                offset = offsets[guest.slot] + 4 * width
                self.assertEqual(pack('<f', scale), guest.image[offset:offset + 4], (guest.slot, width))
            # Slice at the firmware's single-precision normalization, not at the
            # Rust mapper's original double-precision amplitude.
            ratio = scale / (unit * (1 << ((width - 1) // 2)))
            adjusted = {k: z * ratio for k, z in points.items()}
            self.assertEqual(gdmt_data.unmap_bits(adjusted, table, order), stream)

        for width in scales:
            for delta in (-1, 1):
                if width + delta not in scales:
                    continue
                ratio = f32(scales[width + delta] / scales[width])
                for z in (1 - 0.5j, -0.375 + 0.8125j):
                    expected = complex(f32(z.real * ratio), f32(z.imag * ratio))
                    for guest in self.guests:
                        actual = guest.feq_step(width, delta, z)
                        self.assertEqual(actual, expected, (guest.slot, width, delta, z))
