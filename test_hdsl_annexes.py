import unittest

import hdsl
import hdsl_cap as cap


class DS1(unittest.TestCase):
    payload = bytes(range(24))*48
    framing = bytes.fromhex('a12b34c5d678')

    def test_halves_and_f_bits(self):
        tx, rx = hdsl.DS1('NTU'), hdsl.DS1('NTU')
        for long in (False, True):
            wires = tx.encode(self.payload, self.framing, stuffed=long)
            self.assertEqual([len(w) for w in wires], [2351+2*long]*2)
            if not long:
                for index, wire in enumerate(wires):
                    stripe = hdsl.Line(3, 'NTU').decode(wire)
                    self.assertEqual(stripe.z, self.framing)
                    self.assertEqual(stripe.payload, bytes(range(index*12, index*12+12))*48)
            frame = rx.decode(wires)
            self.assertEqual(frame.payload, self.payload)
            self.assertEqual(frame.framing, self.framing)
            self.assertEqual(frame.previous_ok, (True, True) if long else (None, None))

    def test_crossed_pairs_not_detected(self):
        tx, rx = hdsl.DS1(), hdsl.DS1()
        for stuffed in (True, False):
            got = rx.decode(tx.encode(self.payload, self.framing, stuffed=stuffed)[::-1])
        self.assertEqual(got.previous_ok, (True, True))
        self.assertEqual(got.payload, (bytes(range(12, 24))+bytes(range(12)))*48)

    def test_different_f_bits(self):
        a, _ = hdsl.DS1().encode(self.payload, self.framing)
        _, b = hdsl.DS1().encode(self.payload, bytes(6))
        with self.assertRaisesRegex(ValueError, 'framing bits disagree'):
            hdsl.DS1().decode((a, b))


class CAP(unittest.TestCase):
    def test_figure_b4(self):
        # Figure B.4 subsets in ascending destination order. Z2 Z1 Z0
        # labels 000,010,100,110 give A-D; 011,101,111,001 give E-H.
        for s, row in enumerate('ABDC DCAB HGFE EFGH BACD CDBA GHEF FEHG'.split()):
            actual = ['']*4
            for i in range(4):
                dest, label = cap.step(s, i)
                self.assertEqual(dest >> 2, (s >> 1) & 1)
                actual[dest & 3] = 'AHBECFDG'[label]
            self.assertEqual(''.join(actual), row)

    def test_figure_b3(self):
        for n, energy in ((64, 42), (128, 170)):
            points = cap.constellation(n)
            self.assertEqual(len(set(points)), n)
            self.assertAlmostEqual(sum(abs(p)**2 for p in points)/n, energy)
            self.assertEqual(points[0], 1+1j)
            for state in range(8):
                groups = list(range(n//2))
                coded, end = cap.encode(groups, n, state)
                self.assertEqual(cap.decisions(coded, n, state), (groups, groups))
                a, mid = cap.encode(groups[:13], n, state)
                b, last = cap.encode(groups[13:], n, mid)
                self.assertEqual((a+b, last), (coded, end))
        self.assertEqual(cap.constellation(64)[0b010111], -7+7j)
        self.assertEqual(cap.constellation(128)[0b1110001], -13+11j)
        self.assertEqual(cap.constellation(128)[0b1101110], 13-15j)

    def test_filter_pair(self):
        for n in cap.MODES:
            taps = cap.pulse(n)
            self.assertAlmostEqual(sum(t.real*t.imag for t in taps), 0)
            points = cap.constellation(n)
            wave = cap.modulate(points, n)
            self.assertTrue(all(isinstance(x, float) for x in wave))
            got = cap.matched(wave, n)
            self.assertEqual(len(got), n)
            self.assertLess(max(abs(x-y) for x, y in zip(points, got)), .15)

    def test_locked_scrambler(self):
        for sender, tap in (('LTU', 5), ('NTU', 18)):
            ones = [1]*120
            seq = list(cap.locked(ones, sender))
            for i in range(23, len(seq)):
                self.assertEqual(seq[i], 1 ^ seq[i-tap] ^ seq[i-23])
            seq[21] ^= 1
            ones[21] = 0
            self.assertEqual(list(cap.locked(seq, sender)), ones)

    def test_frames_straddle_symbols(self):
        for n, length, count, stuff in ((64, 864, 7008, [2, 1, 0, 0, 2]),
                                        (128, 1728, 4640, [0, 2])):
            payloads = [bytes([k])*length for k in range(len(stuff))]
            symbols, frames = cap.frame_trial(n, payloads, sender='NTU', stuff=stuff)
            self.assertEqual(symbols, count)
            self.assertEqual([f.payload for f in frames], payloads)
            self.assertEqual([f.previous_ok for f in frames], [None]+[True]*(len(stuff)-1))
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            cap.frame_trial(64, [bytes(864)])

    def test_noise(self):
        for n in cap.MODES:
            hard, soft = cap.trial(n, 500, 21)
            self.assertGreater(hard, soft)
