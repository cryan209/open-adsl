"""ATU-C and ATU-R state diagrams (G.992.1 Annex D, Figures D.1 and D.2).

Annex D makes every state mandatory except Retrain and Resync. Host
controller commands ("c:" at the ATU-C, "r:" at the ATU-R in the figures)
are examples, so their names follow the figures. Events from the line:

- "pass" / "fail": self test result.
- "tones_req": R-TONES-REQ received at the ATU-C (G.994.1).
- "success": initialization reached SHOWTIME.
- "timeout": one initialization attempt failed (a 10.1.4 reset or a timer).
- "persistent_los" / "persistent_lof": D.2.2 and D.2.3, from
  performance.Monitor.persistent().
- "lof_rs": D.2.1, a resync is required (Resync state, vendor option).
- "high_ber": D.2.4, from CRC-8 anomalies over a period (Retrain state,
  fast retrain for further study).

Leaving SHOWTIME on persistent LOS or LOF goes to C-SILENT1 / R-SILENT0,
the reset states of 10.1.4; Table D.1 calls this the transition to
C-Activate/Init/Train, which starts again from G.994.1. An ATU-R in
automatic training mode then requests tones again, which is the next
attempt.
"""

TRAIN_TRIES = 3     # Train_Try_Counter (Table D.1): vendor discretionary.

C_TRANSITIONS = {
    ("C-SELFTEST", "pass"): "C-SILENT1",
    ("C-SELFTEST", "fail"): "C-UNIT-FAIL",
    ("C-UNIT-FAIL", "c:selftest"): "C-SELFTEST",
    ("C-SILENT1", "tones_req"): "C-INIT/TRAIN",
    ("C-SILENT1", "c:activate"): "C-INIT/TRAIN",
    ("C-SILENT1", "c:idle_ignore"): "C-IDLE",
    ("C-SILENT1", "c:selftest"): "C-SELFTEST",
    ("C-IDLE", "c:idle_monitor"): "C-SILENT1",
    ("C-IDLE", "c:activate"): "C-INIT/TRAIN",
    ("C-IDLE", "c:selftest"): "C-SELFTEST",
    ("C-INIT/TRAIN", "success"): "C-SHOWTIME",
    ("C-INIT/TRAIN", "c:idle_ignore"): "C-IDLE",
    ("C-SHOWTIME", "persistent_los"): "C-SILENT1",
    ("C-SHOWTIME", "persistent_lof"): "C-SILENT1",
    ("C-SHOWTIME", "lof_rs"): "C-RESYNC",
    ("C-SHOWTIME", "high_ber"): "C-RETRAIN",
    ("C-SHOWTIME", "c:reconfig2"): "C-RETRAIN",
    ("C-SHOWTIME", "c:idle_ignore"): "C-IDLE",
    ("C-SHOWTIME", "c:idle_monitor"): "C-SILENT1",
    ("C-RESYNC", "success"): "C-SHOWTIME",
    ("C-RESYNC", "persistent_los"): "C-SILENT1",
    ("C-RESYNC", "persistent_lof"): "C-SILENT1",
    ("C-RETRAIN", "success"): "C-SHOWTIME",
    ("C-RETRAIN", "persistent_los"): "C-SILENT1",
    ("C-RETRAIN", "persistent_lof"): "C-SILENT1",
}

