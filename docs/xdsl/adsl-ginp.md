[xDSL wiki](README.md) · [G.INP return channel](ginp.md) · [Run the ATM retry experiment](adsl-ginp-lab.md)

# G.INP on ADSL2 and ADSL2+: how to tell if it's really running

**ADSL2 and ADSL2+ can retransmit downstream data over ATM.** Neither VDSL2 nor PTM is required. The upstream still has work to do: it carries the protected acknowledgements. It doesn't get its own retransmission service in these modes. Original G.dmt (G.992.1) isn't covered.

The relevant text is [G.998.4 (11/2018)](https://www.itu.int/rec/T-REC-G.998.4-201811-I/en) Annex A for G.992.3 and Annex B for G.992.5. These letters identify **DSL generations** in G.998.4, not POTS versus ISDN. For instance, an ADSL2+ Annex A modem uses G.998.4 **Annex B** for retransmission.

This wasn't a later addition borrowed from VDSL2. The [first edition (06/2010)](https://www.itu.int/rec/T-REC-G.998.4-201006-S/en) already specified downstream-only ADSL2 and ADSL2+ operation and both queue limits. The [2019 corrected text](https://www.itu.int/rec/T-REC-G.998.4-201908-I!Cor1/en) retains those rules and the C-PARAMS wording discussed below.

## Where the bits go

```text
Exchange → subscriber  Path 1: user bearer 0 in repeatable DTUs, with Reed–Solomon
                       Path 0: protected overhead, no user data
Subscriber → exchange  24-bit return word first, then ordinary upstream path
```

This is the one-way configuration of Figures 6-2 and 6-3. Only one bearer is supported in each direction (Table A.3 note). Two downstream latency paths don't imply two user bearers. Under Table 9-3 the downstream **data path must use interleaving depth 1** on ADSL2/2+. The overhead path has 16 parity octets, depth 1, 2 or 4 and an INP of at least seven symbols (§A.1.2). Depth 1 on a status page therefore doesn't establish that burst protection is off.

The [return word](ginp.md) uses 12 information bits and 12 Golay protection bits. At 4,000 data frames/s Table 9-2 counts **48 kbit/s in aggregate rate** but **96 kbit/s in total data rate** upstream. These are two views of the same word, not charges to add together. Neither is a guaranteed reduction in a customer's upload speed: the starting allocation might have spare capacity below a service cap. The [shared upstream experiment](adsl-ginp-upload.md) measures the tradeoff with both an ATM upload and feedback on the same symbols.

For scale, run `python3 -m tools.loop_reach --gauge 26 1000 5000 6000`. On the bench's uncoded 26 AWG split-band budget at −140 dBm/Hz, those upstream grids hold 1,500, 1,092 and 748 kbit/s. Reserving 96 would consume 6.4%, 8.8% and 12.8% respectively. That's accounting against a gross budget, **not** a G.INP handshake, a promised net rate or evidence the downstream can negotiate protection on those loops.

## Follow the handshake, not just the capability label

In [G.994.1 (02/2021)](https://www.itu.int/rec/T-REC-G.994.1-202102-I/en) look at Tables 11.30.0.3 (ADSL2 A/L) and 11.44.0.3 (ADSL2+ A). Both put the following selectors in **octet 4 of the operating mode's SPar(2)**. That's not byte four of an entire handshake frame.

| Mask | Parameter |
| --- | --- |
| `0x04` | Downstream ATM TPS-TC #0 RETX |
| `0x08` | Downstream PTM TPS-TC #0 RETX |

The same bit positions in **octet 3** mean ordinary downstream and upstream ATM #0. A decoder using the wrong octet could report a fictitious retransmission capability. The selectors also introduce subordinate parameter blocks: ATM has a reserved octet; PTM signals pre-emption and short-packet support.

**Don't search a trace for `RTX` alone.** G.994.1 also has a `REQ-RTX` message for resending a damaged *handshake frame* (§7, Table 7.1). That can happen without ever selecting G.INP for user data.

The selection rules in G.998.4 §§A.2.1 and B.2 matter:

1. The exchange's **CL** reflects support **and** operator enablement. The subscriber's **CLR** advertises support.
2. A mode-select **MS** can select a RETX transport only if the corresponding bit was present in both latest lists. At most one RETX transport can be selected. An ATM-only offer and a PTM-only reply have no common RETX mode.
3. Selecting RETX clears the ordinary downstream STM, ATM and PTM selectors for instances 0–3. A cleared ordinary ATM bit can therefore be consistent with **ATM service**.
4. If the operator forces retransmission but neither RETX selector is set in MS, the exchange enters `C-SILENT1` after G.hs, increments initialization failures and reports **MIB failure cause 6**. This is different from a later `010` initialization status in PARAMS when the maximum delay is shorter than the actual round trip (§A.2.4.2).

## A byte that buys almost 4 KB of retry memory

The following offsets are **zero-based within the PMS-TC portion** of each message, not raw frame offsets. Illustrative ADSL2+ fields from Tables A.4–A.6 and B.1:

| Message | Example hex | Interpretation |
| --- | --- | --- |
| `C-MSG1` octets 0–2 | `01 09 87` | Exchange offers CRC framing type 2 alongside mandatory type 1; transmitter half-roundtrip 9 symbols + 0 DTUs; maximum `1/S = 8`; 12,000-byte queue supported |
| `R-MSG1` octet 0 | `4A` | Receiver half-roundtrip 10 symbols + 0 DTUs; requests protection of C-PARAMS |
| `R-PARAMS` octets 18–22 | `00 04 03 0B 0B` | Receiver selects type 1, four RS words per DTU, three pad bytes, reference retry interval 11 DTUs, look-back 11 |

In ADSL2+ `C-MSG1`, changing `87` to `07` leaves the advertised maximum `1/S` alone but cuts the queue limit to **8,001 octets**. In ADSL2 that high bit isn't available; the limit is always 8,001. The [queue experiment](adsl-ginp-lab.md) shows a case where this single bit makes the difference between fitting and not fitting.

Even the handshake message lengths change. Table A.8 gives 336 symbols for ADSL2 `C-MSG1`, including a 32-symbol prefix and 16-bit CRC. ADSL2+ §B.2 gives 336 without windowing or `336 + NSCds/4` with it: **464 symbols** at `NSCds = 512`. `R-MSG1` is 88 symbols (Table A.9).

## Protecting startup before retransmission exists

`C-PARAMS` travels downstream but includes the **upstream** bits-and-gains table. It can repeat each 4-QAM symbol `2 × INP_CPARAMS + 1` times. With `NSCus = 32`, 32 message-bearing tones and `INP_min_rein = 2`:

```text
Message plus CRC       336 + 24 × 32 = 1,104 bits
Capacity per symbol    2 × 32 = 64 bits
Distinct symbols       ceil(1,104 / 64) = 18, including 48 pad bits
No repetition          18 symbols
Protection requested   18 × (2 × 2 + 1) = 90 symbols
```

Two editorial traps in §A.2.5.3 are worth recording. Table A.5 puts the flag in **R-MSG1**, although the subsequent prose refers to R-MSG2, which supplies the carrier selection. And Table A.10 rounds **before** multiplying, whereas rounding after multiplication as suggested by the introductory sentence would give 87 symbols here. The padding rule and explicit instruction to repeat each complete symbol support 90. This is a reading of the cited edition, not a captured exchange or an official correction.

## What happens during a rate change?

With retransmission enabled, ADSL2/2+ use **type 5** online reconfiguration in place of the ordinary type 2 and 3 requests (§§A.3.4, B.3.4). The receiver can specify new DTU geometry and retry timing as well as bits and gains. Old units can't simply be retried with new RS and DTU parameters. Section A.4 describes temporarily holding new traffic and resending queued units before switching. Clause 13 resets the absolute DTU count for the new framing; that's different from clearing lifetime retry statistics. Ordinary ADSL2 L2 low-power operation isn't supported alongside G.INP in this edition.

## Evidence in a real ADSL driver

The [OpenWrt-hosted Lantiq VRX driver 4.17.18.6](https://sources.openwrt.org/drv_dsl_cpe_api_vrx-4.17.18.6.tar.gz) has distinct configuration, status and counter paths. In the archive, start under `src/device/`:

- `drv_dsl_cpe_msg_vrx.c:3976–4048` checks `DSL_MIN_FW_VERSION_RETX_ADSL_DS`, reads ADSL feature settings, suppresses unsupported directions and can select `CMD_RTX_Control_RTX_DS_ENABLE`. An upstream configuration field exists even though this branch doesn't support ADSL upstream retransmission.
- `drv_dsl_cpe_device_vrx.c:2741–2780` queries the firmware and copies `RtxUsedDs` and `RtxUsedUs` into **status**. A requested `bReTxEnable` in configuration isn't the same evidence as the status value.
- `drv_dsl_cpe_device_vrx.c:3636–3678` combines the high and low halves of corrected and uncorrected DTU counters. It derives `nRxCorruptedTotal` by addition. **It explicitly sets `nRxRetransmitted` to zero because that field isn't valid for VRX200/VRX300.** Don't use that zero to conclude that no repeats occurred.

This agrees with a distinction in Table A.13: the subscriber reports downstream `rtx-c` and `rtx-uc`, but the exchange reports its `rtx-tx` in the opposite management report. Requests, received outcomes and transmitter attempts are different observations. For a live line, record the negotiated mode, active downstream status and changes in both outcome counters over the same interval. Zero outcomes on a quiet line are compatible with active protection.

The source confirms a driver path, not successful operation on a particular modem, firmware image or DSLAM. See [firmware provenance](../FIRMWARE.md) and the [bench coverage matrix](../../specs/COVERAGE.md). The [sampled retry bench](adsl-ginp-waveform.md) exercises both the downstream and the [upstream return words](adsl-rrc-lab.md), with `--ideal` available for comparison. It doesn't negotiate G.INP or change the ordinary ADSL2+ packet trials.
