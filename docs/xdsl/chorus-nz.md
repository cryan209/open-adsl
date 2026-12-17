[xDSL wiki](README.md) · [VDSL2 bands](vdsl.md) · [Line statistics](line-stats.md) · [Unavailable seconds](unavailable-seconds.md)

# Chorus NZ: DLM, 8b and 17a, and the change from 997 to 998

**New Zealand's distinctive VDSL2 choice was the 997 frequency plan.** Chorus later moved to **998ADE**. A modem could still say `17a` before and after the change, yet use some of the same frequencies in the opposite direction. Separately, Chorus used **Dynamic Line Management (DLM)** on VDSL and subsequently extended it to Ethernet-based ADSL.

Four different things were often called a *profile*:

| What an old NZ discussion might say | What it identifies |
| --- | --- |
| `8b` or `17a` | ITU-T VDSL2 transceiver profile: capabilities including spectral extent and power limits |
| `997` or `998ADE` | Band plan: which frequencies carry which direction |
| `DLM-1` or `DLM-6` | Historical operator settings for protection and delay, as reported by NZ users |
| `50/10` | A rate description, possibly a service limit or a measured line rate; check the context |

## The New Zealand timeline

- **Before the change:** Telecom NZ's *PTC 274:2010, Requirements for connection of VDSL2* describes 997 with profiles 8b and 17a. Chorus's later [modem test update](https://partners.chorus.co.nz/changes/updates/increasing-our-vdsl-coverage-and-speed-band-plan-change-update) describes testing **both profiles on both plans**. `8b → 17a` and `997 → 998` weren't interchangeable upgrades.
- **Second half of 2015:** Chorus's [VDSL band plan change](https://partners.chorus.co.nz/changes/updates/vdsl-band-plan-change) describes moving from 997 to 998ADE and declining equipment support for 997. The former Telepermit news page reported most Chorus DSLAMs changed in the latter half of 2015. [Stuff, 29 January 2016](https://www.stuff.co.nz/business/industries/76395858/broadband-speeds-rise-after-vdsl-technology-upgrade) reported the speed changes. This was a network migration, not every line switching on one night.
- **2016–17:** Chorus [proposed adding DLM to ADSL](https://partners.chorus.co.nz/changes/updates/wed-like-to-upgrade-copper-broadband), described a [diagnosis-driven DLM trial](https://partners.chorus.co.nz/changes/updates/trialling-diagnosis-driven-dlm) and published [Adding Dynamic Line Management to Ethernet-based ADSL](https://partners.chorus.co.nz/changes/updates/adding-dynamic-line-management-to-ethernet-based-adsl). A [contemporary NZ discussion](https://www.geekzone.co.nz/forums.asp?forumid=49&topicid=210455) reproduces an announcement of ADSL rollout and VDSL optimization from 3 April 2017. That isn't the date DLM first appeared on VDSL.
- **Later:** [Chorus's vectoring rollout](https://partners.chorus.co.nz/changes/updates/vectoring-rollout-to-increase-speed-and-stability-of-vdsl) was another separate change. [Vectoring](vectoring.md) cancels crosstalk between coordinated lines; it isn't the DLM algorithm or a band plan.

**Source limits:** The Chorus partner site now routes historical notices through a portal. The notice titles and indexed excerpts, including the modem test description, were available, not complete engineering attachments. The old Telepermit URLs for [PTC 274](https://www.telepermit.co.nz/PTC%20274_May-2010.pdf) and [news](https://www.telepermit.co.nz/news.html) now redirect. The [Commerce Commission's Part 3 interference plan](https://www.comcom.govt.nz/assets/pdf_file/0027/195480/VDSL-Interference-Management-Plan-Part-3-998-Incorporating-VDSL-Band-Plan-998-ADE.PDF) is the local reference to look for when checking deployment masks. The calculations below use the ITU tables, **not** a reconstruction of every NZ mask, card, firmware revision or DLM threshold.

## What moved on the copper?

Compare the POTS variants **997E17** and **998ADE17** in [G.993.2 (02/2019)](https://www.itu.int/rec/T-REC-G.993.2-201902-I/en), Table 6-1 and Annex B Table B.1. These are the extended 17a cases. The `ADE` matters: **998E17** and **998ADE17** don't allocate the top end the same way.

| Nominal range, MHz | 997E17 | 998ADE17 |
| --- | --- | --- |
| 0.025–0.138 | Up | Up |
| 0.138–3.000 | Down | Down |
| **3.000–3.750** | **Up** | **Down** |
| 3.750–5.100 | Up | Up |
| **5.100–5.200** | **Down** | **Up** |
| 5.200–7.050 | Down | Down |
| **7.050–8.500** | **Up** | **Down** |
| 8.500–12.000 | Up | Up |
| 12.000–14.000 | Down | Down |
| **14.000–17.664** | **Up** | **Down** |

For example, **tone 800 at 3.45 MHz** went from upload to download. The 100 kHz strip from 5.1 to 5.2 MHz went the other way. Above 12 MHz the ADE plan gives the entire remaining 17a band to downstream. This is why an old 997 bit-loading plot can look so different from a 998 plot on the same pair.

At **8b**, don't extrapolate the 17a table to the top of the spectrum. On the 997 family the top supported downstream/upstream tone indices are 1634/2047. On 998ADE they are 1971/1205. That last upstream tone is around **5.2 MHz**, not 8.832 MHz. The next upstream band begins at 8.5 MHz, but the 8b/998ADE profile limits don't give it to the modem.

### Count the candidate tones

The repository's [phy.py](../../phy.py) key `997` implements the **base plan ending at 12 MHz**. Its 17a profile has the extended top indices, but calling `g993_2('17a', '997')` alone doesn't populate the two extra bands. This comparison adds them locally using the table's top indices. It doesn't alter the modem.

```python
from phy import g993_2

for profile in ('8b', '17a'):
    old = g993_2(profile, '997')
    new = g993_2(profile, '998ADE17')
    down, up = set(old.downstream), set(old.upstream)
    if profile == '17a':
        down.update(range(2783, 3247))  # DS3, through tone 3246
        up.update(range(3247, 4096))    # US3, through tone 4095
    print(profile, len(down), len(up), len(new.downstream), len(new.upstream))
```

| Profile | 997 family down / up | 998ADE family down / up |
| --- | ---: | ---: |
| 8b | 1,115 / 927 | 1,603 / 363 |
| 17a | 1,579 / 2,511 | 2,916 / 1,174 |

These are **candidate tones**, not bit rates. The example includes US0, applies the bench's band-edge convention, and ignores guard tones, notches, power shaping and line loss. An upstream tone at 16 MHz that never carried any bits costs nothing to give up. A newly available downstream tone at 3.45 MHz may be worth several bits per symbol. An upload decrease was possible, not inevitable. Don't read the old description of 997 as *symmetrical* as a guarantee of equal sync rates.

## What DLM did differently

DLM is the operator's longer-term control loop. It can observe stability across many intervals and select a configuration for the line. The modem then trains or adapts within the limits it has been given. **A line can change latency while staying on the same VDSL2 profile and frequency plan.**

Examples of the available controls are target noise margin, maximum interleaving delay, minimum impulse noise protection (INP) and rate bounds. [G.997.1 §§7.2–7.3](https://www.itu.int/rec/T-REC-G.997.1-201902-I/en) defines measurements and configuration parameters. It doesn't say how many errors should cause Chorus to move a line from one named DLM setting to another.

### Remember DLM-1 through DLM-8?

The early NZ [Geekzone *VDSL Performance & Tuning* guide](https://www.geekzone.co.nz/forums.asp?topicid=105744) and [GP Forums guide](https://www.gpforums.co.nz/please-read-important-vdsl-information-t472725.html) circulated this mapping. It is **historical community documentation**, not an official or timeless configuration table. The values below are the published delay labels in milliseconds, not a numerical interleaver depth or a measured Internet ping.

| Reported delay | INP 0 | INP 1 | INP 2 | INP 4 |
| ---: | --- | --- | --- | --- |
| 1 ms | DLM-1 | — | — | — |
| 8 ms | DLM-2 | DLM-4 | DLM-6 | — |
| 16 ms | DLM-3 | DLM-5 | DLM-7 | DLM-8 |

The numbers don't form a simple latency ladder. **DLM-3 → DLM-4** meant *less* nominal delay but *more* required impulse protection in that table. If both directions actually changed from 8 ms to 1 ms, the DSL component of a round trip would fall by about `2 × (8 − 1) = 14 ms`. Real framing delays, direction-specific settings, queues and routing determine the observed ping.

The same early guides described an initial **roughly ten-day** period of more active evaluation followed by ongoing monitoring. It wasn't ten days of physical-layer handshake, or a promise that settings froze on day eleven. Don't assume later diagnosis-driven policies used the same timers or settings.

### Why speed can change without a new band plan

At fixed received SNR, a lower target margin leaves more of the signal budget for bits. Try the repository's illustrative [gap loader](../../bitloading.py):

```python
from bitloading import tone_bits
for target in (12, 9, 6):
    print(target, tone_bits(40, margin_db=target))
```

This example gives 6, 7 and 8 bits on a 40 dB tone. Those are **example targets**, not a recovered Chorus policy. The margin shown on a modem after a noisy evening isn't necessarily the target used at training. A higher rate or lower margin reading on its own doesn't identify a DLM change.

## Reading an old modem screenshot

1. Record `8b` or `17a`, both sync rates, uptime and the date. Check which plan was in use before comparing profiles across years.
2. Look for US1 beginning near **3.0 or 3.75 MHz** in the negotiated band boundaries. A gap in a downstream-only graph can be upstream spectrum, a notch or unusable tones. Boundaries are stronger evidence than a single zero-bit tone.
3. Compare actual delay and INP **in each direction**, plus target margin if exposed. Don't infer a DLM number from ping alone or apply the early table blindly to a [retransmitting](ginp.md) line.
4. Save [errored seconds, severe seconds and unavailable time](unavailable-seconds.md), retrain reasons and rates over comparable intervals. A rate change after a reboot may reflect different noise at sync, not a new operator policy. [Bit swaps and SRA](gdmt-rate-changes.md) are separate mechanisms too.
