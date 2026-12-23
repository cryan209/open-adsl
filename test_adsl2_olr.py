from dataclasses import replace
import math
import unittest

import adsl2_messages as msg
import adsl2_olr as olr
import bitloading
import pmstc
from tools.adsl_files import Session


class Commands(unittest.TestCase):
    def params(self, n):
        table = (bitloading.Entry(4, 512),)*(n-1)
        return msg.Params(table, tuple(range(1, n)), False, pmstc.choose(4*(n-1), 'down', n))

    def test_table_9_7(self):
        for n, hexdata in [(256, '01 01 02 23 20 03 ff 20 05'),
                           (512, '01 01 00 02 00 23 20 03 01 ff 20 05')]:
            p = self.params(n)
            command = olr.encode(p, {35: 3, n-1: 5}, n == 512)
            self.assertEqual(command, bytes.fromhex(hexdata))
            new = olr.parse(p, command, n == 512, 'down', False)
            self.assertEqual((new.table[34].bits, new.table[-1].bits), (3, 5))
            self.assertEqual(new.framing, p.framing)

    def test_no_partial_updates(self):
        p = self.params(256)
        command = olr.encode(p, {35: 3, 99: 5}, False)
        for bad in (command[:-1], command+b'x', command[:6]+command[3:6],
                    command[:-1]+b'\x06', command[:-2]+b'\x21\x05',
                    command[:-3]+b'\0\x20\x05'):
            with self.assertRaises(ValueError):
                olr.parse(p, bad, False, 'down', True)
        self.assertEqual(p.table[34].bits, 4)
        sra = olr.encode(p, {35: 3}, False)
        self.assertEqual(sra[:4], bytes.fromhex('01 03 03 fb'))
        with self.assertRaises(ValueError):
            olr.parse(p, sra, False, 'down', False)
        with self.assertRaises(ValueError):
            olr.parse(p, sra[:4]+b'\0'+sra[5:], False, 'down', True)

    def test_disabled_sra_responds_and_lost_request_expires(self):
        p = self.params(256)
        a, b = olr.Control('down', False, True), olr.Control('up', False, False)
        for e in a, b:
            e.tx = e.rx = p
            e.framer = pmstc.Transmitter(p.framing, {0: bytes})

        def read(sender):
            rx = pmstc.MdlcReceiver()
            rx.push(bytes(sender.framer.overhead.messages))
            sender.framer.overhead.messages.clear()
            return rx.frames

        a.request({35: 3})
        b.messages(read(a), 10)
        self.assertFalse(b.flag_tx())
        reply = read(b)
        self.assertEqual(reply[0][3], b'\x01\x83\x03')
        a.messages(reply, 20)
        self.assertEqual(a.rejected, 1)
        a.request({35: 3, 99: 5})
        read(a)  # Discard before the peer receives it.
        a.messages([], 100)
        a.messages([], 1699)
        self.assertIsNotNone(a.pending)
        a.messages([], 1700)
        self.assertIsNone(a.pending)
        self.assertEqual(a.timeouts, 1)
        self.assertIs(a.rx, p)


