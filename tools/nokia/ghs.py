"""Run the Nokia ATU-R's own G.994.1 message layer against the bench ATU-C.

The 2230 slot 1 SACHEM image (DynaMiTe) carries the same handshake classes as
the named ITeX Linux object: HsCapabilities, HsMessage and its identification,
standard and non-standard information fields. This probe constructs those
objects with the image's own constructors, lets HsCapabilities read a
synthetic modem configuration through the image's getters, and then composes
and decomposes messages with the image's code. The host supplies only heap
allocation, a segment pool and the configuration words below. The optional PCM bench uses firmware message and frame codecs and TX phase
encoding; the bench supplies startup, waveform I/O, RX alignment and cleardown.
"""
from __future__ import annotations
from argparse import ArgumentParser
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack

from .sachem import modem_images
from .zimg import unpack_zimg

LATE_SLOT1 = "3c3bbdebef7335a79aa725ac1cda510711fc2ba42bfe83d21e187cf5f4469dbc"

# Thumb entry points in the 2230 slot 1 image, named after the ITeX symbols
# whose call sequences and vtable slots they match.
NEW = 0x68DC                   # operator new
DELETE = 0x6900                # __builtin_delete
LOG = 0x61DC                   # printf-style trace
LINE_CHECK = 0xC628            # reads the interrupt dispatcher; answered by the host
GET_SEGMENT = 0x2372C          # HsSegmentPool::getSegment
RELEASE_SEGMENT = 0x2379C      # HsSegmentPool::releaseSegment
CAPABILITIES = 0x1E0FC         # HsCapabilities::HsCapabilities(ModemSubsystemItf *)
INITIALIZE_CAPABILITIES = 0x1E190  # ... ::initialize -> retrieveModemCapabilities
MESSAGE = 0x21324              # HsMessage::HsMessage(ModemSubsystemItf *, HsSegmentPool *)
INITIALIZE_MESSAGE = 0x213B8   # HsMessage::initialize
COMPOSE = 0x213DC              # HsMessage::compose(HsMsgType, bool *, bool *)
DECOMPOSE = 0x21564            # HsMessage::decompose(HsSegment *, HsMsgType *, bool *, bool *)

# HsTypes::HsMsgType, from ITeX HsTypes::getStrMessage.
MESSAGE_TYPES = ("CL", "CLR", "MR", "MS", "ACK1", "ACK2", "NAK_EF", "NAK_NR",
                 "NAK_NS", "REQ_MS", "REQ_MR", "REQ_CLR", "NAK_NU")

UNALIGNED_ARM_VENEER = 0x3AAEA
ARM_VENEER_TARGET = 0x3AAEC
RETURN = 0x5F000
HEAP = 0x110000
STACK = 0x2F0000


@dataclass
class Configuration:
    """Words the image's own getters read while building local capabilities."""

    dmt: bool = True           # CapabilityManager +0x218 bit 1 (isDmtModeAllowed)
    lite: bool = True          # CapabilityManager +0x218 bit 3 (isLiteModeAllowed)
    revision: int = 1          # OperationalData +0x14, ATU-R G.994.1 revision
    tx_nsif: bool = False      # HsConfigSettings +8 (getTxNsif)
    line_check: int = 0        # return value supplied for LINE_CHECK


