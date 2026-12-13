import collections
import os
import struct
import unittest
from unittest.mock import Mock, patch

import bme_boot
import ghs

PINNED = os.getenv("OPEN_ADSL_XTENSA_TEST")


class GuestLifecycleTests(unittest.TestCase):
    @patch("bme_boot.image", return_value=b"firmware")
    @patch("bme_boot.tempfile.NamedTemporaryFile")
    @patch("bme_boot.subprocess.Popen")
    def test_spawn_failure_releases_image(self, popen, tempfile, _image):
        popen.side_effect = FileNotFoundError("QEMU missing")
        with self.assertRaisesRegex(FileNotFoundError, "QEMU missing"):
            bme_boot.Boot()
        tempfile.return_value.close.assert_called_once_with()

    @patch("bme_boot.image", return_value=b"firmware")
    @patch("bme_boot.tempfile.NamedTemporaryFile")
    @patch("bme_boot.subprocess.Popen")
    @patch("bme_boot.probe.Guest", side_effect=RuntimeError("debug setup failed"))
    def test_reset_failure_releases_guest_and_image(self, _guest, popen, tempfile, _image):
        proc = popen.return_value
        proc.poll.return_value = None
        with self.assertRaisesRegex(RuntimeError, "debug setup failed"):
            bme_boot.Boot()
        proc.kill.assert_called_once_with()
        proc.wait.assert_called_once_with()
        proc.stdin.close.assert_called_once_with()
        proc.stdout.close.assert_called_once_with()
        tempfile.return_value.close.assert_called_once_with()


class FormatTests(unittest.TestCase):
    def test_printf_conversions(self):
        self.assertEqual(bme_boot.cformat("p%d %x %08x %c %p %%", [0xffffffff, 255, 0x1234, 65, 16]),
                         "p-1 ff 00001234 A 0x10 %")
        self.assertEqual(bme_boot.cformat("%u %5d|", [7, 3]), "7     3|")

    def test_strings_come_from_the_image(self):
        data = bytes(16) + b"hello\0"
        self.assertEqual(bme_boot.string_at(bme_boot.LOAD + 16, data), "hello")
        self.assertIsNone(bme_boot.string_at(bme_boot.LOAD - 4, data))


class ReceiveTests(unittest.TestCase):
    def test_ghs_report_preserves_signal_and_guard_bins(self):
        report = bme_boot.ghs_report(ghs.table("c"))
        bins = list(struct.iter_unpack(">hh", report[4:88]))
        self.assertEqual([i for i, pair in enumerate(bins) if pair != (0, 0)], [3, 10, 17])
        self.assertEqual(bins[3], (10922, 0))
        shifted = ghs.table("c")[1:] + ghs.table("c")[:1]
        self.assertGreater(struct.unpack_from(">hh", bme_boot.ghs_report(shifted), 16)[1], 0)
        with self.assertRaises(ValueError):
            bme_boot.ghs_report([0] * 255)

    def test_rms_follows_consumed_pcm_and_live_gain(self):
        boot = object.__new__(bme_boot.Boot)
        boot.bfifo = collections.deque()
        boot.events = collections.Counter()
        boot.afe = [0] * 32
        boot.rx_rms = 0
        boot.sync = Mock()
        boot.write = Mock()
        boot.vpending = 0
        addr = bme_boot.DMA_CONTROL + 12
        boot.mmio = {addr + 128: bme_boot.BFIFO, addr + 192: 0x402ce834}

        def transfer():
            boot.mmio[addr] = 0x3031c01
            boot.dma_started = {3}
            boot.complete_dma()

        boot.queue_ghs([1, 0, -1, 0] * 64 + [0] * 256)
        self.assertEqual(boot.load(bme_boot.RX_POWER, 4), 0)
        transfer()
        self.assertAlmostEqual(boot.rx_rms, 2**-0.5)
        for mode, shift in [(0, 4), (0x109, 2)]:
            boot.mmio[bme_boot.RX_CONFIG] = mode
            self.assertEqual(boot.load(bme_boot.RX_POWER, 4) >> (shift + 13), 181)
        boot.afe[31] = 8
        boot.afe[1] = (8 << 6) | (3 << 22)  # PGA1 index 9
        boot.afe[8] = 3
        self.assertAlmostEqual(bme_boot.afe_gain(boot.afe), 10.0)
        self.assertEqual(boot.load(bme_boot.RX_POWER, 4) >> 15, 1810)
        transfer()
        self.assertEqual(boot.load(bme_boot.RX_POWER, 4), 0)

    def test_bfifo_waits_for_report_then_interrupts(self):
        boot = object.__new__(bme_boot.Boot)
        boot.events = collections.Counter()
        boot.vpending = 0
        boot.dma_started = set()
        boot.bfifo = collections.deque()
        boot.sync = Mock()
        boot.write = Mock()
        boot.console = {}
        addr = bme_boot.DMA_CONTROL + 12
        boot.mmio = {addr + 0x80: bme_boot.BFIFO, addr + 0xc0: 0x402ce834}
        boot.store(addr, 4, 0x19031801)
        boot.complete_dma()
        self.assertEqual(boot.vpending, 0)
        self.assertEqual(boot.dma_started, {3})
        boot.write.assert_not_called()
        with self.assertRaises(ValueError):
            boot.queue_bfifo(bytes(6400))
        report = bytes.fromhex("00000003") + bytes(range(256)) * 3
        boot.queue_bfifo(report)
        boot.complete_dma()
        self.assertEqual(boot.vpending, 1 << 23)
        self.assertEqual(boot.mmio[addr], 0x19031901)
        self.assertFalse(boot.dma_started)
        self.assertEqual(b"".join(call.args[1] for call in boot.write.call_args_list),
                         report.ljust(0x1904, b"\0"))
        self.assertEqual(boot.events["bfifo_reports"], 1)


