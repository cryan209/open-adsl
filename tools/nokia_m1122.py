"""Offline M11x2 family and SACHEM arithmetic probes. Run as python -m tools.nokia_m1122."""

import argparse
from hashlib import sha256
from pathlib import Path
from struct import Struct, pack, unpack

from unicorn import (Uc, UC_ARCH_ARM, UC_ARCH_PPC, UC_HOOK_CODE, UC_MODE_BIG_ENDIAN,
                     UC_MODE_PPC32, UC_MODE_THUMB)
from unicorn import arm_const as arm, ppc_const as ppc

from bitloading import trellis_overhead
from tools.nokia_mseries_tables import application, modem_images, objects

R04 = 'ad649bb32c6bce9f21d61a6832de6bdd4ec4911d4359050f0105a9667ac75cc9'


def run(cpu, start, stop, pc, limit=128):
    cpu.emu_start(start, stop, count=limit)
    if cpu.reg_read(pc) != stop:
        raise RuntimeError(f'probe did not reach {stop:#x}')


def family_labels(data):
    """Run three bounded PPC blocks, excluding host OS calls and all peripherals."""
    if sha256(data).hexdigest() != R04:
        raise ValueError('family probe requires original Gx1x2230.R04')
    cpu = Uc(UC_ARCH_PPC, UC_MODE_PPC32 | UC_MODE_BIG_ENDIAN)
    cpu.mem_map(0, 0x300000)
    cpu.mem_write(0x100, application(data))
    cpu.mem_map(0x400000, 0x8000)
    cpu.mem_map(0x1000000, 0x1000)
    for tag in (0, 0xff, 1):
        for index in range(4):
            # Force the unused source to disagree, to check the fallback path.
            legacy, current = (index, 3 - index) if tag in (0, 0xff) else (3 - index, index)
            cpu.mem_write(0x1000030, pack('>II', legacy, (tag << 24) | current))
            cpu.reg_write(ppc.UC_PPC_REG_31, 0x1000000)
            run(cpu, 0x15e34c, 0x15e3a0, ppc.UC_PPC_REG_PC)
            cpu.reg_write(ppc.UC_PPC_REG_3, cpu.reg_read(ppc.UC_PPC_REG_31))
            cpu.mem_write(0x4070dc, b'\xff')
            run(cpu, 0x4119c, 0x4121c, ppc.UC_PPC_REG_PC)
            cpu.mem_write(0x4009ed, b'\xff' * 7)
            run(cpu, 0x94224, 0x942f4, ppc.UC_PPC_REG_PC)
            code = cpu.mem_read(0x4070dc, 1)[0]
            label = bytes(cpu.mem_read(0x4009ed, 7)).split(b'\0')[0].decode('ascii')
            yield tag, index, code, label


