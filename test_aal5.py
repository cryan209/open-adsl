"""AAL5 wire fixtures and G.dmt SHOWTIME integration."""
import binascii
import contextlib
import io
import random
import tempfile
import unittest
from unittest.mock import patch

import aal5
import atm
from gdmt_init import AnnexA, Profile, initialize, main


class ShowtimeTests(unittest.TestCase):
    def test_bidirectional_packets_across_sync_symbols(self):
        down = (bytes(range(256)) * 52, b"second downstream packet")
        up = (bytes(range(255, -1, -1)) * 6, b"last upstream packet")
        profile = Profile(aal5_down=down, aal5_up=up, r_trellis=False,
                          showtime_superframes=4)
        result = initialize(profile=profile, delay=17068, reverse_delay=6302,
                            gain=-0.5, reverse_gain=0.42, noise=0.005)
        self.assertTrue(result.link_up, (result.central_reason, result.remote_reason))
        for counts, expected in ((result.downstream, down), (result.upstream, up)):
            self.assertEqual(tuple(map(len, counts["aal5_packets"])), tuple(map(len, expected)))
            self.assertEqual(counts["aal5_packets"], expected)
            self.assertEqual(counts["aal5_errors"], 0)
            self.assertFalse(counts["aal5_partial"])
            self.assertEqual(counts["damaged_cells"], 0)
            self.assertEqual(counts["sequence_gaps"], 0)

    def test_unaligned_upstream_through_trellis_and_mode_zero(self):
        packets = (bytes(range(256)) * 4, b"after sync")
        profile = Profile(c_framing=0, atm_up_offset=5, aal5_up=packets)
        result = initialize(profile=profile, noise=0.005)
        self.assertTrue(result.link_up, (result.central_reason, result.remote_reason))
        self.assertEqual(result.rates["framing"], 0)
        self.assertTrue(result.rates["trellis"])
        self.assertEqual(result.upstream["aal5_packets"], packets)
        self.assertEqual(result.upstream["hec_errors"], 0)
        self.assertNotIn("aal5_packets", result.downstream)
        self.assertGreater(result.downstream["cells"], 10)
        self.assertEqual(result.downstream["sequence_gaps"], 0)

    def test_cli_incomplete_packet_fails_even_on_a_clean_link(self):
        with tempfile.NamedTemporaryFile() as fh:
            fh.write(bytes(range(256)) * 32)
            fh.flush()
            out, err = io.StringIO(), io.StringIO()
            args = ["gdmt_init.py", "--no-trellis", "--superframes", "1", "--aal5-up", fh.name]
            with patch("sys.argv", args), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as failure:
                    main()
            self.assertEqual(failure.exception.code, 1)
            self.assertIn("upstream AAL5: 0/1 packets", out.getvalue())
            self.assertIn("partial=True", out.getvalue())
            self.assertIn("AAL5 delivery failed", err.getvalue())

    def test_reject_invalid_traffic_before_training(self):
        with self.assertRaisesRegex(ValueError, "mode 0"):
            initialize(profile=Profile(atm_up_offset=3))
        for packets in ((b"",), (bytes(65536),), b"abc"):
            with self.assertRaisesRegex(ValueError, "AAL5"):
                initialize(profile=Profile(aal5_up=packets))
        with self.assertRaisesRegex(ValueError, "ATM"):
            initialize(AnnexA.R_ACK2 | AnnexA.STM, profile=Profile(aal5_down=(b"x",)))


def cells(packet):
    return [head + payload for head, payload in aal5.segment(packet, 35)]


