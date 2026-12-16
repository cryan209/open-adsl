# Nokia M1122 and the M11x2 firmware family

**The M1122 is a first-generation ADSL modem.** Nokia's [M1122 user manual,
Figure 5][screen] shows a unit labelled **Nokia M1122**, hardware `T66280.00 0`,
boot `0.0.8` and application **`Gx1x2200.T01`**. This ties the model to the
`Gx1x` firmware family independently of the modem payload analysis. The
[NZDSL archive][archive] samples start at 2210, not the 2200 test build in
the screenshot. They are not verified dumps of a particular JetStream unit.

## What the M1122 supports

Nokia manual C33906.21 A0, dated 25 August 2000, distinguishes the following:

| Interface | Documented capability | Source |
| --- | --- | --- |
| Full-rate DMT | G.992.1, up to 8 Mbit/s down and 800 kbit/s up | [§4.6][atm] |
| ADSL Lite | G.992.2, up to 1,536 kbit/s down and 512 kbit/s up | [§4.6][atm] |
| Negotiation | G.994.1 handshake; ANSI T1.413 Issue 2 compatibility | [§5][spec] |
| Rate adaptation | 32 kbit/s steps, operator-configured at the DSLAM | [§4.6][atm] |
| ATM | Up to eight simultaneous PVCs, UBR; RFC 2684 bridging/routing and RFC 2364 PPP | [§5][spec] |
| LAN | Built-in four-port 10Base-T half-duplex hub | [§1][intro], [§5][spec] |

These are line rates, not IP throughput. G.lite is explicitly covered in
§4.6 even though the shorter §5 list omits it. The manual does not claim
ADSL2 or ADSL2+. The later M-series schedule changes below do not establish
such an upgrade either.

## Family selection in the PowerPC application

All eight expanded applications contain `M51x2`, `M11x2`, `MW51x2` and
`MW11x2`. In `Gx1x2230.R04` they occur at file offsets `0x219a54` through
`0x219a6c`. The [offline probe](../tools/nokia_m1122.py) runs three native
PowerPC blocks on synthetic board records, not just a string search:

1. At `0x15e34c` the selector reads a byte at record offset `+0x34`. For
   `00` or `ff` it uses the word at `+0x30`, remapping 2 to 3. Otherwise it
   uses the low two bits of the big-endian word at `+0x34`.
2. The caller's switch at `0x4119c` stores the resulting family code at
   `0x004070dc`. The probe passes the first block's result into the caller
   without executing the intervening OS calls.
3. Code at `0x94224` copies the corresponding label to `0x004009ed`.

| Family input | Tag `00` or `ff` | Tag `01` |
| ---: | --- | --- |
| 0 | M51x2 | M51x2 |
| 1 | **M11x2** | **M11x2** |
| 2 | MW11x2 | MW51x2 |
| 3 | MW11x2 | MW11x2 |

All 12 cases passed with conflicting values in the unused input. This
identifies the wired M11x2 branch, not the digit represented by `x`. It is
**not** the ARM image selector. No board record from a physical M1122 was
supplied and no modem slot is assigned to the M1122 by these cases.

## What is in a router update?

Unlike the [DSL-502T](DLINK-DSL-502T.md), these routers do not use a TI
TIDSL container. The ZIMG header names a bzip2 stream containing a big-endian
PowerPC application. Inside it a pair of descriptors selects two alternative
little-endian ARM/Thumb modem images associated with Alcatel DynaMiTe and
SACHEM. They are alternatives, not sequential overlays. The files examined
were 2210 R09, 2211 R09, 2220 R04/R08/R09 and 2230 R02/R03/R04.

| ARM payload | Host releases | Bytes | SHA-256 prefix |
| --- | --- | ---: | --- |
| Early slot 1 | 2210 through 2220 | 249,176 | `2e89cf5f8092306a` |
| Late slot 1 | 2230 | 269,084 | `3c3bbdebef7335a7` |
| Slot 2 | All eight | 176,090 | `a49e7612f27bbe82` |

In R04, the descriptor at expanded offset `0x234af8` contains two triples
`(address, length, address)` separated by a zero word. Subtract `0x100`
from the stored address to get the expanded file offset: `0x234b14` and
`0x276630`. All offsets below are **relative to the individual ARM payload**.
The [comparison tool](../tools/nokia_mseries_tables.py) checks the full
payload hashes. Neither a physical board selection nor a live line was tested.

