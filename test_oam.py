"""Unit tests for G.992.1 EOC, AOC, indicator bits and bit swap (oam.py)."""
from collections import deque
import unittest

import bitloading
import gdmt_data
import maintenance
import oam
from oam import ATU_C, ATU_R, Eoc, EocMaster, EocSlave

REGISTERS = {0: b"VENDORID", 1: b"\x01", 2: b"SERIAL".ljust(32), 3: b"\x00",
             4: bytes(4), 5: bytes(4), 6: b"\x50", 7: b"\x0c", 8: bytes(range(30))}


def run(script, delay=2, slots=5000, slave=None):
    """ATU-C master against an ATU-R slave with `delay` EOC slots each way."""
    slave = slave or EocSlave(REGISTERS)
    master = EocMaster(script)
    down, up = deque([None] * delay), deque([None] * delay)
    drain = 2 * delay + 1
    for _ in range(slots):
        down.append(master.next())
        m = down.popleft()
        if m:
            slave.receive(m)
        up.append(slave.next())
        master.slot(up.popleft())
        if master.finished and not master.autonomous_tx:
            drain -= 1          # Let messages still on the line arrive.
            if drain < 0:
                break
    return master, slave


class SwapRecoveryTests(unittest.TestCase):
    def test_exhausted_retries_require_retraining(self):
        state = maintenance.Maintenance("R")
        fields = [(oam.DECREASE, 1), (oam.INCREASE, 2)]
        state.plan = lambda: (fields, ())
        for tick in range(100):
            state.rx_superframe = tick
            state._maybe_request()
        self.assertEqual([(event, tick) for _, event, tick, _ in state.swaps],
                         [("requested", 0), ("resent", 29), ("resent", 58), ("retrain", 87)])
        self.assertEqual(list(state.aoc_tx.queue), [oam.swap_request(fields)] * 3)
        self.assertEqual(state.swap_counts()["downstream"], dict(requested=1, resent=2, retrain=1))
        self.assertIsNone(state.request)
        self.assertIsNone(state.rx_switch)
        self.assertEqual(state.retrain_reason, "bit swap acknowledgement timeout")

    def test_conflicting_request_does_not_replace_pending_swap(self):
        state = maintenance.Maintenance("C")
        state.start_transmit((bitloading.Entry(4, 512),) * 2)
        fields = [(oam.DECREASE, 1), (oam.INCREASE, 2)]
        state.tx_superframe = 245
        state._respond(fields)
        state.tx_superframe += 29
        state._respond(fields)
        state._respond([(oam.INCREASE, 1), (oam.DECREASE, 2)])
        ack = oam.swap_ack(245 + maintenance.SWAP_DELAY)
        self.assertEqual(list(state.aoc_tx.queue), [ack, ack, bytes([oam.AOC_UTC])])
        state.tx_superframe = 245 + maintenance.SWAP_DELAY + 1
        self.assertEqual([e.bits for e in state.tx_superframe_start()], [3, 5])
        self.assertEqual(state.report()["swap_counts"]["downstream"],
                         dict(acknowledged=1, ack_repeated=1, refused=1, applied=1))


class EocMessageTests(unittest.TestCase):
    def test_fast_byte_pair(self):
        """Figure 7-6: eoc6..1 in bits 7..2 of the even byte, eoc13..7 odd."""
        m = Eoc(ATU_R, True, True, True, 0x07)          # REQCOR to the ATU-R.
        even, odd = m.to_bytes()
        bits = m.bits
        self.assertEqual(bits & 0b11, 0b00)                   # eoc1-2 address.
        self.assertEqual(bits >> 2 & 0b111, 0b111)            # opcode, odd, protocol.
        self.assertEqual(even, (bits & 0x3F) << 2 | 0b11)
        self.assertEqual(odd, (bits >> 6) << 1 | 1)
        self.assertEqual(Eoc.from_bytes(even, odd), m)

    def test_sync_control_is_not_eoc(self):
        self.assertIsNone(Eoc.from_bytes(gdmt_data.NO_SYNC_ACTION, gdmt_data.NO_SYNC_ACTION))

    def test_round_trip(self):
        for m in (oam.command(oam.READ[8]), oam.data(0xA5, False),
                  Eoc(ATU_C, True, True, False, oam.DGASP)):
            self.assertEqual(Eoc.from_bytes(*m.to_bytes()), m)