class AfifoTests(unittest.TestCase):
    def test_dma_partial_read_on_channel_two(self):
        boot = Mock()
        boot.afifo = bytes(range(256)) * 128
        boot.dma_started = {2}
        boot.events = collections.Counter()
        boot.vpending = 0
        addr = bme_boot.DMA_CONTROL + 8
        boot.mmio = {addr: 0x04031001, addr + 0x80: bme_boot.AFIFO + 12,
                     addr + 0xc0: 0x40300000}
        bme_boot.Boot.complete_dma(boot)
        self.assertEqual([c.args for c in boot.write.call_args_list],
                         [(0x40300000, boot.afifo[12:1036]),
                          (0x40300400, boot.afifo[1036:1040])])
        self.assertEqual(boot.mmio[addr], 0x04031101)
        self.assertEqual(boot.vpending, 1 << (bme_boot.DMA_IRQ + 2))
        self.assertFalse(boot.dma_started)

    def test_snapshot_size(self):
        for n in (0, bme_boot.AFIFO_SIZE - 1, bme_boot.AFIFO_SIZE + 1):
            with self.assertRaises(ValueError):
                bme_boot.capture_afifo(bytes(n))

    @unittest.skipUnless(PINNED, "requires AVM image and QEMU")
    def test_firmware_captures_ghs_symbols(self):
        # The reference stays at the bench. Eight data symbols fill the FIFO.
        samples = ghs.modulate("c", b"\xa7")
        pcm = [round(x * 30000) for x in samples[ghs.SPS:]]
        fmt = f">{len(pcm)}h"
        raw = struct.pack(fmt, *pcm)
        captured = bme_boot.capture_afifo(raw)
        self.assertTrue(captured == raw, "AFIFO DMA changed the waveform")
        decoded = [x / 30000 for x in struct.unpack(fmt, captured)]
        self.assertEqual(ghs.demodulate("c", samples[:ghs.SPS] + decoded), b"\xa7")


class PayloadTests(unittest.TestCase):
    def test_line_settings_and_missing_reply(self):
        boot = Mock()
        boot.request.side_effect = [[bytes([0, 0, 9, bme_boot.OK, 1, 0])],
                                    [bytes([1, 0, 192, 1, 0, 2, 251, 0])]]
        statuses = bme_boot.Boot.start_line(boot, profile=3, modes=8, tones=0x22, board=2)
        self.assertEqual(statuses, {"system info": bme_boot.OK, "provision": None})
        info, provision = boot.request.call_args_list
        self.assertEqual(info.args[4], bme_boot.system_info(3))
        self.assertEqual(provision.args[4], bme_boot.provisioning(8, 0x22, 2))

    def test_bring_up_payloads(self):
        info = bme_boot.system_info(psd_mask=3, ports=2)
        self.assertEqual((len(info), info[61], info[62]), (88, 3, 2))
        prov = bme_boot.provisioning()
        self.assertEqual(len(prov), 130)
        self.assertEqual(bme_boot.provisioning(ghs_sets=4)[79:81], b"\x11\x04")
        self.assertEqual((prov[2:6], prov[79], prov[124]), (b"\0\0\0\1", 0x11, 1))