## How the data was identified

The [NZDSL ITeX Linux archive][itex] contains an unstripped x86 ELF object,
`itex1483-2.4.16.o`. Its named data objects provide independent reference
bytes. Matching complete objects, rather than guessing from adjacent text,
found **40 symbol names** in early slot 1, 37 in late slot 1 and 24 in slot 2.
23 names match in all three. Some names share identical bytes, so these are
not counts of distinct implementations. The [full match inventory](NOKIA-M-SERIES-tables.csv)
includes lengths and first exact offsets. Empty cells mean no exact match,
not absence of the function. Shared data does not imply identical machine code.

## What changed in 2230?

The schedules below start with a little-endian 16-bit count followed by that
many 16-bit words. The count correctly predicts the named object lengths and
the adjacent schedule boundaries, allowing for alignment. Early slot 1 has
nine exact schedule matches. Three of them no longer match exactly in 2230,
but only **seven added words and one changed word** separate those three
sequences after excluding their length fields.

| ITeX name | Early slot 1 | Late slot 1 | Words early → late |
| --- | --- | --- | ---: |
| `RECEIVE_SCHEDULE` | `0x3a608` | `0x3ef10` | 67 → 67 |
| `RX_HS_SCHEDULE` | `0x3aa1c` | `0x3ef98` | 78 → 82 |
| `TX_HS_SCHEDULE` | `0x3a91a` | `0x3f32c` | 128 → 128 |
| `SCHED_TR_TRAINING` | `0x3a690` | `0x3f298` | 70 → 73 |
| `SCHED_TR_EXCHANGE` | `0x3a71e` | `0x3f1dc` | 93 → 93 |
| `RX_SHOWTIME_SCHEDULE` | `0x3a8be` | `0x3f0e8` | 45 → 45 |
| `TX_SHOWTIME_SCHEDULE` | `0x3a872` | `0x3f50c` | 37 → 37 |
| `RX_RETRAIN_SCHEDULE` | `0x3ab96` | `0x3f040` | 83 → 83 |
| `TX_RETRAIN_SCHEDULE` | `0x3aaba` | `0x3f430` | 109 → 109 |

Using zero-based word indices **after** the count, the three edits are:

- Receive handshake: insert `1000 e10c 2009 2a04` before old word 32.
- Training: insert `d137 3211 1000` before old word 54.
- Receive showtime: replace word 6, `e101` → `e121` (one bit).

The other six schedules are unchanged despite relocation. A likely activation
schedule at `0x3a7da` / `0x3f144` is identical between Nokia builds. Its 75
words equal ITeX `SCHED_TR_ACTIVATION` with words 50 (`e940`) and 55 (`1000`)
omitted from the 77-word reference. This is a near match, not an exact symbol.
The word meanings and timing are unresolved. These changes do not establish
ADSL2+ support or a particular interoperability fix.

## SNR and bit loading

Six `_7Channel.reqSnr*` tables match exactly across all three ARM payloads.
Each consists of 15 little-endian 16-bit entries, starting `0, 32767`.
The loading loop actually tries indices 14 down to 2 and does not attempt
one-bit loading. There is no entry 15 in these objects. The native gain
conversion below establishes **1/16 dB** units: the loader adds signed gain
to SNR and subtracts the selected threshold, and eight gain units correspond
to 0.5 dB in the encoded amplitude.

| Bits | No RS, no trellis | No RS, trellis | Threshold difference |
| ---: | ---: | ---: | ---: |
| 2 | 229 | 136 | 5.81 dB |
| 4 | 342 | 256 | 5.38 dB |
| 8 | 537 | 458 | 4.94 dB |
| 12 | 728 | 650 | 4.88 dB |
| 14 | 824 | 746 | 4.88 dB |

For example, the uncoded 8-bit entry gives `537/16 = 33.56 dB`. Subtracting
`10 log10(2^8 − 1)` gives a gap of about 9.50 dB, close to the 9.8 dB
baseline in [bitloading.py](../bitloading.py). At 3 bits the corresponding
gap is about 10.74 dB. A single constant gap does not reproduce the table.
Do not treat the paired differences as measured coding gains or substitute
these values for simulator defaults without checking how margins are applied.

