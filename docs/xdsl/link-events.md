[xDSL wiki](README.md) · [Training and showtime](signals.md) · [Line statistics](line-stats.md)

# What the modems say when a line goes wrong

Three log entries that sound like disconnects mean very different things. **SOS** tries to keep a VDSL2 link up. **L2** keeps an ADSL2 link carrying traffic at reduced power. A **dying gasp** reports that the subscriber modem is losing electrical power.

## VDSL2: Save Our Showtime

That's the expansion of **SOS** in G.993.2. Imagine a source of interference switching on across hundreds of tones. Moving a few bits between tones might not be enough, and describing every individual change could take too long over an already struggling link.

| Online change | What the receiver asks for |
| --- | --- |
| Bit swap | Redistribute the bits without changing the total rate. |
| Seamless rate adaptation (SRA) | Change the rate and revise the allocation without restarting initialization. |
| SOS | Quickly cut loading across groups of tones to preserve showtime. Refine the result with SRA if needed. |

An SOS request uses a **four-bit reduction per tone group**. A group of tones carrying `9, 8, 7, 6` bits with a reduction of two becomes `7, 6, 5, 4`. One number describes four changes. The receiver gives up eight bits per data symbol in this example. The reduction needn't be identical across groups. There's a catch: if subtracting two would take a tone from three bits to one, SOS sets it to **zero**, not one. It doesn't create new one-bit loadings. Tones reserved for the robust overhead channel are exempt from the group reduction.

### What triggers it?

Under the standard trigger, **both** the percentage of persistently degraded tones and the normalized CRC anomaly count must exceed configured thresholds in the same time window. A low margin reading alone isn't the trigger. With SOS enabled, setting `SOS-TIME` to zero disables the standard trigger but permits vendor-specific criteria.

Suppose the standard trigger fires with 200 degraded tones. That's more than 128, so the receiver must request SOS. With just 40 degraded tones and an SRA request taking less than 100 ms to transmit, it can choose SOS or SRA. With no other online reconfiguration outstanding, the request must appear on the line in less than 128 ms after the criteria become valid. **That is a request deadline, not a recovery-time guarantee.**

A successful SOS can still involve some bit errors during the transition. Look for uninterrupted DSL uptime, a change in rate and an increment in the successful SOS counter. A rate drop alone can't distinguish SOS from ordinary SRA. Under reinitialization policy 0, even successful rescues count towards a configured threshold in successive 120-second windows, starting with the first success. Repeated rescues can therefore precede a retrain.

### How does the request get through a noisy link?

VDSL2 can negotiate a **robust overhead channel (ROC)**. In single-latency-with-ROC mode, latency path 0 carries only overhead. Its bits don't share subcarriers with path 1's payload bits. The control traffic can therefore use different tones from the data it needs to reconfigure. ROC is optional; seeing SOS in a log doesn't establish that ROC was negotiated.

The bench's [online reconfiguration implementation](../../vdsl2_olr.py) is a bit-swap example, not an SOS simulator. For SOS see G.993.2 §§11 and 13.3–13.4.4, for ROC §§9.5.3.1–2, and for restart policy Table 12-3.

## ADSL2: waking up without a retrain

| Link state | Downstream | Upstream |
| --- | --- | --- |
| L0 — full on | Normal traffic | Normal traffic |
| L2 — low power | Reduced-power signal carrying background data | Normal data-carrying signal |
| L3 — idle | No signal | No signal |

L2 is asymmetric. The subscriber can still send normally. If downstream demand exceeds the reduced rate, the network end initiates a return to L0. **Either end needing a bit swap also forces a return to L0** before the swap. An L2 exit isn't proof that somebody started a large download.

The exit marker uses two data-symbol positions: `SS-REVERB` followed by `SS-SEGUE`. What if a periodic sync symbol is due in between? The standard spells out this exact case:

```text
position     66         67          sync          0          1
on the wire  data A     SS-REVERB   sync (L2)     SS-SEGUE   data B
```

Data A and B must still be consecutive frames from the framing layer. The marker occupies time without discarding the next two frames. By contrast, an L3 link needs initialization to carry traffic again. L3 by itself doesn't tell you whether the modem still has electrical power.

See G.992.3 §8.7, Table 9-31 and §§9.5.1–9.5.3. Link power states are different from the numbered training states in a [startup trace](../../STARTUP.md).

VDSL2 has a separate [two-stage low-power procedure](vdsl-low-power.md). A receiver detecting repetitive impulse noise can request a return from L2.2 to L2.1 even without new user traffic.

## ADSL: a last message before power fails

A subscriber modem can report **loss of power (LPR)** before its signal disappears. A technician looking at the network end can then distinguish a reported power problem from an unexplained loss of signal. The signalling changed between generations:

| | G.dmt (G.992.1) | ADSL2 (G.992.3) |
| --- | --- | --- |
| What the subscriber sends | At least six consecutive unsolicited `DGASP` messages, opcode `0xE7`, over the embedded operations channel (EOC) | The normally high LPR indicator goes low for at least three consecutive transmissions |
| What the network looks for | At least four gasps in twelve aligned upstream EOC bytes (six messages) | At least two zeros in three consecutive LPR indicators |

[SHDSL](shdsl-lab.md) has a related warning in its 6 ms frame. The remote end drives the normally high `ps` (power status) bit low for at least one frame and preferably three consecutive frames. Regenerators pass the bit through (G.991.2 §7.1.2.5.3). The current symbol lab sets this indicator to normal.

In G.dmt the network doesn't acknowledge the gasp. In ADSL2 the shutdown sequence at the network end looks for far-end LPR followed by local loss of signal. A gasp reports a supply problem **at the modem**; it can't tell whether a power adapter failed, someone pulled the plug or the whole street went dark. No gasp doesn't rule out a power failure either: the warning still needs time and a functioning upstream path.

Run the [G.dmt EOC test](../../test_oam.py) from the repository root to see the subscriber queue six gasps and the network assert LPR:

```sh
python3 -m unittest test_oam.EocProtocolTests.test_dying_gasp
```

See [the standards catalogue](../../specs/README.md) for the editions used here: G.992.1 §9.2.5.4 and Table 9-2; G.992.3 §8.12.2 and §9.5.3.2; G.993.2 (02/2019) for the VDSL2 procedures above.
