"""SHOWTIME maintenance state of one ATU (G.992.1 §§9.2-9.3, 11.2).

One Maintenance object belongs to one modem. Its transmitter asks it for
overhead content (it is the Framer's overhead source) and its receiver
feeds it what arrives: the received overhead bytes, cell delineation and
per-tone decision errors. Nothing here reads the far modem's state; all
coordination crosses the line in indicator bits, EOC and AOC.
"""
from collections import deque
import math

import atm
import bitloading
import gdmt_data
import clear_eoc
import oam
import performance
import rs
import trellis

FRAMES = gdmt_data.FRAMES
LOS_WINDOW = 6          # Superframes in 0.1 s (6 x 69 symbols ~ 0.1035 s).
LOS_DROP = 0.25         # 6 dB below the reference power.
SEF_SCORE = 0.5         # Sync symbol correlation below this does not match.
SWAP_TRIGGER_DB = 3.0   # Request a bit swap when a tone falls this far below target.
SWAP_TIMEOUT = 29       # Superframes in 500 ms (11.2.6).
SWAP_RETRIES = 2        # Vendor policy (11.2.6). Retrain if the ACK never arrives.
SWAP_DELAY = 48         # Acknowledged counter: at least 47 ahead (11.2.5).
TEST_WINDOW = 58        # Superframes in 1 s, the ATN averaging period (9.5.1).
NTR_CYCLES = 69 * 544   # 2.208 MHz cycles per superframe (17 ms).
LPR_HOLD = math.ceil(500 / performance.SUPERFRAME_MS)  # Far-end LPR termination (9.3.4.2).