Other matches include the 552-byte handshake event/state table in both
slot-1 branches, `InitTeqEqualizer`, `Pre_calc_Tx_up`, `FFT`, `IFFT`, and
`constellationScale`. The unchanged SNR and transform tables alongside the
changed schedules distinguish stable numerical data from changes to training
control. Both POTS and ISDN references exist; slot number alone does not
identify an Annex.

## Native SNR selection and trellis arithmetic

The [Unicorn probe](../tools/nokia_m1122.py) runs the original Thumb functions
from entry to return. Only the stack, object pointers and input state are
synthetic. The guest performs its own capability lookup and returns its own
SNR table pointer. The host compares the 30 bytes there against the named
ITeX reference. No line samples, training states or peripheral responses are
supplied. The addresses below are offsets in the ARM payload mapped at zero.

| Image | SNR selector | Payload calculation | Capability index | SNR cases |
| --- | --- | --- | ---: | ---: |
| Early slot 1 | `0x6244` | `0x629c` | `0x15` | 6 |
| Late slot 1 | `0xc8d8` | `0xc940` | `0x15` | 18 |
| Slot 2 | `0xcf2c` | `0x46f0` | `4` | 6 |

The six tables are three pairs. In slot 1, coding-gain argument 0 selects
`PbyteRef*_2`, 1 selects `PbyteRef*`, and tested value 2 selects `NoRS*`.
Within each pair an active capability selects `Trellis`, otherwise
`NoTrellis`. **The 2230 slot-1 selector adds an override:** argument `r2 = 1`
forces the trellis table and `r2 = 2` forces the non-trellis table, even when
the capability disagrees. Zero follows the capability. The early selector
has no such branch. Slot 2 uses channel state instead of this argument:
`channel+0x4c` unequal to 1 selects `NoRS`; when equal to 1, the secondary
getter selects between the two `PbyteRef` pairs. These checks establish which
tables are selected. The caller's policy for choosing a coding-gain argument
is not exercised.

All three payload routines independently implement this calculation for the
positive loaded-tone counts tested:

```text
overhead = trellis_active ? ceil(loaded_tones / 2) + 4 : 0
payload  = max(0, gross_bits - overhead)
```

This agrees with [bitloading.trellis_overhead](../bitloading.py) for every
count 1–255. The probe tests gross counts 0, 4 and `8 * loaded_tones` with
the capability off and on: **4,590 comparisons** across the three images.
For example, 31 loaded tones at 248 gross bits yield 228 bits with trellis.
A deliberately inconsistent control, 8 gross bits but zero loaded tones,
returns 4 with trellis active; the simulator special-cases zero loaded tones
and would retain 8. This is not a physically valid allocation. The probe
does not modify the allocator or claim that a complete link trained.

## Native bit loading and the R-B&G message

The ITeX object names `loadTones__4Bigi`, `roundGain__4Bigiss`,
`getMessageGain__14ReceiveChannels` and `build__5RBiGi`. The corresponding
Thumb code in the three Nokia payloads can now run on the same SNR inputs.
`Channel.load_tones()` runs the whole first-pass loader including gain
rounding and counting. `Channel.bigi()` passes the same carrier records to
the native message loop, pilot handling and CRC code. These are not complete
calls to the enclosing rate negotiation or message-transmission tasks.

| ARM payload | Load tones | Round gain | Message gain | Pack records | Calculate CRC |
| --- | --- | --- | --- | --- | --- |
| Early slot 1 | `0x2db8` | `0x2d30` | `0xf0fc` | `0x22674` | `0xca74` |
| Late slot 1 | `0x9154` | `0x90cc` | `0x161b0` | `0x2dcc4` | `0x137fc` |
| Slot 2 | `0x1ed8` | `0x1e3c` | `0xc7cc` | `0x16c8a` | `0x9dc8` |

### First-pass decision rule

The loader uses eight-byte little-endian carrier records: active flag and
width (one byte each), then signed 16-bit gain, SNR and target margin. The
SNR field becomes the residual after loading. The control object points to
the carrier array at `+0x3c` and the selected SNR table at `+0x40`. It writes
gross bits at `+0x58` and loaded-tone count at `+0x5c`. Both counters are
checked against the returned rows.

The bench supplies zero per-width corrections, zero nominal gain, an 8-unit
gain step, a 14-bit ceiling and no special-tone exception. Slot 1 hardcodes
bounds of ±40 units; slot 2 reads bounds from its object and the probe sets
them to ±40 for comparison. Under **these conditions** the observed rule for
an eligible tone is:

