import random
import unittest

import ptm_tc as P
from ghs import fcs


def packets(count, seed=1, sizes=(64, 65, 127, 128, 129, 1500, 1518)):
    rng = random.Random(seed)
    return [bytes(rng.getrandbits(8) for _ in range(rng.choice(sizes))) for _ in range(count)]


class CodewordTests(unittest.TestCase):
    def test_independent_checksum_endpoints(self):
        packet = bytes(range(64))
        alternate = lambda data: fcs(data) ^ 1
        tx = P.Transmitter(checksum=alternate)
        tx.send(packet)
        stream = tx.take(5 * P.CODEWORD)
        native = P.Receiver()
        native.push(stream)
        self.assertEqual(native.packets, [])
        self.assertEqual(native.report.crc_errors, 1)
        matched = P.Receiver(checksum=alternate)
        matched.push(stream)
        self.assertEqual(matched.packets, [packet])

    def test_control_characters(self):
        # Table N.2.
        self.assertEqual([P.c(k) for k in (0, 1, 2, 3, 62, 63)], [0x90, 0x11, 0x12, 0x93, 0x4E, 0xCF])
        self.assertEqual((P.Z, P.Y, P.S), (0x00, 0xD1, 0x50))

    def test_formats(self):
        tx = P.Transmitter()
        self.assertEqual(tx.codeword(), bytes([0xF0]) + bytes(64))             # All idle.
        packet = bytes(range(100))
        tx.send(packet)
        frame = P.tc_frame(packet)
        first = tx.codeword()                                                  # Start while idle.
        self.assertEqual(first[:2], bytes([0xF0, P.S]))
        self.assertEqual(first[2:], frame[:63])
        second = tx.codeword()                                                 # End of frame.
        self.assertEqual(second[:2], bytes([0xF0, P.c(39)]))
        self.assertEqual(second[2:41], frame[63:])
        self.assertEqual(second[41:], bytes(24))

    def test_all_data_then_end_and_start(self):
        tx = P.Transmitter()
        a, b = bytes(range(64)) * 3, bytes(64)
        tx.send(a)
        tx.send(b)
        words = [tx.codeword() for _ in range(4)]
        self.assertEqual([w[0] for w in words], [0xF0, 0x0F, 0x0F, 0xF0])
        # 194 frame octets: 63 after S, 64, 64, then C3, three octets, S, b.
        self.assertEqual(words[3][1:5], bytes([P.c(3)]) + P.tc_frame(a)[-3:])
        self.assertEqual(words[3][5], P.S)
        self.assertEqual(words[3][6:], P.tc_frame(b)[:59])

    def test_crc_and_bit_order(self):
        packet = bytes(range(64))
        self.assertEqual(P.tc_frame(packet)[-2:], fcs(packet).to_bytes(2, "little"))
        self.assertEqual(P.to_bearer(bytes([0x0F, 0x01, 0x80])), bytes([0xF0, 0x80, 0x01]))
        with self.assertRaises(ValueError):
            P.tc_frame(bytes(63))


class TransportTests(unittest.TestCase):
    def test_callback_without_packet_history(self):
        sent = packets(4, sizes=(64, 257, 1518))
        tx = P.Transmitter()
        for packet in sent:
            tx.send(packet)
        delivered = []
        rx = P.Receiver(delivered.append, retain_packets=False)
        rx.push(tx.take(P.CODEWORD * 100))
        self.assertEqual(delivered, sent)
        self.assertEqual(rx.report.packets, len(sent))
        self.assertEqual(rx.packets, [])

    def test_round_trip_from_a_misaligned_start(self):
        sent = packets(80)
        tx = P.Transmitter()
        for p in sent:
            tx.send(p)
        rx = P.Receiver()
        rx.push(b"\x0f\x33\x44")
        stream = tx.take(65 * 2500)
        for i in range(0, len(stream), 613):
            rx.push(stream[i:i + 613])
        self.assertEqual(rx.packets, sent)
        self.assertEqual((rx.report.crc_errors, rx.report.coding_violations), (0, 0))

    def test_damage(self):
        sent = packets(6, seed=3, sizes=(300,))
        tx = P.Transmitter()
        for p in sent:
            tx.send(p)
        stream = bytearray(tx.take(65 * 40))
        stream[70] ^= 0x10                       # A data octet of packet 1.
        rx = P.Receiver()
        rx.push(bytes(stream))
        self.assertEqual(rx.report.crc_errors, 1)
        self.assertEqual(rx.packets, sent[1:])
        # Two bad sync octets lose lock; the receiver hunts and recovers.
        tx = P.Transmitter()
        for p in sent:
            tx.send(p)
        stream = bytearray(tx.take(65 * 40))
        stream[65 * 8] = stream[65 * 9] = 0x55
        rx = P.Receiver()
        rx.push(bytes(stream))
        self.assertEqual(rx.report.sync_losses, 1)
        self.assertGreaterEqual(len(rx.packets), 3)
        self.assertTrue(all(p in sent for p in rx.packets))
        self.assertEqual(rx.packets[-1], sent[-1])


if __name__ == "__main__":
    unittest.main()
