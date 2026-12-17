[xDSL wiki](README.md) · [ATM and PTM](transport.md) · [G.hs capabilities](ghs-capabilities.md) · [Vectoring](vectoring.md)

# One Ethernet frame, two telephone pairs

**Bonding can split a single Ethernet frame across multiple DSL lines.** A single download can therefore use both pairs without the server knowing that two modems are involved. That's different from a router assigning whole TCP connections to different WAN ports. It also explains why a perfectly synchronized second pair might not be usable in the group.

```text
                        ┌─ fragment → DSL line A → fragment ─┐
Ethernet frame → split ─┤                                    ├─ reassemble → frame
                        └─ fragment → DSL line B → fragment ─┘
```

Each pair has its own physical transceiver and line conditions. [Vectoring](vectoring.md) coordinates interference between pairs; it doesn't merge their payloads. [G.INP](ginp.md) repeats damaged units; it doesn't create another physical path. All three solve different problems.

## Four similar recommendation numbers

| Recommendation | What it does |
| --- | --- |
| [G.998.1](https://www.itu.int/rec/T-REC-G.998.1/en) | ATM-based multi-pair bonding |
| [G.998.2](https://www.itu.int/rec/T-REC-G.998.2-201811-I/en) | Ethernet-based multi-pair bonding |
| [G.998.3](https://www.itu.int/rec/T-REC-G.998.3/en) | Multi-pair bonding using time-division inverse multiplexing |
| [G.998.4](https://www.itu.int/rec/T-REC-G.998.4-201811-I/en) | Improved impulse-noise protection; **not** a fourth bonding format |

The rest of this page uses **G.998.2 (11/2018)**. Its §6.2.2 reuses the IEEE 802.3ah **PME aggregation function** (PAF). A PME is a physical medium entity, the individual link being aggregated. The PAF segments frames on transmit and reassembles them on receive. Annex A covers 64/65-octet encapsulation. Don't apply [single-line PTM overhead](transport.md) to just the original Ethernet frame and assume the result accounts for fragment overhead too.

## Why the faster pair needs a buffer

Suppose the two links deliver 80 and 20 Mbit/s in the same direction. A 512-byte fragment takes 204.8 µs to serialize on the slower link. During that time, the fast link can deliver **16,384 bits**. Those later bits may have to wait for an earlier fragment.

Section 6.2.3 explains the inherited IEEE case with a 15,000-bit-time differential delay budget. Ignoring additional transceiver jitter, the transmitter needs:

```text
8 × slow-link fragment bytes × (fast rate / slow rate) ≤ 15,000
```

| Fast:slow | Cost of a 512-byte fragment in fast-link bit times | Fits this budget? |
| --- | ---: | --- |
| 1:1 | 4,096 | Yes |
| 2:1 | 8,192 | Yes |
| 3:1 | 12,288 | Yes |
| 4:1 | 16,384 | No |

At 4:1 the arithmetic ceiling is `floor(15000 / 32) = 468` whole bytes. That's an upper bound from this inequality, not a recommended scheduler setting. The maximum fragment size and maximum speed ratio can't simply be selected independently.

**DSL adds timing variation before the bonding layer even sees the bits.** Section 6.2.3 gives an estimate of the additional differential delay due to buffering, symbol timing and FEC. Use bits/s for rates and octets for `K_FEC`:

```python
slow, fast = 20_000_000, 80_000_000
K_FEC = 200  # illustrative data octets per FEC word
extra = (8*K_FEC/slow + 500e-6) * fast
print(round(extra))                       # 46,400 fast-link bit times
print(round((15_000 + extra)/fast*1e6))   # about 768 microseconds total
```

That's 61,400 bit times, equivalent to 7,675 bytes of serial data. This is an estimate, not an exact receive-memory requirement. The Recommendation's own note gives **about 65,000 bit times** for a 100 Mbit/s aggregate at 4:1 without transceiver jitter reduction. Unequal interleaving and processing delays also matter. A request to add a line can fail on differential delay even when each modem works perfectly alone.

The unit matters when comparing generations. Annex D's DTU encapsulation, applicable to technologies such as [G.fast](gfast.md), specifies **1,623,000 bit times**, about 1.623 ms at 1 Gbit/s, and provision for flow control when the receive buffer fills. It also describes a 32-bit ECS per DTU instead of a 16-bit TC-CRC per fragment. Don't read that as a VDSL2 receive-buffer requirement.

## Who decides which pairs belong together?

G.998.2 §§6.2.2 and 8 distinguish **discovery** from **membership**. The ordinary [G.994.1 handshake](ghs-capabilities.md) can carry a 48-bit remote discovery register and a 32-bit aggregate register in CLR. An optional five-bit PME identifier (`0…31`) lets the network identify individual lines during parallel initialization instead of adding them one by one and comparing register changes. The width of this identifier isn't a promise that a device can bond 32 pairs.

There's also an Ethernet control protocol, **BACP**. Table 2 makes the choice explicit: if both capability messages indicate BACP, MS selects it for group management; otherwise MS selects G.994.1-based discovery and aggregation. Selecting BACP doesn't eliminate the DSL handshake.

Annex C gives a useful diagnostic example. Label a link by its group ID at each end:

```text
pair A   (local 1, remote 100)
pair B   (local 1, remote 100)   eligible with A
pair C   (local 1, remote 101)   not eligible with A
```

The two ends don't have to use the same number as each other. **Each end must agree across the proposed members.** Eligibility alone doesn't guarantee admission; the rates and delays still have to work. BACP messages travel through the aggregate, so their successful reception doesn't prove that any particular member carried them.

## Can one pair go to sleep?

Yes. Section 9 explicitly considers extending the life of a backup battery. An ADSL2/2+ or VDSL2 device can orderly shut down part of the group, leave at least one line operating and later bring the other lines back without interrupting group service. Annex C describes why receive and transmit membership can have to change separately during a transition. The same guarantee shouldn't be assumed for a cable cut or a modem crash.

When diagnosing a sudden drop to roughly half speed, look at **individual line showtime, actual group membership, per-pair rates and delays, and whether removal was orderly**. A surviving IP session doesn't prove that both pairs stayed up. Conversely a working pair outside the group isn't automatically a copper fault. This is a standards walkthrough, not a bonded mode implemented by the Open ADSL packet bench.
