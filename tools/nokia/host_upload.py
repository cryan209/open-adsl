"""Replay R04 PowerPC image selection and mailbox transfers."""
from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack_from

from .boot_probe import Diagnostic, diagnose
from .sachem import HOST_BIAS, modem_images
from .zimg import unpack_zimg

APP_HASH = "1dbf016894df75e750457c133651456bad133ebd315520ff7faee54f45b31174"
SELECT = {1: 0x129ce4 + HOST_BIAS, 2: 0x129fbc + HOST_BIAS}
STATUS = 0x05000002
WINDOW = 0x0500000e


@dataclass(frozen=True)
class FirstBatch:
    source: int
    stop: int
    data: bytes
    first_read: int


def _host(raw, stage, strap, variant):
    from unicorn import Uc, UC_ARCH_PPC, UC_MODE_32, UC_MODE_BIG_ENDIAN
    from unicorn.ppc_const import UC_PPC_REG_1, UC_PPC_REG_31

    payload = unpack_zimg(raw).payload
    if sha256(payload).hexdigest() != APP_HASH:
        raise ValueError("host trace supports only the inspected 2230 R04 PPC application")
    if stage not in SELECT or strap not in (0, 0x100) or variant not in (0, 1):
        raise ValueError("select stage 1/2 and explicit strap 0/0x100, variant 0/1")

    vm = Uc(UC_ARCH_PPC, UC_MODE_32 | UC_MODE_BIG_ENDIAN)
    vm.mem_map(0, 0x800000)
    vm.mem_write(HOST_BIAS, payload)
    vm.mem_map(0x03000000, 0x1000)
    vm.mem_write(0x03000000, pack(">H", strap))
    vm.mem_write(0x00403a84, bytes([variant]))
    vm.mem_map(0x05000000, 0x1000)
    frame = 0x7ff000
    vm.reg_write(UC_PPC_REG_1, frame)
    vm.reg_write(UC_PPC_REG_31, frame)
    return vm, payload, frame


def trace_first_batch(raw: bytes, *, stage: int, strap: int, variant: int) -> FirstBatch:
    from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE

    vm, payload, frame = _host(raw, stage, strap, variant)
    writes = []
    reads = []

    def write(_, _access, address, width, value, _data):
        writes.append((address, width, value))

    def read(_, _access, address, width, _value, _data):
        reads.append((address, width))
        vm.emu_stop()

    vm.hook_add(UC_HOOK_MEM_WRITE, write, begin=0x05000000, end=0x05000fff)
    vm.hook_add(UC_HOOK_MEM_READ, read, begin=0x05000000, end=0x05000fff)
    # This is a local function checkpoint, not a simulation of prior acknowledgments.
    vm.emu_start(SELECT[stage], 0x7fff00, count=25000)
    if reads != [(STATUS, 1)] or len(writes) != 498 or any(
        (addr, width) != (WINDOW + i, 1) for i, (addr, width, _) in enumerate(writes)
    ):
        raise ValueError("unexpected host window or status sequence")
    locals_ = vm.mem_read(frame, 0x24)
    source = unpack_from(">I", locals_, 0xc if stage == 1 else 0x18)[0]
    stop = unpack_from(">I", locals_, 0x10 if stage == 1 else 0xc)[0]
    data = bytes(v for _, _, v in writes)
    if not HOST_BIAS <= source < stop <= HOST_BIAS + len(payload) or (
        data != payload[source - HOST_BIAS:source - HOST_BIAS + len(data)]
    ):
        raise ValueError("PPC writes did not match the chosen source")
    if stage == 2 and (source, stop - source) not in {
        (item.host_address, len(item.data)) for item in modem_images(payload)
    }:
        raise ValueError("PPC selected an unrecognised modem image")
    return FirstBatch(source, stop, data, STATUS)


@dataclass(frozen=True)
class Upload:
    boot: bytes
    modem: bytes
    slot: int
    batches: tuple[int, int]
    mailbox: bytes
    diagnostic: Diagnostic | None

    @property
    def settings(self):
        return self.mailbox[0x1fa], self.mailbox[0x1fd]


