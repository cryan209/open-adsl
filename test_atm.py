"""ATM cell delineation under framing slips, header errors and erasures."""
import unittest

import atm
import gdmt_data
import maintenance
import gdmt_init


def shifted(data, offset):
    # Prefix arbitrary bits before the first transmitted MSB, then pad at the end.
    bits = "1" * offset + "".join(f"{byte:08b}" for byte in data)
    bits += "0" * (-len(bits) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def stream():
    source = atm.CellSource(lead_in=8)
    head = atm.header(0, 35)
    expected = []
    for n in range(10):
        payload = bytes(range(n, n + 48))
        source.submit(head, payload)
        expected.append(head + payload)
    return source.take(18 * atm.CELL), expected


class ScramblerTests(unittest.TestCase):
    @staticmethod
    def serial(payload, descramble):
        state = 0
        out = bytearray()
        for byte in payload:
            result = 0
            for shift in range(7, -1, -1):
                bit = (byte >> shift) & 1
                value = bit ^ (state >> 42)
                result = (result << 1) | value
                line = bit if descramble else value
                state = ((state << 1) | line) & ((1 << 43) - 1)
            out.append(result)
        return bytes(out), state

    def test_feedback_matches_serial_across_arbitrary_splits(self):
        data = bytes(range(256)) * 3
        for descramble in (False, True):
            expected, state = self.serial(data, descramble)
            for size in (1, 2, 5, 6, 10, 11, 21, 22, 43, 47, 48, 49, len(data)):
                with self.subTest(descramble=descramble, size=size):
                    f = atm.PayloadScrambler(descramble)
                    actual = bytearray()
                    for i in range(0, len(data), size):
                        actual.extend(f(data[i:i+size]))
                        self.assertEqual(f(b""), b"")
                    self.assertEqual(actual, expected)
                    self.assertEqual(f.state, state)


class DelineationTests(unittest.TestCase):
    def test_transmit_offset_spans_cells_and_take_boundaries(self):
        for offset in range(8):
            plain = atm.CellSource(lead_in=1)
            skewed = atm.CellSource(lead_in=1, bit_offset=offset)
            for source in (plain, skewed):
                source.submit(atm.header(0, 35), bytes(range(48)))
            line = plain.take(159)
            bits = "0" * offset + "".join(f"{b:08b}" for b in line)
            expected = int(bits[:159 * 8], 2).to_bytes(159, "big")
            self.assertEqual(skewed.take(51) + skewed.take(3) + skewed.take(105), expected)

    def test_streaming_counters_include_initial_loss_and_wrap(self):
        source = atm.CellSource(lead_in=8)
        for n in (2, 3, 3, 0xffffffff, 0):
            source.submit(atm.header(0, 35), gdmt_init.test_payload(n))
        source.submit(atm.header(0, 35), bytes(4) + bytes(44))
        sink = gdmt_init.NumberedCells()
        rx = atm.Delineator()
        rx.on_cell = sink.push
        rx.push(source.take(14 * atm.CELL))
        self.assertEqual(rx.user_cells, 6)
        self.assertEqual(rx.cells, [])
        self.assertEqual(sink.gaps, 4)
        self.assertEqual(sink.damaged, 1)

    def test_mode_zero_upstream_hunts_at_all_bit_offsets(self):
        wire, expected = stream()
        for offset in range(8):
            with self.subTest(offset=offset):
                monitor = maintenance.Maintenance("C")
                config = gdmt_data.framing(0, [0], [40], 0, 0, 8, 1)
                monitor.start_receive(config, ())
                rx = monitor.cells["interleaved", 0]
                for byte in shifted(wire, offset):
                    rx.push(bytes([byte]))
                self.assertEqual(rx.state, "SYNC")
                self.assertEqual(rx.cells, expected)
                self.assertEqual(rx.hec_errors, 0)
                self.assertEqual(rx.idle_bit_errors, 0)

    def test_erase_partial_cell_and_reacquire_at_new_offset(self):
        wire, expected = stream()
        rx = atm.Delineator(bit_hunt=True)
        rx.push(shifted(wire, 3)[:-17])
        self.assertEqual(rx.cells, expected[:-1])
        rx.lose_alignment()
        self.assertEqual(rx.state, "HUNT")
        rx.push(shifted(wire, 6))
        self.assertEqual(rx.cells, expected[:-1] + expected)

    def test_consecutive_errors_drop_lock_and_reacquire(self):
        wire, expected = stream()
        rx = atm.Delineator(bit_hunt=True)
        rx.push(wire)
        bad = bytearray(wire[:atm.CELL])
        bad[4] ^= 1
        rx.push(bad * (atm.ALPHA - 1))
        self.assertEqual(rx.state, "SYNC")
        rx.push(wire[:atm.CELL])
        rx.push(bad * (atm.ALPHA - 1))
        self.assertEqual(rx.state, "SYNC")
        rx.push(bad)
        self.assertEqual(rx.state, "HUNT")
        self.assertEqual(rx.hec_errors, 2 * atm.ALPHA - 1)
        rx.push(shifted(wire, 5))
        self.assertEqual(rx.cells, expected * 2)

    def test_single_header_error_drops_cell_without_payload_desync(self):
        wire, expected = stream()
        damaged = bytearray(wire)
        damaged[10 * atm.CELL + 1] ^= 1
        rx = atm.Delineator()
        rx.push(damaged)
        self.assertEqual(rx.hec_errors, 1)
        self.assertEqual(rx.cells, expected[:2] + expected[3:])


if __name__ == "__main__":
    unittest.main()