class EocProtocolTests(unittest.TestCase):
    def test_read_registers(self):
        for delay in (0, 3, 8):
            master, _ = run([("read", 0), ("read", 2), ("read", 8)], delay)
            self.assertEqual([r[1] for r in master.results],
                             [REGISTERS[0], REGISTERS[2], REGISTERS[8]])

    def test_write_vendor_register(self):
        master, slave = run([("write", 4, b"\x12\x34"), ("read", 4)])
        self.assertEqual(master.results[1][1], b"\x12\x34\x00\x00")
        self.assertEqual(bytes(slave.registers[4]), b"\x12\x34\x00\x00")

    def test_read_only_and_reserved_registers(self):
        master, slave = run([("write", 0, b"X"), ("read", 9), ("command", "NEXT")])
        self.assertEqual([r[1] for r in master.results], ["UTC", "UTC", "UTC"])
        self.assertEqual(bytes(slave.registers[0]), REGISTERS[0])

    def test_latched_commands(self):
        master, slave = run([("command", "REQCOR"), ("command", "NOTCOR")])
        self.assertEqual(slave.latched, {"REQCOR", "NOTCOR"})
        master, slave = run([("command", "REQEND")], slave=slave)
        self.assertEqual(slave.latched, {"NOTCOR"})
        master, slave = run([("command", "RTN")], slave=slave)
        self.assertEqual(slave.latched, set())

    def test_at_most_three_outstanding(self):
        master = EocMaster([("read", 0)])
        sent = [master.next() for _ in range(10)]
        self.assertEqual(sum(m is not None for m in sent), 3)

    def test_acts_on_third_identical_message(self):
        slave = EocSlave(REGISTERS)
        for _ in range(2):
            slave.receive(oam.command(oam.REQCOR))
        self.assertEqual(slave.latched, set())
        slave.receive(oam.command(oam.REQCOR))
        self.assertEqual(slave.latched, {"REQCOR"})

    def test_autonomous_data(self):
        master, slave = run([("send", b"clear eoc")])
        self.assertEqual(bytes(slave.autonomous), b"clear eoc")

    def test_dying_gasp(self):
        slave = EocSlave(REGISTERS)
        master = EocMaster()
        slave.dying_gasp()
        for _ in range(8):
            master.slot(slave.next())
        self.assertEqual(master.gasps, 6)
        self.assertTrue(master.lpr)


class TestParameterTests(unittest.TestCase):
    def test_reqtpu_and_self_test_registers(self):
        import maintenance
        m = maintenance.Maintenance("R", registers=REGISTERS)
        m.test = {"attenuation": 12.3, "margin": -1.5}
        master, slave = run([("command", "REQTPU"), ("read", 6), ("read", 7),
                             ("command", "SLFTST"), ("read", 3)], slave=m.eoc_endpoint)
        results = [r[1] for r in master.results]
        self.assertEqual(results[1], bytes([25]))            # 12.5 dB in 0.5 dB steps.
        self.assertEqual(results[2], bytes([(-3) & 0xFF]))   # Signed: -1.5 dB.
        self.assertEqual(results[4], b"\x00")                # Self test passed.


class IndicatorTests(unittest.TestCase):
    def test_idle_is_all_ones(self):
        self.assertEqual(oam.indicator_bytes({}), (0xFF, 0xFF, 0xFF))

    def test_active_low_positions(self):
        """Table 7-2: ib8 FEBE-I ... ib17 HEC-F."""
        status = {"crc_i": True, "sef": True, "hec_f": True}
        b = oam.indicator_bytes(status)
        self.assertEqual(b, (0xFF, 0xFF & ~(1 << 0) & ~(1 << 5), 0xFF & ~(1 << 1)))
        self.assertEqual(oam.indicators_from(b), {"febe_i", "rdi", "hec_f"})