class RomDownload:
    """Modeled on-chip ROM mailbox, shared by initial upload and modem reloads."""

    def __init__(self, images, *, slot, selector=0x7c, boot_rom=None):
        if boot_rom is not None and slot != 1:
            raise ValueError("boot ROM input requires slot 1")
        self.expected = images
        self.slot, self.selector, self.boot_rom = slot, selector, boot_rom
        self.images, self.batches = [], []
        self.diagnostic = None
        self.data = bytearray()
        self.count = 0

    @property
    def complete(self):
        return len(self.images) == len(self.expected)

    def command(self, window):
        """Validate bytes in a 512-byte mailbox; return the ROM's reply window."""
        if len(window) != 512 or self.complete:
            raise ValueError("unexpected ROM upload mailbox")
        window = bytearray(window)
        command = window[0]
        offset, size = unpack_from("<IH", window, 8)
        expected = self.expected[len(self.images)]
        if command == 0x12 and offset == len(self.data) and 0 < size <= 498:
            end = offset + size
            chunk = window[14:14+size]
            if end > len(expected) or chunk != expected[offset:end]:
                raise ValueError(f"upload bytes differ at {offset:#x}")
            self.data.extend(chunk)
            self.count += 1
            window[1:4] = b"\x65\x00\x01"
        elif command == 0x14 and offset == 0 and len(self.data) == len(expected):
            image = bytes(self.data)
            if not self.images and self.slot == 1:
                diagnostic = diagnose(image, bytes(window), selector=self.selector, rom=self.boot_rom)
                if diagnostic.status != 0x80 and not (self.boot_rom is None and diagnostic.status == 0x82):
                    raise ValueError(f"ARM boot diagnostic failed with status {diagnostic.status:#x}")
                self.diagnostic = diagnostic
                window[:] = diagnostic.mailbox
            self.images.append(image)
            self.batches.append(self.count)
            self.data.clear()
            self.count = 0
            # The on-chip ROM is unarchived. Keep the diagnostic result separate.
            window[1:4] = b"\x80\x00\x00"
        else:
            raise ValueError(f"unexpected upload command {command:#x}, offset {offset:#x}, length {size}")
        return bytes(window)


def trace_upload(raw: bytes, *, strap: int, variant: int, selector=0x7c, boot_rom=None) -> Upload:
    """Run both PPC stages with a synchronous mailbox and validate each transfer."""
    vm, payload, _ = _host(raw, 1, strap, variant)
    return transfer(vm, payload, strap, variant, selector, boot_rom)


def transfer(vm, payload, strap, variant, selector=0x7c, boot_rom=None):
    """Continue at the first selector with the caller's live PPC state."""
    from unicorn import UC_HOOK_MEM_WRITE
    from unicorn.ppc_const import UC_PPC_REG_PC, UC_PPC_REG_3

    mailbox = STATUS - 2
    slot = 1 if strap and not variant else 2
    start, size = (0x234408, 0x444) if slot == 1 else (0x23484c, 0x3a6)
    images = (payload[start-HOST_BIAS:start-HOST_BIAS+size], modem_images(payload)[slot-1].data)
    download = RomDownload(images, slot=slot, selector=selector, boot_rom=boot_rom)

    def command(cpu, access, address, width, value, user):
        if width != 1:
            raise ValueError("expected a byte upload command")
        window = bytes([value]) + bytes(cpu.mem_read(mailbox + 1, 511))
        cpu.mem_write(mailbox + 1, download.command(window)[1:])

    handle = vm.hook_add(UC_HOOK_MEM_WRITE, command, begin=mailbox, end=mailbox)
    try:
        vm.emu_start(SELECT[1], 0x12a494, count=20_000_000)
    finally:
        vm.hook_del(handle)
    if vm.reg_read(UC_PPC_REG_PC) != 0x12a494 or vm.reg_read(UC_PPC_REG_3) != 1 or not download.complete:
        raise ValueError(f"incomplete PPC upload at {vm.reg_read(UC_PPC_REG_PC):#x}")
    return Upload(*download.images, slot, tuple(download.batches), bytes(vm.mem_read(mailbox, 512)), download.diagnostic)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--strap", type=lambda s: int(s, 0), required=True)
    parser.add_argument("--variant", type=int, required=True)
    parser.add_argument("--full", action="store_true", help="acknowledge commands and check both images")
    parser.add_argument("--boot-rom", type=Path, help="slot 1 on-chip ROM dump for --full")
    parser.add_argument("--selector", type=lambda s: int(s, 0), default=0x7c)
    args = parser.parse_args()
    if args.boot_rom and not args.full:
        parser.error("--boot-rom requires --full")
    raw = args.image.read_bytes()
    if args.full:
        upload = trace_upload(raw, strap=args.strap, variant=args.variant, selector=args.selector,
                              boot_rom=args.boot_rom.read_bytes() if args.boot_rom else None)
        if upload.diagnostic:
            d = upload.diagnostic
            print(f"ARM diagnostic {d.status:#x}, ROM signature {d.signature:#010x} "
                  f"expected {d.expected:#010x}, handoff {d.handoff:#x}")
            if d.status != 0x80:
                print("Missing on-chip ROM, modeling PPC acknowledgment as 0x80")
        print(f"Slot {upload.slot}, boot {len(upload.boot)} bytes, modem {len(upload.modem)} bytes, "
              f"batches {upload.batches}, settings {upload.settings}")
        return
    for stage in SELECT:
        run = trace_first_batch(raw, stage=stage, strap=args.strap, variant=args.variant)
        print(f"Stage {stage}: source [{run.source:#x}, {run.stop:#x}), "
              f"{len(run.data)} matching bytes to {WINDOW:#x}, stopped before status {run.first_read:#x}")


if __name__ == "__main__":
    main()
