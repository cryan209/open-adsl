[xDSL wiki](README.md) · [ADSL G.INP negotiation](adsl-ginp.md) · [ATM retry geometry](adsl-ginp-lab.md) · [Impulse waveforms](impulse-tests.md)

# ADSL2+ burst recovery: interleave or send another copy?

**A single strong impulse favoured retransmission. Two weaker impulses timed to damage both copies favoured interleaving.** This bench sends the same ten packets through a sampled ADSL2+ downstream with four protection policies. The receiver makes its decisions from the damaged samples, not from a list of which units the experiment intended to damage.

[tools/adsl_ginp.py](../../tools/adsl_ginp.py) extends the [byte-level experiment](adsl-ginp-lab.md) into a controlled waveform test. It doesn't change the normal ADSL2+ modem or negotiate G.998.4. For a longer trace with periodic bursts, queue occupancy, SID wraps and optional type-2 CRC, see the [continuous REIN experiment](adsl-ginp-rein.md). The CLI here also modulates the [upstream return channel](adsl-rrc-lab.md). The examples here leave that channel free of impulse events; use `--ideal` to bypass it.

## Run the comparison

From the repository root:

```sh
python3 -m tools.adsl_ginp --mv 0
python3 -m tools.adsl_ginp --mv 10
python3 -m tools.adsl_ginp --mv 50
python3 -m tools.adsl_ginp --mv 10 --symbols 20 40
python3 -m tools.adsl_ginp --mv 10 --symbols 20 42
python3 -m unittest test_adsl_ginp
```

`--mv` scales the peak of the original G.996.1 table **before** receiver filtering. The default is Test Impulse 1; use `--impulse 2` for the other waveform. The symbol numbers are zero-based downstream data positions. Each waveform starts 200 samples into the corresponding receive FFT window. Use `--seed` to vary the packet contents and background noise.

| Disturbance | RS only | Depth 16 | Depth 32 | One retry allowed |
| --- | ---: | ---: | ---: | ---: |
| None | 10 | 10 | 10 | 10 |
| 10 mV at 20 | 8 | 10 | 10 | 10 |
| 50 mV at 20 | 8 | 6 | 4 | 10 |
| 10 mV at 20 and 40 | 7 | 10 | 10 | 10 |
| 10 mV at 20 and 42 | 7 | 10 | 10 | 8 |

Counts are **intact 1,500-byte packets out of ten**, checked through ATM/AAL5 and against the original bytes in sequence. The four disturbed rows produced the same delivery counts for seeds 1–5. These are deliberately chosen timings on one loop, not estimates of field probabilities.

## Why moving the second spike by two symbols matters

Each data transfer unit (DTU) takes two data symbols. The transmitter uses an 11-slot reference retry interval, so a unit first sent in symbols 20–21 gets another opportunity in 42–43. One retry fits the 8 ms example delay budget; a second retry of the same unit wouldn't. A repeat occupies a real transmission slot and retains the original sequence identifier and timestamp.

```text
Slot                    10       20       21           22          31
First symbol            20       40       42           44          62

Pulses at 20 and 40     #10 bad  #20 bad  #10 retry OK #21 new     #20 retry OK
Pulses at 20 and 42     #10 bad  #20 OK   #10 retry bad #21 new    finished
```

In the first case **two** DTUs need repair, but both copies arrive clean. In the second, only **one** DTU needs repair, but the retry is damaged too. The receiver can't repair it before the deadline. The sender doesn't replay the entire packet. With 15 ATM cells per DTU and 32 cells per packet, DTU 10 straddles two packets: cells 150–159 of the stream finish one packet and cells 160–164 begin the next.

## Why deeper interleaving sometimes lost more packets

In the 10 mV run, interleaving spread the burst thinly enough for the Reed–Solomon decoder to correct the affected words. With the 50 mV burst it spread damage across more words than the decoder could repair. Seed 1 gives:

