"""The native C62x core against tools/ar7/reset.py, field for field."""
import os
import pickle
import random
import unittest
from copy import deepcopy
from struct import pack

from tools.ar7 import native
from tools.ar7.reset import CPU, MULTIPLIES
from tools.ar7.tidsl import Image, Section

FIELDS = ("reg", "pc", "cycles", "branch", "loads", "sat_due", "amr", "icr", "csr", "ier", "isr", "irp",
          "nrp", "irq_return_pending", "irq_returns", "active_irq", "mmio", "probe_reads")
RAM = 0x80000000
# (w & mask) patterns reset.py decodes, so that most random words execute.
TWELVE = [0x578, 0x5F8, 0x418, 0x438, 0x538, 0x78, 0xF8, 0x2F8, 0x1E0, 0x5E0, 0x478, 0x4F8, 0x6F8, 0x5A0,
          0xD8, 0x978, 0x278, 0x1D8, 0x1F8, 0x3F8, 0x358, 0x8F8, 0xAF8, 0xA78, 0x9D8, 0x9F8, 0xBD8, 0xBF8,
          0xAD8, 0xA58, 0x8D8, 0x58, 0xF58, 0xF78, 0x1A0, 0x818, 0x4A0, 0x920, 0xC20, 0xD20, 0xC60, 0xD60,
          0xC00, 0xB80, 0xF80, 0xC78, 0xD58, 0x460, 0xAE0, 0xBE0, 0xEE0, 0xFE0, 0x8A0, 0x8E0, 0x9A0, 0x9E0, 0xDA0, 0xDE0,
          0xCA0, 0xCE0, 0xDD8, 0xDF8, 0x6A0, 0x6E0, 0xFD8, 0xFF8, 0x7A0, 0x7E0, 0x2A0, 0x2E0, *MULTIPLIES]
SEVEN = [0x28, 0x68, 0x50, 0x10, 0x0C, 0x1C, 0x2C, 0x3C, 0x4C, 0x5C, 0x6C, 0x7C]
MEMORY = [0x04, 0x14, 0x24, 0x34, 0x44, 0x64, 0x54, 0x74]
WHOLE = [0x001800E2, 0x000403E2, 0x001803E2, 0x001C03E2]


def instruction(rng):
    w = rng.getrandbits(32) & ~1
    kind = rng.random()
    if kind < 0.55:
        w = w & ~0xFFC | rng.choice(TWELVE)
    elif kind < 0.65:
        w = w & ~0x1FFC | 0x40 | (rng.choice([*range(0x10, 0x14), *range(0x30, 0x3C)]) << 7) | w & 0x1000
    elif kind < 0.82:
        w = w & ~0x17C | rng.choice(MEMORY)
    elif kind < 0.92:
        w = w & ~0x7C | rng.choice(SEVEN)
    elif kind < 0.94:
        w = rng.randrange(9) << 13
    elif kind < 0.96:
        w = w & ~0x0003EFFE | 0x3A2
    elif kind < 0.97:
        w = rng.choice(WHOLE) | rng.randrange(16) << 23
    elif kind < 0.99:
        w = w & ~0xFC | rng.choice((0x08, 0x48, 0x88, 0xC8))
    if rng.random() < 0.95:     # Registers above 15 and predicates mostly just fault or skip.
        w &= ~(1 << 27 | (0 if w & 0x3C == 0x28 or w & 0x7C in (0x10, 0x50) else 1 << 22 | 1 << 17))
    if rng.random() < 0.8:
        w &= 0x0FFFFFFF
    return w


def number(rng):
    kind = rng.random()
    if kind < 0.6:
        return RAM + 0x1000 + rng.randrange(0x80) * 4
    if kind < 0.75:
        return rng.randrange(64)
    if kind < 0.85:
        return rng.choice((0, 1, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, 0x8000, 0x80008000, 0x7FFF7FFF))
    if kind < 0.88:
        return rng.choice((0x02010000, 0x02040010, 0x02090080, 0x02000600)) + 4 * rng.randrange(8)
    return rng.getrandbits(32)


