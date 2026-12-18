[xDSL wiki](README.md) · [Training and showtime](signals.md) · [Line statistics](line-stats.md)

# ATM, PTM and packet overhead

A modem can be in showtime while every website is unreachable. **Sync** means the modems agree on a physical link. Above that, the two ends must agree on how to carry traffic, and the router still needs a working network connection.

```text
Example ADSL path:   packet → AAL5 → ATM cells ─┐
                                               ├→ DSL framing and coding → DMT → copper
Example VDSL2 path:  Ethernet frame → PTM ──────┘
```

These are common pairings and the examples used here, not definitions of ADSL and VDSL2. PPP over Ethernet (PPPoE) is a separate choice: seeing PPPoE doesn't identify the underlying DSL transport.

## ATM: count whole cells

For an operator example, [Telecom NZ and Chorus UBA](nz-uba.md) carried PPPoA on 0/100 and bridged Ethernet on 0/110. The experiment multiplexes both on one bearer and shows how upstream TCP ACK cells can limit downloads.

**Asynchronous Transfer Mode** uses 53-byte cells, each with a 5-byte header and 48 bytes of payload. A virtual path and channel identifier (**VPI/VCI**) selects the connection. **AAL5** adapts variable-length packets to the cells. It adds padding and an 8-byte trailer that includes the length and a CRC.

For an input of `n` bytes handed directly to AAL5:

```text
cells = round up ((n + 8) / 48)
ATM bytes = cells × 53
```

| AAL5 input | Padding | Cells | ATM bytes |
| ---: | ---: | ---: | ---: |
| 40 bytes | 0 | 1 | 53 |
| 41 bytes | 47 | 2 | 106 |
| 1,500 bytes | 28 | 32 | 1,696 |

That one extra byte in the second row costs a whole cell. In the last row the input occupies **88.4%** of the ATM bytes. A 1,500-byte IP packet may have additional encapsulation **before** AAL5, so count at the right boundary.

Trace it in [aal5.py](../../aal5.py) and [atm.py](../../atm.py), or [send a file through the G.dmt bench](../../STARTUP.md#sending-binary-packets-over-atm).

With [ADSL G.INP](adsl-ginp.md), a retransmitted unit can contain multiple whole ATM cells. In the [retry lab](adsl-ginp-lab.md), the modem only needs a second copy of the middle 15 cells of a 32-cell packet. The usual ATM payload scrambler is disabled in this mode.

## PTM: count blocks, not cells

**Packet Transfer Mode** can carry Ethernet frames without chopping them into ATM cells. The bench uses 64/65-octet encapsulation: a full data block carries 64 data octets with one sync octet. The ratio `64/65 ≈ 98.46%` describes that block alone. Packet boundaries, checks, idle time and higher-layer headers also matter. See [ptm_tc.py](../../ptm_tc.py) and its [round-trip tests](../../test_ptm_tc.py).

## Can one frame use two lines?

Yes. [G.998.2 Ethernet bonding](bonding.md) splits frames into fragments and reassembles them across DSL pairs. The faster line can deliver later fragments while an earlier one is still arriving on the slow line. That's why a bonding group has a differential delay budget as well as a rate budget.

## Which rate are you comparing?

* **Gross mapped bits:** sum the [bits on the tones](signals.md) over time. Some carry framing and error protection.
* **Net DSL data rate:** the bearer rate reported by many modems. Check the vendor's definition before subtracting overhead that's already been removed.
* **Application goodput:** useful bytes delivered per second. Encapsulation, retransmissions, congestion and Wi-Fi can all reduce it.

For example, 80 Mbit/s is 10 MB/s before further overhead. If the modem stays at 80 Mbit/s while a wired download slows only at peak times, compare [error counter changes](line-stats.md) over that interval before attributing the slowdown to copper.
