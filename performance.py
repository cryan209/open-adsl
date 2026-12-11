"""Failures and performance monitoring (G.992.1 §9.4, by reference G.997.1).

G.992.1 §9.4 hands failures and performance parameters to G.997.1. This
module implements the parts that apply to a G.992.1 line, from the
primitives of G.992.1 §9.3 reported once per received superframe:

- Line failures (G.997.1 7.1.1): LOS, LOF, LPR and far-end LOS-FE, LOF-FE,
  LPR-FE, declared after 2.5 s and cleared after 10 s.
- ATM data path failures (7.1.4): NCD, LCD and far-end NCD-FE, LCD-FE.
- Line counters (7.2.1): FECS-L, ES-L, SES-L, LOSS-L, UAS-L and the far-end
  -LFE set. Channel counters (7.2.2): CV-C, FEC-C, CV-CFE, FEC-CFE per
  buffer. ATM counters (7.2.4): HEC-P, CD-P, CU-P, IBE-P.
- Inhibition (7.2.7.13): ES, SES and LOSS stop during unavailable time,
  applied retroactively to its onset. Channel and ATM counts stop during
  SES and unavailable seconds.

STM data path failures and counters are for further study in G.997.1
(7.1.3, 7.2.3) and G.992.1 (9.3.2), so there are none here.
"""
from dataclasses import dataclass, field

SUPERFRAME_MS = 17          # 69 symbols at 4000 x 69/68 symbols per second.
SUPERFRAME_S = SUPERFRAME_MS / 1000
DECLARE_S = 2.5
CLEAR_S = 10.0
SES_CRC = 18                # CRC-8 anomalies in one second that make it severe.
UNAVAILABLE_RUN = 10        # Contiguous SES (or non-SES) seconds that change availability.


class Failure:
    """Declared after 2.5 s of a contiguous condition, cleared after 10 s without it."""

    def __init__(self):
        self.active = False
        self.count = 0              # Failure count: declarations so far.
        self.present_s = 0.0
        self.absent_s = 0.0
        self.persist_s = 0.0        # Active with the condition still present (Annex D).

    def update(self, condition, dt, declare=None, clear=None):
        if condition:
            self.present_s += dt
            self.absent_s = 0.0
        else:
            self.absent_s += dt
            self.present_s = 0.0
        if not self.active and (self.present_s >= DECLARE_S - 1e-9 or declare):
            self.active = True
            self.count += 1
        elif self.active and (self.absent_s >= CLEAR_S - 1e-9 or clear):
            self.active = False
            self.present_s = 0.0
        elif self.active and condition:
            self.persist_s += dt
        if not (self.active and condition):
            self.persist_s = 0.0


@dataclass
class Second:
    """Primitives accumulated over one 1 s interval."""
    crc: int = 0
    fec: int = 0
    febe: int = 0
    ffec: int = 0
    los: bool = False
    sef: bool = False
    lpr: bool = False
    los_fe: bool = False
    rdi: bool = False
    lpr_fe: bool = False
    channel: dict = field(default_factory=dict)     # Per-buffer CV/FEC counts.
    atm: dict = field(default_factory=dict)         # HEC-P, CD-P, CU-P, IBE-P.

    @property
    def es(self):
        return bool(self.crc or self.los or self.sef or self.lpr)

    @property
    def ses(self):
        return self.crc >= SES_CRC or self.los or self.sef or self.lpr

    @property
    def es_fe(self):
        return bool(self.febe or self.los_fe or self.rdi or self.lpr_fe)

    @property
    def ses_fe(self):
        return self.febe >= SES_CRC or self.los_fe or self.rdi or self.lpr_fe