@unittest.skipUnless(PINNED, "requires AVM image and QEMU")
class LineTests(unittest.TestCase):
    def test_adsl_profile_rejects_minimal_system_info(self):
        with bme_boot.Boot() as boot:
            self.assertEqual(boot.run(120, ticks=150)[0], "ticks")
            self.assertEqual(boot.start_line(profile=18), {"system info": bme_boot.BAD_VALUE})
            self.assertTrue(any("LOS tones are not set for this bandPlan 18" in line
                                for _, line in boot.log()))

    def test_live_a43_receiver(self):
        with bme_boot.Boot() as boot:
            self.assertEqual(boot.run(120, ticks=150)[0], "ticks")
            statuses = boot.start_line(ghs_sets=4)
            self.assertEqual(statuses["provision"], bme_boot.OK)
            passed, result = bme_boot.check_c_tones(boot)
            self.assertTrue(passed, (result, boot.log()[-8:]))
            self.assertEqual(boot.events["dma3"], 112)
            self.assertEqual(boot.word(0x40191e78), boot.word(0x40191e74))
            lines = [t for _, t in boot.log()]
            self.assertIn("Link(0) 1 -> 3", lines)
            self.assertTrue(any("signal Det for Set: 0" in t for t in lines))
            self.assertFalse(any("shut down" in t for t in lines))

    def test_enable_starts_g_hs(self):
        with bme_boot.Boot() as boot:
            self.assertEqual(boot.run(120, ticks=150)[0], "ticks")
            statuses = boot.start_line()
            self.assertEqual(statuses["system info"], bme_boot.OK)
            self.assertEqual(statuses["provision"], bme_boot.OK)
            self.assertEqual(boot.word(0x4018ff74), 1)        # Port 0 enabled.
            self.assertEqual(boot.run(120, ticks=boot.events["timer0"] + 30)[0], "ticks")
            text = [t for _, t in boot.log()]
            # System info loads the FMC and DMC microcode engines.
            self.assertTrue(any(t.startswith("loading FMC") for t in text))
            self.assertTrue(any(t.startswith("loading DMC") for t in text))
            self.assertIn("xdslProvImportDb(VTU_R) PILOTS = 360 520 700 800", text)
            self.assertTrue(any("XDSL_PROTO_GHS_IDLE" in t for t in text))
            self.assertIn("0 : Try Normal GHS 1:fffff7ff", text)
            self.assertFalse(any("shut down" in t for t in text))


@unittest.skipUnless(PINNED, "requires AVM image")
class ImageTests(unittest.TestCase):
    def test_copy_table(self):
        table = bme_boot.copy_table()
        self.assertEqual(len(table), 14)
        self.assertEqual(table[8], (0x40005000, bme_boot.WINDOW_VECTORS, 384))
        self.assertEqual(table[-1], (0x60020000, 0x19876c, 16314))

    def test_emulated_sites(self):
        intregs, ccompare = bme_boot.sites()
        self.assertEqual(len(intregs), 33)
        self.assertEqual(intregs[0x60023f7e], "rsr a2, interrupt")
        self.assertEqual(sorted(ccompare.values()), [0, 0, 0, 1])
        rfue = {a for a, _ in bme_boot.scan("rfue")}
        self.assertTrue(set(bme_boot.RFUE) <= rfue)


@unittest.skipUnless(PINNED, "requires AVM image and QEMU")
class BootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.boot = bme_boot.Boot()
        cls.stop = cls.boot.run(seconds=120, ticks=150)
        cls.text = [text for _, text in cls.boot.log()]

    @classmethod
    def tearDownClass(cls):
        cls.boot.close()

    def test_runs_past_the_watchdog_on_its_own_tick(self):
        # The symbol watchdog raised errno 17 at tick 119 without the counter.
        self.assertEqual(self.stop[0], "ticks", self.stop)
        self.assertGreaterEqual(self.boot.events["timer0"], 150)
        self.assertFalse(any("shut down" in t for t in self.text), self.text)

    def test_consoles_and_log(self):
        self.assertEqual(self.boot.console[0xe00a0000], b"Application Init\r\n")
        self.assertEqual(self.boot.console[0xe00a2000], b"Trace console init\r\n")
        self.assertIn("RxConst: DS Sample/Sync:4096 Tones:2048", self.text)
        self.assertTrue(any(t.startswith("HPI: Init rxTaskID") for t in self.text))
        self.assertIn("initBME : slicer task creation ... done.", self.text)

    def test_afe_identified(self):
        # Without the AFE port the driver timed out and shut down, errno 307.
        self.assertIn(" AFE Version = 0xf1", self.text)
        self.assertEqual(self.boot.afe[3], 0x40000)

    def test_host_messages(self):
        boot = self.boot
        boot.receive()                       # Posted during boot.
        version = boot.request(0, 0, 198, ctag=5)[-1]
        self.assertEqual(version[:6], bytes([0, 0, 198, 0x01, 5, len(version) - 6]))
        self.assertTrue(version[6:].startswith(b"Firmware-VTU-R:9.5.10.8.ENGIKF6850"))
        self.assertIn(b"IFE<num:Dev.Rev> <0:241.0>", version)
        self.assertEqual(boot.request(0, 0, 7, ctag=6)[-1], bytes([0, 0, 7, 0x89, 6, 0]))
        self.assertEqual(boot.request(0, 0, 3, ctag=7)[-1], bytes([0, 0, 3, 0x88, 7, 0]))
        executed = [t for _, t in boot.log() if "API: Executing" in t]
        self.assertEqual(executed, [])        # HPI debug logging is off by default.

    def test_interrupt_map(self):
        # Timers 0 and 1, the DMA engine, bit 9 and the eight channels 20-27.
        self.assertEqual(self.boot.venable, 0xff00303)
        self.assertEqual(self.boot.mmio[0xe0008194], 0xc0de)


if __name__ == "__main__":
    unittest.main()