```text
S = measured SNR, M = requested margin, T = selected threshold table
b = largest width in 2..14 with S > T[b] + M + 8, or 0 if none
g = max(-40, 8 * ceil((T[b] + M - S) / 8)) if b > 0, else 0
residual = S + g - T[b]
```

The comparison is strict. With 6 dB margin (`M = 96`), no RS and no trellis,
`T[2] = 229`: input 333 gives no bits; 334 (20.875 dB) gives two bits, gain
−8 and residual 97. A sweep of 961 inputs, 0–60 dB in sixteenths, matched
all three output fields for all six tables in all three payloads: **17,298
carrier decisions**. The code does not assume these inputs are retail defaults.

The independent `bitloading.tone_bits` policy (same 6 dB margin and 14-bit
ceiling) disagreed on 54 of 961 no-RS inputs without trellis and 375 with
trellis. The Python policy uses a fixed 9.8 dB gap and 3 dB trellis credit.
It is not the firmware's threshold table or its subsequent power allocator.

### Gain encoding and message integrity

At each of the 55 half-dB points from −18 through +9 dB, the native message
gain result equals `round(512 * 10**(g / 320))` for signed sixteenth-dB
input `g`. This checks all 165 table values across the three images. The
packing loop stores `(gain_code << 4) | b` least significant octet first,
one octet per 16-bit cell. A masked tone keeps `0x0000`; an eligible but
unloaded tone at unity gain gets `0x2000`. These are different even though
neither carries data.

The probe supplies bin 64 as the return value of the board's pilot getter.
It resumes the original pilot store and CRC path, not the hardware query.
The modem sets the inactive pilot to `0x2000`, processes the 510 B&G octets,
appends R-CRC5 and duplicates each octet into both halves of its staging
cell. The host checks the copies and takes one of each before the optional
ANSI shift. No SACHEM peripheral or message scheduler is emulated.

### Firmware allocation on a simulated line

The test measures a known symbol through a deterministic complex channel on
bins 32–255 excluding 64. Attenuation increases by 0.2 dB/bin, with 12×
noise amplitude on bins 100–110. The Rust FFT provides measured points;
the harness converts the known signal/error ratio to SNR units. It supplies
those measurements to the loader, **not** the resulting bit widths or gains.
The three images produce identical B&G bytes per configuration.

| Coding argument | Trellis | Loaded bins | Gross bits | Payload bits/symbol |
| ---: | --- | ---: | ---: | ---: |
| 0 | off | 211 | 1,647 | 1,647 |
| 1 | off | 215 | 1,708 | 1,708 |
| 2 (no RS) | off | 195 | 1,414 | 1,414 |
| 0 | on | 223 | 1,916 | 1,800 |
| 1 | on | 223 | 1,941 | 1,825 |
| 2 (no RS) | on | 223 | 1,770 | 1,654 |

All 18 guest frames were modulated and recovered through `gdmt_init.r_byte`
and `Equalizer.byte` with known timing and flat upstream response (9,216
message symbols). The project's CRC checker accepted all 18 and rejected
all 18 single-bit corruptions. The decoded B&G tables then drove Rust QAM or
trellis transmission and reception on the simulated downstream channel;
all 18 seeded payloads were recovered. Coding arguments select threshold
tables only: the experiment does not run an RS/interleaver negotiation.

**Startup limitation:** These are first-pass tables, not negotiated rates.
The guest stages unity for the pilot, while `Central.check_down_table` in
`gdmt_init.py` expects the mean loaded gain. Those differ for all six cases.
The test checks that discrepancy explicitly; it does not bypass the check
inside a running link. Trace the final power/bit redistribution and pilot
policy before attempting a complete initialization.

### Power redistribution: the complete loader

`Channel.bit_load()` runs the enclosing routine from entry to return. It
selects the SNR table, sets per-tone margins, runs the first pass above,
then moves power and bits between carriers under a budget. Only its log
`printf` and final report call are skipped (their arguments are captured).
Each payload has one `bx pc` veneer at a halfword address. The ARM7 fetches
ARM code from the word below; QEMU does not, so the probe redirects them.

| ARM payload | Loader | Log | Report | Misaligned `bx pc` |
| --- | --- | --- | --- | --- |
| Early slot 1 | `0x3798` | `0x2854c` | `0xfdc8` | `0x360ce` |
| Late slot 1 | `0x9b8c` | `0x61dc` | `0x16f80` | `0x3aaea`, `0x3b456` |
| Slot 2 | `0x28cc` | `0x1a920` | `0xd450` | `0x265b6` |