@dataclass
class NativeHandshake:
    image: bytes
    config: Configuration = field(default_factory=Configuration)
    log: list[str] = field(default_factory=list)

    def __post_init__(self):
        if sha256(self.image).hexdigest() != LATE_SLOT1:
            raise ValueError("expected the 2230 slot 1 SACHEM image")
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED
        from unicorn import arm_const as arm
        self.arm = arm
        self.cpu = cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        cpu.mem_map(0, 0x60000)
        cpu.mem_write(0, self.image)
        cpu.mem_map(0x100000, 0x200000)
        self.heap = HEAP
        for address in (NEW, DELETE, LOG, LINE_CHECK, GET_SEGMENT, RELEASE_SEGMENT):
            cpu.hook_add(UC_HOOK_CODE, self._service, begin=address, end=address)
        cpu.hook_add(UC_HOOK_MEM_UNMAPPED, self._unmapped)
        cpu.hook_add(UC_HOOK_CODE, self._thumb_to_arm,
                     begin=UNALIGNED_ARM_VENEER, end=UNALIGNED_ARM_VENEER)
        self._build()

    # Host services -------------------------------------------------------
    def _alloc(self, size):
        address, self.heap = self.heap, (self.heap + size + 15) & ~15
        return address

    def _w32(self, address, value):
        self.cpu.mem_write(address, pack("<I", value))

    def _r32(self, address):
        return unpack("<I", self.cpu.mem_read(address, 4))[0]

    def _return(self, value=None):
        arm = self.arm
        if value is not None:
            self.cpu.reg_write(arm.UC_ARM_REG_R0, value)
        self.cpu.reg_write(arm.UC_ARM_REG_PC, self.cpu.reg_read(arm.UC_ARM_REG_LR))

    def _service(self, cpu, address, size, user):
        r0 = cpu.reg_read(self.arm.UC_ARM_REG_R0)
        if address == NEW:
            self._return(self._alloc(r0))
        elif address == LOG:
            text = bytes(cpu.mem_read(r0, 128)).split(b"\0")[0]
            self.log.append(text.decode("latin-1").strip())
            self._return()
        elif address == LINE_CHECK:
            self._return(self.config.line_check)
        elif address == GET_SEGMENT:
            segment, data = self._alloc(16), self._alloc(0x100)
            self._w32(segment + 4, data)
            self._return(segment)
        else:  # DELETE, RELEASE_SEGMENT
            self._return()

    def _unmapped(self, cpu, access, address, size, value, user):
        raise RuntimeError(f"unmapped access {address:#x} at {cpu.reg_read(self.arm.UC_ARM_REG_PC):#x}")

    def _thumb_to_arm(self, cpu, _address, _size, _user):
        # BX PC here clears the two low address bits for ARM. Unicorn
        # preserves bit 1 at this unaligned Thumb veneer.
        cpsr = cpu.reg_read(self.arm.UC_ARM_REG_CPSR)
        cpu.reg_write(self.arm.UC_ARM_REG_PC, ARM_VENEER_TARGET)
        cpu.reg_write(self.arm.UC_ARM_REG_CPSR, cpsr & ~0x20)

    def _call(self, entry, *args, stack=(), instruction_limit=2_000_000):
        arm, cpu = self.arm, self.cpu
        sp = STACK - 4 * len(stack)
        for k, value in enumerate(stack):
            self._w32(sp + 4 * k, value)
        for register, value in zip((arm.UC_ARM_REG_R0, arm.UC_ARM_REG_R1,
                                    arm.UC_ARM_REG_R2, arm.UC_ARM_REG_R3), args):
            cpu.reg_write(register, value)
        cpu.reg_write(arm.UC_ARM_REG_SP, sp)
        cpu.reg_write(arm.UC_ARM_REG_LR, RETURN | 1)
        cpu.emu_start(entry | 1, RETURN, count=instruction_limit)
        if cpu.reg_read(arm.UC_ARM_REG_PC) != RETURN:
            raise RuntimeError(f"call {entry:#x} did not return")
        return cpu.reg_read(arm.UC_ARM_REG_R0)

    # Object graph -------------------------------------------------------
    def _build(self):
        c, alloc, w32 = self.config, self._alloc, self._w32
        itf = alloc(0x200)                  # ModemSubsystemItf
        modem = alloc(0x400)                # [itf+8]; CapabilityManager at +8
        operational = alloc(0x100)          # [itf+0x88]: OperationalData
        handler = alloc(0x40)               # [itf+0xa4]: HsTransactionHandler
        owner = alloc(0x400)                # HsConfigSettings at ***(handler+0xc) + 0x30c
        a, b = alloc(16), alloc(16)
        w32(b, owner); w32(a, b); w32(handler + 0xC, a)
        w32(itf + 8, modem); w32(itf + 0x88, operational); w32(itf + 0xA4, handler)
        # HsParameterFormat::initCompose takes the capabilities at **itf + 0x20.
        holder, cell = alloc(0x400), alloc(16)
        w32(cell, holder); w32(itf, cell)
        self.cpu.mem_write(modem + 8 + 0x218, pack("<H", c.dmt << 1 | c.lite << 3))
        self.cpu.mem_write(operational + 0x14, bytes([c.revision]))
        self.cpu.mem_write(owner + 0x30C + 8, bytes([c.tx_nsif]))
        self.capabilities = self._call(CAPABILITIES, holder + 0x20, itf)
        self._call(INITIALIZE_CAPABILITIES, self.capabilities)
        self.message = self._call(MESSAGE, 0, itf, alloc(0x40))
        self._call(INITIALIZE_MESSAGE, self.message)
        self.flags = alloc(8)

    # Messages -------------------------------------------------------------
    def compose(self, kind: str) -> bytes:
        segment = self._call(COMPOSE, self.message, MESSAGE_TYPES.index(kind),
                             self.flags, self.flags + 4)
        if not segment:
            raise RuntimeError(f"no {kind} segment")
        data = self._r32(segment + 4)
        length = self.cpu.mem_read(data, 1)[0]
        return bytes(self.cpu.mem_read(data + 1, length))

    def decompose(self, message: bytes) -> tuple[str, int]:
        """Return (message type, HsReceiveState) for one complete segment."""
        if len(message) > 0x40:
            raise ValueError("one segment carries at most 64 octets")
        segment, data, kind = self._alloc(16), self._alloc(0x100), self._alloc(4)
        self._w32(segment + 4, data)
        self.cpu.mem_write(data, bytes([len(message)]) + message)
        state = self._call(DECOMPOSE, self.message, segment, kind, self.flags,
                           stack=(self.flags + 4,))
        return MESSAGE_TYPES[self._r32(kind)], state

    def capability_states(self, kind: int) -> dict[int, tuple[int, int]]:
        """HsCapabilities table `kind` (0 local, 1 remote, 2 common): set entries."""
        states = {}
        for ident in range(0x18):
            entry = self.capabilities + 0xA0 + kind * 0xC0 + ident * 8
            pair = tuple(self.cpu.mem_read(entry + 4, 2))
            if any(pair):
                states[ident] = pair
        return states


