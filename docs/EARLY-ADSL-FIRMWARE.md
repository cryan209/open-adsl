# Early subscriber-side ADSL firmware

These experiments run the original guest code from reset or a documented
host upload. They are not modem-ready or Showtime claims. Inputs stay
in the Git-ignored `specs/pdfs/dsl-cpe/local/` tree.

- [TI AR7 / D-Link DSL-502T](../tools/ar7/README.md): vendor PHY
  extracted; native C62x guest reaches the foreground loop in a board probe.
  A synthetic INT4 snapshot reaches the native mailbox consumer and
  overlay page 1 request. After the native FFT and first IRQ return,
  modeled DMA completion and a second-frame pointer snapshot lead to the
  guest's own page acknowledgement. Continued frame interrupts execute the
  loaded page and reach guest state 4 with modeled AFE readback. Tagged PCM
  reaches its native sample loads. Lab tone input advances the guest to
  state 7; silence and offset tones retry. A separate native output tap
  shows the three upstream Annex A G.hs bins and phase reversals.
  Completed G.hs and line sync are unproven.
  [Xtra and NZ archive findings](../tools/ar7/XTRA-502T.md).
- [Analog Devices Eagle / ADI930](../tools/eagle/README.md): original
  DSP executes to the first programmable flag-control write.
- [Alcatel SpeedTouch USB / 330](../tools/speedtouch/README.md): both
  original ARM loaders reach byte-exact stage-2 handoff, then both
  revisions reach a matching hardware busy poll.

- [D-Link DSL-302G](../tools/viking/README.md): distinct NZ Viking DSL
  payloads extracted; SPARC host code is identified, line DSP ISA is not.

Long term, these subscriber-side images can serve as independent peers
for the exchange side. None has yet produced line samples in this harness.

## Get the exact firmware inputs

From the repository root, select `nokia`, `502t`, `302g`, `speedtouch`,
`eagle`, or `all`:

```sh
python3 tools/firmware_inputs/fetch.py nokia
python3 tools/firmware_inputs/fetch.py nokia --check-only
```

The [manifest](../tools/firmware_inputs/legacy.json) pins ten original
inputs by size and SHA-256. Downloads go under the ignored
`specs/pdfs/dsl-cpe/local/` tree, and the tool neither runs installers
nor overwrites existing files. The 502T package is D-Link NZ, not the
unrecovered ISP-branded Xtra build. For unpacking and bench steps see
the model-specific notes above and the [Nokia notes](NOKIA-ADSL-ARCHIVES.md).

The public repository contains links, not copies of these third-party
images: a downloadable update is not itself a redistribution grant.
The Eagle I–III/ADI930 references point at the historical Linux firmware
tree; [upstream removed these particular files after reviewing their licence](https://kernel.googlesource.com/pub/scm/linux/kernel/git/firmware/linux-firmware/+/e0a3f55f139c624fb074fb97ce6c3fb49acc3ef4%5E!/).