Arguments are the channel object, margin in **whole dB** (stored × 16 in
each carrier record), maximum bits, two power limits in dBm, and a signed
PSD byte. The PSD selects one of ten levels from −34 to −52 dBm/Hz in 2 dB
steps. The routine multiplies that level by 4312.5 Hz to get the
per-carrier power, which it compares with the budget. A 55-entry table
converts gain to linear power in 0.5 dB steps from −18 to +9 dB. The bench
uses 6 dB margin, 14 bits, 20 dBm and −40 dBm/Hz. With 250 active carriers
the nominal power exceeds that budget, and the 2210 loader logs "Power is
not decreasing" and gives up.

On a synthetic 223-carrier line (bins 32–255 without 64, a 0.15 dB/bin slope
and 2 dB Gaussian ripple), these held for all six table selections:

- 2210 slot 1 and slot 2 produced **identical** carrier records.
- Every loaded carrier ends with residual ≥ the 6 dB margin. Gains are
  multiples of 8 within ±40 (±2.5 dB).
- In 2210, aggregate linear power Σ10^(g/160) never exceeds the loaded
  carrier count, so redistribution does not raise total power.
- The pass is power limited. In each case more than 40 carriers still had
  the SNR for another bit within +2.5 dB.
- It added 117–138 bits over the first pass (for example 2,209 versus 2,079
  bits, coding argument 0 with trellis).
- The report's first two arguments equal the gross bits and loaded-carrier
  count in the returned rows.

**2230 differs.** Its loader calls a new `setTargetMargin` routine with two
changes:

1. **Margin floor above bin 190.** It reads the first and last bins through
   two virtual getters on the configuration object (vtable `+0x10` and
   `+0x14`; the probe supplies stubs). Any carrier above bin 190 gets at
   least 12 dB margin (`0xc0`).
2. **Peer-specific bias.** Below that bin, it adds a bias of 48 (3 dB) when
   a peer-identity block at `0x40694` matches one vendor/version pair.
   Another match skips both adjustments.

The block is zero in the image, so the probe runs the unidentified-peer
path. That path still applies the 12 dB floor. Separately, a
`power boost: %f dB` step raises the budget by `[0x3fb3c] / 16` = 1.5 dB.
On the same line the 2230 loader therefore loads 110–115 fewer bits than 2210
but allows aggregate power above the carrier count, within the 1.5 dB boost.
A margin offset at `[0x3fb40]` (zero in the image) is added to the requested
margin. Which COs triggered the peer-specific branches is not established.

**The pilot gain in this probe: 2210 is within one code, 2230 is not.** `bigi(rows=...)`
packs the redistributed rows with each image's own B&G code. The frames
decode to exactly those rows and pass the constellation check (no 1-bit
carriers, at most 14 bits). G.992.1 §7.11.1.2 and §C.10 require
`b64 = 0, g64 = gsync`. A.1.2.3.4 defines gsync² as the mean gᵢ² over
carriers with bᵢ > 0 (`psd.gsync`). The packer never computes it. In all
three images it writes the constant octet `0x20` (gain code `0x200`, unity)
into an inactive pilot record (`0x2dd4c` in 2230, `0x22704` in 2210). A
capability check (`index 4`) can skip even that store. An active record
keeps its own gain.