| Policy | Wrong bits before FEC | Failed DTU attempts | DTUs ultimately lost | Packets delivered |
| --- | ---: | ---: | ---: | ---: |
| RS only | 567 | 1 | 1 | 8 |
| Depth 16 | 561 | 5 | 5 | 6 |
| Depth 32 | 546 | 9 | 9 | 4 |
| One retry | 567 | 1 | 0 | 10 |

The depth-32 run actually had **fewer raw bit errors** than the RS-only run. It lost more packets because of where the errors landed. This comparison discards the whole DTU if any one of its four words fails. A conventional non-G.INP modem may handle damaged bytes differently. The depth-16 and depth-32 controls deliberately retain the same DTU boundaries; they are **not legal ADSL G.INP data-path settings**. G.998.4 requires depth one there.

## Completion time isn't the longest wait

For a single 10 mV event at symbol 20, all three recovery policies deliver all ten packets:

| Policy | Last unit released | Largest extra wait for a unit | Payload bits / burst duration |
| --- | ---: | ---: | ---: |
| Depth 16 | 12.81 ms | 1.97 ms | 9,367 kbit/s |
| Depth 32 | 14.78 ms | 3.94 ms | 8,118 kbit/s |
| One retry | 11.33 ms | 5.42 ms | 10,588 kbit/s |

The undisturbed depth-one burst takes 10.84 ms. A single repeat adds just one occupied slot to this burst, but the damaged unit waits 11 slots. Subsequent good units wait behind it until the gap closes. The interleavers instead impose a fixed buffering cost even with no errors.

`finish ms` runs from the start of the first data slot through the slot that resolves the last original unit, including interleaver drain or retries. `max extra ms` compares each in-order release with its original slot in a clean, depth-one stream. Both are measured at two-symbol granularity. Neither includes training, propagation, host processing or Internet latency. `burst kb/s` counts only intact application payloads over that finite interval. It is **not** steady-state goodput: a continuous stream can amortize the interleaver fill and drain.

All runs shown here end before the first sync symbol. Two 1,088-sample prefixed symbols at 4.416 MS/s take about 0.493 ms. Thus 22 consecutive symbols take **5.42 ms**, not the 5.50 ms obtained from the long-term average of 4,000 *data* symbols/s, which includes time spent on sync.

## What is simulated

- **Link:** the [ADSL2+ bench](../../adsl2plus_link.py) trains with REVERB, SEGUE and MEDLEY on a 1,500 m 26 AWG PIC loop. It acquires the boundary and per-tone equalizer from samples. Background noise is −140 dBm/Hz. The loader caps tones at seven bits and trims to 3,328 bits per data symbol. All policies reuse the same measured table, receiver, noise samples and injected voltage waveform.
- **Data:** ten AAL5 packets produce 320 ATM cells. Ten idle cells complete 22 type-1 DTUs. Each contains 800 bytes before parity; four RS(208,200) words make 832 transmitted bytes. The simulated path rate is 13.312 Mbit/s averaged over the normal sync cadence. Each slot passes through QAM mapping, real IDFT, prefix, sample corruption, FFT, equalization, hard decisions and RS decoding. No trellis coding is used.
- **Recovery:** a detected RS failure or unexpected SID marks a failed attempt. The experiment assumes known slot identity and uses two upstream reports per downstream attempt. With the default upstream settings the examples above receive clean feedback. New traffic continues while a retry is pending; if the payload queue empties, idle units occupy the intervening slots. The receiver restores order and substitutes idle cells for a unit it gives up on. It checks AAL5 CRC before crediting a packet. A decoder miscorrection needn't trigger a retry.
- **Not simulated:** G.hs RETX selection, full initialization, the separate overhead path, upstream user traffic sharing capacity with the RRC, dynamic retry scheduling, analogue clipping and a dispersive channel. The separate [shared upstream experiment](adsl-ginp-upload.md) adds ATM packets to the return symbols and measures the capacity cost. At most two events per direction can be injected in the first 68 data symbols. If a duplicate and two necessary repeats push the final retry into the next block, the timer includes the intervening sync position without synthesizing the sync waveform.
