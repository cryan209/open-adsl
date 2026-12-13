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
            z = {k: v + complex(rng.gauss(0, 0.2), rng.gauss(0, 0.2)) for k, v in a}
            try:
                a, b = both(lambda: trellis.decode_bits(z, table))
            except TypeError:       # Python's _nearest finds no point (see trellis.py).
                continue
            self.assertEqual(a, b)
        with self.assertRaises(ValueError):
            trellis.encode_bits(1 << 4000, table)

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


if __name__ == "__main__":
    unittest.main()
