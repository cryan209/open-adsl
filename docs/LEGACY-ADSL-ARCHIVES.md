# Additional early ADSL firmware archives

Original downloads and extracted bytes are in the Git-ignored
`specs/pdfs/dsl-cpe/local/legacy/` on the lab Mac, with SHA-256 sums.
The installers were unpacked as archives, not executed.

| Target | Verified result |
| --- | --- |
| [DSL-504G Telecom/Xtra Rev D][xtra] | Actual ISP-branded `504Gupgrade.bin`. Its 163,376-byte Viking DSLC is different from the 302G Xtra image. The DSL-related section contains host SPARC code and tables; the DSP ISA is not yet identified. Not a 502T image. |
| [DSL-300G Rev A B6 AU][300g] | The expanded 158,904-byte DSLC is byte-identical to the 302G B3NZ and B06.XT DSLC. Not an independent line image. |
| [DSL-500 R1.14AU][500] / [DSL-504 R1.14AU][504] | July 2001 installers contain distinct `image114` firmware containers. Extracted the outer archives, not the inner LZ01 streams. |
| [DSL-504 R2.01B2AU][504r2] | March 2002 installer has a different LZ01 container, `imageR2.01.B2AU`. The 2002 US DSL-302G installer also uses LZ01. A matching marker alone does not prove identical compression. |
| [DSL-200 Rev B 12.11][200b] / [Rev C 1.07][200c] | The vendor packages contain GlobespanVirata modem-side blobs `gtipdsp.bin` (160,963 bytes) and `mon_ac_w.bin` (173,494 bytes). The Windows INF files identify the vendor. The load format and guest execution have not been verified. |

Use `python3 tools/viking/viking_dslc.py <local-image> --output <new-file>`
for the Viking DSLC. The Xtra 504G's table has 69 slots rather than 68,
and the first known SPARC return is one word later. The extraction
verifies compressed and expanded lengths and the section fingerprint.

[xtra]: https://files.dlink.com.au/DSL-504G_TX/REV_D/Firmware/
[300g]: https://files.dlink.com.au/DSL-300G/REV_A/Firmware/R2.01M.B6.AU/
[500]: https://files.dlink.com.au/DSL-500/REV_A/Firmware/R1.14AU/
[504]: https://files.dlink.com.au/DSL-504/REV_A/Firmware/R1.14AU/
[504r2]: https://files.dlink.com.au/DSL-504/REV_A/Firmware/R2.01B2AU/
[200b]: https://files.dlink.com.au/DSL-200/REV_B/Drivers/Windows_Driver_v12.11/
[200c]: https://files.dlink.com.au/DSL-200/REV_C/Drivers/DSL-200_Rev.C_Win_98-ME-2K-XP_driver_ver.1.07/

## Early Ethernet modems: additional local corpus

The files below are in model-specific directories under the same ignored
`legacy/` directory. `SHA256SUMS-new-pickup` covers the originals, extracted
images, and accompanying release notes. No installer was executed and none
of these new images has been booted.

| Modem | Source and verification |
| --- | --- |
| Alcatel SpeedTouch Home 2.8.1 (2002) | Archived MxStream [POTS updater][home-pots] and [ISDN updater][home-isdn]. ZIP integrity checks passed. Three distinct ADNT images: `GSV7AA3.281` (919,162 B), `GV8BAA3.281` (1,006,396 B), and `KHDSAA3.281` (1,005,781 B). The GSV7 image in both installers is byte-identical. |
| USRobotics SureConnect 9003 (2003–04) | [Vendor support][usr9003]: April 2003 Annex A and B packages and March 2004 Annex A update. Three different binary images. Not identified as Xtra firmware. |
| PLANET ADE-3000 / ADE-3100 | [ADE-3000 mirror][ade3000] and [ADE-3100 mirror][ade3100]. Four distinct application DLF images across five packages. The 4.1.0.9 releases share exact boot and firmware bytes across models; the R9P2 bundle uses the same boot image. Original release notes document G.hs/interoperability differences. |
| ZyXEL Prestige 645R-A1 | [European distribution mirror][p645]. GJ.1/GJ.2/GJ.4 archives tested and actual ZyNOS binaries extracted. GJ.1 release notes date the image to November 2002. Earlier [P-641][p641] and [P-642R][p642] mirror packages are Prestige Network Commander installers, not confirmed firmware; the vendor's AJ.9 link for the P-642R-11 timed out. |
| Netopia Cayman 33xx | [Netopia archive][netopia], 7.4.0 R0 (2004) and 7.4.2 R4 (2005), both labelled for the 3346/3347W among other 33xx models. Both contain little-endian ARM startup words and an `rVmI` marker; no line-side payload has been isolated. These are not 3220-H images. |

### SpeedTouch Home unpacking notes

All three ADNT variants start a checksum-validated zlib stream at `0x12d`.
It expands to 1,670,544 / 1,906,816 / 1,960,195 bytes respectively
(GSV7/GV8B/KHDS). All three contain SACHEM references, including ADSL receive
sequence source paths. A second zlib stream starts two bytes after the first
one ends (after the `1f 8b` marker) and expands to 187,908 / 189,060 /
189,060 bytes respectively. The remaining 191,488 bytes are a readable
79-entry tar archive of web UI resources, byte-identical across all three.
Load addresses and executable roles for the two zlib streams are not established.
The known SpeedTouch USB FFT/IFFT table bytes were not found verbatim in the
two expanded streams; that does not establish a different instruction set
or even prove that the tables differ after further unpacking.

[home-pots]: https://web.archive.org/web/20021022093903id_/http://www.mxstream.nl:80/support/downloads/H328POTS.exe
[home-isdn]: https://web.archive.org/web/20021015084348id_/http://www.mxstream.nl:80/support/downloads/H328ISDN.exe
[usr9003]: https://support.usr.com/support/drivers-template.asp?prod=9003
[ade3000]: https://ftp.asm.cz/Planet/0-ARCHIV/ADE-3000/Firmware/
[ade3100]: https://ftp.asm.cz/Planet/0-ARCHIV/ADE-3100/Firmware/
[p645]: https://ftp.gwdg.de/pub/misc/zyxel-euro/P-645R-A1/firmware/
[p641]: https://ftp.gwdg.de/pub/misc/zyxel-euro/P-641/software/
[p642]: https://ftp.gwdg.de/pub/misc/zyxel-euro/P-642R/software/
[netopia]: https://files.serialport.org/network/Netopia/firmware/firmware.html
