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