class Automatic(unittest.TestCase):
    def setUp(self):
        table = (bitloading.Entry(6, 512),)*12
        framing = pmstc.Config((pmstc.Path((20,), 1, 1, 4, 1, 72),))
        self.p = msg.Params(table, tuple(range(1, 13)), False, framing)
        self.auto = olr.Adapt(olr.Policy(), self.p)
        self.reference = bitloading.GAP_DB+10*math.log10(63)

    def observe(self, weak, params=None):
        snr = {k: self.reference+(2 if k in weak else 7) for k in range(1, 13)}
        return self.auto.observe(params or self.p, snr, True)

    def test_dwell_requires_same_tones_and_uninterrupted_measurements(self):
        first, second = range(1, 5), range(5, 9)
        for tones in (first, first, second, first, first):
            self.assertEqual(self.observe(tones), {})
        self.auto.reset()  # Missed marker or a timing adjustment.
        for _ in range(2):
            self.assertEqual(self.observe(first), {})
        self.assertEqual(self.observe(first), dict.fromkeys(first, 5))
        self.auto.reset()
        reduced = replace(self.p, table=(bitloading.Entry(5, 512),)*4+self.p.table[4:],
                          framing=pmstc.Config((replace(self.p.framing.paths[0], l=68),)))
        for _ in range(4):
            self.assertEqual(self.observe((), reduced), {})
        self.assertEqual(self.observe((), reduced), dict.fromkeys(first, 6))
        self.assertEqual(self.observe((), self.p), {})

    def test_isolated_tone_swaps_instead(self):
        for _ in range(3):
            changes = self.observe({3})
        self.assertEqual(changes[3], 5)
        self.assertEqual(sum(b-6 for b in changes.values()), 0)
        with self.assertRaises(ValueError):
            olr.Policy(low=8, high=7)

    def test_simultaneous_noise_and_recovery(self):
        session = Session('2', metres=4000, auto_sra=olr.Policy(), bitswap=True)
        c, r = session.call.central, session.call.remote
        rates = session.rates
        for e in c, r:
            e.line_in.raise_noise(4.5, 1000)
        pair = bytes(range(256))*400, bytes(range(251))*405
        self.assertEqual(session.transfer(*pair), pair)
        self.assertEqual(session.rates, rates)
        for rx, tx, rate, offset in ((r, c, rates[0], 1), (c, r, rates[1], 4)):
            changes = rx.olr.rate_changes
            self.assertGreaterEqual(len(changes), 2)
            self.assertLess(changes[0][0], 1000)
            self.assertLess(changes[0][1], rate)
            self.assertGreater(changes[-1][0], 1000)
            self.assertEqual(changes[-1][1], rate)
            self.assertEqual(tx.olr.tx_changes, rx.olr.rx_changes)
            self.assertTrue(all(t % 68 == offset for t in rx.olr.rx_changes))
            self.assertEqual(rx.olr.rx.table, tx.olr.tx.table)
            self.assertEqual(rx.report.crc_errors, 0)
            self.assertEqual(rx.report.uncorrectable, 0)
        self.assertEqual(session.retrains, 0)
        counts = [len(e.olr.rx_changes) for e in (c, r)]
        r.line_in.raise_noise(4.5, 50)
        session.idle(500)
        self.assertEqual(counts, [len(e.olr.rx_changes) for e in (c, r)])
        self.assertIsNone(r.olr.pending)


class Sampled(unittest.TestCase):
    def test_decision_directed_swap(self):
        session = Session('2', bitswap=True)
        c, r = session.call.central, session.call.remote
        initial = r.olr.rx
        rates = session.rates
        r.line_in.tone_noise[155] = 5
        pair = bytes(range(256))*100, bytes(range(251))*80
        self.assertEqual(session.transfer(*pair), pair)
        self.assertEqual(r.olr.rx_changes, c.olr.tx_changes)
        self.assertTrue(r.olr.rx_changes)
        self.assertEqual(r.olr.rx_changes[0] % 68, 1)
        self.assertLess(r.olr.rx.table[154].bits, initial.table[154].bits)
        self.assertEqual(r.olr.rx.table, c.olr.tx.table)
        self.assertEqual(session.rates, rates)
        self.assertEqual(r.report.crc_errors, 0)
        self.assertEqual(r.report.uncorrectable, 0)

    def test_live_plus_sra_and_restore(self):
        session = Session('2+', sra=True)
        c, r = session.call.central, session.call.remote
        self.assertEqual(r.far['c_msg1'][0].ra_mode, 3)
        old = r.olr.rx, c.olr.rx
        rates = session.rates
        # Keep the downstream busy beyond the return request and marker.
        pair = bytes(range(256))*1100, bytes(range(251))*120
        session.request_rate('down', -24)
        session.request_rate('up', -5)
        self.assertEqual(session.transfer(*pair), pair)
        for i, (tx, rx, offset, delta) in enumerate(((c, r, 1, 24), (r, c, 4, 5))):
            self.assertEqual(tx.olr.tx_changes, rx.olr.rx_changes)
            self.assertEqual(len(tx.olr.tx_changes), 1)
            self.assertEqual(tx.olr.tx_changes[0] % 68, offset)
            self.assertEqual(tx.olr.tx.table, rx.olr.rx.table)
            self.assertEqual(rx.olr.rx.framing.bits, old[i].framing.bits-delta)
            self.assertLess(session.rates[i], rates[i])
            changes = {k: a.bits for k, (a, b) in enumerate(zip(old[i].table, rx.olr.rx.table), 1) if a != b}
            if not i:
                self.assertGreater(max(changes), 255)
            rx.olr.request(changes)
        self.assertEqual(session.transfer(*pair), pair)
        self.assertEqual(session.rates, rates)
        for rx, params in zip((r, c), old):
            self.assertEqual(rx.olr.rx, params)
            self.assertEqual(rx.report.uncorrectable, 0)
            self.assertEqual(rx.report.crc_errors, 0)
            self.assertEqual(rx.sync_changes, 2)
            self.assertFalse(rx.sync_inverted)
        self.assertEqual(session.retrains, 0)
