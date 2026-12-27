from hashlib import sha256
from importlib.util import find_spec
import os
from pathlib import Path
from struct import pack_into
import unittest

from tools.nokia.host_upload import trace_first_batch, trace_upload
from tools.nokia.sachem import CONTROL, SELECTOR, FIRST_VECTOR, SECOND_VECTOR, STARTUP_WRITES, modem_images, trace_arm
from tools.nokia.wrapper import run_wrapper
from tools.nokia.zimg import unpack_zimg

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")
HAVE_UC = find_spec("unicorn") is not None


def pair():
    raw = bytearray(192)
    pack_into(">7I", raw, 4, 288, 64, 288, 0, 352, 64, 352)
    raw[32:40] = FIRST_VECTOR
    raw[96:104] = SECOND_VECTOR
    return raw


class RuntimeRamTests(unittest.TestCase):
    def test_feq_signed_mantissas_include_both_low_nibbles(self):
        from struct import pack
        from tools.nokia.training_gain import coefficient

        self.assertEqual(coefficient(pack("<Hhh", 0xAB03, -2, 1)), complex(27, -22) / 65536)
        self.assertEqual(coefficient(pack("<Hhh", 0x0F00, -32768, 32767)),
                         complex(1 - 2**-19, -1))

    def test_runtime_tx_selects_bank_and_checks_trellis(self):
        from types import SimpleNamespace
        from bitloading import Entry
        from gdmt_data import Buffer, Framing
        from tools.nokia.training_runtime import RuntimePath

        framing = Framing(3, Buffer(overhead=False), Buffer((16,), parity=4, depth=8))
        regs = {0x71C: 0, 0x71A: 0, 0x716: 0x0411, 0x710: 0x3080, 0xF00: 1}
        supervisor = SimpleNamespace(irq=SimpleNamespace(rd=regs.__getitem__),
                                     programs={"tx": (0,) * 15 + (0xC944,)},
                                     maps={"tx": (0x0401, 0x2107, 0xFC00)})
        path = RuntimePath(supervisor, "tx", framing, True)
        self.assertEqual(path.framing, framing)
        self.assertEqual(path.frames, 68)
        self.assertEqual(path.sync_bins([Entry()] * 6 + [Entry(8, 512)], 0.5), {7: 0.5 - 0.5j})
        boot = {0xa08: 12, 0xa04: 0, 0xa00: 0x0411, 0xa20: 0x8030, 0xf00: 0x11}
        dsp = SimpleNamespace(word=boot.__getitem__)
        self.assertEqual(RuntimePath(supervisor, "tx", framing, True, dsp).framing, framing)
        boot[0xa00] ^= 1
        with self.assertRaisesRegex(RuntimeError, "framing disagrees"):
            RuntimePath(supervisor, "tx", framing, True, dsp)
        regs[0xF00] = 0
        with self.assertRaisesRegex(RuntimeError, "trellis enable"):
            RuntimePath(supervisor, "tx", framing, True)

    def test_runtime_rx_cell_status_tracks_delineation(self):
        from types import SimpleNamespace
        from atm import CELL, DELTA, CellSource, Delineator
        from gdmt_data import Buffer, Framing
        from tools.nokia.modem_dsp import Sachem
        from tools.nokia.training_runtime import RuntimePath

        dsp = Sachem()
        for reg, value in {0x60c: 8, 0x902: 0x0411, 0x920: 0x3000, 0xe02: 64, 0xe04: 0x200, 0xc00: 0x1123}.items():
            dsp.write(reg, value)
        supervisor = SimpleNamespace(programs={"rx": (0,) * 17 + (0xC944,)},
                                     maps={"rx": (0x2107, 0xFC00)})
        framing = Framing(3, Buffer(overhead=False), Buffer((16,), parity=4, depth=8))
        path = RuntimePath(supervisor, "rx", framing, False, dsp)
        rx, source = Delineator(), CellSource()
        cells = {("interleaved", 0): rx}
        path.rx_superframe_done(cells)
        dsp.write(0xc00, 0x7123)  # Guest writes cannot force receive lock.
        self.assertEqual(dsp.read(0xc00), 0x1123)
        rx.push(source.take(CELL * (DELTA + 1)))
        path.rx_superframe_done(cells)
        self.assertEqual(dsp.read(0xc00), 0x3123)
        rx.lose_alignment()
        path.rx_superframe_done(cells)
        self.assertEqual(dsp.read(0xc00), 0x1123)

    def test_runtime_cell_counters_are_interval_deltas(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, call
        from atm import CELL, DELTA, CellSource, Delineator
        from performance import SUPERFRAME_MS
        from tools.nokia.modem_dsp import Sachem
        from tools.nokia.training_runtime import RuntimeStatistics

        dsp = Sachem()
        for reg, value in zip((0x51e, 0x520, 0x522), (0x3248, 0x7fff, 0x3a)):
            dsp.write(reg, value)
        boot = SimpleNamespace(modem=SimpleNamespace(dsp=dsp), showtime_at=0,
                               statistics_irq=Mock(), statistics_samples=[0])
        stats = RuntimeStatistics(SimpleNamespace(irq=None), SUPERFRAME_MS, boot)
        stats.start()
        rx, source = Delineator(), CellSource()
        cells = {("interleaved", 0): rx}
        rx.push(source.take(CELL * (DELTA + 2)))
        stats.superframe(cells)
        stats.superframe(cells)  # No cells arrived since the last PM interrupt.
        rx.push(source.take(CELL * 5))
        stats.superframe(cells)
        self.assertEqual(boot.statistics_irq.call_args_list,
                         [call(), call(0, rx_cells=(0, 2)), call(0, rx_cells=(0, 0)),
                          call(0, rx_cells=(0, 5))])


class TrainingClockTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import Mock
        from tools.nokia.training_sachem import TrainingSachem

        self.pilot = Mock(elapsed=0, deadline=None, boot_receiver=None)
        self.device = TrainingSachem(self.pilot)
        self.device.irq.rd.return_value = 4

    def test_fifo_constellations_match_wire_bytes(self):
        from gdmt_init import r_byte
        from tools.nokia.training_tx import dual_bank
        from tools.nokia.training_medley import NativeMedley

        for byte in range(256):
            word = NativeMedley._pair_swap(byte) * 0x101
            self.assertEqual(dual_bank(word), r_byte(byte))
        self.assertNotEqual(dual_bank(0xFF00), dual_bank(0x00FF))

    def test_segue_requires_ten_consecutive_armed_symbols(self):
        for _ in range(9):
            self.device.rx_score(-1)
            self.device.tick(True)
        self.device.rx_score(1)
        self.device.tick(False)
        for _ in range(9):
            self.device.rx_score(-1)
            self.device.tick(True)
        supervisor = self.pilot.supervisor
        supervisor.segue.assert_not_called()
        supervisor.tx_done.assert_not_called()
        self.device.rx_score(-1)
        self.device.tick(True)
        supervisor.segue.assert_called_once_with()
        supervisor.tx_done.assert_called_once_with()

    def test_serial_fifo_refills_on_sixteenth_symbol_and_blocks_early_compare(self):
        refills = []

        def words():
            for i in range(2):
                refills.append(self.device.symbols)
                yield i

        # Declare one word, then have the guest supply a second.
        self.device.queue(0x2DDB4, words(), (26, 0, 1), 1)
        for _ in range(10):
            self.device.tick(True)
        for _ in range(15):
            self.device.tick(False)
        self.assertEqual(refills, [0])
        with self.assertRaisesRegex(RuntimeError, "busy FIFO"):
            self.device.tick(False)
        self.assertEqual(refills, [0, 26])
        self.assertFalse(self.device.drains)


class SachemTests(unittest.TestCase):
    @unittest.skipUnless(HAVE_UC, "requires Unicorn")
    def test_sar_reset_discards_partial_pdu_without_resetting_descriptors(self):
        from unittest.mock import Mock
        import aal5
        from tools.nokia.sar import ACTIVE, VC, Sar

        vm = Mock()
        memory = {ACTIVE: b"\x01", VC: b"\x01\x00\x00\x23"}
        vm.mem_read.side_effect = lambda addr, size: memory[addr]
        sar = Sar(vm)
        sar.tx[0], sar.rx[0] = 5, 6
        first, *_ = aal5.segment(b"old" * 32, 35)
        sar.up(b"".join(first))  # First cell of an unfinished PDU.
        self.assertEqual(len(sar.reassembly), 1)
        sar.line_reset()
        self.assertEqual((sar.tx[0], sar.rx[0]), (5, 6))
        for header, payload in aal5.segment(b"new link", 35):
            sar.up(header + payload)
        self.assertEqual(list(sar.incoming), [(0, (0, 35), b"new link")])

    @unittest.skipUnless(HAVE_UC, "requires Unicorn")
    def test_sar_counts_bad_pdu_without_poisoning_other_circuits(self):
        from unittest.mock import Mock
        import aal5
        from tools.nokia.sar import ACTIVE, VC, Sar

        vm = Mock()
        memory = {ACTIVE: b"\x01", VC: b"\x01\x00\x00\x23",
                  VC + 4: b"\x01\x00\x00\x64"}
        vm.mem_read.side_effect = lambda addr, size: memory.get(addr, bytes(size))
        sar = Sar(vm)
        good = [header + data for header, data in aal5.segment(b"first" * 100, 100)]
        bad = [header + data for header, data in aal5.segment(b"corrupt" * 100, 35)]
        bad[0] = bad[0][:5] + bytes((bad[0][5] ^ 1,)) + bad[0][6:]
        from itertools import zip_longest
        for a, b in zip_longest(bad, good):
            if a:
                sar.up(a)
            if b:
                sar.up(b)
        self.assertEqual(list(sar.incoming), [(1, (0, 100), b"first" * 100)])
        self.assertEqual((sar.aal5_errors, sar.dropped), (1, 1))
        for header, data in aal5.segment(b"recovered", 35):
            sar.up(header + data)
        self.assertEqual(list(sar.incoming), [(1, (0, 100), b"first" * 100),
                                             (0, (0, 35), b"recovered")])
        sar.line_reset()
        self.assertEqual(list(sar.incoming), [])
        for header, data in aal5.segment(b"fresh link", 35):
            sar.up(header + data)
        self.assertEqual(list(sar.incoming), [(0, (0, 35), b"fresh link")])
        self.assertEqual((sar.aal5_errors, sar.dropped), (1, 1))

    def test_rom_download_rejects_bad_bytes_and_partial_commit(self):
        from tools.nokia.host_upload import RomDownload

        def window(command, offset=0, data=b""):
            raw = bytearray(512)
            raw[0] = command
            pack_into("<IH", raw, 8, offset, len(data))
            raw[14:14+len(data)] = data
            return raw

        download = RomDownload((b"boot", b"modem"), slot=2)
        with self.assertRaisesRegex(ValueError, "bytes differ"):
            download.command(window(0x12, 0, b"boX"))
        self.assertEqual(download.command(window(0x12, 0, b"bo"))[1:4], b"\x65\x00\x01")
        with self.assertRaisesRegex(ValueError, "unexpected upload command"):
            download.command(window(0x14))
        download.command(window(0x12, 2, b"ot"))
        self.assertEqual(download.command(window(0x14))[1:4], b"\x80\x00\x00")
        self.assertFalse(download.complete)
        download.command(window(0x12, 0, b"modem"))
        download.command(window(0x14))
        self.assertTrue(download.complete)
        self.assertEqual(download.images, [b"boot", b"modem"])

    def test_descriptor(self):
        first, second = modem_images(bytes(pair()))
        self.assertEqual([(r.file_offset, r.host_address, len(r.data)) for r in (first, second)],
                         [(32, 288, 64), (96, 352, 64)])

    def test_bad_descriptor_ignores_bare_markers(self):
        for index in (4, 8, 12, 16, 20, 24, 28, 100):
            with self.subTest(index=index):
                raw = pair()
                raw[index] ^= 0x80
                with self.assertRaises(ValueError):
                    modem_images(bytes(raw))

    def test_truncated_pair(self):
        with self.assertRaises(ValueError):
            modem_images(bytes(pair()[:100]))

    @unittest.skipUnless(ROM_DIR, "archived fixtures not provided")
    def test_all_eight_archives_have_only_three_unique_modem_images(self):
        files = sorted(Path(ROM_DIR).glob("*Gx1x*"))
        self.assertEqual(len(files), 8)
        unique = {1: set(), 2: set()}
        for file in files:
            for m in modem_images(unpack_zimg(file.read_bytes()).payload):
                unique[m.slot].add(sha256(m.data).hexdigest())
        self.assertEqual({i: {s[:16] for s in hashes} for i, hashes in unique.items()},
                         {1: {"2e89cf5f8092306a", "3c3bbdebef7335a7"}, 2: {"a49e7612f27bbe82"}})

    @unittest.skipUnless(ROM_DIR and HAVE_UC, "requires archived fixtures and Unicorn")
    def test_all_three_arm_binaries_share_mmio_frontier(self):
        images = {}
        for file in Path(ROM_DIR).glob("*Gx1x*"):
            for m in modem_images(unpack_zimg(file.read_bytes()).payload):
                images[sha256(m.data).hexdigest()] = m
        self.assertEqual(len(images), 3)
        for key, m in images.items():
            with self.subTest(sha=key):
                strict = trace_arm(m)
                self.assertEqual([(a.kind, a.address, a.width, a.value) for a in strict],
                                 [("unmapped write", *STARTUP_WRITES[0])])
                trace = trace_arm(m, accept_startup_writes=True)
                self.assertEqual([(a.address, a.width, a.value) for a in trace[:-1]],
                                 list(STARTUP_WRITES))
                self.assertEqual((trace[-1].kind, trace[-1].address, trace[-1].width, trace[-1].value),
                                 ("unmodelled read", 0x80000018, 4, None))
                self.assertEqual(trace[-1].keep_mask, 0xffffffdf)

    @unittest.skipUnless(ROM_DIR and HAVE_UC, "requires archived fixtures and Unicorn")
    def test_selector_and_native_svc_route_all_three_images(self):
        newer = modem_images(unpack_zimg((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes()).payload)
        older = modem_images(unpack_zimg((Path(ROM_DIR) / "1-Gx1x2210.R09").read_bytes()).payload)[0]
        for item in (*newer, older):
            control = trace_arm(item, accept_startup_writes=True, control_initial=0xffffffff)
            self.assertEqual((control[-1].kind, control[-1].address, control[-1].width),
                             ("unmapped read", SELECTOR, 1))
            for seed in (0, 0xffffffff):
                for selector, frontier in ((0x7a, 0x90000018), (0x7c, 0x90000014)):
                    with self.subTest(offset=item.file_offset, seed=seed, selector=selector):
                        trace = trace_arm(item, accept_startup_writes=True,
                                          control_initial=seed, selector=selector)
                        self.assertEqual([(r.address, r.value) for r in trace if r.kind == "guest SVC"], [(8, 1)])
                        self.assertEqual([r.value for r in trace if r.kind == "startup write" and r.address == CONTROL],
                                         [seed & ~0x20, seed & ~0x8020, seed & ~0xc020])
                        self.assertEqual((trace[-1].kind, trace[-1].address, trace[-1].value),
                                         ("unmodelled read", frontier, None))

    @unittest.skipUnless(ROM_DIR and HAVE_UC, "requires archived fixtures and Unicorn")
    def test_ppc_selects_alternate_boot_and_modem_payloads(self):
        raw = (Path(ROM_DIR) / "Gx1x2230.R04").read_bytes()
        for strap, variant in ((0, 0), (0, 1), (0x100, 0), (0x100, 1)):
            selected = (strap, variant) == (0x100, 0)
            upload = trace_upload(raw, strap=strap, variant=variant)
            self.assertEqual(upload.slot, 1 if selected else 2)
            self.assertEqual(upload.batches, (3, 541) if selected else (2, 354))
            self.assertEqual(upload.settings, (2, 2 if strap else 10))
            if selected:
                from tools.nokia.modem import Modem, IDLE
                d = upload.diagnostic
                self.assertEqual((d.status, d.handoff), (0x82, 0x02000017))
                self.assertEqual((d.signature, d.expected), (0x4c2f90ad, 0x3ff563ef))
                self.assertEqual(d.mailbox[0x4a:0x4d], bytes([2, 28, 29]))
                self.assertEqual(d.mailbox[0xbc:0xc0], b"BCLA")
                rom = bytearray(0x1ac)
                rom[0x1c] = 0x7a
                with self.assertRaisesRegex(ValueError, "status 0x82"):
                    trace_upload(raw, strap=strap, variant=variant, selector=0x7a, boot_rom=bytes(rom))
                guest = Modem(upload.modem, mailbox=upload.mailbox)
                guest.advance(20)
                self.assertEqual((guest.pc, guest.ticks), (IDLE, 20))
            boot = trace_first_batch(raw, stage=1, strap=strap, variant=variant)
            modem = trace_first_batch(raw, stage=2, strap=strap, variant=variant)
            self.assertEqual((boot.source, modem.source),
                             (0x234408, 0x234c14) if selected else (0x23484c, 0x276730))
            self.assertEqual((len(boot.data), len(modem.data)), (498, 498))
            self.assertEqual((boot.first_read, modem.first_read), (0x05000002, 0x05000002))

    @unittest.skipUnless(ROM_DIR and HAVE_UC, "requires archived fixtures and Unicorn")
    def test_native_wrapper_decompression(self):
        raw = (Path(ROM_DIR) / "Gx1x2230.R04").read_bytes()
        self.assertEqual(run_wrapper(raw), unpack_zimg(raw).payload)
        wrong = (Path(ROM_DIR) / "1-Gx1x2230.R03").read_bytes()
        with self.assertRaises(ValueError):
            run_wrapper(wrong)


if __name__ == "__main__":
    unittest.main()