class AocTests(unittest.TestCase):
    def test_five_copies_and_stuffing(self):
        tx = oam.AocTransmitter()
        tx.send(oam.swap_ack(42))
        tx.send(oam.swap_ack(43))
        stream = [tx.next() for _ in range(40)]
        self.assertEqual(bytes(stream[:15]), oam.swap_ack(42) * 5)
        self.assertEqual(stream[15:35], [0] * 20)       # At least 20 stuffing bytes.
        self.assertEqual(bytes(stream[35:40]), oam.swap_ack(43) + oam.swap_ack(43)[:2])

    def test_three_of_five(self):
        message = oam.swap_request([(oam.DECREASE, 40), (oam.INCREASE, 41)])
        rx = oam.AocReceiver()
        corrupt = bytes([oam.SWAP]) + bytes(8)
        accepted = [rx.push(b) for b in message + corrupt + message + corrupt + message]
        self.assertEqual([m for m in accepted if m], [message])

    def test_request_formats(self):
        """Table 11-2 and 11-4: 4 fields normally, 6 in the extended request."""
        normal = oam.swap_request([(oam.INCREASE, 50), (oam.DECREASE, 60)])
        self.assertEqual((normal[0], len(normal)), (oam.SWAP, 9))
        extended = oam.swap_request([(oam.DECREASE, 60)] * 2 + [(oam.INCREASE, 50)] * 2)
        self.assertEqual((extended[0], len(extended)), (oam.EXTENDED, 13))
        self.assertEqual(oam.swap_fields(extended)[:2], [(oam.DECREASE, 60)] * 2)

    def test_apply_swap(self):
        table = tuple(bitloading.Entry(4, 512) for _ in range(10))
        new = oam.apply_swap(table, [(oam.INCREASE, 2), (oam.DECREASE, 3), (0x04, 4)],
                             bitloading.Entry)
        self.assertEqual([e.bits for e in new[:4]], [4, 5, 3, 4])
        self.assertEqual(new[3].gain, round(512 * 10 ** (2 / 20)))      # (11-1).


class OverheadRoleTests(unittest.TestCase):
    def test_mode3_and_mode2(self):
        single = gdmt_data.framing(3, [0] * 10, [64] + [0] * 9, 0, 0, 4, 4)
        self.assertEqual(gdmt_data.roles(single, "interleaved", 0)[0], "crc")
        self.assertEqual(gdmt_data.roles(single, "interleaved", 34)[0], "ib1")
        dual = gdmt_data.framing(2, [8] + [0] * 9, [64] + [0] * 9, 0, 2, 4, 4)
        self.assertEqual(gdmt_data.roles(dual, "fast", 2)[0], "eoc0")
        self.assertEqual(gdmt_data.roles(dual, "fast", 3)[0], "eoc1")
        self.assertEqual(gdmt_data.roles(dual, "interleaved", 5)[0], "aoc")

    def test_overhead_round_trip(self):
        class Source(gdmt_data.Overhead):
            def __init__(self):
                self.messages = deque([oam.command(oam.REQCOR).to_bytes()])

            def indicators(self):
                return oam.indicator_bytes({"crc_i": True})

            def eoc(self):
                return self.messages.popleft() if self.messages else None

            def aoc(self):
                return 0x5A

        config = gdmt_data.framing(3, [0] * 10, [32] + [0] * 9, 0, 0, 4, 1)
        framer, deframer = gdmt_data.Framer(config, Source()), gdmt_data.Deframer(config)
        seen = {}
        for _ in range(gdmt_data.FRAMES):
            for report in deframer.push(framer.push(interleaved=bytes(32))):
                role = gdmt_data.roles(config, "interleaved", report.frame % 68)[0]
                seen.setdefault(role, []).append(report.sync)
        self.assertEqual(seen["ib1"], [0xFE])
        self.assertIn(0x5A, seen["aoc"])
        pairs = list(zip(seen["eoc0"], seen["eoc1"]))
        self.assertEqual(Eoc.from_bytes(*pairs[0]), oam.command(oam.REQCOR))


if __name__ == "__main__":
    unittest.main()
