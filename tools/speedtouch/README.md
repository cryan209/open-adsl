# Alcatel SpeedTouch USB / 330 trace

An offline trace of downloaded modem firmware, not a replacement for the
USB host driver. No firmware binaries are included.

### Inputs

The [SpeedTouchConf archive](https://steve-parker.org/speedtouchconf/)
lists two original two-part packages, `KQD6_R204.zip` (KQD6P1/P2.eni)
and `rev4fw.zip` (ZZZLP1/P2.eni). Keep the raw blobs outside Git. The
[Linux speedtch driver](https://github.com/torvalds/linux/blob/master/drivers/usb/atm/speedtch.c)
documents the corresponding two USB bulk uploads and acknowledgments.

| Archive | SHA-256 |
| --- | --- |
| KQD6_R204.zip | `acdae12348b4e66301813ec8c161cfdfb2d04c7251429790d2f31f99c1dddeff` |
| rev4fw.zip | `b3f628dc0a0fefd51413a76f7b0b8c503c28ae0d026b5db0efed0b48e972bf2a` |

Use Python 3 with Unicorn 2.1.4 in a local environment:

```sh
python trace.py "$FIRMWARE/KQD6P1.eni"
python trace.py --probe-board --stage2 "$FIRMWARE/KQD6P2.eni" "$FIRMWARE/KQD6P1.eni"
python trace.py --probe-board --stage2 "$FIRMWARE/ZZZLP2.eni" "$FIRMWARE/ZZZLP1.eni"
SPEEDTOUCH_ENI_DIR="$FIRMWARE" python -m unittest discover -s . -p test_speedtouch.py
```

Without external firmware the format tests still run; the boot tests skip.

### What the trace proves

Both stages contain little-endian ARM and Thumb code. The contemporary
[ARM annual report](https://media.corporate-ir.net/media_files/irol/19/197211/ar/ar00.pdf#page=25)
confirms a cached ARM core in the original SpeedTouch USB; ARM926 here is
an emulator model, not a chip identification. Strict mode stops at the
first unmapped access. The opt-in model uses scratch pages for a finite
list of observed peripheral addresses and injects decoded upload records
into the guest's USB mailbox. It does not simulate USB on the wire.
The stage-1 firmware acknowledges and copies every record itself. RAM is
compared byte-for-byte at the original firmware's branch to stage 2.
With `--no-start`, uploading every record without the final jump command
leaves the original loader waiting in stage 1.

| Image | Writes | Guest RAM bytes | Stage 2 entry | Common stage 2 poll |
| --- | ---: | ---: | --- | --- |
| KQD6 | 1,332 | 662,982 | `0x4000` | Thumb `0x9f624`, register `0x01500056` |
| ZZZL | 1,524 | 758,736 | `0x10000000` | Thumb `0x100ab7f8`, register `0x90000056` |

Rev4 uses SVC #0 on entry; the trace dispatches via its own installed
low-vector handler. In both revisions the main ARM firmware reaches an
identical sequence that writes `0xd6ff` to a halfword register and then
polls for bit 15 to clear, reading the neighboring halfword as the result.
The model does not clear the bit or supply that result. This is a board
peripheral boundary, not DSL readiness. No waveform, handshake, or
Showtime has been verified.

Stage 2 has SACHEM diagnostics and G.dmt Annex A/B strings. The
[Alcatel SACHEM paper](https://s3-us-west-1.amazonaws.com/ptab-filings%2FIPR2022-00665%2F1027)
describes programmable FFT/IFFT engines and dedicated DMT/ATM hardware.
This is useful for peripheral modeling, but does not identify the
polled register or prove a match between every SACHEM revision and
these images.
