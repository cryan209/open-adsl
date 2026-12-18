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

**[Run the speed comparison](chorus-nz-speeds.md)** on the three loop lengths Chorus tested. A short line could gain speed in *both* directions because the migration also removed a 10 Mbit/s upstream restriction.

The ADSL wholesale options **HIGH / LOW / OFF** had their own meanings, including an EUBA 0 exception. See [JetStream and UBA](nz-uba.md) for the archived ordering guides, 160 kHz loss screens and two ATM circuits.

## The New Zealand timeline

- **2010:** Telecom's [PTC 274](https://web.archive.org/web/20100602093818id_/http://www.telepermit.co.nz/PTC%20274_May-2010.pdf) lists IKANOS CO-5 release ISR 3.7.3, 997, 8b and 17a. This identifies a specified DSLAM environment, not every card later deployed. For the earlier Nokia network see [JetStream](new-zealand-adsl.md).
- **26 November 2012:** [Telecom's multi-ADSL test profile](telecom-nz-adsl-profile.md) specifies 12 dB target margins, 8 ms maximum delays, two-symbol minimum protection and reach-extended ADSL2 Mode 2. This predates the Ethernet ADSL DLM rollout; it isn't a list of DLM levels.
- **29 January 2015:** [Chorus's original modem call](https://web.archive.org/web/20180216002842id_/https://sp.chorus.co.nz/product-update/increasing-our-vdsl-coverage-and-speed-band-plan-change) called NZ the last country using 997 *exclusively*. It cited the cost of 997-specific fixes and upgrades as well as reach, speed and modem choice. This is Chorus's contemporary market assessment, not a claim that nobody else used 997.
- **29 May 2015:** [Chorus's lab report](https://web.archive.org/web/20180216002330id_/https://sp.chorus.co.nz/product-update/increasing-our-vdsl-coverage-and-speed-band-plan-change-update) covers both profiles on both plans, two card generations and 100, 800 and 1,000 m. Download improved at all tested distances; one card generation gained less. Short loops gained upload with the restriction removed; longer ones mostly lost a little. All tested modems automatically resynced. The change didn't retrain ADSL ports.
- **5 November 2015:** [Informer 295](https://web.archive.org/web/20170423182951id_/https://sp.chorus.co.nz/product-update/vdsl-band-plan-change) planned a phased software reconfiguration of 7,000 ISAMs before 18 December. [Telepermit, 16 March 2016](https://web.archive.org/web/20160402122502id_/http://www.telepermit.co.nz/news.html) confirms most DSLAMs changed in the second half of 2015 and identifies **997E17-M2x-A (B7-9) → 998ADE17-M2x-A (B8-11)**.
- **2016:** [March PTC 274](https://web.archive.org/web/20170407233317id_/http://www.telepermit.co.nz/PTC%20274_March-2016.pdf) specifies B8-11 with both 8b and 17a. In §6.8 the modem must average at least 60% of a reference modem's rate in **each** direction over two tests each, no more than five minutes between tests. The 2010 test measured downstream only. This was equipment acceptance, not a subscriber minimum.
- **28 April 2016:** [Informer 353](https://web.archive.org/web/20170520083637id_/https://sp.chorus.co.nz/product-update/vdsl-coverage-extension) announced a prequalification change from **10.8 to 15 dB at 160 kHz**, estimating coverage would rise from 66% to 80%. That's a loss screen, not a target noise margin or a fixed distance.
- **From 3 April 2017:** [Chorus's rollout schedule](https://web.archive.org/web/20170419042905id_/https://sp.chorus.co.nz/product-update/adding-dynamic-line-management-ethernet-based-adsl) adds DLM to Ethernet-based ADSL and upgrades existing VDSL DLM. It starts with 100,000 ADSL lines each on 3 and 5 April; VDSL preparation was staged for Kāpiti on 7 April and elsewhere on 29 April. In the preceding **Wairarapa trial**, Chorus reported average download up 12% across lines, VDSL upload up 40%, unchanged ADSL stability and half as many unstable VDSL lines. These aren't 2015 band-plan results.
- **December 2017:** [Beckenham trial, eSPM screenshots and the zero-touch experiment](chorus-nz-vectoring.md). Chorus reported both vectoring and G.INP on VDSL. A line could protect its neighbours without receiving vectoring gain itself.
- **April 2018:** [Chorus's vectoring trial 2](https://web.archive.org/web/20190220201339id_/https://sp.chorus.co.nz/product-update/vectoring-rollout-increase-speed-and-stability-vdsl) reports mean downstream **56.8 → 67 Mbit/s** with 120/30 maxima to work around a DSLAM limitation. Lines previously below 30 upstream gained 1.9 Mbit/s upstream on average; those above lost 9.5. The notice also describes a separate 100 Mbit/s group for certain modem models. [Vectoring](vectoring.md) cancels coordinated crosstalk; it doesn't remove rate limits.
- **5 December 2018:** [New ordering rules](https://web.archive.org/web/20200211025432id_/https://sp.chorus.co.nz/product-update/we-are-improving-copper-broadband-prequalification) shifted prequalification towards predicted speeds using network analytics and historical data. A technically possible VDSL upgrade with little predicted improvement could become *Inconclusive*. The 2016 attenuation screen alone can't reproduce later qualification decisions.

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

Use `997E17` in [phy.py](../../phy.py) for the historical extended plan. Plain `997` still ends at 12 MHz.

```python
from phy import g993_2

for profile in ('8b', '17a'):
    old = g993_2(profile, '997E17')
    new = g993_2(profile, '998ADE17')
    print(profile, len(old.downstream), len(old.upstream),
          len(new.downstream), len(new.upstream))
```

| Profile | 997 family down / up | 998ADE family down / up |
| --- | ---: | ---: |
| 8b | 1,115 / 927 | 1,603 / 363 |
| 17a | 1,579 / 2,511 | 2,916 / 1,174 |

These are **candidate tones**, not bit rates. The example includes US0, applies the bench's band-edge convention, and ignores guard tones, notches, power shaping and line loss. An upstream tone at 16 MHz that never carried any bits costs nothing to give up. A newly available downstream tone at 3.45 MHz may be worth several bits per symbol. An upload decrease was possible, not inevitable. Don't read the old description of 997 as *symmetrical* as a guarantee of equal sync rates.

## What DLM did differently

DLM is the operator's longer-term control loop. It can observe stability across many intervals and select a configuration for the line. The modem then trains or adapts within the limits it has been given. **A line can change latency while staying on the same VDSL2 profile and frequency plan.**

Examples of the available controls are target noise margin, maximum interleaving delay, minimum impulse noise protection (INP) and rate bounds. [G.997.1 §§7.2–7.3](https://www.itu.int/rec/T-REC-G.997.1-201902-I/en) defines measurements and configuration parameters. It doesn't say how many errors should cause Chorus to move a line from one named DLM setting to another.

### Two generations of control

Chorus's [November 2016 DLM explainer](https://web.archive.org/web/20170419043948id_/https://sp.chorus.co.nz/sites/default/files/File/What%20is%20dynamic%20line%20management.pdf) identifies Alcatel-Lucent **5530 NA-C**. The old system used stability and switch history to choose among predefined profiles. Selective validation could react in one minute after at least ten seconds active; normal operation checked daily. Chorus explicitly said it did not use the module's dynamic spectrum management dimension.

The [September 2016 VDSL guide](https://web.archive.org/web/20170419/https://sp.chorus.co.nz/sites/default/files/files/VDSL%20product%20user%20guide.pdf) §§3.1.1–2 describes DLM working *within* a selected spectrum profile. It calls the default `998E` and reserves `998ADE17` for suitable short loops (attenuation corresponding to about 200 m or less). That's historical provisioning language, not a universal 17a threshold. For actual frequency boundaries use the technical tables above.

The [diagnosis-driven DLM FAQ](https://web.archive.org/web/20170419/https://sp.chorus.co.nz/sites/default/files/files/diagnosis_driven_DLM_FAQs.pdf), pp. 1–4, describes **5530 version 9.1**. Its eSPM screenshot shows `EUBA-FAST-ddDLM` as a service template. The new controller could switch **8b ↔ 17a** and tune directions independently, e.g. stabilise upload while raising download.

- It checked daily, validated a change and reverted an unsuccessful one. Optimising resyncs were scheduled for **4–6 am**. The FAQ says up to ten days to steady state, with monitoring continuing. Neither a port refresh nor modem power loss restarted this controller.
- It lists target margin **6–12 dB**, minimum INP **2 symbols**, maximum interleaving delay **8 ms** and maximum PSD printed as `−40 dBm`. The latter lacks a per-Hz unit; don't substitute it for an Annex B mask. The FAQ also says “11” but enumerates `4 DS + 4 US + Op Mode`; that doesn't identify eleven separate controls.
- Chorus describes changing margin rather than directly setting a sync rate in NZ. A modem-locked margin could limit optimisation. The FAQ's `>10 resyncs within 24 hours` is a **fault-reporting example**, not a published profile-switch threshold.

### Remember DLM-1 through DLM-8?

The early NZ [Geekzone *VDSL Performance & Tuning* guide](https://www.geekzone.co.nz/forums.asp?topicid=105744) and [GP Forums guide](https://www.gpforums.co.nz/please-read-important-vdsl-information-t472725.html) circulated this mapping. It is **historical community documentation**, not an official or timeless configuration table. The values below are the published delay labels in milliseconds, not a numerical interleaver depth or a measured Internet ping.

| Reported delay | INP 0 | INP 1 | INP 2 | INP 4 |
| ---: | --- | --- | --- | --- |
| 1 ms | DLM-1 | — | — | — |
| 8 ms | DLM-2 | DLM-4 | DLM-6 | — |
| 16 ms | DLM-3 | DLM-5 | DLM-7 | DLM-8 |

The numbers don't form a simple latency ladder. **DLM-3 → DLM-4** meant *less* nominal delay but *more* required impulse protection in that table. If both directions actually changed from 8 ms to 1 ms, the DSL component of a round trip would fall by about `2 × (8 − 1) = 14 ms`. Real framing delays, direction-specific settings, queues and routing determine the observed ping.

A question in the later FAQ refers to *nine* VDSL DLM profiles. It doesn't identify a ninth setting or validate this eight-entry community table. Don't use the table to decode a diagnosis-driven line.

### Why speed can change without a new band plan

At fixed received SNR, a lower target margin leaves more of the signal budget for bits. Try the repository's illustrative [gap loader](../../bitloading.py):

```python
from bitloading import tone_bits
for target in (12, 9, 6):
    print(target, tone_bits(40, margin_db=target))
```

This example gives 6, 7 and 8 bits on a 40 dB tone. These examples span the FAQ's range; they don't establish a three-step switching policy. The margin shown on a modem after a noisy evening isn't necessarily the target used at training. A higher rate or lower margin reading on its own doesn't identify a DLM change.

## Reading an old modem screenshot

1. Record `8b` or `17a`, both sync rates, uptime and the date. Check which plan was in use before comparing profiles across years.
2. Look for US1 beginning near **3.0 or 3.75 MHz** in the negotiated band boundaries. A gap in a downstream-only graph can be upstream spectrum, a notch or unusable tones. Boundaries are stronger evidence than a single zero-bit tone.
3. Compare actual delay and INP **in each direction**, plus target margin if exposed. Don't infer a DLM number from ping alone or apply the early table blindly to a [retransmitting](ginp.md) line.
4. Save [errored seconds, severe seconds and unavailable time](unavailable-seconds.md), retrain reasons and rates over comparable intervals. A rate change after a reboot may reflect different noise at sync, not a new operator policy. [Bit swaps and SRA](gdmt-rate-changes.md) are separate mechanisms too.
