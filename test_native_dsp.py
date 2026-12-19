"""The native kernels (native/, Rust) against dmt's Python code, bit for bit."""
from array import array
import math
import random
import unittest

import dmt

BUILT = dmt.native() is not None


def bits(values):
    """Exact float identity, signed zeros included."""
    return [(complex(v).real.hex(), complex(v).imag.hex()) for v in values]


@unittest.skipUnless(BUILT, "native kernels not built (cargo build --release "
                             "--manifest-path native/Cargo.toml)")
class NativeKernelTests(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(7)

    def python(self, f, *args):
        previous = dmt.use_native(False)
        try:
            return f(*args)
        finally:
            dmt.use_native(previous)

    def test_fft_real_and_complex(self):
        for n in (2, 8, 64, 512, 4096, 8192):
            real = [self.rng.gauss(0, 1) for _ in range(n)]
            cplx = [complex(self.rng.gauss(0, 1), self.rng.gauss(0, 1)) for _ in range(n)]
            for x in (real, array("d", real), tuple(real), cplx):
                self.assertEqual(bits(dmt.float_fft(x)), bits(dmt.python_fft(x)), n)

    def test_spectrum(self):
        for n in (64, 512, 4096, 8192):
            x = array("d", (self.rng.uniform(-1, 1) for _ in range(n)))
            x[0] = -0.0
            self.assertEqual(bits(dmt.spectrum(x)), bits(self.python(dmt.spectrum, x)), n)

    def test_synthesize(self):
        for n in (512, 4096, 8192):
            bins = {k: complex(self.rng.choice((-3, -1, 1, 3)), self.rng.choice((-1, 1))) * 0.7
                    for k in self.rng.sample(range(1, n // 2), n // 4)}
            fast, slow = dmt.synthesize(bins, 0.01, n), self.python(dmt.synthesize, bins, 0.01, n)
            self.assertEqual([v.hex() for v in fast], [v.hex() for v in slow], n)
            with self.assertRaises(ValueError):
                dmt.synthesize({n // 2: 1}, 1.0, n)

    def test_bad_size(self):
        with self.assertRaises(ValueError):
            dmt.float_fft([0.0] * 12)

    def test_switch(self):
        self.assertTrue(dmt.use_native(False))
        self.assertIsNone(dmt.native())
        dmt.use_native(True)
        self.assertIsNotNone(dmt.native())


@unittest.skipUnless(BUILT, "native kernels not built")
class NativeStageTests(unittest.TestCase):
    """vdsl2_init's line and SOC stages, native against Python."""

    def setUp(self):
        import vdsl2_init
        import vdsl2_soc
        self.init, self.soc = vdsl2_init, vdsl2_soc
        self.rng = random.Random(11)

    def tearDown(self):
        dmt.use_native(True)

    def line(self):
        import g9961
        loop = g9961.Loop("26 AWG 500 m", [("section", 26, 500)])
        return self.init.StreamLine("down", loop, 100, -140.0, 5, self.init.PROFILE)

    def test_medley_symbols_and_noise(self):
        tones = self.init.base.tones_of("down", self.init.PROFILE)
        amp = {k: 0.5 + self.rng.random() for k in tones}
        streams = []
        for native in (True, False):
            dmt.use_native(native)
            line = self.line()
            for i, octets in enumerate((b"\x7e\x7e", b"\x01\x93", b"\xff\x00", b"\x5a")):
                line.medley(octets, i * 977, tones, amp)
            line.quiet(50)
            streams.append(line.samples.tobytes())
        self.assertEqual(streams[0], streams[1])

    def test_equalizer_and_soc_decisions(self):
        init, soc = self.init, self.soc
        tones = tuple(init.base.tones_of("down", init.PROFILE)[:600])
        results = []
        for native in (True, False):
            dmt.use_native(native)
            rng = random.Random(3)
            e = init.Endpoint.__new__(init.Endpoint)
            e.profile, e.rx_tones, e.watch_silence = init.PROFILE, tones, False
            e._last_z = e._eq_cache = e._w_cache = None
            e.inverse = {k: complex(rng.gauss(0, 1), rng.gauss(0, 1)) for k in tones}
            e.weight = {k: rng.random() for k in tones}
            got = []
            for symbol in range(6):
                e.pos = 0
                window = array("d", (rng.gauss(0, 0.01) for _ in range(init.PROFILE.symbol)))
                gen = e._symbol()
                next(gen)
                try:
                    gen.send(window)
                except StopIteration as stop:
                    z = stop.value
                start = symbol * 4100 % soc.SCRAMBLER_PERIOD
                got.append(([(v.real.hex(), v.imag.hex()) for v in z.values()],
                            e.read_octets(z, tones, start, 2), e.read_octets(z, tones, 0, 1)))
            results.append(got)
        self.assertEqual(results[0], results[1])

    def test_initialization_matches(self):
        # Discovery into training, both ways: identical samples, SNRs and states.
        def run(native):
            dmt.use_native(native)
            r = self.init.initialize(limit=6000)
            o, rr = r.central, r.remote
            return (o.line_out.samples.tobytes(), rr.line_out.samples.tobytes(),
                    sorted(o.cd_snr.items()), sorted(rr.cd_snr.items()), rr.ele,
                    o.states, rr.states)
        self.assertEqual(run(True), run(False))


def both(fn):
    """fn() with the native kernels, then with the Python code."""
    try:
        dmt.use_native(True)
        a = fn()
        dmt.use_native(False)
        return a, fn()
    finally:
        dmt.use_native(True)


@unittest.skipUnless(BUILT, "native kernels not built")
class NativeG992Tests(unittest.TestCase):
    """trellis, Reed-Solomon, CRC-8, noise and clocked sampling, native
    against Python."""

    def test_uncoded_qam(self):
        from bitloading import Entry
        from gdmt_data import constellation, map_bits, unmap_bits

        rng = random.Random(29)
        widths = (0, *range(2, 16), 0, 3)
        table = tuple(Entry(b, rng.randrange(50, 4096) if b else 0) for b in widths)
        order = list(range(1, len(table) + 1))
        rng.shuffle(order)
        for ordering in (None, tuple(order)):
            for _ in range(14):
                stream = rng.getrandbits(sum(widths))
                points, reference = both(lambda: map_bits(stream, table, ordering))
                self.assertEqual(list(points.items()), list(reference.items()))
                self.assertEqual(both(lambda: unmap_bits(points, table, ordering)), (stream, stream))
                noisy = {k: z + complex(rng.gauss(0, 0.3), rng.gauss(0, 0.3)) for k, z in points.items()}
                self.assertEqual(*both(lambda: unmap_bits(noisy, table, ordering)))

        # Decision boundaries, clipped square lattices, and missing corners
        # in cross constellations that are too large for the local search.
        for b in (2, 3, 4, 9, 13, 15):
            _, _, scale, limit = constellation(b)
            coords = (-4 * limit, -limit, -2, 0, 2, limit, 4 * limit)
            points = {k: complex(x * scale, y * scale) for k, (x, y) in
                      enumerate(((x, y) for x in coords for y in coords), 1)}
            bitmap = (Entry(b, 512),) * len(points)
            self.assertEqual(*both(lambda: unmap_bits(points, bitmap)))

        self.assertEqual(both(lambda: map_bits(0, (Entry(),))), ({}, {}))
        self.assertEqual(both(lambda: unmap_bits({}, (Entry(),))), (0, 0))
        with self.assertRaisesRegex(ValueError, "capacity"):
            map_bits(4, (Entry(2, 512),))
        with self.assertRaises(ZeroDivisionError):
            unmap_bits({1: 0j}, (Entry(2, 0),))
        with self.assertRaises(ValueError):
            unmap_bits({1: complex(float("nan"), 0)}, (Entry(2, 512),))

    def test_qam_transmit_window(self):
        from types import SimpleNamespace
        from bitloading import Entry
        from gdmt_data import QamWindowTransmitter, map_bits

        rng = random.Random(53)
        table = (Entry(3, 250), Entry(), Entry(15, 4000), Entry(9, 620), Entry(2, 0))
        order = (3, 2, 4, 1, 5)
        gain = {1: 0.8, 2: 0.1, 3: 0.52, 4: 0.15, 5: 1.0, 21: 0.0}
        amplitude = {k: 0.91 + 0.013 * k for k in gain}
        fixed, extra = {2: 1 + 1j}, {2: -1 + 1j, 4: 1 - 1j, 21: -1j}
        value, scale = rng.getrandbits(29), 0.47
        for size, prefix in ((64, 0), (dmt.N, 32), (8192, 640)):
            profile = SimpleNamespace(size=size, prefix=prefix)
            for bitmap in ((), table):
                stream = value if bitmap else 0
                tx = QamWindowTransmitter(profile, bitmap, gain, scale, order,
                                          fixed=fixed, amplitude=amplitude)
                for additional in (None, extra):
                    bins = map_bits(stream, bitmap, order) | fixed | (additional or {})
                    expected = dmt.with_prefix(
                        dmt.synthesize({k: z * amplitude[k] * gain[k] for k, z in bins.items()},
                                       scale, size), profile)
                    expected = bits(expected)
                    self.assertEqual(both(lambda: bits(tx(stream, additional))), (expected, expected))

        previous = dmt.use_backend(dmt.python_fft)
        try:
            profile = SimpleNamespace(size=dmt.N, prefix=32)
            tx = QamWindowTransmitter(profile, table, gain, scale, order, fixed=fixed)
            calls = []
            dmt.use_backend(lambda samples: calls.append(len(samples)) or dmt.python_fft(samples))
            tx(value, extra)
            self.assertEqual(calls, [dmt.N])
        finally:
            dmt.use_backend(previous)
        with self.assertRaises(ValueError):
            tx(1 << 29)
        with self.assertRaises(ValueError):
            tx(value, {profile.size // 2: 1j})

    def test_qam_receive_window(self):
        from bitloading import Entry
        from gdmt_data import QamWindowReceiver, map_bits, unmap_bits

        rng = random.Random(67)
        table = (Entry(3, 701), Entry(), Entry(8, 105), Entry(15, 293))
        order = (4, 2, 1, 3)
        gains = {1: 0.61, 3: 0.29, 4: 0.73}
        complex_gains = {k: g * complex(0.6, 0.8) for k, g in gains.items()}
        for size in (64, dmt.N, 8192):
            for divide in (False, True):
                attenuation = gains if divide else complex_gains
                eq = gains if divide else {k: 1 / v for k, v in attenuation.items()}
                rx = QamWindowReceiver(size, table, eq, order, divide=divide)
                value = rng.getrandbits(26)
                points = map_bits(value, table, order)
                clean = array("d", dmt.synthesize({k: z * attenuation[k] for k, z in points.items()},
                                                   1.0, size))
                self.assertEqual(both(lambda: rx(clean)), (value, value))
                noise = [rng.gauss(0, 5) for _ in clean]
                self.assertEqual(*both(lambda: rx(noise)))
                with self.assertRaises(ValueError):
                    rx(clean[:-1])

        # A user-selected FFT backend at the default size still gets called.
        seen = []
        bins = [0j] * dmt.N
        for k, z in points.items():
            bins[k] = z
        previous = dmt.use_backend(lambda samples: seen.append(len(samples)) or bins)
        try:
            rx = QamWindowReceiver(dmt.N, table, {k: dmt.N / 2 for k in gains}, order)
            self.assertEqual(rx([0.] * dmt.N), unmap_bits(points, table, order))
            self.assertEqual(seen, [dmt.N])
        finally:
            dmt.use_backend(previous)

    def test_qam_one_bit_tones(self):
        # VDSL2 tables may load one bit (G.993.2 10.3.3.2.2.1); the uncoded
        # native map and slicers use the 1-bit table like the Python code.
        from types import SimpleNamespace
        from bitloading import Entry
        from gdmt_data import (QamMonitoredReceiver, QamWindowReceiver, QamWindowTransmitter,
                               _uncoded_plan, map_bits)

        rng = random.Random(91)
        table = (Entry(1, 512), Entry(11, 529), Entry(), Entry(1, 300), Entry(15, 128))
        order = (4, 1, 5, 2)
        self.assertIsNotNone(_uncoded_plan(table, order)[1])
        attenuation = {k: 0.4 * complex(0.6, 0.8) * (1 + k / 10) for k in (1, 2, 4, 5)}
        eq = {k: 1 / z for k, z in attenuation.items()}
        for size in (64, 8192):
            rx = QamWindowReceiver(size, table, eq, order)
            monitored = QamMonitoredReceiver(size, table, eq | {3: 1.0}, (1, 2, 3, 4, 5), order)
            for _ in range(20):
                value = rng.getrandbits(28)
                points = map_bits(value, table, order)
                clean = array("d", dmt.synthesize({k: z * attenuation[k] for k, z in points.items()},
                                                  1.0, size))
                self.assertEqual(both(lambda: rx(clean)), (value, value))
                self.assertEqual(both(lambda: monitored(clean)[0]), (value, value))
                noise = array("d", (v + rng.gauss(0, 0.05) for v in clean))
                self.assertEqual(*both(lambda: rx(noise)))
                far = array("d", (rng.gauss(0, 50) for _ in clean))
                self.assertEqual(*both(lambda: rx(far)))
            profile = SimpleNamespace(size=size, prefix=size // 16)
            tx = QamWindowTransmitter(profile, table, {k: 1.0 for k in range(1, 6)}, 0.5, order)
            value = rng.getrandbits(28)
            self.assertEqual(*both(lambda: bits(tx(value))))

    def test_qam_monitored_receiver(self):
        from bitloading import Entry
        from gdmt_data import QamMonitoredReceiver, unmap_bits

        rng = random.Random(78)
        table = (Entry(3, 491), Entry(), Entry(8, 1900), Entry(15, 245))
        order = (4, 2, 1, 3)
        monitor = (3, 6, 1, 4, 2, 8)  # Not the QAM extraction order; includes unloaded tones.
        eq = {k: complex(rng.random(), rng.random()) for k in monitor}
        size = 8192
        rx = QamMonitoredReceiver(size, table, eq, monitor, order)
        data = array("d", (rng.gauss(0, 3) for _ in range(size)))
        (native, native_z, power), (reference, reference_z, expected_power) = both(lambda: rx(data))
        self.assertEqual(native, reference)
        self.assertEqual(bits(native_z.values()), bits(reference_z.values()))
        self.assertEqual(native, unmap_bits(native_z, table, order))
        self.assertAlmostEqual(power, expected_power, delta=1e-15)

    def test_trellis(self):
        import trellis
        from bitloading import Entry
        rng = random.Random(5)
        for trial in range(60):
            n = rng.randrange(8, 120)
            table = tuple(Entry(rng.choice((0, 2, 3, 4, 5, 7, 8, 9, 11, 13, 14, 15)),
                                rng.randrange(300, 1200)) for _ in range(n))
            bits = {i: e.bits for i, e in enumerate(table, 1)}
            if sum(1 for b in bits.values() if b) < 4:
                continue
            stream = rng.getrandbits(trellis.data_bits(bits))
            a, b = both(lambda: list(trellis.encode_bits(stream, table).items()))
            self.assertEqual(a, b)
            noise = rng.choice((0.2, 1.0, 3.0))     # 3: well past the 15-bit cross's corners.
            z = {k: v + complex(rng.gauss(0, noise), rng.gauss(0, noise)) for k, v in a}
            a, b = both(lambda: trellis.decode_bits(z, table))
            self.assertEqual(a, b)
        with self.assertRaises(ValueError):
            trellis.encode_bits(1 << 4000, table)

    def test_coded_waveform_and_psd(self):
        from bitloading import Entry
        from psd import TransmitMonitor
        from trellis import data_bits, encode

        rng = random.Random(561)
        for pilot in (None, 64):
            fast = TransmitMonitor("C" if pilot else "R", 0.2)
            reference = TransmitMonitor(fast.rules.side, 0.2)
            fast.g_sync = reference.g_sync = 1.0
            for usable in (30, 99, 179):
                loading = [Entry(rng.choice((0, 2, 6, 9, 13, 15)), rng.randrange(0, 1000))
                           for _ in range(200)]
                loading = loading[:usable] + [Entry(0, 512)] * (200 - usable)
                loading[0] = Entry(3, 462)
                need = data_bits({k: e.bits for k, e in enumerate(loading, 1)})
                loading[0] = Entry(3 + (-need) % 8, 462)
                table = tuple(loading)
                for _ in range(9):
                    frame = rng.randbytes((need + 7) // 8)
                    pcm = fast.coded_symbol(frame, table, pilot)
                    previous = dmt.use_native(False)
                    try:
                        bins = encode(frame, table)
                        if pilot is not None:
                            bins[pilot] = complex(1, 1) * table[pilot - 1].gain / 512
                        expected = reference.data_symbol(
                            bins, table, dmt.with_prefix(dmt.synthesize(bins, 0.2)))
                    finally:
                        dmt.use_native(previous)
                    self.assertEqual([v.hex() for v in pcm], [v.hex() for v in expected])
                self.assertEqual(fast.psd().keys(), reference.psd().keys())
                for k, p in fast.psd().items():
                    if p == -math.inf:
                        self.assertEqual(p, reference.psd()[k])
                    else:
                        self.assertAlmostEqual(p, reference.psd()[k], delta=1e-12)
                self.assertEqual(fast.report(), reference.report())

    def test_aal5_crc(self):
        from aal5 import MAX_PDU, crc32

        rng = random.Random(48)
        self.assertEqual(crc32(b"123456789"), 0xFC891918)
        for size in (0, 1, 47, 48, 576, 1500, 4096, MAX_PDU):
            data = rng.randbytes(size)
            native, reference = both(lambda: crc32(data))
            self.assertEqual(native, reference, size)

    def test_reed_solomon_and_crc(self):
        import gdmt_data
        import rs
        rng = random.Random(9)
        for trial in range(100):
            r = rng.choice((2, 4, 8, 16))
            m = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 255 - r)))
            a, b = both(lambda: rs.encode(m, r))
            self.assertEqual(a, b)
            word = bytearray(m + a)
            for _ in range(rng.randrange(0, r)):
                word[rng.randrange(len(word))] ^= rng.randrange(1, 256)

            def decode():
                try:
                    return rs.decode(bytes(word), r)
                except rs.DecodeFailure as e:
                    return str(e)
            a, b = both(decode)
            self.assertEqual(a, b)
            self.assertEqual(*both(lambda: gdmt_data.crc8(m)))

    def test_rs_decoder_at_correction_limit(self):
        import rs

        rng = random.Random(63)
        # Include odd parity counts, shortened words and the maximum length.
        for n, r in ((1, 1), (2, 2), (10, 3), (34, 16), (255, 32), (255, 254), (255, 255)):
            with self.subTest(n=n, r=r):
                message = bytes(rng.randrange(256) for _ in range(n - r))
                encoded = message + rs.encode(message, r)
                self.assertEqual(both(lambda: rs.decode(encoded, r)), ((message, 0),) * 2)
                word = bytearray(encoded)
                for p in rng.sample(range(n), r // 2):
                    word[p] ^= rng.randrange(1, 256)
                self.assertEqual(both(lambda: rs.decode(word, r)), ((message, r // 2),) * 2)

        # The syndrome ratio is α^-1, so the apparent error would be at
        # degree 254, outside this shortened word.
        word = bytes([0, 0, 0, 1, 3])

        def failure():
            with self.assertRaises(rs.DecodeFailure) as error:
                rs.decode(word, 2)
            return str(error.exception)

        self.assertEqual(both(failure), ("error locations outside the codeword",) * 2)

    def test_streaming_scrambler(self):
        from gdmt_data import Scrambler

        rng = random.Random(26)
        chunks = [bytes(rng.randrange(256) for _ in range(n)) for n in (0, 1, 2, 223, 0, 8, 255)]

        def stream(chunks, descramble=False):
            codec = Scrambler(descramble)
            codec.state = 0x127fbd
            return [(codec(chunk), codec.state) for chunk in chunks]

        encoded, reference = both(lambda: stream(chunks))
        self.assertEqual(encoded, reference)
        decoded, reference = both(lambda: stream([data for data, _ in encoded], True))
        self.assertEqual(decoded, reference)
        self.assertEqual([data for data, _ in decoded], chunks)
        self.assertEqual([state for _, state in decoded], [state for _, state in encoded])

    def test_vdsl_interleaver_streaming(self):
        from vdsl2_pmstc import Deinterleaver, Interleaver

        rng = random.Random(41)
        for block, depth in ((1, 1), (5, 3), (8, 31), (255, 64)):
            with self.subTest(block=block, depth=depth):
                span = (block - 1) * (depth - 1)
                payload = bytes(rng.randrange(256) for _ in range(5 * block))
                data = payload + bytes(span)
                reference = bytearray(len(data))
                for i, byte in enumerate(payload):
                    reference[i + (depth - 1) * (i % block)] = byte

                def transport(switch=False):
                    tx, rx = Interleaver(block, depth), Deinterleaver(block, depth)
                    wire, output = bytearray(), bytearray()
                    cut = len(data) // 2
                    for start, stop in ((0, cut), (cut, len(data))):
                        if switch and start:
                            dmt.use_native(False)
                        for i in range(start, stop, 197):
                            self.assertEqual(tx.push(b""), b"")
                            chunk = tx.push(memoryview(data)[i:min(i + 197, stop)])
                            wire.extend(chunk)
                            # Different chunk boundaries at the receiver.
                            output.extend(rx.push(chunk[:37]))
                            output.extend(rx.push(chunk[37:]))
                    return wire, output

                native, python = both(transport)
                self.assertEqual(native, python)
                self.assertEqual(native[0], reference)
                self.assertTrue(native[1].startswith(payload))
                self.assertEqual(native[1][len(payload):], bytes(len(native[1]) - len(payload)))
                try:
                    self.assertEqual(transport(switch=True), native)
                finally:
                    dmt.use_native(True)

    def test_gauss(self):
        def draw():
            rng = random.Random(4)
            rng.gauss(0, 1)                     # Leaves gauss_next pending.
            x = [math.sin(i) for i in range(1001)]
            out = dmt.gauss_add(rng, x, 0.7, 0.003)
            out = [0.7 * v + rng.gauss(0, 0.003) for v in x] if out is None else list(out)
            return out, rng.getstate()
        a, b = both(draw)
        self.assertEqual(a, b)

    def test_clocked_reads(self):
        from clock_recovery import Sampler, Waveform
        from dmt import N, SYMBOL, synthesize, with_prefix
        import gdmt_init

        def go():
            rng = random.Random(8)
            link = gdmt_init.Link(37, 0.8, 0.01, seed=3)
            link.sampler = Sampler(70)
            link.clock_training = True
            link.write([0.0] * 3 * SYMBOL)
            link.add_outage(3 * SYMBOL + 900, 300)
            for i in range(6):
                bins = {k: complex(rng.choice((-1, 1)), rng.choice((-1, 1))) for k in range(6, 200)}
                x = with_prefix(synthesize(bins, 1.0))
                clip = 0.02 if i == 3 else None
                link.write(Waveform(x, bins if i % 2 else None, 1.0, clip) if i != 4 else x)
            reads = []
            for i, rate in enumerate((0.0, 3e-5, -2e-5, 1e-5, 0.0)):
                reads.append(link.read_clocked(SYMBOL, 0.3 * i, rate, fft_only=i == 2))
            return reads, link.rng.getstate(), link.taken
        a, b = both(go)
        self.assertEqual(a, b)


@unittest.skipUnless(BUILT, "native kernels not built")
class NativeGdmtInterleaverTests(unittest.TestCase):
    def test_streaming_interleavers_match_reference(self):
        from gdmt_data import Deinterleaver, Interleaver

        for lengths, depth in (((1,), 1), ((30,), 16), ((187, 184), 64),
                               ((32, 9), 8), ((10,), 511), ((14,), 9)):
            with self.subTest(lengths=lengths, depth=depth):
                rng = random.Random(129)
                previous = dmt.use_native(False)
                try:
                    tx = Interleaver(lengths, depth)
                    ref = Deinterleaver(lengths, depth)
                finally:
                    dmt.use_native(previous)
                fast = Deinterleaver(lengths, depth)
                fast_tx = Interleaver(lengths, depth)
                self.assertIsNotNone(fast._native)
                self.assertIsNotNone(fast_tx._native)
                wire = bytearray()
                for j in range(depth + 24):
                    word = bytes(rng.randrange(256) for _ in range(lengths[j % len(lengths)]))
                    block = tx.push(word)
                    self.assertEqual(fast_tx.push(word), block)
                    wire.extend(block)
                offset = 0
                while offset < len(wire):
                    n = rng.randrange(0, 3 * max(lengths) + 1)
                    erased = rng.randrange(5) == 0
                    data = wire[offset:offset+n]
                    self.assertEqual(fast.push_with_erasures(data, erased),
                                     ref.push_with_erasures(data, erased))
                    self.assertEqual((fast.next_slot, fast.next_codeword),
                                     (ref.next_slot, ref.next_codeword))
                    offset += n


if __name__ == "__main__":
    unittest.main()
