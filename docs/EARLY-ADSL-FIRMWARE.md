# Early subscriber-side ADSL firmware

These experiments run the original guest code from reset or a documented
host upload. They are not modem-ready or Showtime claims. Inputs stay
in the Git-ignored `specs/pdfs/dsl-cpe/local/` tree.

- [TI AR7 / D-Link DSL-502T](../tools/ar7/README.md): vendor PHY
  extracted; native C62x guest reaches the foreground loop in a board probe.
  Host activation is queued but not consumed.
- [Analog Devices Eagle / ADI930](../tools/eagle/README.md): original
  DSP executes to the first programmable flag-control write.
- [Alcatel SpeedTouch USB / 330](../tools/speedtouch/README.md): both
  original ARM loaders reach byte-exact stage-2 handoff, then both
  revisions reach a matching hardware busy poll.

- [D-Link DSL-302G](../tools/viking/README.md): distinct NZ Viking DSL
  payloads extracted; SPARC host code is identified, line DSP ISA is not.

Long term, these subscriber-side images can serve as independent peers
for the exchange side. None has yet produced line samples in this harness.
