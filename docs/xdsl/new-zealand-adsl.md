# Early ADSL in New Zealand

The first commercial JetStream network wasn't the same as the later G.dmt network. Telecom's own engineering newsletters identify a chipset change and warn that early rented equipment might not work on the replacement access equipment.

## 1999–2000: Nokia, ADI, and a compatibility break

- **June 1999:** Telecom began commercial JetStream service, initially based on Nokia exchange DSLAMs and Nokia M10 customer modems. [OECD country survey](https://www.oecd.org/content/dam/oecd/en/publications/reports/2002/06/the-development-of-broadband-access-in-oecd-countries_g1gh2c8f/9789264034754-en.pdf#page=35) · [Telecom newsletter 120](https://www.telepermit.co.nz/nl120.html)
- **November/December 1999:** Telecom relayed Nokia's identification of the DSL silicon as **ADI** in the installed DSLAMs, the M10 and the Efficient Networks PCI cards. The newsletter describes that installation as ANSI T1.413 Issue 2 and says that it did not interoperate with ITU G.992.1 or G.992.2 equipment. This identifies the vendor, not the chip part number or instruction set. [Telecom newsletter 117](https://www.telepermit.co.nz/nl117.html)
- **April/May 2000:** Telecom said newer Nokia DSLAMs and modems used **Alcatel** chipsets and described their T1.413 implementation as newer and incompatible with the first generation. The two newsletters do not pin down the exact build or mode change; do not infer that every device labelled Issue 2 was incompatible. Telecom was considering what to do with the original units; this is not proof that all of them were replaced. [Telecom newsletter 120](https://www.telepermit.co.nz/nl120.html)
- **August 2000:** Telecom identified the launch-era exchange cards as **Nokia V3** and said **Nokia V5** cards were going into service as their replacements. It paired the M10 with V3, and the newer M11 with V5. V5 supported G.992.1 and T1.413 Issue 2, with G.lite support still provisional. A [November customer account](https://www.unixathome.org/adsl/archives/2000_11/0611.php) records an actual replaced M10 being collected, but does not establish what happened to the entire fleet. [Telecom newsletter 123, §1.3](https://web.archive.org/web/20081014080220id_/http://www.telepermit.co.nz/nl123.html)

This is why a Nokia M10 is a separate preservation target from the M1122 in the bench. The [M1122 firmware notes](../../tools/nokia/README.md) describe the later Alcatel path; the shared Nokia badge doesn't make the firmware interchangeable.

### Nokia M10 firmware fingerprints

Nokia's [M10 manual and release notes](https://www.unixathome.org/adsl/docs/) survive in the NZ ADSL mailing-list archive. The manual's status example (p. 5-38) identifies an **MPC860** host and boot firmware `2.2`; its DSL example (p. 5-34) separately reports **ADI DMT**, hardware revision `0`, and datapump firmware `2220ca05`. Its software-update example (§5.4) names a host image `m10c_500.d39`. The release notes are not update binaries; no matching host image, datapump dump, or exact ADI part number has been verified. The old [NZ ADSL FAQ](https://www.unixathome.org/adsl/docs/nzadsl-faq.html) also records a running M10 with an MPC860SAR and software 5.1.3 R2.

The [M11 manual's DSL trace](https://www.unixathome.org/adsl/docs/nokiam11usermanaual.pdf#page=90) instead identifies `ALC DMT CP`, hardware revision `f`, datapump firmware `2.5.8`, and vendor ID `1f9`; its status example still lists an MPC860SAR host. This independently distinguishes the two DSL datapumps without relying on the case label. Its [installation example](https://www.unixathome.org/adsl/docs/nokiam11usermanaual.pdf#page=83) repeats the `_500.d39` suffix as `M11c_500.d39`, so treat those names as manual examples, not proof either was published. A [period mailing-list post](https://www.unixathome.org/adsl/archives/2000_11/0587.php) speculates that the DSL section was on a replaceable daughtercard; no board photo or service document was found to confirm that.

The launch newsletter's reference to Efficient NICs does not identify every retail 3060 revision. The [Linux LANAI driver documentation](https://kernel.googlesource.com/pub/scm/linux/kernel/git/rusty/linux/+/refs/heads/virtio-next/drivers/atm/Kconfig) describes a SpeedStream 3060 with an **Alcatel** DSL chip, so generic 3060 driver bundles should not be treated as ADI matches without board or binary evidence.

**Candidate, not a board identification:** 1998 [Dataquest coverage](https://archive.computerhistory.org/resources/access/text/2013/04/102723356-05-01-acc.pdf#page=46) names Efficient Networks as an ADI/Aware design win while describing AD20msp910, and [Aware's contemporaneous reporting](https://aware.gcs-web.com/static-files/d80c7178-dd8c-4e88-b2b9-05f7d117762c#page=5) lists Nokia among equipment suppliers in that ecosystem. Neither identifies a specific M10 or V3 board. The [ADI AD6436 datasheet](https://datasheets.pl/elementy_czynne/IC/AD/AD6436.pdf#page=9) documents the AD20msp910 split: ADSP-2183 control DSP, AD6436 DMT engine, AD6435 framing/interleaving/error correction, and AD6437 analogue front end. These numbers are a search checklist for board photos or update strings, not a claim that any particular chip is fitted to the M10. The ADSP-2183 is in the ADSP-218x instruction-set family, but even a positive board ID would not make an Eagle firmware image interchangeable.

### Nokia D50 exchange firmware

Five Nokia D50 exchange-side releases survive in the [FreeCalypso archive](https://www.freecalypso.org/pub/net/DSLAMs/D50/): R5.1, R5.1.2, R9.1.3, 11.1.0 and 11.1.1. They show the same chipset sequence that Telecom described, from the exchange side:

| Line card | DSL chipset named in the host software | First release in the archive |
| --- | --- | --- |
| DMT4 | ADI (ADSP-2183 flash download) | R5.1 |
| DMT4F, DMT4FI | Alcatel | R5.1 |
| DMT8G | Globespan | R5.1 |
| DMT8C, DMT8XA/XB/XC | Globespan | R9.1.3 |
| DMT8A4 | Texas Instruments | 11.1.0 |

The ADI card's DSP data is byte-identical in all five releases, so Nokia kept shipping the original ADI datapump into the 11.x releases (whose TI images were built in December 2002) while it added Alcatel, Globespan and TI cards beside it. The [D50 firmware notes](../../tools/nokia_d50/README.md) decode that flash image, trace the DSP's boot and list each release's line-card files. They also disassemble the TI card's C6000 DSP code (a TNETD5800). It estimates each line's length in feet from upstream received power, then picks a transmit-filter preset by length and by the customer modem's [T1.413 vendor ID](vendor-ids.md): separate presets for ADI, Alcatel and Globespan modems, the three chipset families of New Zealand's first ADSL generations.

**Source limits:** None of these archives is tied to Telecom's V3 or V5 cards. A release containing the ADI card supports Telecom's account of an ADI first generation but doesn't prove that Telecom's DSLAMs ran that build. The ADI CO image's version is also not confirmed to match the M10's `2220ca05` datapump.

## The Telepermit register as a hardware index

Exact model entries from the [Telecom ADSL modem register](https://www.telepermit.co.nz/cgi-bin/b.pl). These identify NZ-approved devices, not necessarily Telecom-supplied units or Xtra-branded firmware.

| Telepermit | Device |
| --- | --- |
| `272/00/001` | Nokia M11 |
| `272/00/005` | Efficient 3060 PCI |
| `272/00/006`–`008` | Alcatel Speed Touch USB, Home and Pro, respectively |
| `272/00/009`–`010` | Nokia M1122 and MW1122 |
| `272/00/011` | Cisco 827 |
| `272/03/033` | D-Link DSL-302G |
| `272/05/024` | D-Link DSL-502T |
| `272/07/005` | D-Link DSL-502T GII |

## Three different speed limits

**JetStart's 128 kbit/s** was the ordinary internet service limit. The contemporary OECD survey reports that these subscribers could reach Telecom's games site at up to **4 Mbit/s**; that figure describes the service, not a recorded modem sync rate. [OECD country survey](https://www.oecd.org/content/dam/oecd/en/publications/reports/2002/06/the-development-of-broadband-access-in-oecd-countries_g1gh2c8f/9789264034754-en.pdf#page=35)

Launch-week evidence places the official JetStart release on **22 January 2001 (NZ time)**, separate from the 1999 JetStream rollout. The date comes from [a participating ISP quoted on the NZ ADSL mailing list](https://www.unixathome.org/adsl/archives/2001_01/0139.php); [Xtra's pricing page was shared on the list that Monday morning](https://www.unixathome.org/adsl/archives/2001_01/0183.php).

On 30 January, [Telecom's Chris Hellberg explained](https://www.unixathome.org/adsl/archives/2001_01/0587.php) that subscribers had to change the PPP login realm to use the gaming service without JetStart's normal rate limit. An [M1122 owner reported](https://www.unixathome.org/adsl/archives/2001_01/0594.php) that the modem switched quickly in either direction at default settings, but hung when NAT port forwards (“pinholes”) were configured. The [Waikato Linux Users Group](https://wiki.wlug.org.nz/JetStreamGames.html) also documented using that login to reach a Debian mirror at higher rates on a 128 kbit/s account. Together these point to a service limit tied to the selected session, not a universal 128 kbit/s physical ceiling. They do not identify the limiter or include before-and-after sync readings. The [slow FTP result in the January thread](https://www.unixathome.org/adsl/archives/2001_01/0589.php) was already on the gaming realm, so it is not a clean comparison between the two logins.

The **DSL sync rate**, **provider traffic cap**, and **shared uplink capacity** can all be different. Rural Conklin FASTmux cabinets make that distinction easy to see: the [Model 2000 datasheet](https://web.archive.org/web/20221024124543id_/https://www.intracom-telecom.com/downloads/pdf/products/access_netw/fastmux2000_datasheet.pdf) lists four local DSL ports on the E1 host, eight-port expansion units, and a shared uplink of one to four E1s. The same box could configure DSL line rates and police ATM traffic, but its manual does not identify how Telecom provisioned any particular plan. A [2012 NZ rural telecom report](https://www.tpk.govt.nz/_documents/Improving-Telecommunications-for-Atihau-Whanganui.pdf#page=4) confirms rural use of the FASTmux and includes a rack photo.

FASTmux capacity also shows up in queues. Figure B1 of [Chorus's 2016 Commerce Commission cross-submission](https://www.comcom.govt.nz/__data/assets/pdf_file/0032/87782/Chorus-Cross-submission-on-UBA-30R-process-and-issues-paper-1-July-2016.PDF#page=28) tracks people waiting for a Conklin port separately from people waiting for an Alcatel port; the Conklin series peaks near 1,300 in 2013. Those are waiting customers, not line rates or E1 load. Conklin's [2001 product page](https://web.archive.org/web/20010807171112id_/http://www.conklincorp.com/FASTmux2.html) lists the ADSL transceiver, expansion firmware and management agent as separately upgradeable, but no FASTmux firmware, DSP part number or vendor MIB has been recovered. IANA enterprise number 3946 belongs to Conklin Corporation and is a fingerprint to look for in a management dump, not a confirmed FASTmux identifier. Conklin also held T1.413 vendor ID 40 (`0x28`); see [vendor IDs](vendor-ids.md).