class PacketTests(unittest.TestCase):
    def test_wire_bytes(self):
        # CRC checked independently using bit reversal around binascii.crc32.
        self.assertEqual(aal5.crc32(b"123456789"), 0xfc891918)
        self.assertEqual(cells(b"abc"), [
            bytes.fromhex("00000232e1") + b"abc" + bytes(39) + bytes.fromhex("0003cbe6cec0")])

    def test_random_packets_across_shifted_cell_and_input_boundaries(self):
        rng = random.Random(4321)
        reverse = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))
        for offset in range(8):
            source = atm.CellSource(lead_in=10, bit_offset=offset)
            packets = [rng.randbytes(rng.randrange(1, 1501)) for _ in range(40)]
            for packet in packets:
                blocks = list(aal5.segment(packet, 35))
                pdu = b"".join(payload for _, payload in blocks)
                # binascii uses the reflected polynomial and bit order.
                crc = binascii.crc32(pdu[:-4].translate(reverse))
                self.assertEqual(pdu[-4:], crc.to_bytes(4, "little").translate(reverse))
                for block in blocks:
                    source.submit(*block)
            rx = atm.Delineator(bit_hunt=True)
            wire = source.take(atm.CELL * (source.lead_in + len(source.queue) + 1))
            i = 0
            while i < len(wire):
                size = rng.randrange(1, 211)
                rx.push(wire[i:i + size])
                i += size
            receiver = aal5.Reassembler(35)
            delivered = [receiver.push(cell) for cell in rx.cells]
            self.assertEqual([p for p in delivered if p is not None], packets)
            self.assertEqual(receiver.errors, 0)

    def test_padding_boundaries(self):
        rx = aal5.Reassembler(35)
        for size in (1, 39, 40, 41, 47, 48, 49, 88, 89, 65535):
            with self.subTest(size=size):
                packet = bytes(i % 256 for i in range(size))
                wire = cells(packet)
                self.assertEqual(len(wire), (size + 55) // 48)
                for cell in wire[:-1]:
                    self.assertEqual(cell[3] & 2, 0)
                    self.assertIsNone(rx.push(cell))
                self.assertEqual(wire[-1][3] & 2, 2)
                self.assertEqual(rx.push(wire[-1]), packet)
        self.assertEqual(rx.errors, 0)

    def test_corruption_loss_and_recovery(self):
        a, b, c = cells(bytes(range(100)))
        for damaged in ([a, c], [a, b, b, c], [b, a, c],
                        [a, b[:10] + b"!" + b[11:], c], [a, b, c[:-1] + bytes([c[-1] ^ 1])]):
            rx = aal5.Reassembler(35)
            for cell in damaged:
                self.assertIsNone(rx.push(cell))
            self.assertEqual(rx.errors, 1)
            self.assertEqual(rx.push(cells(b"next")[0]), b"next")

    def test_lost_end_discards_through_next_end(self):
        rx = aal5.Reassembler(35)
        self.assertIsNone(rx.push(cells(bytes(41))[0]))
        self.assertIsNone(rx.push(cells(b"next")[0]))
        self.assertEqual(rx.errors, 1)
        self.assertEqual(rx.push(cells(b"recovered")[0]), b"recovered")

    def test_abort_invalid_cpi_and_impossible_lengths_with_valid_crc(self):
        rx = aal5.Reassembler(35)
        for cpi, size, length in ((0, 0, 48), (1, 2, 48), (0, 41, 48), (0, 1, 96)):
            body = bytes(length - 7) + bytes([cpi, 0, size])
            pdu = body + aal5.crc32(body).to_bytes(4, "big")
            for i in range(0, length, 48):
                head = atm.header(0, 35, pti=int(i + 48 == length))
                self.assertIsNone(rx.push(head + pdu[i:i+48]))
        self.assertEqual(rx.errors, 4)

    def test_other_channels_and_non_user_cells_do_not_interrupt(self):
        rx = aal5.Reassembler(35)
        first, last = cells(bytes(50))
        self.assertIsNone(rx.push(first))
        for head in (atm.header(1, 35, 1), atm.header(0, 36, 1), atm.header(0, 35, 5)):
            self.assertIsNone(rx.push(head + bytes(48)))
        final = atm.header(0, 35, pti=3, clp=1, gfc=15) + last[5:]
        self.assertEqual(rx.push(final), bytes(50))

    def test_limit_memory_until_end_marker(self):
        rx = aal5.Reassembler(35)
        for _ in range(2000):
            self.assertIsNone(rx.push(atm.header(0, 35) + bytes(48)))
        self.assertFalse(rx.pending)
        self.assertIsNone(rx.push(cells(b"discard")[0]))
        self.assertEqual(rx.push(cells(b"recovered")[0]), b"recovered")
        self.assertEqual(rx.errors, 1)

    def test_uni_fields_cannot_overlap(self):
        for name, limit in dict(vpi=256, vci=65536, pti=8, clp=2, gfc=16).items():
            for value in (-1, limit):
                args = dict(vpi=0, vci=35)
                args[name] = value
                with self.assertRaisesRegex(ValueError, name.upper()):
                    atm.header(**args)


if __name__ == "__main__":
    unittest.main()
