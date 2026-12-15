# Nokia ADSL archive finds

## M-series router images

The [NZDSL public archive capture](https://web.archive.org/web/20040923130344/http://www.nzdsl.co.nz/software/nokia/private/)
yielded eight distinct application images across builds 2210, 2211, 2220
and 2230, plus boot image `Bxxxx110.R01`. The original bytes, download URLs,
unpacked applications and SHA-256 checksums are kept off Git under
`specs/pdfs/dsl-cpe/local/legacy/nokia/`.

All eight applications have a ZIMG container, a PowerPC loader and a
header-indexed bzip2 stream. For example,
[Gx1x2230.R04](https://web.archive.org/web/20040925052938id_/http://www.nzdsl.co.nz:80/software/nokia/private/Gx1x2230.R04)
has 877,942 compressed bytes at offset `0x7db8` and expands to 2,789,784
bytes. The PowerPC application explicitly names Alcatel DynaMiTe and
SACHEM; older branches also identify DynaMiTe 3.6.70, alongside 2.5.8.
This identifies Alcatel line-side code in the host image, rather than
a verified standalone DSP upload. No firmware was booted or flashed.
Do not infer that the images are interchangeable across Annex A/B or
M/W models. The [Spanish M1112 guide](https://www.adslzone.net/routers/2/)
independently names 2220.R08, but is not a source for the NZ binaries.

```sh
python3 -m tools.nokia.zimg Gx1x2230.R04 --output Gx1x2230.R04.ppc.bin
NOKIA_ROM_DIR=/path/to/archives python3 -m unittest -v test_nokia_zimg
```

The [M11 release notes](https://www.unixathome.org/adsl/docs/m11v545r2.pdf)
and [manual](https://www.unixathome.org/adsl/docs/nokiam11usermanaual.pdf#page=147)
survive; a distinct M11 image was not recovered. Nokia's [Ni500 driver
page](https://web.archive.org/web/20020612000133/http://dsl.nokia.co.nz/ni500/driver.htm)
survives, but its linked ZIP was not retrievable from that capture.

## Ni200 PCI and the symbol-rich x86 comparison

The [Nokia Ni200 driver ZIP](https://web.archive.org/web/20021230044333id_/http://dsl.nokia.co.nz:80/ni200/Ni200%20Driver.ZIP)
and Nokia's NZ setup ZIP are preserved. The driver INF identifies the
Ni200 as ITeX PCI 1471:0188, and the packed Win2K driver expands normally
with 7-Zip. The driver has not been executed.

The [NZDSL ITeX Linux package](https://web.archive.org/web/20040801190814id_/http://www.nzdsl.co.nz/software/other/Kernel-2.4.16.tar.gz)
contains unstripped x86 modules. Its symbols include SACHEM access,
handshake transmission (including GALF), Medley preparation, and Showtime
routines; it also shares SACHEM diagnostic text with the Nokia PowerPC
images. This is a useful comparison for locating line functions in the
Nokia binary, not proof of identical code or of a fully software-only
modem. The hardware interface still requires modeling.
