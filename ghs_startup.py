"""A43 G.994.1 (06/99) §11.1.1, remote-initiated duplex startup."""
from dataclasses import dataclass, field
from typing import Optional

from ghs import FLAG, GALF, Signal

C_TONES_MIN_MS = 50
R_SILENCE_MS = 64  # Inside the 50–500 ms interval in §11.1.1.
# Lab watchdogs, not ITU-mandated receive deadlines.
WATCHDOG_MS = 2_000
C_FLAG_HOLD_MS = 32  # Simulation policy: sufficient to deliver two full flags.


@dataclass
class Startup:
    """Advance with time and classified peer signals, not direct sample input.

    The caller must supply the current classification (or None) on each step.
    The GALF/FLAG classifications are expected only after octet validation.
    Once ready, keep sending flags until the transaction layer takes over.
    """
    side: str
    state: str = field(init=False)
    tx: Signal = field(init=False)
    entered_ms: int = field(default=0, init=False)
    last_ms: int = field(default=0, init=False)
    peer_since: int = field(default=0, init=False)
    peer: Optional[Signal] = field(default=None, init=False)
    armed: bool = field(default=False, init=False)
    trace: list = field(default_factory=list, init=False)

    def __post_init__(self):
        if self.side not in ("r", "c"):
            raise ValueError("side must be r or c")
        state, tx = (("wait_c_tones", Signal.R_REQUEST) if self.side == "r"
                     else ("wait_request", Signal.SILENCE))
        self._enter(0, state, tx)

    def _enter(self, now, state, tx):
        self.state, self.tx, self.entered_ms = state, tx, now
        self.trace.append((now, tx.value, state))

    @property
    def ready(self):
        return self.state == "ready"

    def step(self, now_ms, peer=None):
        if now_ms < self.last_ms:
            raise ValueError("clock must not move backwards")
        self.last_ms = now_ms
        if peer is not self.peer:
            self.peer, self.peer_since = peer, now_ms
        elapsed = now_ms - self.entered_ms
        if self.state in ("ready", "timeout"):
            return self.tx
        if self.state != "wait_request" and elapsed >= WATCHDOG_MS:
            self._enter(now_ms, "timeout", Signal.SILENCE)
            return self.tx
        if self.state == "wait_c_tones":
            if peer is Signal.C_TONES and now_ms - self.peer_since >= C_TONES_MIN_MS:
                self._enter(now_ms, "remote_silence", Signal.SILENCE)
        elif self.state == "remote_silence":
            if elapsed >= R_SILENCE_MS:
                self._enter(now_ms, "wait_galf", Signal.R_TONE)
        elif self.state == "wait_galf" and peer is Signal.C_GALF:
            self._enter(now_ms, "wait_c_flag", Signal.R_FLAG)
        elif self.state == "wait_c_flag" and peer is Signal.C_FLAG:
            self._enter(now_ms, "ready", Signal.R_FLAG)
        elif self.state == "wait_request" and peer is Signal.R_REQUEST:
            self.armed = False
            self._enter(now_ms, "wait_r_tone", Signal.C_TONES)
        elif self.state == "wait_r_tone":
            if peer is Signal.SILENCE:
                self.armed = True
            elif peer is Signal.R_TONE and self.armed:
                self._enter(now_ms, "wait_r_flag", Signal.C_GALF)
        elif self.state == "wait_r_flag" and peer is Signal.R_FLAG:
            self._enter(now_ms, "send_c_flag", Signal.C_FLAG)
        elif self.state == "send_c_flag" and elapsed >= C_FLAG_HOLD_MS:
            self._enter(now_ms, "ready", Signal.C_FLAG)
        return self.tx


def simulate(delay_ms=7):
    """Pass classified events over a delayed offline transport, no DSP."""
    if not 1 <= delay_ms <= 200:
        raise ValueError("demo delay must be 1–200 ms")
    from collections import deque
    remote, central = Startup("r"), Startup("c")
    to_remote = deque([Signal.SILENCE] * delay_ms)
    to_central = deque([Signal.SILENCE] * delay_ms)
    for now in range(WATCHDOG_MS):
        rt = remote.step(now, to_remote.popleft())
        ct = central.step(now, to_central.popleft())
        to_remote.append(ct)
        to_central.append(rt)
        if remote.ready and central.ready:
            return remote, central
    raise RuntimeError("startup did not reach the transaction boundary")


if __name__ == "__main__":
    for endpoint in simulate():
        for ms, tx, state in endpoint.trace:
            print(f"{endpoint.side} {ms:4d} ms  {tx:12s}  {state}")

