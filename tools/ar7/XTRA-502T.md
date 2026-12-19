# D-Link DSL-502T Telecom/Xtra firmware and comparison fixtures

The [vendor Xtra archive][xtra] identifies a distinct DSL-502T_TX Rev A.
Its only firmware-directory item is a PDF that refers updates to Xtra.
A [2007 owner report][early] identifies gateway firmware
`V3.00B01T01.TX.20060517`. A second [2008 owner report][later] lists
`V3.00B01T01.TX.20070418` with Annex A DSP `7.03.01.00` and an ADSL2+
connection. A separate [as-delivered owner report][xtra-gen2] names
that same April 2007 build on an **Xtra DSL-502T Gen II**. Another
participant in that thread describes a non-Gen-II Xtra unit, and a
[separate report][revc] identifies a Rev C unit with Xtra firmware.
The vendor's Rev A directory is not a complete hardware map. These
reports do not establish the exact PCB revision of the April 2007
unit or provide its firmware bytes.

The Gen II owner reported that the normal updater rejected generic
NZ `V3.02B01T01.NZ.20071119`. D-Link's [generic release directory][nz07]
lists a 2,584,584-byte single image, but its direct download returned
404 when checked. It remains an offline comparison lead, not an Xtra
backup or an upgrade recommendation.

If an original Xtra unit turns up, record the label, hardware revision,
gateway and DSL versions, and preserve the existing image by read-only
means if available. For a PPP-free copper test, use documented true
1483 bridging on a generic stock modem, or capture only the PHY on the
Xtra unit first. The [reported half-bridge setup][half] followed a change
to generic AU firmware and still terminated PPP on the modem; it does
not establish true bridge support on the shipped Xtra image.

The exact [Telecom support URL][old] was recovered from the [2009
thread that links to it][thread], but that URL and its newer RightNow
path produced no Internet Archive Availability/CDX captures. Exact
build-name searches and vendor archive checks returned documentation,
not the ISP binary. No exact 502T Xtra download is verified. This is
separate from the **DSL-302G** Xtra Viking firmware already archived.
A writable flash dump is not needed to continue researching the generic
AR7 DSPs.

## Generic AR7 extracts verified

| Image | Bytes | TIDSL sections | DSL DSP SHA-256 |
|---|---:|---:|---|
| [NZ Gen I rev A, 2006-07-10][nz1] | 361,898 | 174 | `1587329eb132e13506877dea3716fafae182a3a10d45a957e32a48dc054a3e15` |
| [AU Gen II rev C, 2007-03-06][au0] | 356,930 | 199 | `7b5b420c15b7875c417bf44d588f1d76371afa0fe2376da64d5f127c87ed5b2e` |
| [AU Gen II rev C, 2008-12-11][au] | 385,738 | 215 | `6d9aac313ed507edfd1b1bf3f673f6e6c45f49177cf61260f0605846af77cfec` |
| [NZ Gen II rev C, 2008-12-04][nz] | 385,738 | 215 | `6d9aac313ed507edfd1b1bf3f673f6e6c45f49177cf61260f0605846af77cfec` |

The last two **DSP files are byte-identical**, not necessarily the
router images. This does not establish DSP equality with Xtra. These
packages were unpacked offline without running the Windows programs:
the Gen I package includes an embedded ZIP; Gen II packages expose
InstallShield CAB files through 7-Zip and can then be unpacked with
unshield (keep `data1.cab`, `data1.hdr`, and `data2.cab` together).

The generic Gen I SquashFS starts at `0x81000`; each Gen II image
starts at `0x91000`. All use little-endian SquashFS 1.0 with raw LZMA
streams: each compressed block begins with its four-byte decoded size
followed by the five-byte LZMA properties. The member extractor does
not mount the image or write any other members.

```sh
python3 -m tools.ar7.squashfs_v1 /path/to/DLinkNZ_DSL-502T_singleimage_kernel_fs_V3.00B02.NZ.20060710 \
  --output /tmp/nz-v3-dsp.bin
python3 -m unittest -v tools.ar7.test_squashfs_v1
```

The optional `AR7_SQFS_FIXTURES` environment variable enables the test
against local unpacked router images. See the test for expected paths.
No firmware is bundled.

[xtra]: https://files.dlink.com.au/DSL-502T_TX/REV_A/Firmware/
[early]: https://www.geekzone.co.nz/forums.asp?forumid=64&topicid=18034
[later]: https://www.geekzone.co.nz/forums.asp?forumid=39&topicid=21336
[xtra-gen2]: https://www.geekzone.co.nz/forums.asp?forumid=49&topicid=19171
[nz07]: https://files.dlink.com.au/DSL-502T-GenII_NZ/REV_C/Firmware/Firmware_V3.02B01T01.NZ.20071119_WEB/
[half]: https://www.geekzone.co.nz/forums.asp?forumid=49&topicid=18700
[revc]: https://www.geekzone.co.nz/forums.asp?forumid=39&topicid=24286
[old]: http://telecom.custhelp.com/cgi-bin/telecom.cfg/php/enduser/std_adp.php?p_faqid=1361
[thread]: https://www.gpforums.co.nz/big-time-ping-today-t363227-s50.html
[nz1]: https://files.dlink.com.au/DSL-502T_NZ/REV_A/Firmware/Firmware_3.00B02.NZ.20060710_EXE/DSL-502T_V3.00B02.NZ.20060710.exe
[au0]: https://files.dlink.com.au/DSL-502T-GenII/REV_C/Firmware/Firmware_V3.02B01T01.AU.20070306_EXE/DSL-502T_GenII_V3.02B01T01.AU.20070306.exe
[au]: https://files.dlink.com.au/DSL-502T-GenII/REV_C/Firmware/Firmware_V3.02B01T01.AU.20081211_EXE/Firmware_V3.02B01T01.AU.20081211_EXE.zip
[nz]: https://files.dlink.com.au/DSL-502T-GenII_NZ/REV_C/Firmware/Firmware_V3.02B01T01.NZ.20081204_EXE/Firmware_V3.02B01T01.NZ.20081204_EXE.zip

## Version-matched TI reference package

The [OpenWrt source mirror][sangam] has TI's `sangam_atm-D7.03.01.00-R2.tar.bz2`
(690,732 bytes). Its MD5 is `bc6e9c6adb1be25820c7ee661de8ca7d`, matching the
[historical OpenWrt recipe][owrt]. The extracted `ar0700mp.bin` is byte-for-byte
identical to both December 2008 AU and NZ Gen II DSPs in the table above (all
385,738 bytes, including every overlay). This means no additional DSP target
is needed for that TI multiprofile reference. The alternate `ar0700db.bin`
is distinct, 376,866 bytes and 209 sections, SHA-256
`e6c70eed613b020d135ed427dabd9c161babb6826fc7fa7ddc495b9299ea8805`.
The source package and extracted DSPs are kept in the ignored local comparison
folder. The AU August 2008 and April 2009 web-upgrade directories listed their
extensionless files but their direct links returned 404. The Xtra-branded
package itself has still not been recovered, and the matching version string
does not by itself establish binary identity with Xtra.

[sangam]: https://mirror2.openwrt.org/sources/sangam_atm-D7.03.01.00-R2.tar.bz2
[owrt]: https://dev.archive.openwrt.org/changeset/10118.html
