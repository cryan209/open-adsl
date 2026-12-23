"""Native C-RATES1/C-MSG1 receipt and parameter application at the SACHEM boundary."""
from __future__ import annotations

from dataclasses import dataclass
from struct import pack

from gdmt_messages import MessageError, bytes_to_bits

C_MESSAGES1_CTOR = 0xBA10
GET_SYMBOL_BUFFER = 0x29974
MESSAGE_DONE = 0x29FB8
EXTRACT_PARAMETERS = 0x299A4
MESSAGE_ERROR = 0x114CC
INITIALIZATION_ERROR = 0x114E4
SYMBOL_COUNT = 1072
APPLY_SELECTION = 0x13DBC   # reset the CapabilityManager, then 0xc2b0 with both annex mode sets
SET_ITU_MODE = 0xC660       # operationMode from the mode word, as the G.hs result handler 0x1f0e4 calls it


def select_itu_gdmt(native, caps):
    """Put the CapabilityManager at caps + 8 in ITU G.992.1 Annex A mode.

    The firmware's G.hs result path does this; the bench G.hs runs only the
    message layer. 0xc2b0 takes two mode sets: Annex A at caps + 0x28d and
    Annex B at caps + 0x29e (any Annex B mode adds mode-word bit 0x200, the
    Annex B carrier plan). With G.dmt in the Annex A set it writes 0x402,
    and 0xc660 selects operation mode 4: isITU (0xc454) is true, the R-MSG1
    builder takes its G.992.1 branch, and the plan is TX 7-29, RX 38-255,
    pilot 64.
    """
    native.cpu.mem_write(caps + 0x28D, b"\x02")   # Annex A modes: G.dmt
    native.cpu.mem_write(caps + 0x29E, b"\x00")   # Annex B modes: none
    # Operator profile: trellis allowed in Annex A G.dmt (mode 4 checks bit 0).
    native.cpu.mem_write(caps + 0x290, pack("<H", 1))
    native._call(APPLY_SELECTION, caps)
    native._call(SET_ITU_MODE, caps + 8, 1)


@dataclass(frozen=True)
class Parameters:
    max_bits: int
    psd_dbm_hz: int
    target_margin: int
    framing: int
    offers: bytes


@dataclass(frozen=True)
class Check:
    payload: bytes
    accepted: bool
    backup: bool
    parameters: Parameters | None


class NativeMessages1:
    """Supply hard carrier decisions, but run the majority vote and both CRCs in ARM."""

    def __init__(self, native, *, shared_capabilities=False):
        from unicorn import UC_HOOK_CODE

        self.native = native
        self.checks = []
        self.dispatcher = None
        itf, self.caps, self.rx, tx, op = (
            native._alloc(n) for n in (0x140, 0x500, 0x300, 0x300, 0x100)
        )
        for offset, value in ((0x8, self.caps), (0x70, self.rx), (0x74, tx), (0x88, op)):
            native._w32(itf + offset, value)
        self.shared_capabilities = shared_capabilities
        if shared_capabilities:
            native._call(0xC1C8, self.caps + 8, itf)
            select_itu_gdmt(native, self.caps)
            # The simulated peer uses a dedicated downstream pilot. Apply
            # the firmware's no-DATA_ON_DS_PILOT branch from G.hs (0x1f254).
            native._call(0xBDDC, native._call(0xBCF0, self.caps + 0x10, 4))
        else:
            native._w32(self.caps + 0x21C, 3)  # local framing support for this Annex A checkpoint
            native.cpu.mem_write(self.caps + 0x220, pack("<H", 0x0200))  # checkpoint template: bit 0x200 is the Annex B plan; Annex A callers clear it
        native.cpu.mem_write(self.rx + 0x50, b"\x0f")
        self.message = native._call(C_MESSAGES1_CTOR, 0, itf)
        self.fifo = native._call(GET_SYMBOL_BUFFER, self.message)
        for address in (EXTRACT_PARAMETERS, MESSAGE_ERROR, INITIALIZATION_ERROR):
            native.cpu.hook_add(UC_HOOK_CODE, self._outcome, begin=address, end=address)

    def _outcome(self, _cpu, address, _size, _user):
        self._accepted = address == EXTRACT_PARAMETERS
        # For a valid CRC, continue into the original parameter consumer.
        # The larger state machine's error notifications stop at the boundary.
        if not self._accepted:
            self.native._return()

    def complete(self, receiver, callback, buffer, words):
        if self.dispatcher is None:
            self.native.cpu.mem_write(buffer, pack(f"<{len(words)}H", *words))
            self.native._call(callback, receiver, 0)
        else:
            self.dispatcher.sachem.rx.deliver(receiver, callback)

    def decode(self, words):
        if len(words) != SYMBOL_COUNT:
            raise ValueError(f"expected {SYMBOL_COUNT} demapper words")
        native = self.native
        self._accepted = None
        log_start = len(native.log)
        self.complete(self.message, MESSAGE_DONE, self.fifo, words)
        if self._accepted is None:
            raise RuntimeError("native C-MESSAGES1 took no outcome branch")
        payload = bytes(native.cpu.mem_read(self.message + 0x14, SYMBOL_COUNT // 8))
        params = None
        if self._accepted:
            def byte(offset, *, signed=False):
                return int.from_bytes(native.cpu.mem_read(self.rx + offset, 1), "little",
                                      signed=signed)

            params = Parameters(byte(0x50), byte(0x6A, signed=True), byte(0x5A),
                                native._r32(self.caps + 0x21C),
                                bytes(native.cpu.mem_read(self.caps + 0x303, 120)))
        self.checks.append(Check(payload, self._accepted,
                                 any("backup tones" in line for line in native.log[log_start:]),
                                 params))
        return self.checks[-1]

    @staticmethod
    def votes(equalizer, symbols):
        """Adapt equalized per-tone signs, not the bench's combined bits or CRC verdict."""
        usable = sorted(k for k in equalizer.sent if k != equalizer.pilot)
        # The checkpoint has no native demapper schedule. Use two disjoint
        # 8-tone banks from the software equalizer. XOR with the firmware's
        # polarity templates to represent the signs as hardware vote bytes.
        if len(usable) < 16:
            raise ValueError("need at least 16 usable tones for two vote banks")
        primary = usable[::len(usable) // 16][:8]
        backup = usable[len(usable) // 2::len(usable) // 16][:8]
        if len(primary) != 8 or len(backup) != 8 or set(primary) & set(backup):
            raise ValueError("need two disjoint usable vote banks for Annex A")
        words = []
        for symbol in symbols:
            points = equalizer.equalize(symbol, primary + backup)
            votes = [int((points[k] * equalizer.sent[k].conjugate()).real < 0)
                     for k in primary + backup]
            mask = sum(bit << i for i, bit in enumerate(votes))
            words.append(0x3D90 ^ mask)
        return words

    def receive(self, equalizer, symbols):
        return self.payload(self.votes(equalizer, symbols))

    def payload(self, words):
        result = self.decode(words)
        if not result.accepted:
            raise MessageError("Nokia firmware rejected C-RATES1/C-MSG1 CRC")
        return bytes_to_bits(result.payload)
