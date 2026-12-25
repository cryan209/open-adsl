"""The 502T bench's copper pair and programmed receive path. No firmware needed."""

import cmath
import math
import random
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import dmt
import g9961
import gdmt_data
import gdmt_training
import psd
from gdmt_init import AnnexA, Central, Link, Profile
from tools.ar7 import line, loop
from tools.ar7.line import Noise, TrainingPeer, rebuild, spread_options


class FirTests(unittest.TestCase):
    def test_kernel_and_python_agree(self):
        rng = random.Random(1)
        taps = [rng.gauss(0, 1) for _ in range(33)]
        before, x = [rng.gauss(0, 1) for _ in range(32)], [rng.gauss(0, 1) for _ in range(100)]
        self.assertEqual(list(dmt.fir(before, x, taps)), list(dmt.python_fir(before, x, taps)))
        with self.assertRaises(ValueError):
            dmt.fir(before[1:], x, taps)


class CableTests(unittest.TestCase):
    def test_blocks_of_any_size_join_up(self):
        network = loop.parse_loop("1000")
        x = [random.Random(2).gauss(0, 1) for _ in range(1500)]
        whole, parts = loop.Cable(network), loop.Cable(network)
        out = []
        for a, b in ((0, 507), (507, 512), (512, 1056), (1056, 1500)):
            out += parts.push(x[a:b])
        self.assertEqual(out, list(whole.push(x)))

    def test_named_and_measured_loops(self):
        self.assertAlmostEqual(loop.parse_loop("T#7").loss_db(3e5), loop.parse_loop("4116/26").loss_db(3e5))
        for bad in ("T#99", "1000/99", "-5"):
            with self.assertRaises(ValueError):
                loop.parse_loop(bad)


