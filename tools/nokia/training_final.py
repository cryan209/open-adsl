"""Run the Nokia final downstream training-message receiver at its demapper boundary."""
from __future__ import annotations

from dataclasses import dataclass
from struct import iter_unpack, pack, unpack

from bitloading import Entry, UNITY, decode
from gdmt_messages import MessageError

from .training_medley import NativeMedley

TX_CTOR = 0x31488
BUFFER_ALLOC = 0x68AC
C_FINAL_CTOR = 0xBAB8
C_FINAL_DONE = 0x2A3D8
OUTCOMES = {
    0x2A4C2: "accepted",  # task-dispatch call site (shared target with C-MESSAGES-RA)
    0x2A4A0: "invalid",
    0x2A4B8: "initialization failure",
    0x2A46E: "no upstream option",
}
ANNEX_A_SYMBOLS = 73


@dataclass(frozen=True)
class FinalCheck:
    outcome: str
    backup_blocks: tuple[str, ...] = ()
    native_tones: tuple[int, int] | None = None
    payload: bytes | None = None


class NativeFinalMessages:
    """Receive both carrier banks and let firmware check CRCs, options and B&G."""

    def __init__(self, messages):
        self.messages = messages
        if messages is None:
            # 2230 Annex A TX range observed from the channel getters.
            self.plan = range(7, 30)
            self.checks = []
            return
        self.native = n = messages.native
        self.itf = n._r32(messages.message + 4)
        self.checks = []
        self.tx = None

    def _tone_range(self, tx):
        n = self.native
        vtable = n._r32(tx)
        return tuple(n._call(n._r32(vtable + off), tx) for off in (0x10, 0x14))

    def upstream_plan(self):
        """Create the dispatch TX channel before the peer budgets C-B&G."""
        from unicorn import UC_HOOK_CODE

        n = self.native
        mode = self.messages.caps + 0x220
        saved = n._r32(mode)
        hook = n.cpu.hook_add(UC_HOOK_CODE, self._malloc, begin=BUFFER_ALLOC, end=BUFFER_ALLOC)
        try:
            n._w32(mode, saved & ~0x200)
            self.tx = n._call(TX_CTOR, 0, self.itf)
            lo, hi = self._tone_range(self.tx)
            if not 1 <= lo <= hi <= 31:
                raise RuntimeError("invalid Annex A TX carrier range")
            self.plan = range(lo, hi + 1)
            return self.plan
        finally:
            n._w32(mode, saved)
            n.cpu.hook_del(hook)

    def _malloc(self, cpu, _address, _size, _user):
        n = self.native
        n._return(n._alloc(cpu.reg_read(n.arm.UC_ARM_REG_R0)))

    def create_receiver(self):
        from unicorn import UC_HOOK_CODE

        n = self.native
        hook = n.cpu.hook_add(UC_HOOK_CODE, self._malloc, begin=BUFFER_ALLOC, end=BUFFER_ALLOC)
        try:
            return n._call(C_FINAL_CTOR, 0, self.itf)
        finally:
            n.cpu.hook_del(hook)

    def _inspect(self, cpu, address, _size, _user):
        self._outcome = OUTCOMES[address]
        if self._outcome == "accepted" and self.messages.dispatcher:
            return  # continue into the rate task on this very stack
        # Observe the original caller's branch without invoking an absent
        # task scheduler. The checked decoder and its state writes run.
        cpu.reg_write(self.native.arm.UC_ARM_REG_PC, (address + 4) | 1)

    def receive(self, equalizer, symbols, carriers, down_option):
        if len(symbols) != ANNEX_A_SYMBOLS or len(carriers) != 2:
            raise ValueError("expected 73 Annex A symbols with two carrier banks")
        return self.decode(NativeMedley.bank_words(equalizer, symbols, carriers), down_option)

    def decode(self, words, down_option):
        from unicorn import UC_HOOK_CODE

        if len(words) != ANNEX_A_SYMBOLS or down_option not in (1, 2, 3, 4):
            raise ValueError("invalid native C-MESSAGES2 checkpoint input")
        n = self.native
        caps, rx, itf = self.messages.caps, self.messages.rx, self.itf
        original_annex = n._r32(caps + 0x220)
        original_tx = n._r32(itf + 0x74)
        original_opt = bytes(n.cpu.mem_read(rx + 0x48, 2))
        n._w32(caps + 0x220, original_annex & ~0x200)
        hooks = []
        self._outcome = None
        try:
            hooks.append(n.cpu.hook_add(UC_HOOK_CODE, self._malloc, begin=BUFFER_ALLOC, end=BUFFER_ALLOC))
            tx = self.tx or n._call(TX_CTOR, 0, itf)
            if self.messages.dispatcher:
                # Keep the guest's C-RATES-RA framing options on the TX
                # channel that consumes C-RATES2 and programs the mapper.
                n.cpu.mem_write(tx + 0x10, bytes(n.cpu.mem_read(original_tx + 0x10, 32)))
            n._w32(itf + 0x74, tx)
            n.cpu.mem_write(rx + 0x48, pack("<H", down_option - 1))
            receiver = n._r32(itf + 0x48) if self.messages.dispatcher else n._call(C_FINAL_CTOR, 0, itf)
            count = n._call(n._r32(n._r32(receiver) + 0x10), receiver)
            if count != len(words):
                raise RuntimeError("firmware requested an unexpected final-symbol count")
            for a in OUTCOMES:
                hooks.append(n.cpu.hook_add(UC_HOOK_CODE, self._inspect, begin=a, end=a))
            buf = receiver + 0x14
            log_mark = len(n.log)
            self.messages.complete(receiver, C_FINAL_DONE, buf, words)
            if self._outcome == "no upstream option":
                self.checks.append(FinalCheck(self._outcome))
                return {"option": None}, None
            if self._outcome != "accepted":
                log = n.log[log_mark:]
                cause = next((line for line in reversed(log) if line.startswith(
                    ("CRC error", "Selected option", "Invalid", "RATES"))), self._outcome or "no outcome")
                self.checks.append(FinalCheck(cause))
                raise MessageError(f"Nokia rejected final training: {cause}")
            payload = bytes(n.cpu.mem_read(buf, count * 2))[::2]
            if self.messages.dispatcher:
                self.messages.dispatcher.supervisor.tx = tx
                # The runtime mapper calls the same carrier-range getters
                # again. Keep the Annex A plan that allocated the TX rows
                # (already so in dispatch, where the firmware is in mode 4).
                original_annex &= ~0x200
            return self._checked(n.cpu, tx, payload, words, down_option, *self._tone_range(tx))
        finally:
            for hook in hooks:
                n.cpu.hook_del(hook)
            n._w32(caps + 0x220, original_annex)
            n._w32(itf + 0x74, original_tx)
            n.cpu.mem_write(rx + 0x48, original_opt)

    def booted(self, boot, words, down_option):
        if boot.final_outcome != "accepted":
            self.checks.append(FinalCheck(boot.final_outcome))
            if boot.final_outcome == "no upstream option":
                return {"option": None}, None
            raise MessageError(f"Nokia rejected final training: {boot.final_outcome}")
        return self._checked(boot.modem.cpu, boot.tx_channel, boot.final_payload, words,
                             down_option, self.plan.start, self.plan.stop - 1)

    def _checked(self, cpu, tx, payload, words, down_option, lo, hi):
        raw = decode("c", payload[9:71])
        if not 1 <= lo <= hi <= len(raw):
            raise RuntimeError("invalid upstream carrier plan from firmware")
        # The original TX channel only has rows for its usable carrier
        # range. Keep the CRC-validated wire entries outside that range.
        table = list(raw)
        rows = cpu.mem_read(unpack("<I", cpu.mem_read(tx + 0x78, 4))[0], (hi - lo + 1) * 8)
        for k, (active, bits, _, _, correction) in enumerate(iter_unpack("<BBBBf", rows), lo):
            # The native rows store amplitude as dB relative to MEDLEY.
            gain = round(UNITY * 10**(correction / 20)) if active else 0
            table[k-1] = Entry(bits, gain)
            if table[k-1] != raw[k-1]:
                raise MessageError(f"Nokia C-B&G diverged from its checked payload at tone {k}: {table[k-1]} vs {raw[k-1]} ({correction:.6g} dB)")
        backup = tuple(name for name, start, stop in (
            ("C-MSG2", 0, 6), ("C-RATES2", 6, 9), ("C-B&G", 9, 73)
        ) if payload[start:stop] != bytes(
            NativeMedley._pair_swap(w & 0xFF) for w in words[start:stop]))
        u16 = lambda offset: unpack("<H", cpu.mem_read(tx + offset, 2))[0]
        msg = dict(option=(down_option, u16(0x48) + 1), attenuation=u16(0x56),
                   margin=cpu.mem_read(tx + 0x5D, 1)[0] // 2, bmax=u16(0x52))
        self.checks.append(FinalCheck("accepted", backup, (lo, hi), payload))
        return msg, tuple(table)