class Channel:
    """Run intact Thumb functions on a synthetic channel and capability object."""

    def __init__(self, image, slot):
        self.slot = slot
        self.image = image
        self.cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        self.cpu.mem_map(0, 0x50000)
        self.cpu.mem_write(0, image)
        self.cpu.mem_map(0x100000, 0x4000)
        self.cpu.mem_write(0x100004, pack('<I', 0x101000))
        for offset in (8, 12, 0x64):
            self.cpu.mem_write(0x101000 + offset, pack('<I', 0x102000))

    def capability(self, active):
        if self.slot == 'slot_2':
            self.cpu.mem_write(0x102000 + 8 + 4 * 8, pack('<II', 1, active))
        else:
            self.cpu.mem_write(0x102000 + 16 + 0x15 * 16, pack('<4I', 1, active, 0, 0))

    def call(self, start, arg1, arg2, *, obj=0x100000, limit=128):
        cpu = self.cpu
        cpu.reg_write(arm.UC_ARM_REG_SP, 0x104000)
        cpu.reg_write(arm.UC_ARM_REG_LR, 0x4f001)
        cpu.reg_write(arm.UC_ARM_REG_R0, obj)
        cpu.reg_write(arm.UC_ARM_REG_R1, arg1)
        cpu.reg_write(arm.UC_ARM_REG_R2, arg2)
        run(cpu, start | 1, 0x4f000, arm.UC_ARM_REG_PC, limit=limit)
        return cpu.reg_read(arm.UC_ARM_REG_R0)

    def payload(self, gross, loaded):
        entry = {'early_1': 0x629c, 'late_1': 0xc940, 'slot_2': 0x46f0}[self.slot]
        return self.call(entry, gross, loaded)

    def message_gain(self, gain):
        """Convert a signed 1/16 dB gain to the firmware's Q3.9 amplitude."""
        entry = {'early_1': 0xf0fc, 'late_1': 0x161b0, 'slot_2': 0xc7cc}[self.slot]
        return self.call(entry, gain & 0xffffffff, 0)

    def load_tones(self, snrs, *, margin=96, coding_gain=2):
        """Run the initial BiGi load pass with neutral corrections, not rate refinement.

        SNR and margin are in sixteenths of a dB. None marks an inactive tone.
        Return (bits, signed gain, residual) for each tone, including idle ones.
        """
        if not 1 <= len(snrs) <= 255 or coding_gain not in (0, 1, 2):
            raise ValueError('need 1..255 tones and a known coding gain')
        if not 0 <= margin <= 1600 or any(s is not None and not -1600 <= s <= 1600 for s in snrs):
            raise ValueError('SNR or margin outside the probe range')
        entry = {'early_1': 0x2db8, 'late_1': 0x9154, 'slot_2': 0x1ed8}[self.slot]
        base, rows = 0x102400, 0x102800
        record = Struct('<BBhhh')
        self.cpu.mem_write(rows, b''.join(record.pack(s is not None, 0, 0, s or 0, margin)
                                          for s in snrs))
        # Bigi: zero per-width corrections and gain centers, 8-unit gain grid.
        state = bytearray(0x80)
        state[0x3c:0x44] = pack('<II', rows, self.table(coding_gain, 0))
        state[0x4e] = 14
        state[0x68] = 8
        # No special carrier or second gain region. The loop includes the last index.
        # Slot 1 hardcodes +/-40 in roundGain. Slot 2 reads both bounds.
        shift = 4 if self.slot == 'slot_2' else 0
        if shift:
            state[0x6c:0x70] = pack('<hh', 40, -40)
        state[0x72 + shift:0x74 + shift] = pack('<H', 0xffff)
        state[0x78 + shift:0x7c + shift] = pack('<HH', 0xffff, len(snrs) - 1)
        self.cpu.mem_write(base, bytes(state))
        self.call(entry, 0, 0, obj=base, limit=4096 * len(snrs))
        raw = self.cpu.mem_read(rows, record.size * len(snrs))
        result = [(bits, gain, residual) for _, bits, gain, residual, _ in record.iter_unpack(raw)]
        total, loaded = unpack('<H2xH', self.cpu.mem_read(base + 0x58, 6))
        if (total, loaded) != (sum(r[0] for r in result), sum(r[0] > 0 for r in result)):
            raise ValueError('firmware counters disagree with carrier records')
        return result

    def bigi(self, snrs, *, margin=96, coding_gain=2, rows=None):
        """Pack 255 carrier records, apply the Annex A pilot and append R-CRC5.

        The harness supplies bin 64 as the pilot callback result. The return
        frame is before the optional ANSI shift, one copy of each staged byte.
        Without rows the first-pass loader fills the records; otherwise rows
        are (bits, gain, residual) per carrier, as bit_load returns them.
        """
        if len(snrs) != 255:
            raise ValueError('downstream B&G requires bins 1..255')
        if rows is None:
            loaded = self.load_tones(snrs, margin=margin, coding_gain=coding_gain)
        else:
            if len(rows) != 255:
                raise ValueError('need one row per carrier')
            record = Struct('<BBhhh')
            self.cpu.mem_write(0x102800, b''.join(
                record.pack(s is not None, b, g, r, margin) for s, (b, g, r) in zip(snrs, rows)))
            loaded = rows
        if snrs[63] is not None:
            raise ValueError('reserve downstream pilot bin 64')
        start, stop, pilot, end, channel_offset, rows_offset = {
            'early_1': (0x22674, 0x226cc, 0x226ec, 0x2271a, 0x68, 0x80),
            'late_1': (0x2dcc4, 0x2dd16, 0x2dd36, 0x2dd62, 0x68, 0x7c),
            'slot_2': (0x16c8a, 0x16cdc, 0x16cfa, 0x16d26, 0x44, 0x78),
        }[self.slot]
        cpu = self.cpu
        msg, parent, channel, sp = 0x103000, 0x103500, 0x103600, 0x103f00
        cpu.mem_write(msg, bytes(0x414))  # inactive tones retain zero octets
        cpu.mem_write(msg + 4, pack('<I', parent))
        cpu.mem_write(parent + channel_offset, pack('<I', channel))
        cpu.mem_write(parent + channel_offset + 8, pack('<I', channel))
        cpu.mem_write(channel + rows_offset, pack('<I', 0x102800))
        cpu.mem_write(sp, pack('<I', 255))
        cpu.reg_write(arm.UC_ARM_REG_SP, sp)
        cpu.reg_write(arm.UC_ARM_REG_R5, 1)
        cpu.reg_write(arm.UC_ARM_REG_R7, msg)
        run(cpu, start | 1, stop, arm.UC_ARM_REG_PC, limit=255 * 100)
        # The modem stages one octet per 16-bit cell, before framing and CRC.
        raw = cpu.mem_read(msg + 0x14, 510 * 2)
        if any(raw[1::2]):
            raise ValueError('unexpected upper bits in R-B&G staging buffer')
        # Resume after the board-specific pilot getter, not after its store.
        cpu.reg_write(arm.UC_ARM_REG_R0, 64)
        run(cpu, pilot | 1, end, arm.UC_ARM_REG_PC, limit=100000)
        frame = cpu.mem_read(msg + 0x14, 512 * 2)
        if frame[::2] != frame[1::2]:
            raise ValueError('expected duplicated octets after R-CRC5')
        return loaded, bytes(frame[::2])

    def bit_load(self, snrs, *, margin_db=6, coding_gain=2, max_bits=14, power_dbm=20,
                 psd_dbm_hz=-40, first_bin=1):
        """Run the complete loader: the BiGi pass, then its power redistribution.

        SNR is in sixteenths of a dB, None marks an inactive tone; the margin is
        whole dB, as the modem's configuration byte supplies it. Both power
        arguments get the same budget. first_bin is the bin of snrs[0], which the
        2230 setTargetMargin reads through a virtual getter. Its peer-identity
        block stays as the image initializes it: no CO vendor recognized. Return (status, rows, report, log), where
        rows hold (bits, signed gain, residual) and status 1 means loaded.
        """
        if not 1 <= len(snrs) <= 255 or coding_gain not in (0, 1, 2):
            raise ValueError('need 1..255 tones and a known coding gain')
        if not 0 <= first_bin <= first_bin + len(snrs) - 1 <= 255:
            raise ValueError('bins must fit 8-bit immediates')
        entry, log, report, veneers = {
            'early_1': (0x3798, 0x2854c, 0xfdc8, (0x360ce,)),
            'late_1': (0x9b8c, 0x61dc, 0x16f80, (0x3aaea, 0x3b456)),
            'slot_2': (0x28cc, 0x1a920, 0xd450, (0x265b6,)),
        }[self.slot]
        cpu = self.cpu
        if not hasattr(self, '_loader'):
            cpu.mem_map(0x110000, 0x10000)
            self._loader = True
        base, rows, sp = 0x110000, 0x111000, 0x11f000
        record = Struct('<BBhhh')
        cpu.mem_write(rows, b''.join(record.pack(s is not None, 0, 0, s or 0, 0) for s in snrs))
        # The same carrier layout as load_tones; the loader fills in the rest.
        state = bytearray(0x80)
        state[0x3c:0x40] = pack('<I', rows)
        state[0x48:0x4c] = pack('<I', 0x100000)
        state[0x68] = 8
        shift = 4 if self.slot == 'slot_2' else 0
        if shift:
            state[0x6c:0x70] = pack('<hh', 40, -40)
        state[0x72 + shift:0x74 + shift] = pack('<H', 0xffff)
        state[0x74 + shift:0x76 + shift] = pack('<H', 0)
        state[0x7a + shift:0x7c + shift] = pack('<H', len(snrs) - 1)
        cpu.mem_write(base, bytes(state))
        # Config vtable getters for the first (+0x10) and last (+0x14) bins,
        # each a Thumb `movs r0, #bin; bx lr`.
        cpu.mem_write(0x100000, pack('<I', 0x11e000))
        cpu.mem_write(0x11e010, pack('<II', 0x11e101, 0x11e105))
        cpu.mem_write(0x11e100, pack('<4H', 0x2000 | first_bin, 0x4770,
                                     0x2000 | (first_bin + len(snrs) - 1), 0x4770))
        # Selector state: the early selector reads +0x50, the late one +0x4c.
        if self.slot == 'slot_2':
            cpu.mem_write(0x10004c, pack('<H', int(coding_gain != 2)))
            cpu.mem_write(0x102010, pack('<I', int(coding_gain == 0)))
        else:
            cpu.mem_write(0x100000 + (0x50 if self.slot == 'early_1' else 0x4c),
                          pack('<I', coding_gain))
        messages, reports = [], []

        def skip(uc, address, size, _):
            r0, r1, r2, r3 = (uc.reg_read(getattr(arm, f'UC_ARM_REG_R{i}')) for i in range(4))
            if address == log:
                messages.append(bytes(uc.mem_read(r0, 64)).split(b'\0')[0].strip().decode())
            else:
                top = uc.reg_read(arm.UC_ARM_REG_SP)
                reports.append((r1, r2, r3, *unpack('<fI', uc.mem_read(top, 8))))
            uc.reg_write(arm.UC_ARM_REG_PC, uc.reg_read(arm.UC_ARM_REG_LR))

        def interwork(uc, address, size, _):
            # `bx pc` at a halfword address: ARM7 ignores PC bit 1 in ARM state.
            uc.reg_write(arm.UC_ARM_REG_CPSR, uc.reg_read(arm.UC_ARM_REG_CPSR) & ~0x20)
            uc.reg_write(arm.UC_ARM_REG_PC, address + 2)

        hooks = [cpu.hook_add(UC_HOOK_CODE, skip, begin=a, end=a) for a in (log, report)]
        hooks += [cpu.hook_add(UC_HOOK_CODE, interwork, begin=a, end=a) for a in veneers]
        try:
            cpu.mem_write(sp, pack('<Ii', power_dbm, psd_dbm_hz))
            for reg, value in ((arm.UC_ARM_REG_SP, sp), (arm.UC_ARM_REG_LR, 0x4f001),
                               (arm.UC_ARM_REG_R0, base), (arm.UC_ARM_REG_R1, margin_db),
                               (arm.UC_ARM_REG_R2, max_bits), (arm.UC_ARM_REG_R3, power_dbm)):
                cpu.reg_write(reg, value)
            run(cpu, entry | 1, 0x4f000, arm.UC_ARM_REG_PC, limit=50_000_000)
        finally:
            for hook in hooks:
                cpu.hook_del(hook)
        status = cpu.reg_read(arm.UC_ARM_REG_R0)
        raw = cpu.mem_read(rows, record.size * len(snrs))
        result = [(bits, gain, residual) for _, bits, gain, residual, _ in record.iter_unpack(raw)]
        return status, result, reports, messages

    def feq_step(self, bits, delta, coefficient):
        """Run the Thumb bit-swap scale block, between complex unpack and repack."""
        if delta not in (-1, 1) or not (2 <= bits <= 14 and 2 <= bits + delta <= 14):
            raise ValueError('need adjacent widths in the 2..14 scale table')
        start, stop, table_ptr = {
            'early_1': (0x95c6, 0x961c, 0x102100),
            'late_1': (0x1010c, 0x1015e, 0x10207c),
            'slot_2': (0x77d8, 0x782a, 0x102078),
        }[self.slot]
        # One synthetic tone at index zero. The early code follows a pointer
        # from SP+20; the others use a field in the receive object at r7.
        cpu = self.cpu
        sp = 0x103f00
        cpu.reg_write(arm.UC_ARM_REG_SP, sp)
        cpu.reg_write(arm.UC_ARM_REG_R6, 0)
        cpu.reg_write(arm.UC_ARM_REG_R7, 0x102000)
        cpu.mem_write(sp, pack('<IffIII', 0, coefficient.real, coefficient.imag,
                               0, 0x102200, table_ptr))
        cpu.mem_write(0x102200, bytes([1 if delta == -1 else 2]))
        cpu.mem_write(table_ptr, pack('<I', 0x102300))
        cpu.mem_write(0x102301, bytes([bits]))
        run(cpu, start | 1, stop, arm.UC_ARM_REG_PC, limit=4096)
        return complex(*unpack('<ff', cpu.mem_read(sp + 4, 8)))

    def table(self, gain, override):
        if self.slot == 'slot_2':
            self.cpu.mem_write(0x10004c, pack('<H', int(gain != 2)))
            self.cpu.mem_write(0x102010, pack('<I', int(gain == 0)))
            return self.call(0xcf2c, 0, 0)
        return self.call(0x6244 if self.slot == 'early_1' else 0xc8d8, gain, override)