class CentralReceiverTests(unittest.TestCase):
    """The central end's echo, canceller and equaliser."""
    REVERB = gdmt_training.r_reverb()
    OWN = gdmt_training.c_reverb(0)

    def test_transmit_filter_meets_the_mask(self):
        """The nominal -40 dBm/Hz, filtered, against Figure A.2."""
        for f in range(5000, 1104000, 1000):
            level = -40 + 20 * math.log10(abs(loop.central_filter(f)))
            self.assertLessEqual(level, psd.mask("C", f, True), f)
        self.assertGreater(-40 + 20 * math.log10(abs(loop.central_filter(138e3))), -45)

    def test_trained_equalizer_keeps_symbols_apart(self):
        """The worst tone's SNR over random symbols, on a line without noise to speak of."""
        rng = random.Random(6)
        sent = [{k: complex(rng.choice((-1, 1)), rng.choice((-1, 1))) for k in range(7, 32)} for _ in range(40)]
        symbols = [gdmt_training.synthesize(bins, 1 / 64) for bins in sent]
        for name in ("2000", "4000", "T#13"):
            up = loop.Upstream(loop.parse_loop(name), 1e-9, 1)
            blocks = [up.push(self.REVERB) for _ in range(12)][4:]
            worst = {}
            for taps in (None, loop.train_equalizer(blocks)):
                up.taps = taps
                up.push([0.0] * 2048)
                heard = [v for x in symbols for v in up.push([*x[-32:], *x])] + list(up.push([0.0] * 512))
                # The best window. The filters' own delay is LEAD + UP_LAG samples.
                worst[taps is not None] = max(self.snr(sent, heard, at) for at in range(232, 289, 8))
            with self.subTest(loop=name):
                self.assertGreater(worst[True], 40)
                self.assertGreater(worst[True], worst[False] + 15)

    def snr(self, sent, heard, at):
        spectra = [dmt.spectrum(heard[at + 544 * i:at + 544 * i + 512]) for i in range(4, 38)]
        out = []
        for k in range(7, 32):
            ratios = [s[k] / bins[k] for s, bins in zip(spectra, sent[4:])]
            mean = sum(ratios) / len(ratios)
            out.append(abs(mean) ** 2 * len(ratios) / sum(abs(r - mean) ** 2 for r in ratios))
        return 10 * math.log10(min(out))

    def test_echo_is_cancelled(self):
        """Trained on C-REVERB, it takes the echo off other signals too."""
        up = loop.Upstream(loop.parse_loop("4000"), 0, 1)
        silence = [0.0] * 512

        def power(samples, blocks=6):
            total = 0
            for i in range(blocks):
                up.transmit(samples(i))
                heard = up.push(silence)
                total += sum(v * v for v in heard) if i > 2 else 0
            return total
        medley = [gdmt_training.synthesize(bins, 0.18) for bins in
                  ({k: complex((-1) ** (k * k * i // 7), (-1) ** (k * i // 5)) for k in range(33, 256)}
                   for i in range(6))]
        before = power(medley.__getitem__)
        power(lambda i: self.OWN)
        up.listen()
        power(lambda i: self.OWN)
        up.learn()
        self.assertIsNone(up.quiet)
        self.assertLess(10 * math.log10(power(medley.__getitem__) / before), -35)

    def test_blocks_of_any_size_join_up(self):
        rng = random.Random(5)
        x, own = ([rng.gauss(0, 1) for _ in range(2176)] for _ in range(2))
        whole, parts = (loop.Upstream(loop.parse_loop("1000"), 0, 1) for _ in range(2))
        for up in (whole, parts):
            up.canceller = tuple(rng.gauss(0, 1) for _ in range(loop.CANCEL_TAPS)) if up is whole else whole.canceller
            up.taps = tuple(range(loop.UP_TAPS * loop.UP_STEP))
            up.transmit(own)
        out = []
        for i in range(0, 2176, 544):
            out += parts.push(x[i:i + 544])
        for a, b in zip(out, whole.push(x)):
            self.assertAlmostEqual(a, b, places=6)


class ReceiverTests(unittest.TestCase):
    def test_frame_length_applies_two_frames_later(self):
        r = loop.Receiver()
        lengths = []
        for value in (0x400, 0x480, 0x400, 0x440, None, None):
            lengths.append(r.next_length())
            r.program([(0, loop.FRAME, value)] if value else [])
        self.assertEqual(lengths, [512, 512, 512, 576, 512, 544])

    def test_equalizer_taps(self):
        r = loop.Receiver()
        x = list(range(512))
        self.assertEqual(r.split(x), tuple(x))
        # Taps 0 and 1 share the first word, low half first.
        r.program([(0, loop.TEQ, 0xC000 << 16 | 0x4000)])
        self.assertEqual(r.split(x), (-511.0,) + (1.0,) * 511)

    def test_gain_steps(self):
        r = loop.Receiver()
        for low, third, db in ((0x00, 0x50, 0), (0x0D, 0x50, 39), (0x0F, 0x50, 39), (0x4F, 0x50, 51),
                               (0x7F, 0x52, 53)):
            r.program([(0, loop.PGA_12, low), (0, loop.PGA_3, third)])
            self.assertAlmostEqual(r.gain(), 10 ** ((db + loop.OFFSET) / 20))

    def test_analog_equaliser(self):
        """A straight slope in dB, 0 dB at its reference, set by the high nibble of the third gain."""
        size = 4096
        for setting in range(6):
            r = loop.Receiver()
            r.program([(0, loop.PGA_3, setting << 4 | 2)])
            self.assertEqual((r.stages[2], r.setting), (2, setting))
            shaped = dmt.float_fft(list(loop.analog_equalizer(setting)) + [0.0] * (size - loop.AEQ_TAPS))
            for f in (138e3, 300e3, 600e3, 1100e3):
                k = round(f * size / loop.FS)
                self.assertAlmostEqual(20 * math.log10(abs(shaped[k])),
                                       loop.AEQ_STEP * setting * (k * loop.FS / size - loop.AEQ_ZERO) / 1e6, delta=0.1)
        rng = random.Random(4)
        x = [rng.gauss(0, 3000) for _ in range(1024)]
        whole, parts = loop.Receiver(), loop.Receiver()
        for r in (whole, parts):
            r.program([(0, loop.PGA_3, 0x30), (0, loop.PGA_12, 6)])
        self.assertEqual(whole.convert(x, False), parts.convert(x[:300], False) + parts.convert(x[300:], False))

    def test_echo_follows_the_hybrid(self):
        network = loop.parse_loop("1000")
        echo = loop.Echo(network, 0.5)
        f = 24 * 552000 / 128                           # 103.5 kHz: whole periods in a frame.
        tone = [1000 * math.cos(2 * math.pi * f * i / 552000) for i in range(128)]
        heard = {}
        for hybrid in (0, 1):
            echo.hybrid = hybrid
            for _ in range(8):
                echo.push(tone)
            echo.queue = echo.queue[-512:]
            out = echo.add([0.0] * 512)
            heard[hybrid] = max(map(abs, out)) / 500
            self.assertAlmostEqual(heard[hybrid], abs(loop.echo_gain(network, hybrid, f)) * loop.echo_filter(f), delta=0.01)
        self.assertLess(heard[1], heard[0] / 3)

    def test_echo_clock(self):
        """It pads with silence, whatever the receiver's frame length."""
        echo = loop.Echo(loop.parse_loop("1000"), 1.0)
        self.assertEqual(len(echo.add([0.0] * 512)), 512)
        self.assertEqual(echo.add([5.0] * 71), [5.0] * 71)
        echo.push(())
        self.assertEqual(len(echo.queue), 512)
        echo.push([1] * 136)
        self.assertEqual(len(echo.queue), 512 + 544)
        for _ in range(8):      # A receiver on shorter frames must not fall ever further behind.
            echo.push([1] * 136)
            self.assertEqual((len(echo.queue), len(echo.sent)), (loop.QUEUE,) * 2)

    def test_hybrid_switch(self):
        receiver = loop.Receiver(loop.Echo(loop.parse_loop("1000"), 1.0))
        for value, hybrid in ((0x80, 0), (0x81, 1), (0x82, 2), (0x84, 3), (0x88, 4)):
            receiver.program([(0, loop.HYBRID, value)])
            self.assertEqual(receiver.echo.hybrid, hybrid)
        with self.assertRaises(ValueError):
            receiver.program([(0, loop.HYBRID, 0x83)])

    def test_canceller(self):
        """A filter made as the firmware makes it takes the echo off the second path only."""
        receiver = loop.Receiver(loop.Echo(loop.parse_loop("4000"), 1.0))
        rng = random.Random(1)
        echo = [rng.randrange(-300, 300) for _ in range(loop.CANCELLER_TAPS)]
        late = loop.CANCELLER_LATE + 4 * 32

        def heard(symbols):
            sent = [0.0] * 2048
            for _ in range(symbols):
                fine = [0.0] * 544
                fine[::4] = [rng.gauss(0, 100) for _ in range(136)]
                receiver.sent = sent = (sent + fine)[-2048:]
            end = len(sent) - late
            return [sum(h / 64 * sent[end - 512 + i - k] for k, h in enumerate(echo)) for i in range(512)]
        values = heard(4)
        self.assertEqual(receiver.cancelled(2, values), values)
        # Bits 16 to 19 shift right, by 3 here, and one tap of 512 is unity.
        receiver.program([(0, loop.CANCELLER_CONTROL, 0x32002)])
        self.assertEqual((receiver.cancels, receiver.delay, receiver.shift), (2, 32, 3))
        receiver.load_canceller([64 * h for h in echo])
        self.assertLess(max(map(abs, receiver.cancelled(2, values))), 1e-6)
        self.assertEqual(receiver.cancelled(1, values), values)
        # The second path's window may end earlier than the first's.
        self.assertGreater(max(map(abs, receiver.cancelled(2, values, 1))), 1)
        # Written a word at a time, low half first.
        receiver.program([(0, loop.CANCELLER + 4, 0xFFFE0003)])
        self.assertEqual(receiver.canceller[2:4], [3, -2])

    def test_canceller_clock(self):
        """What was sent stays in step with its echo, also when frames run dry."""
        receiver = loop.Receiver(loop.Echo(loop.parse_loop("4000"), 1.0))
        for length in (512, 544, 71, 544):
            receiver.convert([0.0] * length, True)
            self.assertEqual(len(receiver.sent), 2048)
            receiver.echo.push([7] * (length // 4 if length > 500 else 0))
            self.assertEqual(len(receiver.echo.sent), len(receiver.echo.queue))

    def test_receive_filter(self):
        """The firmware's training setting: a high-pass at 120 kHz."""
        receiver = loop.Receiver()
        self.assertEqual(loop.digital_filter(tuple(receiver.filter)), (1.0,) + (0.0,) * (loop.FILTER_TAPS - 1))
        values = 14, 0xA417, 0x219E, 0x28BF, 0xAE83, 0x28BF, 14, 0x953F, 0x3162, 0x4000, 0x8000, 0x4000
        receiver.program([(0, loop.FILTER + 2 * i, v) for i, v in enumerate(values)])
        taps = loop.digital_filter(tuple(receiver.filter))

        def gain(f):
            return abs(sum(h * cmath.exp(-2j * math.pi * f * i / loop.FS) for i, h in enumerate(taps)))
        self.assertLess(gain(60e3), 0.07)
        self.assertGreater(gain(160e3), 0.93)
        self.assertAlmostEqual(gain(800e3), 1, delta=0.01)

    def test_second_path(self):
        """Its own frame clock and equaliser, on the same samples."""
        r, x = loop.Receiver(), list(range(4096))
        at = [0]

        def frame(*writes):
            length = r.next_length()
            main = r.split(x[at[0]:at[0] + length])
            at[0] += length
            r.program([(0, *w) for w in writes])
            return main, r.other
        frame()
        self.assertEqual(*frame((loop.FRAME, 72 * 2), (loop.FRAME + 0x400, 56 * 2)))
        frame((loop.FRAME, 1024), (loop.FRAME + 0x400, 1024))
        frame()                 # The short one.
        main, other = frame()
        self.assertEqual(main[-1] - other[-1], 16)
        r.program([(0, loop.TEQ + 0x1000, 0x2000)])
        main, other = frame()
        self.assertEqual((main[-1] - 16) / 2, other[-1])

    def test_second_path_keeps_the_prefix(self):
        """The firmware trains on how a symbol's prefix differs from its end."""
        r, x = loop.Receiver(), list(range(4096))
        for i in range(4):
            r.program([(0, loop.FRAME, 1088), (0, loop.FRAME + 0x400, 1088)])
            main = r.split(x[544 * i:544 * i + 544])
        self.assertEqual(r.other, tuple(x[3 * 544:4 * 544]))
        self.assertEqual(main, r.other[32:])


class FaultTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(loop.Fault.parse("700:10", False), loop.Fault(700, 10))
        self.assertEqual(loop.Fault.parse("700:10:-110:up", True), loop.Fault(700, 10, -110.0, "up"))
        for text, burst in (("700", False), ("700:10:left", False), ("700:0", False), ("700:10", True),
                            ("700:10:-20", True), ("a:b", False)):
            with self.assertRaises(ValueError):
                loop.Fault.parse(text, burst)

    def test_extent_and_direction(self):
        fault = loop.Fault(5, 2, way="up")
        self.assertEqual([fault.hits(n, "up") for n in (4, 5, 6, 7)], [False, True, True, False])
        self.assertFalse(fault.hits(5, "down"))
        self.assertTrue(loop.Fault(5, 2, way="both").hits(5, "down"))
        self.assertEqual(fault.apply([1.0, 2.0], 0, 1), [0.0, 0.0])
        burst = loop.Fault(5, 2, -100)
        self.assertEqual(burst.apply([1.0] * 4, 3, 1), burst.apply([1.0] * 4, 3, 1))
        self.assertNotEqual(burst.apply([1.0] * 4, 3, 1), burst.apply([1.0] * 4, 3, 2))


class CrosstalkTests(unittest.TestCase):
    NETWORK = loop.parse_loop("2000")

    def measured(self, way, rate, disturbers, tones):
        """Mean noise power on some tones, in dBm/Hz, against `Noise`'s own white noise."""
        size = rate * 512 // line.FS // 2
        talk = Noise(crosstalk=disturbers).coupled(self.NETWORK, way, 1, rate)
        blocks = 300
        # A Hann window, as the spectra fall steeply.
        window = [.5 - .5 * math.cos(math.tau * i / size) for i in range(size)]
        power = [0.0] * size
        for _ in range(blocks):
            values = talk.add([0.0] * size)
            for k, z in enumerate(dmt.float_fft([v * w for v, w in zip(values, window)])):
                power[k] += abs(z) ** 2
        unit = talk.sigma ** 2 * sum(w * w for w in window) * blocks
        return [10 * math.log10(sum(power[k - 1:k + 2]) / 3 / unit) for k in tones]

    def expected(self, way, disturbers, tones):
        psd = loop.crosstalk_psd(disturbers, self.NETWORK, way)
        return [g9961.w_to_dbm(sum(psd(j * 4312.5) for j in (k - 1, k, k + 1)) / 3) for k in tones]

    def test_spectrum_follows_g996_1(self):
        for way, rate, tones in (("down", 2 * line.FS, (12, 40, 100, 200)), ("up", 2 * line.FS, (10, 20, 40, 200)),
                                 ("up", line.FS // 2, (10, 20, 30))):
            for disturbers in ((("adsl", 24),), (("hdsl", 10), ("t1", 4))):
                with self.subTest(way=way, rate=rate, disturbers=disturbers):
                    for got, want in zip(self.measured(way, rate, disturbers, tones),
                                         self.expected(way, disturbers, tones)):
                        self.assertAlmostEqual(got, want, delta=1)

    def test_blocks_of_any_size_join_up(self):
        a, b = (Noise(crosstalk=(("dsl", 24),)).coupled(self.NETWORK, "down", 1) for _ in range(2))
        whole = a.add([0.0] * 1200)
        self.assertEqual(whole, b.add([0.0] * 507) + b.add([0.0] * 5) + b.add([0.0] * 688))

    def test_parse(self):
        self.assertEqual(loop.parse_crosstalk("hdsl:10"), ("hdsl", 10))
        for text in ("hdsl", "vdsl:3", "dsl:0", "dsl:50", "dsl:-1", "dsl:x"):
            with self.assertRaises(ValueError):
                loop.parse_crosstalk(text)

    def test_none_by_default(self):
        self.assertIsNone(Noise().coupled(self.NETWORK, "down", 1))


class DitherTests(unittest.TestCase):
    def test_a_weak_repeating_tone_shows_its_rounding_error(self):
        """Undithered, a repeated symbol rounds alike each time and seems noise-free."""
        values = [100 * math.cos(2 * math.pi * 200 * n / 512) for n in range(512)]
        exact = 100 * 256 / loop.FFT_SCALE
        plain = {line.fft_bank(values, loop.FFT_SCALE)[400] for _ in range(50)}
        self.assertEqual(plain, {round(exact)})
        weak = [v / 97 for v in values]
        rng = random.Random(1)
        heard = [line.fft_bank(weak, loop.FFT_SCALE, rng)[400] for _ in range(2000)]
        self.assertGreater(len(set(heard)), 1)
        self.assertAlmostEqual(sum(heard) / len(heard), exact / 97, delta=0.05)
        self.assertEqual(set(line.fft_bank([0.0] * 512, loop.FFT_SCALE, rng)), {0})


class RedialTests(unittest.TestCase):
    """The driver's part, with replay itself replaced."""

    def dial(self, reasons, redials, faults=(loop.Fault(700, 4000),), count=11, symbols=(18141,) * 9):
        calls, cpus = [], []

        class CPU:
            image = None

            def __init__(self):
                self.queued = 0

            def queue_activation(self, mailbox):
                self.queued += 1

        def replay(cpu, wave, frames, *, ended, **setup):
            calls.append(setup)
            after = CPU()
            cpus.append(cpu)
            ended(after, SimpleNamespace(receiver=f"registers {len(calls)}"), SimpleNamespace(symbols=symbols[len(calls) - 1]))
            return SimpleNamespace(reason=reasons[len(calls) - 1], frames=1000 * len(calls))

        with patch.object(line, "replay", replay), patch.object(line, "inspect", lambda image: None):
            results = line.connections(CPU(), (), 60000, redials, faults=faults, showtime_superframes=count)
        return results, calls, cpus

    def test_redials_until_connected(self):
        results, calls, cpus = self.dial(
            ["502T dropped the link", "502T gave up in state 7", "sustained Showtime", "unused"], 5)
        self.assertEqual(len(results), 3)
        self.assertEqual([c.queued for c in cpus], [0, 1, 1])
        # Outlasts the outage first; faults then keep one clock.
        self.assertEqual([c["showtime_superframes"] for c in calls], [270, 11, 11])
        self.assertEqual([c.get("elapsed") for c in calls], [None, 18141, 18141 + 2000])
        self.assertEqual([c.get("receiver") for c in calls], [None, "registers 1", "registers 2"])

    def test_the_faults_clock_starts_with_showtime(self):
        """A first training that fails leaves the faults still to come."""
        _, calls, _ = self.dial(["502T gave up in state 97 (C-REVERB-RA timed out)", "502T dropped the link",
                                 "sustained Showtime"], 5, symbols=(0, 18141, 0))
        self.assertEqual([c.get("elapsed") for c in calls], [None, None, 18141])
        self.assertEqual([c["showtime_superframes"] for c in calls], [270, 270, 11])
        self.assertTrue(all(c["await_idle"] for c in calls))

    def test_limits(self):
        self.assertEqual(len(self.dial(["502T dropped the link"] * 3, 1)[0]), 2)
        results, calls, _ = self.dial(["recovered"], 3, (loop.Fault(700, 10),))
        self.assertEqual((len(results), calls[0]["showtime_superframes"]), (1, 11))


class SpreadOptionTests(unittest.TestCase):
    """C-RATES-RA with Reed-Solomon codewords over several symbols."""

    def options(self, bmax, snr_up, spread=True, **state):
        central = Central(AnnexA.R_ACK1 | AnnexA.ATM, Profile(), Link(0, 1, 0, 1), Link(0, 1, 0, 2), [])
        central.r_msg1 = dict(dual_down=True, dual_up=True, framing=3, trellis=True, max_bits=15, half_s=False)
        central.r_ra, central.snr_up = dict(bmax=bmax, loaded=0), {k: snr_up for k in range(7, 32)}
        for name, value in state.items():
            setattr(central, name, value)
        before = central.profile
        out = spread_options(central) if spread else central.rate_adaptive_options()
        self.assertIs(central.profile, before)
        return out

    def test_the_span_grows_as_the_rate_falls(self):
        spans = []
        for bmax in (2100, 700, 420, 200):
            plain, spread = self.options(bmax, 40, False)[0], self.options(bmax, 40)[0]
            down = spread.down
            spans.append(down.s)
            self.assertEqual((down.s * down.rsi, down.s * down.depth), (16, 32))
            self.assertLessEqual(spread.framing("down").interleaved.codeword, 255)
            self.assertLessEqual(spread.bits("down"), bmax)
            self.assertGreaterEqual(spread.kbps("down"), plain.kbps("down"))
            # Upstream is chosen by itself: four symbols, and two check bytes in each.
            self.assertEqual((spread.up.s, spread.up.rsi, spread.up.depth), (4, 2, 2))
            self.assertEqual(spread.kbps("up") - plain.kbps("up"), 32 * (plain.up.rsi - 2))
        self.assertEqual(spans, [1, 2, 4, 8])

    def test_every_offer_can_start_with_the_superframe(self):
        for bmax in range(150, 2100, 90):
            for option in self.options(bmax, 25):
                for direction in ("down", "up"):
                    self.assertEqual(gdmt_data.start_fill(option.framing(direction).interleaved), 0)

    def test_fixed_rates_are_left_alone(self):
        self.assertEqual(self.options(700, 40, stm=True), self.options(700, 40, False, stm=True))


class ClockTests(unittest.TestCase):
    def test_steering_is_signed(self):
        for low, high, steps in ((0, 0, 0), (100, 0, 100), (0xFF, 1, -1), (0, 1, -256)):
            cpu = SimpleNamespace(last_mmio_write={loop.CLOCK_LOW: low, loop.CLOCK_HIGH: high}.get)
            self.assertEqual(loop.steering(cpu), steps * loop.PPM_PER_STEP)

    def test_samples_follow_a_drifting_clock(self):
        for ppm in (0, 100, -100):
            for tone in (30, 240):
                turn = 2 * math.pi * tone / 512
                clock, sampler, made, used, power = loop.Clock(), loop.Resampler(128), 0, 0, 0.0
                for block in range(60):
                    clock.run(544, ppm)
                    missing = sampler.missing(544)
                    sampler.held += [math.cos(turn * (made + i)) for i in range(missing)]
                    made += missing
                    out = sampler.take(544, clock.at, clock.end, 544 + clock.slip)
                    if block > 1:
                        power += sum((v - math.cos(turn * (used + i + clock.at + i * (clock.end - clock.at) / 544))) ** 2
                                     for i, v in enumerate(out)) / 544 / 58
                    used += 544 + clock.slip
                self.assertLess(10 * math.log10(2 * power + 1e-12), -48)
                # A faster clock takes more samples of its own from the same signal.
                self.assertAlmostEqual(used + clock.end - clock.slip, 60 * 544 * (1 - ppm * 1e-6), 6)

    def test_both_directions_slip_together(self):
        peer = TrainingPeer(AnnexA.R_ACK1 | AnnexA.ATM, Noise(), loop.parse_loop("1000"))
        for ppm in (100, -100):
            for _ in range(50):
                peer.pull(512, ppm)
                peer.observe([0] * 128)
                self.assertEqual(peer.pulled, peer.written)
            self.assertNotEqual(peer.clock.at, 0)
        self.assertAlmostEqual(peer.pulled, 100 * 512, delta=1)     # Back to where it began.

    def test_limits(self):
        with self.assertRaises(ValueError):
            line.replay(SimpleNamespace(active_irq=None, pc=0xF9B8), (), 0, clock_ppm=50)


class RebuildTests(unittest.TestCase):
    def test_a_rebuilt_peer_continues_identically(self):
        selection = AnnexA.R_ACK1 | AnnexA.ATM
        network, noise = loop.parse_loop("2000"), Noise(*loop.noise_snr(-140), crosstalk=(("adsl", 24),))
        rng = random.Random(3)

        def step(peer, length, samples):
            down = peer.pull(length, 40.0)
            peer.observe(samples)
            return down, peer.up.buf[peer.up.pos:]

        peer = TrainingPeer(selection, noise, network)
        blocks = [[rng.randrange(-9000, 9000) for _ in range(128)] for _ in range(12)]
        for i, samples in enumerate(blocks[:10]):
            step(peer, 507 if i == 4 else 512, samples)
        again = rebuild(selection, bytes(peer.observed), noise, network)
        for samples in blocks[10:]:
            self.assertEqual(step(peer, 512, samples), step(again, 512, samples))
        self.assertEqual(peer.pulled, again.pulled)


if __name__ == "__main__":
    unittest.main()