class _Availability:
    """UAS state machine of G.997.1 7.2.1.1.5 for one end.

    Each closed second brings the counter increments it would make. Seconds
    whose fate depends on what follows (a run of SES that may become
    unavailable time, or a run of clear seconds that may end it) wait in
    `run`; they are committed or dropped when the run decides, which makes
    the inhibition of 7.2.7.13 retroactive.
    """

    def __init__(self, uas):
        self.uas = uas              # Counter name: UAS-L or UAS-LFE.
        self.unavailable = False
        self.run = []
        self.counts = {uas: 0}

    def _commit(self, seconds):
        for increments in seconds:
            for key, value in increments.items():
                self.counts[key] = self.counts.get(key, 0) + value

    def close(self, increments, ses):
        if not self.unavailable:
            if ses:
                self.run.append(increments)
                if len(self.run) == UNAVAILABLE_RUN:
                    self.unavailable = True             # These 10 SES are unavailable.
                    self.counts[self.uas] += UNAVAILABLE_RUN
                    self.run = []
            else:
                self._commit(self.run + [increments])
                self.run = []
        else:
            self.counts[self.uas] += 1
            if ses:
                self.run = []
            else:
                self.run.append(increments)
                if len(self.run) == UNAVAILABLE_RUN:
                    self.unavailable = False            # These 10 s are available after all.
                    self.counts[self.uas] -= UNAVAILABLE_RUN
                    self._commit(self.run)
                    self.run = []

    def provisional(self):
        """Counts as if pending seconds kept the current state."""
        out = dict(self.counts)
        if not self.unavailable:
            for increments in self.run:
                for key, value in increments.items():
                    out[key] = out.get(key, 0) + value
        return out