def machine_state(rng):
    words, end = [], rng.choice((0, 0, 0, 1, 1, 1, 2, 2, 3, 4, 7))
    for i in range(8):
        words.append(instruction(rng) | (i < end))
    data = pack("<8I", *words) + bytes(32) + bytes(rng.getrandbits(8) for _ in range(256))
    image = Image(data, (Section(0, 64, 0, 0), Section(RAM + 0x1000, 256, 64, 0)))
    cpu = CPU(image, trace_mmio=rng.random() < 0.9, probe_308c=0 if rng.random() < 0.5 else None)
    cpu.reg = [[None if rng.random() < 0.02 else number(rng) for _ in range(16)] for _ in range(2)]
    cpu.cycles = rng.randrange(1000)
    cpu.csr = rng.randrange(4) | rng.choice((0, 0x200))
    if rng.random() < 0.2:
        cpu.amr = rng.getrandbits(26)
    if rng.random() < 0.5:
        cpu.irp = 32
        cpu.active_irq = 4
    cpu.branch = [(32, k) for k in sorted(rng.sample(range(1, 6), rng.choice((0, 0, 1, 2))))]
    cpu.loads = [(cpu.cycles + rng.randrange(1, 5), rng.randrange(2), rng.randrange(16),
                  None if rng.random() < 0.1 else number(rng)) for _ in range(rng.randrange(4))]
    cpu.sat_due = [cpu.cycles + rng.randrange(1, 4) for _ in range(rng.randrange(2))]
    return cpu


def machine(rng):
    cpu = machine_state(rng)
    for i in range(0x100, 0x400):
        if rng.random() < 0.9:
            cpu.ram_bytes[RAM + 0x1000 + i] = None if rng.random() < 0.02 else rng.getrandbits(8)
    return cpu


def outcome(cpu, step):
    try:
        step()
        error = None
    except (ValueError, IndexError) as exc:
        error = str(exc)
    return error