def late_slot1(rom: bytes) -> bytes:
    return modem_images(unpack_zimg(rom).payload)[0].data


def transaction(image: bytes, capabilities=None, *, config: Configuration | None = None):
    """Nokia ATU-R against the bench ATU-C. Returns the (sender, octets) trace."""
    import ghs_negotiation as g

    nokia = NativeHandshake(image, config or Configuration())
    bench = g.Negotiation("c", g.DEFAULT_CAPABILITIES if capabilities is None else capabilities)
    bench.start(0)
    trace = []

    def to_bench(kind):
        octets = nokia.compose(kind)
        trace.append(("nokia", octets))
        return bench.receive(len(trace), octets)

    def to_nokia(replies, expected):
        for octets in replies:
            trace.append(("bench", octets))
            kind, state = nokia.decompose(octets)
            if kind != expected:
                raise RuntimeError(f"Nokia decoded {kind}, expected {expected}")

    to_nokia(to_bench("CLR"), "CL")
    if to_bench("ACK1"):
        raise RuntimeError("bench answered the capability ACK")
    to_nokia(to_bench("MS"), "ACK1")
    return trace, bench, nokia


class PcmTransaction:
    """Host transaction driver for the Nokia message layer on Annex A.

    A firmware call is made only on a framing/FCS-checked incoming message.
    The original software chooses MS; the host decodes it only to report and
    cross-check the result. The modem PCM bench owns timing and cleardown.
    """

    def __init__(self, native):
        from ghs_negotiation import AnnexA
        from .ghs_framing import NativeFraming

        self.native = native
        self.codec = NativeFraming(native)
        self.annex = "A"
        self.modes = {"A": AnnexA.R_ACK2 | AnnexA.ATM} if native.config.dmt else {"A": AnnexA(0)}
        self.selection = AnnexA(0)
        self.state = "idle"
        self.trace = []
        self.octets = []
        self.heard = None

    def _send(self, now, kind):
        message = self.native.compose(kind)
        self.trace.append((now, "queue", kind))
        self.octets.append(("nokia", message))
        return message

    def start(self, now):
        self.state = "wait_cl"
        return (self._send(now, "CLR"),)

    def receive(self, now, message):
        from ghs_negotiation import AnnexA, Message, decode_modes

        expected = {"wait_cl": "CL", "wait_selection_ack": "ACK1"}.get(self.state)
        if expected is None:
            return ()
        kind, state = self.native.decompose(message)
        if kind != expected or state != 0:
            raise RuntimeError(f"Nokia decoded {kind}, result {state}; expected {expected}")
        self.octets.append(("bench", message))
        self.trace.append((now, "rx", kind))
        if kind == "ACK1":
            self.state = "send_cleardown"
            return ()

        ack, ms = self._send(now, "ACK1"), self._send(now, "MS")
        msg_type, modes = decode_modes(ms)
        if msg_type != Message.MS or modes.keys() - {"A"}:
            raise RuntimeError("Nokia selected a mode outside the Annex A PCM probe")
        self.selection = modes.get("A", AnnexA(0))
        self.state = "wait_selection_ack"
        return ack, ms