R_TRANSITIONS = {
    ("R-SELFTEST", "pass"): "R-SILENT0",
    ("R-SELFTEST", "pass_idle_ignore"): "R-IDLE",    # Under external control.
    ("R-SELFTEST", "fail"): "R-UNIT-FAIL",           # No exit but a power cycle.
    ("R-SILENT0", "r:activate"): "R-INIT/TRAIN",
    ("R-SILENT0", "r:idle_ignore"): "R-IDLE",
    ("R-SILENT0", "eoc:selftest"): "R-SELFTEST",
    ("R-IDLE", "r:activate"): "R-INIT/TRAIN",
    ("R-INIT/TRAIN", "success"): "R-SHOWTIME",
    ("R-INIT/TRAIN", "timeout"): "R-SILENT0",
    ("R-INIT/TRAIN", "fail"): "R-SILENT0",
    ("R-INIT/TRAIN", "c:silent"): "R-SILENT0",       # G.994.1 silent bit from the ATU-C.
    ("R-INIT/TRAIN", "r:idle_ignore"): "R-IDLE",
    ("R-SHOWTIME", "persistent_los"): "R-SILENT0",
    ("R-SHOWTIME", "persistent_lof"): "R-SILENT0",
    ("R-SHOWTIME", "lof_rs"): "R-RESYNC",
    ("R-SHOWTIME", "high_ber"): "R-RETRAIN",
    ("R-SHOWTIME", "r:reconfig2"): "R-RETRAIN",
    ("R-SHOWTIME", "eoc:selftest"): "R-SELFTEST",
    ("R-RESYNC", "success"): "R-SHOWTIME",
    ("R-RESYNC", "persistent_los"): "R-SILENT0",
    ("R-RESYNC", "persistent_lof"): "R-SILENT0",
    ("R-RETRAIN", "success"): "R-SHOWTIME",
    ("R-RETRAIN", "persistent_los"): "R-SILENT0",
    ("R-RETRAIN", "persistent_lof"): "R-SILENT0",
    ("R-RETRAIN", "timeout"): "R-SILENT0",
}

OPTIONAL = {"C-RESYNC", "C-RETRAIN", "R-RESYNC", "R-RETRAIN"}


class Atu:
    """One ATU's Annex D state.

    `resync` and `retrain` enable the optional states; without them their
    events are ignored and SHOWTIME waits for persistent LOS or LOF.
    Events with no transition from the current state are ignored, as an
    ATU-C in C-IDLE ignores R-TONES-REQ. `history` lists (event, state).
    """

    def __init__(self, side, *, automatic=True, train_tries=TRAIN_TRIES,
                 resync=False, retrain=False):
        self.side = side
        self.table = C_TRANSITIONS if side == "C" else R_TRANSITIONS
        self.state = f"{side}-SELFTEST"
        self.automatic = automatic          # ATU-R: training on its own after self test.
        self.train_tries = train_tries
        self.tries_left = 0
        self.optional = {f"{side}-RESYNC"} if resync else set()
        if retrain:
            self.optional.add(f"{side}-RETRAIN")
        self.history = []

    def event(self, name):
        if self.side == "R" and self.state == "R-SELFTEST" and name == "pass" and not self.automatic:
            name = "pass_idle_ignore"
        target = self.table.get((self.state, name))
        if target in OPTIONAL and target not in self.optional:
            target = None
        if target is None and self.state.endswith("INIT/TRAIN") and name == "timeout":
            target = self._retry()
        if target is None:
            self.history.append((name, None))
            return self.state
        if target.endswith("INIT/TRAIN") and not self.state.endswith("INIT/TRAIN"):
            self.tries_left = self.train_tries          # Initialize Train_Try_Counter.
        self.state = target
        self.history.append((name, target))
        return target

    def _retry(self):
        """Table D.1: while (--Train_Try_Counter >= 0) transmit C-TONES again;
        once the tries run out, C-SILENT1."""
        self.tries_left -= 1
        if self.side == "C":
            return "C-INIT/TRAIN" if self.tries_left > 0 else "C-SILENT1"
        return "R-SILENT0"

    @property
    def transmitting(self):
        """Table D.1/D.2: quiet in self test, unit fail, idle and silent states."""
        quiet = ("SELFTEST", "UNIT-FAIL", "IDLE", "SILENT1", "SILENT0")
        return not self.state.endswith(quiet)


def high_ber(crc_errors, superframes, threshold=0.5):
    """D.2.4: high BER by thresholding CRC-8 anomalies over a period. The
    bench threshold is CRC anomalies per superframe across both buffers."""
    return superframes > 0 and crc_errors / superframes >= threshold
