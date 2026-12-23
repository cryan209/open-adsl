"""Run the D50 11.1.0 SACHEM PM paths with synthetic CRC samples."""
from hashlib import sha256
from importlib.util import find_spec
import os
from pathlib import Path
from struct import pack, unpack_from
import tarfile
import unittest

from tools.nokia_d50.survey import elf_symbols

ROOT = os.getenv("D50_ROM_DIR")


@unittest.skipUnless(ROOT and find_spec("unicorn"), "requires D50 archives and Unicorn")
class D50PmTests(unittest.TestCase):
    def test_dmt4f_statistics(self):
        with tarfile.open(Path(ROOT) / "d50-fw-11.1.0.tar.bz2") as archive:
            for name, digest in (
                ("Dmt4f.o", "178c6cb087bda13eb44bba99c4fd791a43a4744b7a04a1a553922bd6e72e7a89"),
                ("Dmt4fi.o", "d38b349aea3bfaf1f3e3041966cb394613ab40c59ea82d61cce5f35cd2f229a0"),
            ):
                with self.subTest(driver=name):
                    raw = archive.extractfile("./" + name).read()
                    self.assertEqual(sha256(raw).hexdigest(), digest)
                    self.check_pm(raw)

    def test_dmt4f_cpe_statistics(self):
        reference = None
        for version in ("11.1.0", "r9.1.3", "r5.1.2"):
            with self.subTest(version=version):
                with tarfile.open(Path(ROOT) / f"d50-fw-{version}.tar.bz2") as archive:
                    raw = archive.extractfile("./Dmt4f_cpe.o").read()
                functions = {k: v for k, v in elf_symbols(raw).items() if "__2Pm" in k
                             and k.startswith(("start", "updateCounters", "defCounterPoll",
                                               "enableCorruptCRC", "disableCorruptCRC"))}
                self.assertEqual(len(functions), 5)
                if version == "11.1.0":
                    self.assertEqual(sha256(raw).hexdigest(),
                                     "9c48c0c39ac165b7a56824c27b4bc74a6586bff20b76422ea58f6bcd16f58a22")
                    reference = functions
                    self.check_pm(raw, cpe=True)
                else:
                    self.assertEqual(functions, reference)

    def check_pm(self, raw, cpe=False):
        from unicorn import Uc, UC_ARCH_PPC, UC_MODE_32, UC_MODE_BIG_ENDIAN, UC_HOOK_CODE
        from unicorn import ppc_const as reg

        symbols = elf_symbols(raw)
        cpu = Uc(UC_ARCH_PPC, UC_MODE_32 | UC_MODE_BIG_ENDIAN)
        cpu.mem_map(0, 0x100000)
        # Place the functions at their original .text offsets. The unresolved
        # .data selector uses the mapped low page shared by start and update.
        def load(prefix):
            code, = (v for k, v in symbols.items() if k.startswith(prefix))
            addr = raw.index(code) - 0x34
            cpu.mem_write(addr, code)
            return addr

        callback = load("updateCounters__2Pm")
        poll = load("defCounterPoll__2Pm")
        if cpe:
            start = load("start__2Pm")
            ignore = load("enableCorruptCRCIgnored__2Pm")
            resume = load("disableCorruptCRCIgnored__2Pm")
        else:
            reset = load("reset_counters__14DebugSubsystem")
            update = load("updatePerformanceCounters__14DebugSubsystem")
        tick = load("pgOneSecWDTimerHandle")
        handler = load("lcmIntraModMsgsHandle")
        # Resolve the callback's R_PPC_REL24 calls by symbol name.
        shoff, = unpack_from(">I", raw, 32)
        size, count = unpack_from(">HH", raw, 46)
        sections = [unpack_from(">10I", raw, shoff + i * size) for i in range(count)]
        for section in sections:
            if section[1] != 4 or section[7] != 1:  # SHT_RELA targeting .text
                continue
            symtab = sections[section[6]]
            strings = sections[symtab[6]][4]
            for pos in range(section[4], section[4] + section[5], 12):
                pc, info, addend = unpack_from(">IIi", raw, pos)
                if not callback <= pc < poll or info & 255 != 10:
                    continue
                name, target = unpack_from(">II", raw, symtab[4] + (info >> 8) * 16)
                key = raw[strings + name:raw.index(b"\0", strings + name)].decode()
                self.assertIn(key.split("__")[0], ("read", "readBit", "setOffset", "updatePerformanceCounters"))
                cpu.mem_write(target, symbols[key])
                cpu.mem_write(pc, pack(">I", 0x48000001 | ((target + addend - pc) & 0x3fffffc)))

        pm, itf, debug, dsp, bank, dest = range(0x90000, 0xf0000, 0x10000)
        for addr, value in ((pm, itf), (pm + 0x74, bank), (pm + 0x7c, bank),
                            (itf + 4, debug), (itf + (0x40 if cpe else 0x44), dsp), (debug, itf)):
            cpu.mem_write(addr, pack(">I", value))
        cpu.mem_write(dsp + (0x4c2c if cpe else 0x4c38), pack(">H", 0x1a03))
        reports = []

        def report(cpu, pc, size, data):
            # Capture the report record, skip storage and printf, run native reset.
            addr = cpu.reg_read(reg.UC_PPC_REG_8)
            seconds, = unpack_from(">I", cpu.mem_read(addr, 4))
            # The fast CRC total feeds the formatted report separately.
            crc, = unpack_from(">I", cpu.mem_read(debug + 0x1ac, 4))
            reports.append((seconds, crc))
            cpu.reg_write(reg.UC_PPC_REG_PC, update + 0x360)

        def copy(cpu, pc, size, data):
            to, src, length = (cpu.reg_read(r) for r in (reg.UC_PPC_REG_3, reg.UC_PPC_REG_4, reg.UC_PPC_REG_5))
            self.assertEqual((src, length), (pm + 8, 48))
            cpu.mem_write(to, bytes(cpu.mem_read(src, length)))
            cpu.reg_write(reg.UC_PPC_REG_PC, pc + 4)

        def subscribe(cpu, pc, size, data):
            # Capture arguments before the unresolved dispatcher call.
            args = tuple(cpu.reg_read(r) for r in (reg.UC_PPC_REG_4, reg.UC_PPC_REG_5, reg.UC_PPC_REG_8))
            self.assertEqual(args, (0x148, 4, 8))
            cpu.reg_write(reg.UC_PPC_REG_PC, pc + 4)

        cpu.hook_add(UC_HOOK_CODE, copy, begin=poll + 0x1c, end=poll + 0x1c)
        if cpe:
            cpu.hook_add(UC_HOOK_CODE, subscribe, begin=start + 0x108, end=start + 0x108)
        else:
            cpu.hook_add(UC_HOOK_CODE, report, begin=update + 0x1d4, end=update + 0x1d4)

        def call(pc, obj):
            cpu.reg_write(reg.UC_PPC_REG_1, 0xff000)
            cpu.reg_write(reg.UC_PPC_REG_3, obj)
            cpu.reg_write(reg.UC_PPC_REG_4, dest)
            cpu.reg_write(reg.UC_PPC_REG_LR, 0xffff0)
            cpu.emu_start(pc, 0xffff0, count=5000)
            self.assertEqual(cpu.reg_read(reg.UC_PPC_REG_PC), 0xffff0)

        # Exercise the independent watchdog increment and modulo-900 gate.
        # Stop before pgPMHandle or the epilogue, bypassing queue traffic.
        lcm = 0xe0000
        for seconds in range(1, 901):
            cpu.reg_write(reg.UC_PPC_REG_3, lcm)
            cpu.emu_start(tick + 0x20, tick + 0x34, count=5)
            cpu.reg_write(reg.UC_PPC_REG_30, lcm)
            cpu.emu_start(handler + 0x310, handler + 0x32c, count=6)
            expected = 0x328 if seconds == 900 else 0x34c
            self.assertEqual(cpu.reg_read(reg.UC_PPC_REG_PC), handler + expected)
        self.assertEqual(cpu.mem_read(lcm + 0x1fc, 4), pack(">I", 900))

        if cpe:
            # CPE has no debug report call. Distinguish raw CRC samples from
            # the running totals returned to the host, including an EOC test.
            for period in (1000, 1003):
                call(start, pm)
                cpu.mem_write(bank + 0x5418, pack(">HH", 5, 7))
                self.assertEqual(cpu.mem_read(pm + 0x70, 2), b"\0\1")
                call(callback, pm)
                self.assertEqual(cpu.mem_read(pm + 0x70, 2), bytes(2))
                self.assertEqual(cpu.mem_read(pm + 0xc, 4), bytes(4))
                call(ignore, pm)
                call(callback, pm)
                self.assertEqual(cpu.mem_read(pm + 0x66, 2), pack(">H", 5))
                self.assertEqual(cpu.mem_read(pm + 0x6c, 2), pack(">H", 7))
                call(poll, pm)
                self.assertEqual(cpu.mem_read(dest + 4, 4), bytes(4))
                call(resume, pm)
                previous = 0
                for index in range(1, 901):
                    frames = index * period // 17
                    cpu.mem_write(bank + 0x5418, pack(">HH", frames - previous, 1))
                    previous = frames
                    call(callback, pm)
                    if index in (17, 60, 900_000 // period, 900):
                        call(poll, pm)
                        self.assertEqual(cpu.mem_read(dest + 4, 4), pack(">HH", frames, index))
            # At or below 0x1a02 the interleaved path checks a channel
            # field instead of the EOC flag. Use row zero in both directions.
            cpu.mem_write(dsp + 0x4c2c, pack(">H", 0x1a02))
            channel = 0xf0000
            cpu.mem_write(itf + 0x70, pack(">II", channel, channel))
            cpu.mem_write(bank + 0x5418, pack(">HH", 5, 7))
            for field, expected in ((7, 7), (8, 0)):
                cpu.mem_write(channel + 0x14, bytes([field]))
                call(start, pm)
                call(callback, pm)
                call(ignore, pm)
                call(callback, pm)
                call(poll, pm)
                self.assertEqual(cpu.mem_read(dest + 4, 4), pack(">HH", 0, expected))
            return

        for period in (1000, 1003):
            reports.clear()
            call(reset, debug)
            self.assertEqual(cpu.mem_read(debug + 0x1c0, 4), pack(">I", 60))
            cpu.mem_write(debug + 0x1c4, b"\x01")
            cpu.mem_write(pm + 8, bytes(48))
            cpu.mem_write(pm + 0x70, b"\x01")
            call(callback, pm)
            self.assertEqual(cpu.mem_read(pm + 0x70, 1), b"\0")
            # Align time zero just after the inhibited callback.
            at_bin = 900_000 // period
            previous = 0
            for index in range(1, 901):
                frames = index * period // 17
                cpu.mem_write(bank + 0x5418, pack(">H", frames - previous))
                previous = frames
                call(callback, pm)
                if index in (17, at_bin, 900):
                    call(poll, pm)
                    self.assertEqual(cpu.mem_read(dest + 4, 2), pack(">H", frames))
                    self.assertEqual(len(reports), index // 60)
                    self.assertEqual(cpu.mem_read(debug + 0x1bc, 4), pack(">I", index % 60))
            self.assertEqual(reports, [(60, n * period // 17 - (n - 60) * period // 17)
                                       for n in range(60, 901, 60)])