@unittest.skipUnless(native.available(), "native kernels not built")
class NativeCore(unittest.TestCase):
    def assertSame(self, slow, fast, note=""):
        for field in FIELDS:
            self.assertEqual(getattr(slow, field), getattr(fast, field), f"{field} {note}")
        self.assertRam(slow.ram_bytes, fast.ram_bytes, note)

    def assertRam(self, slow, fast, note):
        self.assertEqual(len(slow), len(fast), note)
        self.assertEqual(slow, {a: fast[a] for a in slow}, note)

    def test_random_packets_match_the_interpreter(self):
        rng = random.Random(int(os.environ.get("AR7_FUZZ_SEED", 502)))
        taken, executed = 0, 0
        base = None
        for case in range(int(os.environ.get("AR7_FUZZ", 6000))):
            if case % 40 == 0:
                base = machine(rng)         # RAM is slow to build; reuse it.
            cpu = machine_like(rng, base)
            slow, fast = deepcopy(cpu), native.accelerate(deepcopy(cpu))
            before = {f: deepcopy(getattr(fast, f)) for f in FIELDS}
            words = cpu.image.data[:32].hex(" ", 4)
            error = outcome(slow, slow.step)
            done, _ = fast.run(1)
            if done:
                self.assertIsNone(error, words)
                self.assertSame(slow, fast, words)
                taken += 1
            else:                           # Nothing may have changed before Python takes over.
                self.assertEqual({f: getattr(fast, f) for f in FIELDS}, before, words)
                self.assertRam(cpu.ram_bytes, fast.ram_bytes, words)
            executed += error is None
        # Python keeps only the rare packets; the rest must not hide there.
        self.assertGreater(taken, 1500)
        self.assertGreater(taken / executed, 0.9)

    def test_each_opcode_runs_natively(self):
        rng = random.Random(1)
        for pattern in TWELVE:
            for _ in range(150):
                src2 = rng.randrange(7) * 2
                src1 = (rng.randrange(2) if pattern == 0xD58 else 0 if pattern in (0x818, 0xC78)
                        else rng.randrange(16))
                w = rng.randrange(8) << 24 | src2 << 18 | src1 << 13 | rng.randrange(2) << 1 | pattern
                image = Image(pack("<I", w), (Section(0, 4, 0, 0),))
                cpu = CPU(image)
                cpu.reg = [[number(rng) for _ in range(16)] for _ in range(2)]
                slow, fast = deepcopy(cpu), native.accelerate(cpu)
                may_refuse = pattern in (0x358, 0xEE0, 0xFE0)   # The last two: an inverted bit range.
                if may_refuse and outcome(slow, slow.step):
                    continue
                if not may_refuse:
                    slow.step()
                self.assertEqual(fast.run(1), (1, 0), f"{w:08x}")
                self.assertSame(slow, fast, f"{w:08x}")

    def test_foreground_pauses_where_the_interpreter_does(self):
        # Loop: LDW *B4,B5; ADD.L A1+1; B 0 with five delay slots. Idle at 0x20.
        words = [0x029002E6, 0x01 << 23 | 1 << 18 | 1 << 13 | 0x58, 0x10, 4 << 13, 0, 0, 0, 0, 8 << 13]
        image = Image(pack("<9I", *words), (Section(0, 36, 0, 0),))
        pauses = set()
        for cycles in range(1, 60):
            slow = CPU(image)
            slow.reg[1][4], slow.reg[0][1], slow.csr = RAM, 0, 1
            slow.ram_bytes = {RAM + i: 0 for i in range(4)}
            fast = native.accelerate(deepcopy(slow))
            for cpu in (slow, fast):
                cpu.run_foreground(cycles, 0x20)
                self.assertTrue(cpu.interruptible())
                self.assertGreaterEqual(cpu.cycles, cycles)
            self.assertSame(slow, fast, cycles)
            pauses.add(slow.cycles)
        self.assertGreater(len(pauses), 3)
        fast.pc, fast.cycles = 0x20, 0
        fast.branch = [(0x20, 5)]           # The next pass over the idle loop ends the run early.
        fast.run_foreground(10_000, 0x20)
        self.assertLess(fast.cycles, 20)

    def test_unusual_packets_are_left_to_python(self):
        def cpu(*words, **options):
            data = pack(f"<{len(words)}I", *words)
            return native.accelerate(CPU(Image(data, (Section(0, len(data), 0, 0),)), **options))
        read = 0x029002E6                   # LDW *B4,B5
        c = cpu(read, trace_mmio=True, irq_status={0x02090148: 7})
        c.active_irq, c.reg[1][4] = 4, 0x02090148
        self.assertEqual(c.run(9), (0, 3))
        c.step()
        self.assertEqual(c.loads[0][-1], 7)
        c = cpu(0xE0000000)
        self.assertEqual(c.run(1), (0, 3))
        with self.assertRaisesRegex(ValueError, "reserved predicate"):
            c.step()

    def test_two_stores_to_one_address(self):
        """AU frame 18763: legal only while one store leaves memory unchanged."""
        a, b = (r << 23 | 6 << 18 | 1 << 9 | 0x80 | 0x76 for r in (4, 5))  # STW B4/B5,*+B6[0]
        for values, wanted in (((7, 7), 7), ((7, 9), 9), ((9, 7), 9), ((8, 9), None)):
            data = pack("<2I", a | 1, b)
            slow = CPU(Image(data, (Section(0, 8, 0, 0),)))
            slow.reg[1][4:7] = [*values, RAM]
            slow.ram_bytes = {RAM + i: v for i, v in enumerate(pack("<I", 7))}
            fast = native.accelerate(deepcopy(slow))
            self.assertEqual(fast.run(1), (0, 3))
            for cpu in (slow, fast):
                if wanted is None:
                    with self.assertRaisesRegex(ValueError, "conflicts"):
                        cpu.step()
                else:
                    cpu.step()
                    self.assertEqual(cpu.guest_byte(RAM), wanted)

    def test_overlay_and_ram_copies(self):
        data = pack("<2I", 0x00006000, 0x00006000)
        c = native.accelerate(CPU(Image(data, (Section(0, 8, 0, 0),))))
        c.pc, c.overlay_window = 0x100, (0x100, 0x40, pack("<I", 0x000000A8))  # MVK 1,A0
        self.assertEqual(c.run(2), (1, 3))  # The second word is unbacked transfer padding.
        self.assertEqual(c.reg[0][0], 1)
        c.ram_bytes.update({RAM: 5, RAM + 1: None})
        self.assertEqual((c.guest_byte(RAM), c.guest_byte(RAM + 1), len(c.ram_bytes)), (5, None, 2))
        for other in (deepcopy(c), pickle.loads(pickle.dumps(c))):
            self.assertIs(type(other), native.NativeCPU)
            other.ram_bytes[RAM] = 9
            self.assertEqual((c.ram_bytes[RAM], other.reg[0][0]), (5, 1))
        self.assertIs(type(native.plain(c)), CPU)
        self.assertEqual(native.plain(c).ram_bytes, {RAM: 5, RAM + 1: None})
        with self.assertRaises(KeyError):
            c.ram_bytes[0x90000000] = 1


def machine_like(rng, base):
    """New code and registers over an existing machine's RAM."""
    fresh = machine_state(rng)
    cpu = CPU(Image(fresh.image.data[:64] + base.image.data[64:], base.image.sections),
              trace_mmio=fresh.trace_mmio, probe_308c=fresh.probe_308c)
    for field in FIELDS:
        setattr(cpu, field, getattr(fresh, field))
    cpu.ram_bytes = base.ram_bytes
    return cpu


if __name__ == "__main__":
    unittest.main()
