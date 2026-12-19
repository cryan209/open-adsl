# ITU-T ADSL specifications

The collection pins English editions for offline development and includes
the original G.hs and G.dmt corrigenda. ITU retains copyright. The PDFs are
stored in the Git-ignored `specs/pdfs/` directory. The catalogue links below
list the available amendments and corrections by recommendation.

```sh
sh specs/fetch.sh
sh specs/fetch.sh --check
```

The fetch script uses `curl`, `unzip`, and `shasum`. It checks each PDF
against the recorded SHA-256 digest before installing it. G.992.3 and
G.992.5 each come as an archive containing a core document and an Annex C
document.

## Implementation references

| Edition | Where it applies | Official files |
| --- | --- | --- |
| [G.994.1 (1999)](https://www.itu.int/rec/T-REC-G.994.1-199907-S/en) | G.hs handshake used by this bench. The PDF says 06/99 and the catalogue says 07/99. | [Base PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.994.1-199907-S%21%21PDF-E&lang=e&type=items), [Corrigendum 1](https://www.itu.int/rec/dologin.asp?id=T-REC-G.994.1-200004-S%21Cor1%21PDF-E&lang=e&type=items) |
| [G.992.1 (1999)](https://www.itu.int/rec/T-REC-G.992.1/en) | G.dmt. Annex A over POTS and [regional profiles](REGIONAL.md) B and C. | [Base PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.992.1-199907-I%21%21PDF-E&lang=e&type=items), [Corrigendum 1](https://www.itu.int/rec/dologin.asp?id=T-REC-G.992.1-200111-I%21Cor1%21PDF-E&lang=e&type=items), [Corrigendum 2](https://www.itu.int/rec/dologin.asp?id=T-REC-G.992.1-200207-I%21Cor2%21PDF-E&lang=e&type=items) |

| Implementation area | G.994.1 (1999) reference |
| --- | --- |
| A43 carriers and DBPSK in `ghs.py` | §6.1.1, Table 1, and §6.2 |
| Frame flags, FCS, and octet transparency in `ghs.py` | §8.2 through §8.4 |
| R-TONES-REQ through C-FLAG1 in `ghs_startup.py` and `ghs_pcm.py` | §3.4 for GALF and §11.1.1, Figure 14, for duplex startup |
| Capabilities and mode negotiation in `ghs_negotiation.py` | §§7 and 9, Transactions C and A (§10.1), Corrigendum 1 Table 11-1, and G.992.1 §§10.2–10.3 |
| PCM session cleardown in `ghs_pcm.py` | §11.3 and Figure 18 |

| Implementation area | G.992.1 (1999) reference |
| --- | --- |
| 512-point IDFT, cyclic prefix in `dmt.py` | §§7.11.2, 7.12, A.2.1, A.2.3 |
| Training signals and detectors in `gdmt_training.py` | §§10.4–10.5, A.3.1, A.3.4–A.3.7, Table A.1 |
| Channel analysis and exchange messages in `gdmt_messages.py` | §§10.6–10.9, Tables 10-5 to 10-19, A.3.8–A.3.9 |
| Initialization to SHOWTIME in `gdmt_init.py` | §§10.1.4, 10.4–10.9, Figures 10-5 and 10-6, A.3.2–A.3.3 |
| SHOWTIME data path in `gdmt_data.py`, `trellis.py`, `rs.py`, `atm.py` | §§7.2.3, 7.4–7.10, 8.4–8.10, 10.9.2.8 |
| Indicator bits, EOC, AOC and bit swap in `oam.py`, `maintenance.py` | Table 7-2, §§9.2–9.3, 11 |
| STM transport, synchronization control and NTR in `stm.py` | §§7.1, 7.3, 7.4.2, 8.4 |
| Failures and performance monitoring in `performance.py` | G.992.1 §§9.3–9.4, G.997.1 §§7.1–7.2 |
| Payload transfer delay check in `gdmt_init.py` | §§7.1.4, 7.2.2, 8.1, 8.2 |
| Clear EOC and the G.997.1 HDLC data link in `clear_eoc.py`, `oam.py` | §§9.1, 9.2.3.4, G.994.1 Table 11-a, G.997.1 §§6.1, 6.3, 6.4.1 |
| Overlapped spectrum, hybrid echo and echo canceller in `echo_cancel.py`, `gdmt_init.py` | §§10.1.2, 10.4.7, 10.5.4, 10.6.4, 10.7.6, A.1.2.3.1 |
| ATU state diagrams and persistent LOS/LOF in `lifecycle.py`, `performance.py` | Annex D (Figures D.1–D.2, Tables D.1–D.2), G.997.1 §7.2.1.1.5 |
| Bits and gains in `bitloading.py` | §§7.9.1, 7.10, 10.8.13, 10.9.14 |
| D/A converter in the MTPR test in `psd.py` | §§7.13.1–7.13.2, 8.13 |
| G.996.1 test loops, crosstalk and impulses in `g9961.py` | G.996.1 §§5.1.2–5.1.3, 6.1, 7, Figures 9 and 10, Tables 2, 5, 7, 35 and 36 |
| Annex F and G performance tests in `annex_fg.py` | Annexes F and G, with G.996.1 |
| ATU line interface and POTS splitters in `splitter.py` | A.4, Annex E (E.1, E.2) |

[COVERAGE.md](COVERAGE.md) lists every G.992.1 clause with its status on the bench.

## Related DSL recommendations

| Edition | Subject | Official file |
| --- | --- | --- |
| [G.961 (1993)](https://www.itu.int/rec/T-REC-G.961-199303-I/en) | [Basic-rate frame lab](../docs/xdsl/isdn-lab.md): Appendices I and II, MMS43 and 2B1Q | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.961-199303-I%21%21PDF-E&lang=e&type=items) |
| [G.991.1 (1998)](https://www.itu.int/rec/T-REC-G.991.1-199810-I/en) | [HDSL 2B1Q lab](../docs/xdsl/hdsl-lab.md): §§5.3–5.4, 6.2, Tables 2–6 and 18–19, Annex A; [CAP](../docs/xdsl/hdsl-cap.md) Annex B | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.991.1-199810-I%21%21PDF-E&lang=e&type=items) |
| [G.991.2 (2003)](https://www.itu.int/rec/T-REC-G.991.2-200312-I/en) | [SHDSL symbol bench](../docs/xdsl/shdsl-lab.md): §§6.1–2, 7.1–2 and Annex F (activation frame, synchronous PMS-TC, TC-PAM and precoder) | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.991.2-200312-I%21%21PDF-E&lang=e&type=items) |
| [G.992.2 (1999)](https://www.itu.int/rec/T-REC-G.992.2/en) | [G.lite fast retrain](../docs/xdsl/glite-lab.md): §§7, 11–12, Tables 5, 8, 25 and 42–44 | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.992.2-199907-I%21%21PDF-E&lang=e&type=items) |
| [G.992.3 (2009)](https://www.itu.int/rec/T-REC-G.992.3/en) | ADSL2 | [PDF archive](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.992.3-200904-I%21%21ZPF-E&lang=e&type=items) |
| [G.992.4 (2002)](https://www.itu.int/rec/T-REC-G.992.4/en) | Splitterless ADSL2 | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.992.4-200207-I%21%21PDF-E&lang=e&type=items) |
| [G.992.5 (2009)](https://www.itu.int/rec/T-REC-G.992.5/en) | ADSL2+ | [PDF archive](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.992.5-200901-I%21%21ZPF-E&lang=e&type=items) |
| [G.993.1 (2004)](https://www.itu.int/rec/T-REC-G.993.1-200406-I/en) | [QAM VDSL](../docs/xdsl/radsl-lab.md): I.2.2.3.1–2, Tables I.6–7 | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.993.1-200406-I%21%21PDF-E&lang=e&type=items) |
| [G.993.2 (2019)](https://www.itu.int/rec/T-REC-G.993.2/en) | VDSL2. Table 6-1 profiles, 10.4 DMT sizing and Annex B band plans in `phy.py`, `vdsl2_link.py`; clause 9 PMS-TC in `vdsl2_pmstc.py`; L.3 PTM-TC (with G.992.3 Annex N) in `ptm_tc.py` | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.993.2-201902-I%21%21PDF-E&lang=e&type=items) |
| [G.993.5 (2019)](https://www.itu.int/rec/T-REC-G.993.5-201902-I/en) | [VDSL2 self-FEXT vectoring](../docs/xdsl/vectoring.md): 6.2 pilot sequences, 7.2 and 7.4 error feedback, 10.1 initialization | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.993.5-201902-I%21%21PDF-E&lang=e&type=items) |
| [G.996.1 (2001)](https://www.itu.int/rec/T-REC-G.996.1/en) | DSL transceiver testing | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.996.1-200102-I%21%21PDF-E&lang=e&type=items) |
| [G.997.1 (2019)](https://www.itu.int/rec/T-REC-G.997.1/en) | Physical layer management | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.997.1-201902-I%21%21PDF-E&lang=e&type=items) |
| [G.998.2 (2018)](https://www.itu.int/rec/T-REC-G.998.2-201811-I/en) | [Ethernet multi-pair bonding](../docs/xdsl/bonding.md): 6.2 aggregation and delay, 8 discovery, 9 partial shutdown, Annex C BACP | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.998.2-201811-I%21%21PDF-E&lang=e&type=items) |
| [G.998.4 (2018)](https://www.itu.int/rec/T-REC-G.998.4/en) | Impulse noise protection | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.998.4-201811-I%21%21PDF-E&lang=e&type=items) |
| [G-series Supplement 50 (2011)](https://www.itu.int/rec/T-REC-G.Sup50/en) | Overview of the DSL standards family | [PDF](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.Sup50-201109-I%21%21PDF-E&lang=e&type=items) |

The [G.994.1 catalogue](https://www.itu.int/rec/T-REC-G.994.1/en) also
lists later handshake editions and amendments. See the
[ITU copyright notice](https://www.itu.int/itudoc/about/copyrght.htm)
for the terms covering ITU documents.
