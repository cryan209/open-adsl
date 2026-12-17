"""G.998.4 type-1 ATM DTUs and the controlled ADSL2+ retry experiment."""
import unittest

import rs
from tools import adsl_ginp as lab


class FramingTests(unittest.TestCase):
    def test_dtu_reset_and_four_correctable_bytes_per_word(self):
        cells = bytes(i % 251 for i in range(795))
        for sid, stamp in [(0, 0), (10, 20), (255, 254)]:
            words = list(lab.words(sid, stamp, cells))
            self.assertEqual(words[0][:2], bytes([sid, stamp]))
            self.assertEqual([len(w) for w in words], [208]*4)
            damaged = []
            for word in words:
                copy = bytearray(word)
                for i in (0, 40, 100, 207):
                    copy[i] ^= 0x80
                damaged.append(copy)
            self.assertEqual(lab.recover(damaged), (sid, cells, 16))

    def test_failure_is_detected_without_comparing_to_clean_data(self):
        blocks = [bytearray(w) for w in lab.words(1, 2, lab.EMPTY)]
        for i in range(40, 45):
            blocks[0][i] ^= 255
        with self.assertRaises(rs.DecodeFailure):
            lab.recover(blocks)
        with self.assertRaises(ValueError):
            lab.recover(blocks[:-1])

    def test_repeat_replaces_new_traffic_and_is_byte_identical(self):
        class RecordingLine:
            def __init__(self):
                self.sent = []

            def transmit(self, slot, wire):
                self.sent.append(bytes(wire))
                if slot == 10:
                    wire = bytearray(wire)
                    for i in range(40, 45):
                        wire[i] ^= 255
                    return wire, 40
                return wire, 0

        line = RecordingLine()
        result = lab.trial(line, retry=True)
        self.assertEqual(line.sent[10], line.sent[21])
        self.assertEqual(line.sent[22][:2], bytes([21, 44]))
        self.assertEqual(result.max_extra_slots, 11)
        self.assertEqual((result.delivered, result.last_slot), (10, 22))


class SampledTests(unittest.TestCase):
    def test_clean_and_interleaver_drain(self):
        channel = lab.Waveform(peak_mv=0)
        for depth, extra in [(1, 0), (16, 4), (32, 8)]:
            r = lab.trial(channel, depth)
            self.assertEqual((r.delivered, r.bit_errors, r.lost), (10, 0, 0))
            self.assertEqual((r.last_slot, r.max_extra_slots), (21 + extra, extra))
        self.assertEqual(lab.trial(channel), lab.trial(channel, retry=True))
        with self.assertRaises(ValueError):
            lab.trial(channel, 16, retry=True)

    def test_strong_burst(self):
        channel = lab.Waveform(peak_mv=50)
        plain = lab.trial(channel)
        retry = lab.trial(channel, retry=True)
        self.assertGreater(plain.bit_errors, 0)
        self.assertEqual(plain.bit_errors, retry.bit_errors)
        self.assertEqual((plain.delivered, retry.delivered), (8, 10))
        self.assertEqual((retry.repeats, retry.recovered, retry.lost), (1, 1, 0))
        self.assertLess(lab.trial(channel, 32).delivered, plain.delivered)

    def test_second_impulse_hits_repeat_or_new_data(self):
        collision = lab.Waveform(peak_mv=10, events=(20, 42))
        r = lab.trial(collision, retry=True)
        self.assertEqual((r.failed_attempts, r.repeats, r.recovered, r.lost), (2, 1, 0, 1))
        self.assertEqual(r.delivered, 8)
        self.assertEqual(lab.trial(collision, 16).delivered, 10)
        separate = lab.Waveform(peak_mv=10, events=(20, 40))
        r = lab.trial(separate, retry=True)
        self.assertEqual((r.repeats, r.recovered, r.lost, r.delivered), (2, 2, 0, 10))
        self.assertEqual(r.last_slot, 31)