class BootTransaction:
    """Observe the booted guest's decisions without composing messages for it."""

    def __init__(self, receiver):
        from ghs_negotiation import AnnexA
        self.receiver = receiver
        self.annex = "A"
        self.modes = {"A": AnnexA.R_ACK2 | AnnexA.ATM}
        self.selection = AnnexA(0)
        self.state = "idle"
        self.trace = []
        self.octets = []

    def exchange_pcm(self, now, samples, finished, segment):
        from ghs import unframe
        from ghs_negotiation import Message, decode_modes

        phases = self.receiver.exchange(samples, finished)
        # The bench decoder is only a monitor. All RX decisions use the FIFO.
        if segment is not None:
            self.octets.append(("bench", segment))
            self.trace.append((now, "rx", Message(segment[0]).label))
        if not phases:
            return
        bits = int.from_bytes(phases, "little")
        wire = (bits ^ (bits << 1)) & ((1 << (8 * len(phases))) - 1)
        wire = wire.to_bytes(len(phases), "little")
        if wire == b"~" * 4 + b"\x81" * 4:
            self.trace.append((now, "queue", "R-GALF2"))
            self.state = "draining"
            return phases
        message = unframe(wire)
        kind, modes = decode_modes(message)
        self.octets.append(("nokia", message))
        self.trace.append((now, "queue", kind.label))
        if kind == Message.MS:
            if set(modes) != {"A"}:
                raise RuntimeError("booted guest selected a mode outside Annex A")
            self.selection = modes["A"]
        self.state = "negotiating"
        return phases


def pcm_transaction(image: bytes, capabilities=None, *, config=None, **line):
    """Exchange native Nokia G.hs octets as tones, no direct RX byte injection."""
    from ghs_negotiation import DEFAULT_CAPABILITIES
    from ghs_pcm import simulate_negotiation

    from .modem_dsp import StartupReceiver

    receiver = line.get("remote_tones_detector")
    if isinstance(receiver, StartupReceiver):
        if config is not None:
            raise ValueError("booted G.hs uses guest configuration")
        transaction = BootTransaction(receiver)
    else:
        transaction = PcmTransaction(NativeHandshake(image, config or Configuration()))
    return simulate_negotiation(
        central_capabilities=DEFAULT_CAPABILITIES if capabilities is None else capabilities,
        remote_transaction=transaction, **line,
    )


def main():
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("rom", type=Path, help="Gx1x2230 ZIMG (R02-R04)")
    parser.add_argument("--nsif", action="store_true", help="enable HsConfigSettings txNsif")
    parser.add_argument("--pcm", action="store_true", help="exchange messages over the simulated A43 line")
    args = parser.parse_args()
    image = late_slot1(args.rom.read_bytes())
    config = Configuration(tx_nsif=args.nsif)
    if args.pcm:
        from ghs import FS

        remote, central = pcm_transaction(image, config=config, delay_samples=8534,
                                          reverse_delay=8645, gain=-0.33, reverse_gain=0.42,
                                          noise=0.075)
        bench, nokia = central.negotiation, remote.negotiation.native
        trace = remote.negotiation.octets
        print(f"PCM cleardown: {remote.epoch_samples * 1000 / FS:.1f} ms; {remote.mode}")
        for side in (remote, central):
            for now, direction, event in side.negotiation.trace:
                print(f"{side.startup.side} {now:4d} ms {direction:5s} {event}")
    else:
        trace, bench, nokia = transaction(image, config=config)
    for sender, octets in trace:
        print(f"{sender:5} {octets.hex(' ')}")
    print(f"bench state={bench.state} annex={bench.annex} selection={bench.selection!r}")
    for line in nokia.log:
        print("log", line)


if __name__ == "__main__":
    main()
