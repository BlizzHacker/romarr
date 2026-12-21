# ROM Hub host companion preview

This is a first-party ROMarr host feature, not a runnable ROM Hub catalog
plugin. A Git revision on an ordinary catalog entry does not authorize native
host registration. The private ROM Hub candidate `63f0942` supplies the inert
descriptor and its validator. A coordinated release still needs to verify the
published first-party package and its provenance, ship the descriptor at the
fixed package path, and independently approve its exact digest in trusted
ROMarr source. The digest alone does not authenticate the publisher. Never
take the descriptor or its pin from a catalog entry, browser, or settings.

## Local owner flow

A compatible build with approved package data can show the **RomM-On-Demand**
card in ROM Hub. Open the dedicated, unproxied local ROMarr backend over
trusted loopback HTTPS and sign in with its local password. Use a separate
ROMarr data directory for this backend; the registration record lives there.
Remote, proxy/SSO, API-key and scoped-account sessions cannot use this card.

1. **Install** records the reviewed descriptor.
2. **Enable** records consent and reveals the fixed setup link.
3. Independently configure the supported local host and native library using
   the [On-Demand setup guide](ROMM-ON-DEMAND.md). On that host, open an eligible
   game from the configured RomM library and choose **On-Demand: Download & Play**.

The first two steps neither download games nor install native binaries, ask
for credentials, or start a game. The separate playback route checks the host
configuration, downloads policy, enabled descriptor, local session, exact
origin and selected RomM game. It checks download policy and consent again
before starting queued work. A changed descriptor pin requires fresh review
and opt-in. **Disable** blocks new launches without interrupting an already
running emulator or deleting the reviewed registration. **Enable** restores
it without reinstalling. There is no Uninstall button. To turn off playback
at the deployment level, unset `ROMARR_ON_DEMAND_ENABLED` and restart.

## What has been tested

- Private Windows Edge tests cover the actual ROM Hub page and local
  Install and Enable workflow with a fixture pin. They do not prove
  Windows native playback.
- An isolated Debian Linux fixture covered direct loopback TLS/password
  sign-in, explicit registration and native mGBA launch using synthetic local
  test content. It did not use a production server or a commercial game.
- Other host platforms and signed device packages have not been proven by
  these tests. See the [On-Demand platform matrix](ROMM-ON-DEMAND.md).

The HTTP routes and browser card exist in source but fail closed without an
approved package pin and matching bundled descriptor. There is no production
pin or distributed companion in this change, so normal builds cannot discover,
install, enable, or play through this preview. Cross-repository fixture tests
use the private ROM Hub candidate on `PYTHONPATH`; they do not grant runtime
trust to arbitrary code or a catalog.

Native file access uses [joonboi's RomM-On-Demand](https://github.com/joonboi/RomM-On-Demand),
licensed under MIT. The companion does not bundle it or turn it into an emulator.