class Maintenance(gdmt_data.Overhead):
    def __init__(self, side, *, eoc_script=(), registers=None, target_margin=6.0,
                 gap_db=bitloading.GAP_DB, coded=False, tx_max=15, rx_max=15, swap=True,
                 attenuation=0.0, stm=False, ntr_ppm=None, ntr=False, clear_eoc_frames=None):
        self.side = side
        # G.997.1 OAM over the clear EOC, when both ends set EOC-Clear in G.hs.
        self.clear_eoc = (clear_eoc.Link(clear_eoc_frames)
                          if clear_eoc_frames is not None else None)
        self._autonomous_seen = 0
        if side == "C":
            self.eoc_endpoint = oam.EocMaster(eoc_script)
        else:
            self.eoc_endpoint = oam.EocSlave(registers or {})
        self.aoc_tx, self.aoc_rx = oam.AocTransmitter(), oam.AocReceiver()
        self.target_margin, self.gap_db, self.coded = target_margin, gap_db, coded
        self.tx_max, self.rx_max = tx_max, rx_max     # Nmax of each direction.
        self.swap = swap
        self.trained_attenuation = attenuation    # ATN measured in initialization.
        self.stm = stm              # STM: no cell delineation, NCD/HEC bits stay 1.
        self.ntr_ppm = ntr_ppm      # ATU-C: NTR offset from the LTR it transports.
        self._ntr_phase = 0         # ATU-C: whole 2.208 MHz cycles of NTR phase so far.
        self.ntr_values = []        # ATU-R: received ntr3-ntr0 values, one per superframe.
        self.ntr = ntr              # ATU-R: C-MSG1 says ib23-ib20 carry the NTR.
        self.monitor = performance.Monitor(atm=not stm)
        self._pm = self._pm_fresh()
        self._far_now = None       # None when there is no valid indicator word.
        self._far_line_defects = set()
        self._far_ncd = {"i": {"fncd": True, "zeros": 0, "ones": 0},
                         "f": {"fncd": True, "zeros": 0, "ones": 0}}
        self._cell_totals = (0, 0, 0, 0)
        self._lpr = self._lpr_fe = False
        self._lpr_quiet = 0
        self._lpr_indications_seen = 0
        self.test = {}                            # Near-end ATN and SNR margin (9.5.1).
        self._gain = deque(maxlen=TEST_WINDOW)    # Received / nominal data power.
        self._rx_power = self._nominal_power = 0.0
        self.near = {}                  # Counts of near-end anomalies and defects.
        self.far = {}                   # Counts of far-end indicators seen active.
        self.on_indicators = None
        self.runtime_indicators = None
        self.runtime_eoc = None
        self.reported = {}              # Conditions the next indicator bits carry.
        self.defects = {"los": False, "sef": False, "lcd_i": False, "lcd_f": False}
        self.tx_superframe = self.rx_superframe = 0
        self.tx_table = self.rx_table = None
        self.tx_switch = self.rx_switch = None
        self.swap_retries = 0
        self.retrain_reason = None
        self.request = None             # (fields, new table, sent at rx superframe)
        self.swaps = []                 # Log of (role, event, superframe, detail).
        self.margins = {}
        self.events = []
        self._mse = {}
        self._symbols = 0
        self._power = deque(maxlen=LOS_WINDOW)
        self._power_sum = 0.0
        self._power_symbols = 0
        self._reference = None
        self._los_history = []
        self._sync_misses = self._sync_hits = 0
        self._eoc_half = None
        self._ib = [None, None, None]
        self._ib_damaged = False
        self._buffers = {}
        self.corrupt_notified = False
        if side == "R":
            self.eoc_endpoint.on_update = self._update_registers
            self.eoc_endpoint.on_self_test = self.self_test

    def _update_registers(self, registers):
        """REQTPU: load the current near-end test parameters (9.2.4, 9.5.2).

        The bench updates at once, well inside the 10 s the spec allows.
        ATN is unsigned 0.5 dB steps (0-127), SNR margin signed 0.5 dB.
        """
        if "attenuation" in self.test:
            registers[6] = bytearray([max(0, min(127, round(2 * self.test["attenuation"])))])
        if "margin" in self.test:
            registers[7] = bytearray([max(-128, min(127, round(2 * self.test["margin"]))) & 0xFF])

    @staticmethod
    def self_test():
        """SLFTST: bench self test of the data path blocks (register 3).

        Register 3 is vendor discretionary (Table 9-3). The bench writes one
        byte: 0x00 when every check passes, otherwise bit 0 RS, bit 1 CRC,
        bit 2 scrambler, bit 3 trellis for each check that failed.
        """
        failed = 0
        message = bytes(range(1, 40))
        word = bytearray(message + rs.encode(message, 8))
        word[3] ^= 0xA5
        word[20] ^= 0x0F
        try:
            failed |= (rs.decode(bytes(word), 8)[0] != message) << 0
        except rs.DecodeFailure:
            failed |= 1
        failed |= (gdmt_data.crc8(b"\x00" * 4) != 0 or gdmt_data.crc8(message) == 0) << 1
        tx, rx = gdmt_data.Scrambler(), gdmt_data.Scrambler(descramble=True)
        failed |= (rx(tx(message)) != message) << 2
        bits = [0] * 6 + [2, 4, 6, 8] * 8 + [5]          # 144 data bits after trellis.
        table = tuple(bitloading.Entry(b, 512) for b in bits)
        data = trellis.data_bits({k: b for k, b in enumerate(bits, 1)})
        frame = bytes((i * 37) & 0xFF for i in range(data // 8))
        failed |= (trellis.decode(trellis.encode(frame, table), table)[:len(frame)]
                   != frame) << 3
        return bytes([failed])

    # Transmitter side (gdmt_data.Overhead) -----------------------------------
    @property
    def corrupt_crc(self):
        if self.side == "R":
            if self.runtime_indicators is not None:
                return self.runtime_indicators.corrupt_crc
            return "REQCOR" in self.eoc_endpoint.latched
        return self.corrupt_notified

    def indicators(self):
        status = dict(self.reported)
        if self.runtime_indicators:
            status.pop("crc_i", None)
            status.pop("crc_f", None)
        if self.stm:
            for key in ("ncd_i", "ncd_f", "hec_i", "hec_f"):
                status.pop(key, None)
        out = list(oam.indicator_bytes(status))
        if self.runtime_indicators:
            self.runtime_indicators.transmit(out)
        if self.side == "C" and self.ntr_ppm is not None:
            out[2] = out[2] & 0x0F | (self._ntr_value() & 0xF) << 4
        return tuple(out)

    def _ntr_value(self):
        """Change of NTR phase offset this superframe in clock cycles (7.3.2).

        Positive when the LTR (sampling clock / 276) is above the NTR. The
        offset is counted in whole cycles, so the fractions carry forward.
        """
        superframes = self.tx_superframe + 1
        phase = math.floor(-self.ntr_ppm * 1e-6 * NTR_CYCLES * superframes)
        value, self._ntr_phase = phase - self._ntr_phase, phase
        return max(-8, min(7, value))

    def aoc_idle(self):
        return not self.aoc_tx.stream

    def eoc(self):
        if self.runtime_eoc and not self.eoc_endpoint.gasps:
            pair = self.runtime_eoc.modem.transmit_eoc()
            if pair is not None:
                return pair
        link = self.clear_eoc
        if link is not None and not self.eoc_endpoint.autonomous_tx:
            byte = link.take()
            if byte is not None:
                self.eoc_endpoint.autonomous_tx.append(byte)
        message = self.eoc_endpoint.next()
        if self.side == "C" and message is not None and message.opcode and message.protocol:
            if message.info == oam.NOTCOR:
                self.corrupt_notified = True
            elif message.info in (oam.NOTEND, oam.RTN):
                self.corrupt_notified = False
        return message.to_bytes() if message else None

    def aoc(self):
        return self.aoc_tx.next()

    def start_transmit(self, table):
        self.tx_table = table

    def tx_superframe_start(self):
        """Apply an acknowledged bit swap at frame 0 of superframe n + 1."""
        if self.tx_switch and self.tx_superframe % 256 == (self.tx_switch[0] + 1) % 256:
            self.tx_table = self.tx_switch[1]
            self.swaps.append(("transmitter", "applied", self.tx_superframe, None))
            self.tx_switch = None
        return self.tx_table

    def tx_superframe_done(self):
        self.tx_superframe += 1

    def lose_power(self):
        """Raise the ATU-R's local LPR primitive and queue its dying gasp."""
        self._lpr = True
        self.eoc_endpoint.dying_gasp()

    # Receiver side --------------------------------------------------------------
    def start_receive(self, config, table):
        self.config = config
        self.rx_table = table
        self.cells = {}
        for name in ("fast", "interleaved"):
            buffer = getattr(config, name)
            streams = [i for i, n in enumerate(buffer.bearers) if n]
            for i in streams:
                self.cells[name, i] = atm.Delineator(bit_hunt=self.side == "C" and config.mode == 0)
            if buffer.k and buffer.overhead:
                self._buffers[name] = {"fec": False, "hec": 0, "ocd": False,
                                       "synced": False, "lcd_run": 0, "clear_run": 0}

    def rx_superframe_start(self):
        if self.rx_switch and self.rx_superframe % 256 == (self.rx_switch[0] + 1) % 256:
            self.rx_table = self.rx_switch[1]
            self.swaps.append(("receiver", "applied", self.rx_superframe, None))
            self.rx_switch = None
            self.request = None
        return self.rx_table

    def observe_symbol(self, points, decided, pilot=None):
        """Decision errors per tone and received power for LOS (9.3.1.3).

        The data tones' received power against that of the decided points
        tracks any change in loop loss since training, for ATN (9.5.1).
        """
        for k, z in decided.items():
            if k == pilot:
                continue
            y = points[k]
            e = y - z
            self._mse[k] = self._mse.get(k, 0.0) + (e.real * e.real + e.imag * e.imag)
            self._rx_power += y.real * y.real + y.imag * y.imag
            self._nominal_power += z.real * z.real + z.imag * z.imag
        self._symbols += 1
        self.observe_power(points, decided, pilot)

    def observe_power(self, points, loaded, pilot=None):
        """Received power for LOS (9.3.1.3): the pilot downstream, the mean
        over loaded tones upstream. Alone, for symbols that are not decoded."""
        if pilot is not None:
            power = abs(points[pilot]) ** 2
        else:
            power = sum(abs(points[k]) ** 2 for k in loaded) / max(1, len(loaded))
        self._power_sum += power
        self._power_symbols += 1

    def sync_symbol(self, score):
        """End of a received superframe: SEF, LOS, margins and bit swap."""
        # SEF: two consecutive sync symbols that do (not) correlate (9.3.1.3).
        # C.6.1: NEXT syncs advance superframe time without a correlation
        # observation. Keep the FEXT streak intact across these slots.
        if score is None:
            pass
        elif score < SEF_SCORE:
            self._sync_misses, self._sync_hits = self._sync_misses + 1, 0
        else:
            self._sync_hits, self._sync_misses = self._sync_hits + 1, 0
        if self._sync_misses >= 2:
            self.defects["sef"] = True
        elif self._sync_hits >= 2:
            self.defects["sef"] = False
        # LOS: 0.1 s average against the first 0.1 s of SHOWTIME, less 6 dB.
        self._power.append(self._power_sum / max(1, self._power_symbols))
        self._power_sum, self._power_symbols = 0.0, 0
        if self._reference is None and len(self._power) == LOS_WINDOW:
            self._reference = sum(self._power) / LOS_WINDOW
        if self._reference is not None:
            average = sum(self._power) / len(self._power)
            self.defects["los"] = average < LOS_DROP * self._reference
        for name in ("los", "sef"):
            if self.defects[name]:
                self._count(self.near, name)
        self.reported["los"] = self.defects["los"]
        self.reported["sef"] = self.defects["sef"]

        if self._symbols:
            mse = {k: v / self._symbols for k, v in self._mse.items()}
            self.margins = oam.tone_margins(mse, self.rx_table, self.gap_db)
        if self._nominal_power and self._rx_power and not self.defects["los"]:
            self._gain.append(self._rx_power / self._nominal_power)
            gain = sum(self._gain) / len(self._gain)
            self.test["attenuation"] = self.trained_attenuation - 10 * math.log10(gain)
        if self.margins:
            # The tone margins' mean in dB; every loaded tone shares the target BER.
            self.test["margin"] = sum(self.margins.values()) / len(self.margins)
        self._mse, self._symbols = {}, 0
        self._rx_power = self._nominal_power = 0.0
        if self.swap and not (self.defects["los"] or self.defects["sef"]):
            self._maybe_request()
        self._monitor_superframe()
        self.rx_superframe += 1

    @staticmethod
    def _pm_fresh():
        return {"crc": 0, "fec": 0, "ncd": False, "channel": {}}

    def _far_cell_defects(self, far):
        """FNCD, FOCD and FLCD from the NCD indicators (9.3.3.2, 9.3.3.4)."""
        out = {}
        for x in ("i", "f"):
            st = self._far_ncd[x]
            if far is None:
                out[x] = (st["fncd"], st["zeros"] > 0 and not st["fncd"],
                          self.defects.get(f"flcd_{x}", False))
                continue
            zero = f"ncd_{x}" in far
            if zero:
                st["zeros"], st["ones"] = st["zeros"] + 1, 0
            else:
                st["ones"], st["zeros"] = st["ones"] + 1, 0
                st["fncd"] = False          # FNCD ends at the first NCD coded 1.
            focd = zero and not st["fncd"]
            flcd = self.defects.get(f"flcd_{x}", False)
            if focd and st["zeros"] >= 4 and "rdi" not in far:
                flcd = True
            elif st["ones"] >= 4:
                flcd = False
            self.defects[f"flcd_{x}"] = flcd
            out[x] = (st["fncd"] and zero, focd, flcd)
        return out

    def _monitor_superframe(self):
        """Hand this superframe's primitives to the G.997.1 monitor."""
        indicators, pm = self._far_now, self._pm
        self._far_now = None
        far = indicators or set()
        if indicators is not None:
            self._far_line_defects = far & {"los", "rdi"}
        cells = {}
        if not self.stm and self.cells:
            totals = (sum(d.hec_errors for d in self.cells.values()),
                      sum(d.delineated for d in self.cells.values()),
                      sum(d.user_cells for d in self.cells.values()),
                      sum(d.idle_bit_errors for d in self.cells.values()))
            cells = {k: b - a for k, a, b in zip(("HEC-P", "CD-P", "CU-P", "IBE-P"),
                                                  self._cell_totals, totals)}
            self._cell_totals = totals
        # Far-end LPR (9.3.4.2): ends after 0.5 s with no LPR indicator and no near LOS.
        if self.side == "C":
            indications = self.eoc_endpoint.lpr_indications
            if indications > self._lpr_indications_seen:
                self._lpr_fe, self._lpr_quiet = True, 0
            elif self._lpr_fe:
                self._lpr_quiet = 0 if self.defects["los"] else self._lpr_quiet + 1
                if self._lpr_quiet >= LPR_HOLD:
                    self._lpr_fe = False
            self._lpr_indications_seen = indications
        channel = dict(pm["channel"])
        for x in ("I", "F"):
            if f"febe_{x.lower()}" in far:
                channel[f"CV-{x}FE"] = channel.get(f"CV-{x}FE", 0) + 1
            if f"fecc_{x.lower()}" in far:
                channel[f"FEC-{x}FE"] = channel.get(f"FEC-{x}FE", 0) + 1
        cell_far = self._far_cell_defects(indicators) if not self.stm else {}
        self.monitor.superframe(
            crc=pm["crc"], fec=pm["fec"], los=self.defects["los"], sef=self.defects["sef"],
            lpr=self._lpr,
            febe=sum(f"febe_{x}" in far for x in "if"),
            ffec=sum(f"fecc_{x}" in far for x in "if"),
            los_fe="los" in self._far_line_defects, rdi="rdi" in self._far_line_defects,
            lpr_fe=self._lpr_fe,
            ncd=pm["ncd"], lcd=self.defects["lcd_i"] or self.defects["lcd_f"],
            ncd_fe=any(v[0] for v in cell_far.values()),
            lcd_fe=any(v[2] for v in cell_far.values()),
            channel=channel, atm=cells)
        self._pm = self._pm_fresh()

    def receive_report(self, report):
        """One decoded mux frame of one buffer: cells, overhead, anomalies."""
        name = report.buffer
        buffer = getattr(self.config, name)
        offset = 0
        state = self._buffers.get(name)
        position = report.frame % FRAMES
        if position == 0 and report.frame and state is not None:
            self._close_buffer(name, state, report.crc_error)
        role, lex_role = gdmt_data.roles(self.config, name, position)
        if report.erased:
            for (buffer_name, _), delineator in self.cells.items():
                if buffer_name == name:
                    delineator.lose_alignment()
            if state is not None:
                state["ocd"] |= state["synced"]
            self._ib = [None, None, None]
            self._ib_damaged = role != "ib2"
            self._eoc_half = None
            self.aoc_rx.current.clear()
            self.aoc_rx.recent.clear()
            return
        for i, count in enumerate(buffer.bearers if not self.stm else ()):
            if count:
                d = self.cells[name, i]
                before = d.hec_errors
                was_sync = d.state == "SYNC"
                d.push(report.bearer[offset:offset + count])
                if state is not None:
                    state["hec"] += d.hec_errors - before
                    if d.state == "SYNC":
                        state["synced"] = True
                    elif was_sync or state["synced"]:
                        state["ocd"] = True
            offset += count
        if state is not None and report.corrected_codewords:
            state["fec"] = True
            self._pm["fec"] += report.corrected_codewords
            channel = self._pm["channel"]
            key = "FEC-I" if name == "interleaved" else "FEC-F"
            channel[key] = channel.get(key, 0) + report.corrected_codewords
        if report.uncorrectable:
            self._ib_damaged = True
            if role == "eoc1":
                self._eoc_half = None       # Do not act on a damaged EOC message.
            if role and role.startswith(("eoc", "ib")):
                role = None if role != "ib2" else role
        self._overhead(role, report.sync)
        if lex_role == "aoc" and not (role == "sync" and report.sync is not None
                                      and not report.sync & 1):
            self._aoc(report.lex)       # sc0 = 1: the LEX byte carries AOC (Table 7-4).

    # Internals ----------------------------------------------------------------
    @staticmethod
    def _count(table, key):
        table[key] = table.get(key, 0) + 1

    def _close_buffer(self, name, state, crc_error):
        x = "i" if name == "interleaved" else "f"
        ncd = (state["ocd"] or self.defects[f"lcd_{x}"]
               or not all(d.state == "SYNC" for (b, _), d in self.cells.items() if b == name))
        pm = self._pm
        pm["crc"] += bool(crc_error)
        X = x.upper()
        pm["channel"][f"CV-{X}"] = pm["channel"].get(f"CV-{X}", 0) + bool(crc_error)
        pm["ncd"] |= any(b == name for b, _ in self.cells) and not state["synced"]
        status = {f"fec_{x}": state["fec"], f"crc_{x}": bool(crc_error)}
        if not self.stm:                # NCD and HEC are ATM only (Table 7-2).
            status.update({f"hec_{x}": state["hec"] > 0, f"ncd_{x}": ncd})
        for key, present in status.items():
            if present:
                self._count(self.near, key)
        self.reported.update(status)
        # LCD: OCD in each of 4 consecutive superframes and no SEF (9.3.3.3).
        if state["ocd"] and state["synced"] and not self.defects["sef"]:
            state["lcd_run"], state["clear_run"] = state["lcd_run"] + 1, 0
        else:
            state["clear_run"], state["lcd_run"] = state["clear_run"] + 1, 0
        if state["lcd_run"] >= 4:
            self.defects[f"lcd_{x}"] = True
        elif state["clear_run"] >= 4:
            self.defects[f"lcd_{x}"] = False
        if self.defects[f"lcd_{x}"]:
            self._count(self.near, f"lcd_{x}")
        state.update(fec=False, hec=0, ocd=False)

    def _overhead(self, role, byte):
        if role is None or byte is None:
            return
        if role.startswith("ib"):
            self._ib[int(role[2])] = byte
            if role == "ib2":
                if None not in self._ib and not self._ib_damaged:
                    if self.on_indicators:
                        self.on_indicators(bytes(self._ib))
                    self._far_now = oam.indicators_from(self._ib)
                    for name in self._far_now:
                        self._count(self.far, name)
                    if self.side == "R" and self.ntr:
                        value = self._ib[2] >> 4
                        self.ntr_values.append(value - 16 if value & 8 else value)
                self._ib = [None, None, None]
                self._ib_damaged = False
        elif role == "eoc0":
            self._eoc_half = byte
        elif role == "eoc1" and self._eoc_half is not None:
            if self.runtime_eoc and self._eoc_half & byte & 1:
                self.runtime_eoc.modem.receive_eoc(self._eoc_half, byte)
                self._eoc_half = None
                return
            m = oam.Eoc.from_bytes(self._eoc_half, byte)
            self._eoc_half = None
            if self.side == "C":
                self.eoc_endpoint.slot(m)
            elif m is not None:
                self.eoc_endpoint.receive(m)
        elif role == "aoc":
            self._aoc(byte)

    def _aoc(self, byte):
        message = self.aoc_rx.push(byte)
        if message is None:
            return
        if message[0] == oam.AOC_UTC:
            if self.request and not self.rx_switch:
                self.swaps.append(("receiver", "refused", self.rx_superframe, None))
                self.request = None
        elif message[0] == oam.SWAP and len(message) == 3:
            if self.request and not self.rx_switch:
                self.rx_switch = (message[2], self.request[1])
                self.swaps.append(("receiver", "acknowledged", self.rx_superframe, message[2]))
        else:
            self._respond(oam.swap_fields(message))

    def _respond(self, fields):
        """Transmitter side of a bit swap (11.2.7)."""
        if self.tx_switch:
            # A retry after a lost ACK must keep the original counter.
            if tuple(fields) == self.tx_switch[2]:
                self.aoc_tx.send(oam.swap_ack(self.tx_switch[0]))
                event = "ack_repeated"
            else:
                self.aoc_tx.send(bytes([oam.AOC_UTC]))
                event = "refused"
            self.swaps.append(("transmitter", event, self.tx_superframe, fields))
            return
        table = oam.apply_swap(self.tx_table, fields, bitloading.Entry)
        if not self._valid(self.tx_table, table, self.tx_max):
            self.aoc_tx.send(bytes([oam.AOC_UTC]))
            self.swaps.append(("transmitter", "refused", self.tx_superframe, fields))
            return
        counter = (self.tx_superframe + SWAP_DELAY) % 256
        self.tx_switch = (counter, table, tuple(fields))
        self.aoc_tx.send(oam.swap_ack(counter))
        self.swaps.append(("transmitter", "acknowledged", self.tx_superframe, fields))

    def _data_bits(self, table):
        total = sum(e.bits for e in table)
        loaded = sum(1 for e in table if e.bits)
        return total - (bitloading.trellis_overhead(loaded) if self.coded else 0)

    def _valid(self, old, new, limit):
        if any(e.bits == 1 or e.bits > limit for e in new):
            return False
        if any(e.bits and not 97 <= e.gain <= 681 for e in new):     # 0.19 to 1.33.
            return False
        return self._data_bits(new) == self._data_bits(old)

    def retry_swap(self, message):
        """Retry the original bytes or retrain if the peers may disagree."""
        if self.swap_retries >= SWAP_RETRIES:
            self.retrain_reason = "bit swap acknowledgement timeout"
            self.swaps.append(("receiver", "retrain", self.rx_superframe, None))
            return False
        self.swap_retries += 1
        self.aoc_tx.send(message)
        self.swaps.append(("receiver", "resent", self.rx_superframe, None))
        return True

    def _maybe_request(self):
        """Receiver side of a bit swap (11.2.3, 11.2.6)."""
        if self.rx_switch or self.retrain_reason:
            return
        if self.request:
            if self.rx_superframe - self.request[2] >= SWAP_TIMEOUT:
                if self.retry_swap(self.request[3]):
                    self.request = self.request[:2] + (self.rx_superframe, self.request[3])
                else:
                    self.request = None
            return
        plan = self.plan()
        if plan is None:
            return
        fields, table = plan
        message = oam.swap_request(fields)
        self.aoc_tx.send(message)
        self.swap_retries = 0
        self.request = (fields, table, self.rx_superframe, message)
        self.swaps.append(("receiver", "requested", self.rx_superframe, fields))

    def plan(self):
        """Move bits off the worst tone onto the tones with most margin."""
        if not self.margins:
            return None
        worst = min(self.margins, key=self.margins.get)
        deficit = self.target_margin - self.margins[worst]
        if deficit < SWAP_TRIGGER_DB:
            return None
        b = self.rx_table[worst - 1].bits
        # One request carries six fields: shed at most three bits per swap.
        remove = min(b, 3, max(1, math.ceil(deficit / 3)))
        if b - remove == 1:
            remove = b if b <= 3 else remove - 1
        fields = [(oam.DECREASE, worst)] * remove
        table = oam.apply_swap(self.rx_table, fields, bitloading.Entry)
        need = self._data_bits(self.rx_table) - self._data_bits(table)
        # A tone can take a bit if its margin stays at the link's present floor:
        # the target, or the typical tone margin if the whole line runs below it.
        ordered = sorted(self.margins.values())
        floor = min(self.target_margin, ordered[len(ordered) // 2]) - 0.5
        spare = {k: m - floor for k, m in self.margins.items()
                 if k != worst and 2 <= self.rx_table[k - 1].bits < self.rx_max}
        added = {}
        for _ in range(need):
            if not spare:
                return None
            k = max(spare, key=spare.get)
            if spare[k] < 3:
                return None
            fields.append((oam.INCREASE, k))
            added[k] = added.get(k, 0) + 1
            spare[k] -= 3
            if self.rx_table[k - 1].bits + added[k] >= self.rx_max:
                del spare[k]
        if len(fields) > 6:
            return None
        table = oam.apply_swap(self.rx_table, fields, bitloading.Entry)
        if not self._valid(self.rx_table, table, self.rx_max):
            return None
        return fields, table

    def ntr_estimate(self):
        """ATU-R: NTR offset from the received LTR in ppm, from ntr3-ntr0."""
        if self.side != "R" or not self.ntr_values:
            return None
        return -sum(self.ntr_values) / (len(self.ntr_values) * NTR_CYCLES) * 1e6

    def _clear_eoc_receive(self):
        received = self.eoc_endpoint.autonomous
        if self.clear_eoc is not None and len(received) > self._autonomous_seen:
            self.clear_eoc.received(bytes(received[self._autonomous_seen:]))
            self._autonomous_seen = len(received)

    def swap_counts(self):
        """Group local AOC events by the bearer direction being modified."""
        counts = {"upstream": {}, "downstream": {}}
        for role, event, _, _ in self.swaps:
            down = (role == "transmitter") == (self.side == "C")
            group = counts["downstream" if down else "upstream"]
            group[event] = group.get(event, 0) + 1
        return counts

    def report(self):
        self._clear_eoc_receive()
        out = {"near": dict(self.near), "far": dict(self.far),
               "ntr": self.ntr_estimate(), "pm": self.monitor.report(),
               "defects": dict(self.defects), "swaps": list(self.swaps), "swap_counts": self.swap_counts(),
               "test": {k: round(v, 1) for k, v in self.test.items()}}
        if self.side == "C":
            out.update(eoc=list(self.eoc_endpoint.results), lpr=self.eoc_endpoint.lpr, gasps=self.eoc_endpoint.gasps,
                       autonomous=bytes(self.eoc_endpoint.autonomous))
        elif self.runtime_eoc:
            out.update(self.runtime_eoc.eoc_report())
        else:
            out.update(latched=sorted(self.eoc_endpoint.latched), executed=list(self.eoc_endpoint.executed),
                       registers={k: bytes(v) for k, v in self.eoc_endpoint.registers.items()},
                       autonomous=bytes(self.eoc_endpoint.autonomous))
        if self.clear_eoc is not None:
            out["clear_eoc"] = {"frames": list(self.clear_eoc.frames),
                                "counts": dict(self.clear_eoc.receiver.counts),
                                "queued": len(self.clear_eoc.tx)}
        return out