The unity pilot comes from the probe, not from what the modem
transmits. `bigi` requires bin 64 to be inactive (`snrs[63] is None`), so
the packer takes its inactive branch. `bit_load` also stops after
`0x9b8c` and never runs the final allocator `0x9f14`. In the full 2230
run ([NOKIA-CONFORMANCE.md](NOKIA-CONFORMANCE.md#pilot-gain)), the
firmware's own carrier plan (bins 38–255) makes the pilot record active.
`0x9f14` then runs the idle-tone routine `0x9abc`, which gives that
active, no-bit record −0.5 dB, and the packer sends 483. Marking the
probe's pilot active changes nothing by itself: without `0x9f14` its
gain stays 0, which still packs as 512. `test_probe_pilot_lacks_the_idle_gain`
in `test_nokia_conformance.py` calls `0x9abc` in the probe's emulator and
gets −8 (483) for the pilot. So the table shows the probe's packing,
not the transmitted 2230 pilot:

| Image | gsync, RMS loaded gain (Q3.9) | Packed pilot | Pilot relative to gsync |
| --- | ---: | ---: | ---: |
| 2210 slot 1, slot 2 | 511–512 | 512 | 0 to +0.017 dB |
| 2230 slot 1 | 521–523 | 512 | −0.15 to −0.19 dB |
| 2230 slot 1, full run | 528.18 | 483 | −0.78 dB |

The 2210 redistribution keeps aggregate power at or below the loaded-carrier
count. That holds the RMS gain at unity, so the hard-coded pilot is exact in
two of six cases and one code high in the others. The 2230 power boost
raises the RMS gain, so its pilot is consistently low. With the default
`down_pilot_tolerance_db = 0`, `Central.check_down_table` rejects every 2230
table and the four 2210 tables at 511. The Nokia training path
([tools/nokia/training.py](../tools/nokia/training.py)) opts in to 1.0 dB. How much tolerance real ATU-Cs allowed is not
established. The rate check is out of scope: no C-RATES-RA option is
negotiated here. The report's other arguments (a float and a
minimum-residual term) are not interpreted.

[NOKIA-CONFORMANCE.md](NOKIA-CONFORMANCE.md) checks the transmitted reply
from a full native-dispatch run, along with the firmware's other messages,
against G.994.1 and G.992.1.

## Testing the modem arithmetic against Rust

[The integration tests](../test_nokia_rust.py) require a loaded Rust library.
They compare the ARM routines with the existing kernels in
[`native/src/adsl.rs`](../native/src/adsl.rs), rather than adding a Rust
copy of the Nokia formulas. Six integration tests run on the same three
hash-verified ARM payloads. No M1122 hardware or complete modem boot is
involved.

### Count the bits the Rust decoder actually returns

For every loaded-tone count from 4 through 255, test both uniform 8-bit
loading and a seeded mixture of 2–14 bits. The four-tone minimum allows the
last two 4-D symbols to terminate the code. The three firmware routines agree
on the payload length for all 504 maps. That length sets the input size, with
the highest bit set to detect a dropped partial byte. Rust `oa_trellis_encode`
and `oa_trellis_decode` round-trip the stream. The **returned decoder count**,
not the Python capacity estimate, matches the firmware in all 1,512
comparisons. These are arithmetic cases; 255 loaded tones is not a claim
about a usable Annex A downstream band.

### Recover the normalization used for bit swaps

`_7Channel.constellationScale` contains 15 little-endian binary32 values.
For widths `b = 2..14`, measure `unit(b)` as the smallest absolute real
coordinate in the Rust mapper output at unity gain. The relationship is:

```text
S(b) = binary32(unit(b) × 2^floor((b−1)/2))
```

All 13 values match **bit for bit** in each image (39 checks). All 32,764
labels across those widths survive Rust slicing after the mapping is rounded
to the Nokia scale. The Rust mapper uses the project's Python-generated QAM
constellation tables. This checks normalization and Rust round trips; it does
not independently establish Nokia's label order or a width-15 scale.

The ITeX `adaptFeqForBitswap__3FeqP14ReceiveChannel` routine references the
current and adjacent scale entries. The equivalent Thumb blocks below run
from the command read through the two floating-point multiplies, stopping
before the coefficient is repacked for hardware. Addresses are half-open.

| Image | Thumb block | Scale table |
| --- | --- | --- |
| Early slot 1 | `0x95c6..0x961c` | `0x390b4` |
| Late slot 1 | `0x1010c..0x1015e` | `0x3fc60` |
| Slot 2 | `0x77d8..0x782a` | `0x27e8c` |

With current width `b`, command 1 selects `b−1` and command 2 selects `b+1`.
The guest computes `S(new) / S(old)` and multiplies both components of the
complex frequency-domain equalizer (FEQ) coefficient by that ratio. Rounding
the ratio and products separately to binary32 reproduces the guest output
exactly for all 24 directed adjacent transitions, two complex inputs and
three images (144 checks). The probe does not replace the guest's software
floating-point routines.

### Does the updated FEQ recover data?

The synthetic test uses 24 carriers (37–60) and a fixed complex channel. It
trades one bit within each adjacent pair in four batches of six tones. Each
batch preserves the gross bit count. The host converts the receive bins to
the guest's lattice units using the target width, then Rust synthesizes 512
real samples. Rust's `oa_qam_observe` transforms the samples and applies the
guest-updated FEQ. Its equalized points feed the Rust Viterbi decoder.

Across three images, four batches and eight seeded symbols per batch,
**96/96 payloads decoded exactly**. The maximum relative constellation error
was below `1e-6` for every symbol. Using the same samples with the pre-swap
coefficients instead produced errors in **72/96 payloads** and a maximum
relative point error above 10% in every symbol. The first, low-order batch
still decoded correctly despite the gain error. This isolates the arithmetic
benefit of the update, not a full bit-swap protocol exchange. The model
supplies the channel, coordinates and swap requests; it does not execute a
SACHEM FFT, exchange AOC messages or demonstrate showtime.

## Reproduce

Use the original ZIMG applications, not the boot image or previously expanded
files. Locally the inputs are under `specs/pdfs/dsl-cpe/local/legacy/nokia`
in the separate early-firmware worktree. No binaries are included here.

```sh
N=/path/to/legacy/nokia
python3 tools/nokia_mseries_tables.py "$N"/itex/itex1483-2.4.16.o \
  "$N"/mrouter/*Gx1x* > /tmp/nokia-tables.csv
cmp /tmp/nokia-tables.csv docs/NOKIA-M-SERIES-tables.csv
```

For the additional native checks, use Python with Unicorn 2.1 (tested with
2.1.4, ARM and PowerPC backends). The host probe checks the R04 file hash;
the Thumb probes check the extracted payload hashes. No firmware or driver
is loaded into the host OS as executable code.

```sh
python3 -m tools.nokia_m1122 "$N"/mrouter/1-Gx1x2210.R09 \
  "$N"/mrouter/Gx1x2230.R04 "$N"/itex/itex1483-2.4.16.o
```

To run the Rust comparisons from the repository root, use a Python environment
with Unicorn 2.1.4. Without `NOKIA_ROM_DIR` the six optional tests skip;
with it set, unavailable images or an unavailable Rust library fail the run.

```sh
cargo build --release --manifest-path native/Cargo.toml
NOKIA_ROM_DIR="$N/mrouter" python3 -m unittest -v test_nokia_rust
```

The static comparison tool reads only the pinned ITeX ELF object. It compares file-backed
`STT_OBJECT` symbols at least 16 bytes long with at least four distinct byte
values. It checks every supplied update, requiring both slot-1 generations.
To verify the non-exact schedule matches, use the same inputs:

```sh
python3 - "$N" <<'PY'
from pathlib import Path
from struct import unpack_from
import sys
from tools.nokia_mseries_tables import modem_images, objects
root = Path(sys.argv[1])
images = {}
for path in (root / 'mrouter').glob('*Gx1x*'):
    images.update(modem_images(path.read_bytes()))
ref = dict(objects((root / 'itex/itex1483-2.4.16.o').read_bytes()))
def words(data, start=0):
    n, = unpack_from('<H', data, start)
    return list(unpack_from(f'<{n}H', data, start + 2))
for name, at, index, remove, replacement in [
    ('RX_HS_SCHEDULE', 0x3ef98, 32, 0, [0x1000, 0xe10c, 0x2009, 0x2a04]),
    ('SCHED_TR_TRAINING', 0x3f298, 54, 0, [0xd137, 0x3211, 0x1000]),
    ('RX_SHOWTIME_SCHEDULE', 0x3f0e8, 6, 1, [0xe121]),
]:
    old = words(ref[name])
    old[index:index+remove] = replacement
    assert old == words(images['late_1'], at)
activation = words(ref['SCHED_TR_ACTIVATION'])
del activation[55], activation[50]
assert activation == words(images['early_1'], 0x3a7da) == words(images['late_1'], 0x3f144)
PY
```

[intro]: https://www.unixathome.org/adsl/docs/m1122.pdf#page=2
[screen]: https://www.unixathome.org/adsl/docs/m1122.pdf#page=7
[atm]: https://www.unixathome.org/adsl/docs/m1122.pdf#page=21
[spec]: https://www.unixathome.org/adsl/docs/m1122.pdf#page=24
[archive]: https://web.archive.org/web/20040923130344/http://www.nzdsl.co.nz/software/nokia/private/
[itex]: https://web.archive.org/web/20040801190814id_/http://www.nzdsl.co.nz/software/other/Kernel-2.4.16.tar.gz
