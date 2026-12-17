[xDSL wiki](README.md) · [G.INP coding](ginp.md) · [Downstream experiment](adsl-ginp-waveform.md) · [ADSL G.INP](adsl-ginp.md)

# When a damaged G.INP return word says “received”

A downstream impulse spoiled a data transfer unit (DTU). The subscriber correctly requested another copy. An upstream impulse then changed that request into a plausible acknowledgement **with the correct transmission count**. In this sampled experiment the exchange skipped the retry and two AAL5 packets were lost. Checking one extra field recovered both packets in this case.

The behavior depends on the receiver policy. [G.998.4 §§8.4–8.5](https://www.itu.int/rec/T-REC-G.998.4-201811-I/en) specify the return word, coding and timing conventions. **The tone maps, error handling, timing choices and history check below are bench policies**, not requirements or observations from a commercial modem.

## From a failed downstream unit to a retry

[tools/adsl_ginp.py](../../tools/adsl_ginp.py) trains independent downstream and upstream sample paths on the same 1.5 km 26 AWG cable model. The [downstream trial](adsl-ginp-waveform.md) uses two data symbols per DTU. Each upstream data symbol carries one 24-bit [Golay-protected return word](ginp.md), equivalent to 96 kbit/s averaged over normal ADSL2+ framing. The return word acknowledges *transmission attempts*, including repeats, not packet numbers.

| Data symbol | What happens for attempt 10 |
| --- | --- |
| 20–21 | Downstream DTU. A 50 mV Test Impulse 1 in symbol 20 defeats RS decoding. |
| 22–31 | Ten symbols of assumed receiver processing. Other traffic continues. |
| 32–33 | Two upstream reports identify attempt 10 as the latest. They contain the same information because no new status is available between them. |
| 34–41 | Eight symbols of assumed transmitter processing after the second report. |
| 42–43 | Retry the queued unit or use this slot for new traffic. |

The model knows which absolute count to expect from its fixed timing. It rejects mismatched five-bit counts, treats an uncorrectable Golay tie as an erasure and retries if neither report supplies a usable ACK. A retry of a unit that already arrived is discarded at the receiver but still occupies a slot. There is only time for one repeat under this experiment's 8 ms added-delay limit.

The CLI uses sampled feedback by default. `--ideal` bypasses the return path for comparison. The RRC model starts with the first available real report at symbol 12 and stops when the downstream burst is resolved. Counts include reports in flight whose retry decisions would fall after the burst; the bench doesn't wait for acknowledgement of the entire tail.

## First, lose a good ACK

Here `--mv 0` keeps the downstream free of injected impulses. `--up-mv` scales G.996.1 Test Impulse 2 at the exchange receiver. Its default placements are data symbols 32 and 33, starting 200 samples into each FFT window.

```sh
python3 -m tools.adsl_ginp --mv 0 --up-mv 300
python3 -m tools.adsl_ginp --mv 0 --up-bits 12 --up-mv 235
python3 -m tools.adsl_ginp --mv 0 --up-bits 12 --up-mv 300 --up-symbols 32
python3 -m tools.adsl_ginp --mv 0 --up-bits 12 --up-mv 300
```

| Bits/tone | Upstream events | Raw return bit errors | Corrected words | Erased words | Duplicate retries |
| ---: | --- | ---: | ---: | ---: | ---: |
| 2 | 300 mV twice | 0 | 0 | 0 | 0 |
| 12 | 235 mV twice | 4 | 2 | 0 | 0 |
| 12 | 300 mV once | 6 | 0 | 1 | 0 |
| 12 | 300 mV twice | 12 | 0 | 2 | 1 |

All ten packets arrived in all four runs. In the last run, though, completion moved from 10.84 to 11.33 ms. **The exchange sent a repeat even though the downstream receiver had no error to repair.** This is one reason not to subtract receiver recovery counters from transmitter retry counters to calculate losses.

The default maps 24 bits onto tones 7–18 at two bits each. `--up-bits 12` instead uses tones 7 and 8 at twelve bits each. The nominal density per active tone stays fixed, not total power. Both the constellation spacing and the frequencies carrying the word change. This isn't an equal-energy coding comparison, nor does it establish how a negotiated modem would distribute these bits.

## Now change a NACK into an ACK

The following deliberately chosen stress case uses a large 850 mV source-table peak at a different arrival phase. It isn't a calibrated field noise level. The receiver model is linear and doesn't simulate clipping. Leave the downstream disturbance on at its default.

```sh
python3 -m tools.adsl_ginp --up-bits 12 --up-mv 850 --up-offset 250 --up-symbols 32
python3 -m tools.adsl_ginp --up-bits 12 --up-mv 850 --up-offset 250 --up-symbols 32 --nack-wins
python3 -m tools.adsl_ginp --up-bits 12 --up-mv 850 --up-offset 250 --nack-wins
python3 -m tools.adsl_ginp --up-bits 12 --up-mv 850 --up-offset 250 --check-history
```

| Upstream hits | Policy | Exchange decision | Packets |
| --- | --- | --- | ---: |
| 32 | Any valid ACK suffices | Skip retry despite conflicting NACK | 8/10 |
| 32 | NACK wins a conflict | Retry | 10/10 |
| 32 and 33 | NACK wins a conflict | Both wrong words agree; skip retry | 8/10 |
| 32 and 33 | Check prior history | Reject both reports; retry | 10/10 |

The double-hit outcome with and without the history check held for seeds 1–5. These are repeated placements of one selected waveform. They don't measure the probability of false ACKs in service.

### What the hard decoder saw

Packed words for seed 1, with bit zero transmitted first:

```text
Correct information     FAA    count 10, newest bad, previous good, run 31
Transmitted codeword    7C7FAA
Hard decisions          7C2502   seven bits from the transmitted word
Nearest codeword        5C210A   three bits from the decisions
Decoded information     10A    count 10, newest good, previous good, run 2
```

The hard decoder did exactly what its three-error correction radius calls for. The received bits happen to be closer to a different codeword. Its five-bit count is correct, so a freshness check alone doesn't catch it. The CLI's `wrong` counter compares with known sent bits **for scoring only**; a live transmitter wouldn't know that number.

`--check-history` uses only previously decoded feedback. The preceding report was `F89`: count 9, both recent attempts good and a saturated run of 31. If the penultimate DTU was good in both reports, the run must grow by one or stay saturated. It can't jump from 31 to two. Also, the previous newest NACK bit must become the next penultimate NACK bit. When the run's counting origin changes, the check doesn't extrapolate its length. After an ambiguous or missing report it starts again without a trusted predecessor.

## What history cannot detect

A word claiming count 10, run 31 and **both** recent units good (`F8A`) is entirely plausible after `F89`. History cannot predict whether the newest DTU actually arrived. Enumerate all five-bit errors in this one NACK with [tools/adsl_rrc.py](../../tools/adsl_rrc.py):

```python
from itertools import combinations
from tools import adsl_rrc as rrc

false_acks = passed = 0
for bits in combinations(range(24), 5):
    mask = sum(1 << i for i in bits)
    msg = rrc.decode(rrc.encode(0xFAA) ^ mask)
    if msg is not None and (msg & 63) == 10:  # count 10, newest ACK
        false_acks += 1
        passed += rrc.consistent(0xF89, msg)
assert (false_acks, passed) == (1848, 56)
```

Of **42,504** possible masks, 1,848 produce a false ACK with the right count and 56 still pass the history check. The last number has a simple explanation: the true NACK and the plausible ACK codewords differ in eight places. Flipping any five of those eight puts the wrong one within three bits, and `C(8,5) = 56`. This counts masks for one word, not two-report outcomes or equally likely physical disturbances. A bad prior report can also make the guard reject a good word.

## Boundaries of the experiment

Both paths use actual QAM synthesis, background noise, sample injection, FFT and hard decisions. This isolated feedback path carries no other upstream data. The [shared upstream experiment](adsl-ginp-upload.md) repeats the false-ACK case with a concurrent ATM upload. There is no shared analogue front end, echo or coupling between directions, negotiated RRC allocation, continuous clock tracking, or implementation of every possible retry schedule. Reports use the fixed processing timeline above, and only the newest status is used to request a retry. The extra history fields are a consistency check, not a general recovery algorithm. The experiment doesn't change the ordinary ADSL2+ modem.
