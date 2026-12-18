[xDSL wiki](README.md) · [JetStream hardware](new-zealand-adsl.md) · [PTC 273 test profiles](telecom-nz-adsl-profile.md) · [Chorus DLM](chorus-nz.md) · [ATM and PTM](transport.md)

# From JetStream to Enhanced UBA: why the old modem still worked

An NZ ADSL modem could keep sending PPP over ATM on **0/100** even when the ISP received PPP over Ethernet. The DSLAM could perform the conversion. The parallel bridged Ethernet service used **0/110** on the same copper pair. The two circuits shared a bandwidth allowance.

## The original JetStream settings

[Telecom Access Standards Newsletter 125, November 2000, §2](https://web.archive.org/web/20101208182819id_/http://www.telepermit.co.nz/nl125.html) reported more than 9,000 connections, mostly Nokia. It specified G.dmt or T1.413 Issue 2 rather than G.lite, PPPoA, **VPI 0 / VCI 100**, VC multiplexing. It explicitly warned about imported modems defaulting to **8/35**. A modem could train successfully on copper while selecting the wrong virtual circuit. The [setup sheet](https://web.archive.org/web/20101227125917id_/http://www.telepermit.co.nz/ADSLModemsetup.html) also describes the ISP realm and single-address NAT arrangement.

Chorus's [Basic UBA product guide](https://web.archive.org/web/20170419041642id_/https://sp.chorus.co.nz/sites/default/files/files/Basic_UBA_product_user_guide.pdf), Appendix B.1.4, still lists 0/100, VC-Mux and G.dmt Annex A, plus **13 maximum upstream bits per tone**, PPP compression off, PAP and a 1,500-byte Ethernet MRU example. Thirteen is a modem setting, not the ITU constellation maximum. On the bench's 25 upstream tones, `25 × 13 × 4000 = 1,300,000 bit/s` before coding and framing. It isn't a promised upload rate.

### Run the sampled G.dmt link

```python
from gdmt_init import Profile, initialize
from tools.nz_pppoa import packet

p = Profile(n_up_max=13, aal5_vci=100,
            aal5_down=(packet(1500), packet(1479, 1)),
            aal5_up=(packet(40, reverse=True),))
r = initialize(profile=p, noise=0.005)
assert r.link_up
assert r.downstream['aal5_packets'] == p.aal5_down
assert r.upstream['aal5_packets'] == p.aal5_up
```

[gdmt_init.py](../../gdmt_init.py) also accepts `--aal5-vci 100` with `--aal5-down FILE` and/or `--aal5-up FILE`. Supply the complete AAL5 input, including the PPP protocol field. The override is for first-bearer packet traffic only. Without it, the bench retains 0/35 down and 0/36 up. The example exercises modem training, modulation, ATM and AAL5, not PPP authentication, TCP connection establishment or real operator equipment.

## Two services on one pair

The [Chorus Enhanced UBA product user guide, May 2016 (DOCX)](https://web.archive.org/web/20170419043639id_/https://sp.chorus.co.nz/sites/default/files/File/EUBA%20product%20user%20guide.docx), §§9.5 and 9.11, describes parallel access channels:

| Customer-side ATM PVC | What goes inside AAL5 | What the provider sees |
| --- | --- | --- |
| **0/110** | RFC 2684 LLC/SNAP bridged Ethernet, 802.1Q VLAN 10; priority 0 for best effort or 6 for real time | Bridged service; example handover VLAN pair `5/206` |
| **0/100** | Optional legacy RFC 2364 PPPoA VC-Mux | DSLAM converts to PPPoE, best effort only, separate C-VID offset by 1,600; example `5/1806` |

**VLAN 10 isn't VCI 10** and it isn't the handover C-VID. PPPoE was optional on the bridged channel. The guide gives a maximum 1,500-byte IP packet there without PPPoE, or 1,492 with it. The PPPoA compatibility feature itself specifies IP MTU 1,492 and PPP MRU 1,500. Don't blindly transfer an old Basic UBA MTU to the converted service.

Run [tools/nz_pppoa.py](../../tools/nz_pppoa.py):

```sh
python3 -m tools.nz_pppoa --large
python3 -m tools.nz_pppoa --metres 3000 --delay 16
```

This second experiment uses [the PTC 273 ADSL2+ framing search](telecom-nz-adsl-profile.md), **not** the sampled G.dmt call. It alternates ATM cells from the two PVCs through one scrambler and PMS-TC path, then delineates and reassembles by address. At 1,492 IP bytes it recovered **8/8 on 0/100 and 8/8 on 0/110**, byte for byte. A simultaneous filter for 8/35 accepted none. This tests multiplexing, not the operator's PPP conversion, QoS scheduler or admission controls.

### Why 1,492 fits so neatly

In this example the two packets have the same IP bytes and **both cost 32 ATM cells**, despite different encapsulations:

| Bytes counted towards the 48-byte cell payloads | VC-Mux PPPoA | Bridged PPPoE |
| --- | ---: | ---: |
| IP | 1,492 | 1,492 |
| Uncompressed PPP protocol ID | 2 | 2 |
| PPPoE session header | — | 6 |
| Tagged Ethernet header | — | 18 |
| LLC/SNAP + pad, no preserved LAN FCS | — | 10 |
| AAL5 trailer | 8 | 8 |
| AAL5 padding | 34 | 0 |
| **Total** | **1,536** | **1,536** |

See [RFC 2364 §5](https://www.rfc-editor.org/rfc/rfc2364#section-5), [RFC 2684 §5.2](https://www.rfc-editor.org/rfc/rfc2684#section-5.2) and [RFC 2516 §5](https://www.rfc-editor.org/rfc/rfc2516#section-5). The bench chooses bridged PID `00 07` and an already established PPPoE session. Neither the 34 padding bytes nor the five header bytes per cell carry IP data.

### How an upload limit can slow downloads

On a conventional PPPoA path, 1,500 IP bytes with no IP/TCP options carry 1,460 TCP data bytes and need 32 cells. A 40-byte TCP ACK needs **two**: `40 + 2 + 8 = 50`, just over one cell. Let `d` and `u` be the two framed bearer rates in bit/s and `a` the number of data segments per ACK. The ideal TCP payload ceiling is:

```text
min(d / (32 × 53 × 8), u × a / (2 × 53 × 8)) × 1460 × 8
```

At the simulated 23,999.89 / 1,198.93 kbit/s bearer, one ACK per segment limits download to **16.51 Mbit/s**; one per two segments allows **20.66 Mbit/s**. At 3 km the 8 ms run is downstream-limited to **3.08 Mbit/s** either way. These are steady-state accounting bounds, not measured TCP speeds. The simulator doesn't model congestion control, other uploads or delayed-ACK timers.

With VC-Mux, 1,478 IP bytes fill exactly 31 cells; 1,479 require 32. The tool shows that smaller packets can win when download cells are scarce but lose when ACK capacity is scarce. This isn't a blanket recommendation to change MTU.

## What HIGH, LOW and OFF actually meant

The Enhanced UBA guide §§6.1–6.2 and service specification table give these **general** interleaving labels. The real-time packet delay figures are separate from the interleaving component and exclude serialisation.

| Setting | Interleaving down/up | Real-time mean one-way packet delay down/up |
| --- | ---: | ---: |
| HIGH (default) | 16 / 0 ms | 20 / 4 ms |
| LOW | 8 / 0 ms | 12 / 4 ms |
| OFF | 0 / 0 ms | 4 / 4 ms |

In this table HIGH → OFF changes the round-trip interleaving contribution by **16 ms**, not 32. **EUBA 0 was an explicit exception**: HIGH mapped to Basic UBA Normal, while *both* LOW and OFF mapped to Basic UBA Fast, with a 64 kbit/s sync threshold. Basic UBA §3.8 offered on/off, default on. The [UBA service description](https://web.archive.org/web/20170419043833id_/https://sp.chorus.co.nz/sites/default/files/File/EUBA%20Service%20Description.pdf) §§3.14–16 and 4.14–16 describes on/off for Basic and high/low for Enhanced; the product guide adds detail on OFF. None of this identifies a VDSL `DLM-n` or a particular interleaver depth.

The guide explicitly preferred ADSL2+ and warned that plain G.992.3 support wasn't guaranteed on all ports. **A mode required of a Telepermit test modem need not have been offered on every service.**

## Why a 90 kbit/s voice class can cost 106 kbit/s on the line

The guide suggests EUBA 90 for G.711 and uses a 200-byte packet metric. Take 20 ms of 64 kbit/s audio: 160 bytes, plus 12 RTP, 8 UDP and 20 IPv4 bytes. Use the bridged channel with direct IPv4, no PPPoE, priority 6 and VLAN 10 (`TCI = 0xc00a`). At 50 packets/s in one direction:

| Accounting boundary | Bytes per packet | kbit/s |
| --- | ---: | ---: |
| Audio | 160 | 64.0 |
| IPv4 packet | 200 | 80.0 |
| Single-tagged Ethernet including FCS | 222 | 88.8 |
| ATM cells, bridged PID `00 07` | 5 × 53 | 106.0 |

For the final row, omit the LAN FCS and add the 10-byte RFC 2684 prefix and 8-byte AAL5 trailer: `ceil((200 + 18 + 10 + 8) / 48) = 5`. A real-time allowance at one layer isn't the number of raw line bits required to carry it. This illustrates the distinction, not a determination of the exact bytes counted by a particular policer.

## What a 56.4 dB pass actually meant

Both guides use estimated **160 kHz cable loss** for historical prequalification. The Enhanced variant numbers are real-time traffic allowances in **kbit/s**, not DSL sync caps. The guide gives different upstream figures for service availability and the derived prequalification table; retain both rather than substituting one for the other.

| Service | Stated minimum upstream kbit/s | Prequalification table up/down kbit/s | Loss ceiling |
| --- | ---: | ---: | ---: |
| Basic FS/FS | 64 | 64 minimum | 56.4 dB |
| EUBA 0 | 64 | — | 56.4 dB |
| EUBA 40 / 90 | 256 | 288 / 2,048 | 56.4 dB |
| EUBA 180 | 360 | 430 / 2,048 | 48.7 dB |

For comparison, find the first whole metre above each ceiling on straight [G.996.1 PIC](../../g9961.py), then subtract one. This isn't a calibration to NZ plant.

```python
from g9961 import Loop
for gauge in (24, 26):
    def loss(m):
        return Loop('PIC', [('section', gauge, m)]).loss_db(160000)
    print(gauge, [next(m for m in range(1, 8000) if loss(m) > db) - 1
                  for db in (10.8, 15, 48.7, 56.4)])
```

| Gauge | Earlier VDSL 10.8 | Later VDSL 15 | EUBA 180 48.7 | Basic / other EUBA 56.4 |
| --- | ---: | ---: | ---: | ---: |
| 24 AWG | 1,241 m | 1,722 m | 5,582 m | 6,464 m |
| 26 AWG | 897 m | 1,242 m | 4,025 m | 4,660 m |

A pass didn't certify the rate, wiring or noise environment. [Later ordering rules](chorus-nz.md) shifted towards speed prediction. In particular, adding a 75 m open branch 10 m before the end of a 3 km 26 AWG line changes modelled 160 kHz loss by only **0.48 dB** but cuts the gross ADSL2+ budget by **24%**:

```python
from g9961 import Loop
from tools.nz_adsl import capacity
for tap in (0, 75):
    loop = Loop('PIC', [('section', 26, 2990), ('tap', 26, tap), ('section', 26, 10)])
    print(round(loop.loss_db(160000), 2), 4 * capacity(loop, '2+', 'down'))
# 36.28 4480; 36.76 3400 (dB, gross kbit/s)
```

An open branch is not the same as a filter. [Telecom PTC 281](https://web.archive.org/web/20100602084511id_/http://www.telepermit.co.nz/PTC281.pdf) §§1.2.3–5 distinguishes **at least** 30 dB isolation to the phone at 32–200 kHz and 55 dB at 200–2,200 kHz from **at most** 1 dB bridging loss at 25–2,200 kHz. Annex A2.5 tests five filters together, not 1 dB per filter. See [bridged taps](loop-reach.md).

## A fast sync didn't guarantee a fast evening

The Enhanced guide's traffic-contract section describes best-effort local aggregation path bandwidth as the greater of **24 Mbit/s or 45 kbit/s × customer count** on the destination DSLAM. At 400 tails that formula gives 24 Mbit/s; at 800 it gives 36 Mbit/s. This was an aggregate contract, not a per-customer cap or necessarily the physical uplink speed. Basic UBA Appendix A.1.1 separately used **32 kbit/s × customer count** to dimension the aggregate handover and described a 99.9% probability of at least 32 kbit/s average downstream over a 15-minute period on demand. That gives 12.8 Mbit/s for 400 customers. The two formulas refer to different products and points in the network; neither is a DSL sync rate.

Chorus's [September 2016 *Congestion free networks*](https://web.archive.org/web/20170419040719id_/https://sp.chorus.co.nz/sites/default/files/File/Congestion%20free%20networks%20white%20paper.pdf), pp. 4–5, used a different measure: under 95% average utilisation over 15 minutes on internal network interfaces, excluding access lines and provider handovers. It also noted roughly 2% of broadband customers on legacy technology where limited backhaul could cause peak-time congestion. Neither definition rules out short queues or [constrained rural equipment](new-zealand-adsl.md).