class Monitor:
    """One ATU's near-end and far-end failures and performance counters."""

    def __init__(self, atm=True):
        self.atm = atm
        self._elapsed_ms = 0
        self.second = Second()
        self.seconds = 0
        self.near = _Availability("UAS-L")
        self.far = _Availability("UAS-LFE")
        self.failures = {name: Failure() for name in (
            "LOS", "LOF", "LPR", "LOS-FE", "LOF-FE", "LPR-FE")}
        if atm:
            for name in ("NCD", "LCD", "NCD-FE", "LCD-FE"):
                self.failures[name] = Failure()
        self._lpr_fe_seen = False
        self.stopped = False

    def persistent(self):
        """G.992.1 D.2.2/D.2.3: 2.5 s of LOS (LOF) failure with the LOS (SEF)
        defect still present. Returns "LOS", "LOF" or None."""
        for name in ("LOS", "LOF"):
            if self.failures[name].persist_s >= DECLARE_S - 1e-9:
                return name
        return None

    def stop_showtime(self):
        """The receiver stops processing SHOWTIME symbols to re-initialize
        (7.2.1.1.5, 7.2.1.2.5): the line is unavailable from the start of
        any contiguous SES run, near-end and far-end alike."""
        if self.stopped:
            return
        if self._elapsed_ms > self.seconds * 1000:
            self._close()
        for end in (self.near, self.far):
            if not end.unavailable and end.run:
                end.counts[end.uas] += len(end.run)
                end.run = []
            end.unavailable = True
        self.stopped = True

    def superframe(self, *, crc=0, fec=0, los=False, sef=False, lpr=False,
                   febe=0, ffec=0, los_fe=False, rdi=False, lpr_fe=False,
                   ncd=False, lcd=False, ncd_fe=False, lcd_fe=False,
                   channel=None, atm=None):
        """Primitives of one received superframe (17 ms)."""
        if self.stopped:
            return
        s = self.second
        s.crc += crc
        s.fec += fec
        s.febe += febe
        s.ffec += ffec
        s.los |= los
        s.sef |= sef
        s.lpr |= lpr
        s.los_fe |= los_fe
        s.rdi |= rdi
        s.lpr_fe |= lpr_fe
        for key, value in (channel or {}).items():
            s.channel[key] = s.channel.get(key, 0) + value
        for key, value in (atm or {}).items():
            s.atm[key] = s.atm.get(key, 0) + value
        self._failures(los, sef, lpr, los_fe, rdi, lpr_fe, ncd, lcd, ncd_fe, lcd_fe)
        self._elapsed_ms += SUPERFRAME_MS
        if self._elapsed_ms >= (self.seconds + 1) * 1000:
            self._close()

    def _failures(self, los, sef, lpr, los_fe, rdi, lpr_fe, ncd, lcd, ncd_fe, lcd_fe):
        f, dt = self.failures, SUPERFRAME_S
        # LOS: 2.5 s of LOS, or LOS present when LOF's criteria are met.
        f["LOS"].update(los, dt, declare=los and f["LOF"].present_s + dt >= DECLARE_S)
        # LOF: 2.5 s of SEF, except under LOS; cleared when LOS is declared.
        f["LOF"].update(sef and not (los or f["LOS"].active), dt, clear=f["LOS"].active)
        f["LPR"].update(lpr, dt)
        f["LOS-FE"].update(los_fe, dt,
                           declare=los_fe and f["LOF-FE"].present_s + dt >= DECLARE_S)
        f["LOF-FE"].update(rdi and not (los_fe or f["LOS-FE"].active), dt,
                           clear=f["LOS-FE"].active)
        # LPR-FE: an LPR-FE primitive, then 2.5 s of near-end LOS.
        self._lpr_fe_seen |= lpr_fe
        f["LPR-FE"].update(self._lpr_fe_seen and los, dt)
        if not los and not f["LPR-FE"].active:
            self._lpr_fe_seen = self._lpr_fe_seen and lpr_fe
        if self.atm:
            f["NCD"].update(ncd, dt)
            f["LCD"].update(lcd, dt)
            f["NCD-FE"].update(ncd_fe, dt)
            f["LCD-FE"].update(lcd_fe, dt)

    def _close(self):
        s = self.second
        near = {"ES-L": int(s.es), "SES-L": int(s.ses), "LOSS-L": int(s.los)}
        far = {"ES-LFE": int(s.es_fe), "SES-LFE": int(s.ses_fe), "LOSS-LFE": int(s.los_fe)}
        # All other counts are also inhibited during SES (7.2.7.13).
        if not s.ses:
            near["FECS-L"] = int(s.fec > 0)
            near.update({k: v for k, v in s.channel.items() if not k.endswith("FE")})
            near.update(s.atm)
        if not s.ses_fe:
            far["FECS-LFE"] = int(s.ffec > 0)
            far.update({k: v for k, v in s.channel.items() if k.endswith("FE")})
        self.near.close(near, s.ses)
        self.far.close(far, s.ses_fe)
        self.seconds += 1
        self.second = Second()

    def report(self):
        """Counters over the closed seconds, plus the open second as if it
        closed now (the current interval as a management read sees it)."""
        saved = self.second, self.seconds, _copy(self.near), _copy(self.far)
        if self._elapsed_ms > self.seconds * 1000 and not self.stopped:
            self._close()
        counts = {**self.near.provisional(), **self.far.provisional()}
        self.second, self.seconds, self.near, self.far = saved
        line = ("FECS-L", "ES-L", "SES-L", "LOSS-L", "UAS-L",
                "FECS-LFE", "ES-LFE", "SES-LFE", "LOSS-LFE", "UAS-LFE")
        out = {"seconds": self._elapsed_ms / 1000}
        out.update({k: counts.get(k, 0) for k in line})
        out["channel"] = {k: v for k, v in counts.items() if k.startswith(("CV-", "FEC-"))}
        if self.atm:
            out["atm"] = {k: counts.get(k, 0) for k in ("HEC-P", "CD-P", "CU-P", "IBE-P")}
        out["failures"] = {k: v.active for k, v in self.failures.items()}
        out["failure_counts"] = {k: v.count for k, v in self.failures.items()}
        return out


def _copy(availability):
    out = _Availability(availability.uas)
    out.unavailable = availability.unavailable
    out.run = [dict(r) for r in availability.run]
    out.counts = dict(availability.counts)
    return out
