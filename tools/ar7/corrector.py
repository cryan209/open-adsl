"""The AR7's Reed-Solomon decoder, as the AU V1 firmware uses it.

After deinterleaving a downstream codeword the firmware writes its address to
0x02010040, its length in words to 0x02010044 and a control word to 0x02010000
(PC 0x51ac-0x5298): bit 0 starts it, bits 1-8 are the codeword's bytes with the
sync byte, bits 9-13 its check bytes. In the next symbol the routine at 0x1c440
reads the result and XORs each correction into the buffer itself.

The status bits come from what that routine does with them. Bits 0 and 1 both
make it leave the codeword alone, each with its own counter; bits 16-19 are the
number of corrections. Which of the two bits the hardware sets for a codeword
beyond repair is not known: bit 0 here. Only one path is modelled, the one that
framing mode 3 uses.
"""
import rs

CONTROL, STATUS, POINTER = 0x02010000, 0x02010008, 0x02010040
POSITIONS, VALUES = 0x02010010, 0x02010028  # A byte each, up to eight.
FAILED = 1


class Corrector:
    def __init__(self):
        self.status, self.errors = 0, []
        self.pointer = None
        self.corrected = self.failed = 0    # Codewords.

    def attach(self, cpu):
        cpu.irq_status[STATUS] = lambda cpu: self.status
        for i in range(8):
            cpu.irq_status[POSITIONS + i] = lambda cpu, i=i: self.error(i)[0]
            cpu.irq_status[VALUES + i] = lambda cpu, i=i: self.error(i)[1]

    def error(self, i):
        # The firmware's loop reads one entry past the last.
        return self.errors[i] if i < len(self.errors) else (0, 0)

    def service(self, cpu, writes):
        """Decode the codeword that this symbol's register writes started."""
        for _, address, value in writes:
            if address == POINTER:
                self.pointer = value
            elif address == CONTROL and value & 1:
                length, parity = value >> 1 & 0xFF, value >> 9 & 0x1F
                self.decode([cpu.guest_byte(self.pointer + i) for i in range(length)], parity)

    def decode(self, word, parity):
        if None in word:
            raise ValueError("unknown byte in a 502T codeword")
        self.status, self.errors = 0, []
        try:
            message, fixed = rs.decode(bytes(word), parity)
        except rs.DecodeFailure:
            self.status = FAILED
            self.failed += 1
            return
        if fixed:
            right = message + rs.encode(message, parity)
            self.errors = [(i, a ^ b) for i, (a, b) in enumerate(zip(word, right)) if a != b]
            self.status = len(self.errors) << 16
            self.corrected += 1