def check_channel(image, slot, references):
    guest = Channel(image, slot)
    selections = payloads = 0
    for active in (0, 1):
        guest.capability(active)
        for override in (range(3) if slot == 'late_1' else (0,)):
            trellis = active if override == 0 else override == 1
            for gain in range(3):
                address = guest.table(gain, override)
                name = '_7Channel.reqSnr' + ('NoRS' if gain == 2 else 'PbyteRef')
                name += ('Trellis' if trellis else 'NoTrellis') + ('_2' if gain == 0 else '')
                if image[address:address + 30] != references[name]:
                    raise ValueError(f'{slot} expected {name} at returned pointer {address:#x}')
                selections += 1
        for loaded in range(1, 256):
            overhead = trellis_overhead(loaded) if active else 0
            for gross in (0, 4, 8 * loaded):
                result = guest.payload(gross, loaded)
                if result != max(0, gross - overhead):
                    raise ValueError(f'{slot} payload mismatch: {active=} {loaded=} {gross=}')
                payloads += 1
        # A nonphysical input distinguishes the firmware's unconditional +4.
        if guest.payload(8, 0) != (4 if active else 8):
            raise ValueError('unexpected zero-tone control')
    return selections, payloads


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('early', type=Path, help='2210–2220 ZIMG application')
    parser.add_argument('r04', type=Path, help='Gx1x2230.R04 ZIMG application')
    parser.add_argument('itex', type=Path, help='itex1483-2.4.16.o')
    args = parser.parse_args()
    data = args.r04.read_bytes()
    labels = ('M51x2', 'M11x2', 'MW51x2', 'MW11x2')
    for tag, index, code, label in family_labels(data):
        expected = 3 if tag in (0, 0xff) and index == 2 else index
        if code != expected or label != labels[expected]:
            raise ValueError(f'unexpected family: {tag=} {index=} {code=} {label=}')
        print(f'tag={tag:#04x} input={index} family={code} label={label}')
    references = dict(objects(args.itex.read_bytes()))
    images = modem_images(args.early.read_bytes())
    if 'early_1' not in images:
        parser.error('first input must have an early slot 1')
    images.update(modem_images(data))
    for slot, image in images.items():
        tables, payloads = check_channel(image, slot, references)
        print(f'{slot}: {tables} SNR selections, {payloads} positive-tone payload checks')


if __name__ == '__main__':
    main()
