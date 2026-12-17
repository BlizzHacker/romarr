# On-Demand release handoff

The prerelease validation below does not authorize a production companion pin.

- ROM Hub build-only preflight run 49918348583, source
  `cbf6b1208252cd9a2006e87d847a552f393aaa6c`, emitted
  `rom_hub-0.1.0rc1-py3-none-any.whl`.
- Wheel SHA-256:
  `3cef0155cd702555689fcd3460e2af4c7a27370df5823564394202a42706eb14`.
- Inside that wheel, the exact bytes of
  `rom_hub/host_companions/romm-on-demand.host-companion.json`
  hash to `08104389ac8e4d231831d4b1d7c0a078058565f796d47db8f602c30f0bf72a5c`.
- ROMarr 4d63f721 passed 14 Windows tests using the attested preflight wheel,
  including authenticated loopback HTTPS in Edge through Install, Enable, and
  Download & Play with a mock emulator launch. That is not proof of signed
  mobile playback or of streaming before a complete file is staged.

For a coordinated release, first verify the **published** ROM Hub wheel
against the trusted release workflow, exact source revision, and content
digest. Do not treat the preflight wheel or these digests as authorizing a
public release. A new artifact must be checked independently.

Then add the approved descriptor at `romarr/romm-on-demand.host-companion.json`
and review its digest in ROMarr source. Ensure each supported distribution
includes both the fixed descriptor and the trusted ROM Hub validator; the
older Hub revisions pinned by Docker and Android are not proof of this.
Validate clean installs from built packages, not from a checkout or
`PYTHONPATH`. An absent, invalid, or unexpected descriptor must keep the
card and launch path unavailable. Verify supported native launch separately
before changing the platform matrix.
