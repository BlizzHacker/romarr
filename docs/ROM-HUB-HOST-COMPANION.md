# ROM Hub host companion: private consumer prototype

ROM Hub f2cbee98 catalog pinning associates a plugin source with a Git revision for ordinary plugin review; it does not authorize native ROMarr host registration or authenticate a new companion descriptor. The candidate validator is the separate ROM Hub review commit 9ee7273. A compatible release must explicitly approve and pin an exact descriptor digest in **trusted ROMarr source** after independently verifying the reviewed first-party package and its provenance. Never accept a digest supplied by the same catalog entry or the browser. There is no released companion artifact, signature or production allowlist entry in this change.

The fixture tests prove an exact reviewed byte sequence can be discovered and explicitly registered as an inert setup affordance. It grants no permissions, persists no settings, and launches nothing. A future coordinated release must wire this adapter to a host-admin opt-in with persisted state in an existing trusted installation flow; enough proof requires validating authorization, local readiness and launch consent independently. Until then, the actual no-pin discovery method fails closed, and no routes or listings call it.

To run the full cross-repo test, include the private compatible ROM Hub src directory from 9ee7273 on PYTHONPATH; without it, only closed-failure tests run and integration cases are skipped.


## Intended owner flow

A compatible ROMarr release would show the reviewed **RomM-On-Demand** companion to an administrator only after verifying the packaged declaration. **Install** records the reviewed package; **Enable** reveals a fixed first-party setup link. Neither action downloads a ROM, installs a native library, starts a game, or asks for credentials. Review and acquire the native runtime independently. Only the separately authorized local playback action can use it.

Native file access is based on [joonboi's RomM-On-Demand](https://github.com/joonboi/RomM-On-Demand), licensed under MIT. ROMarr and ROM Hub provide the optional integration; the companion registration does not make upstream an emulator or imply native compatibility.

The persistence prototype is exercised at its actual admin-operation entry point with exact ROM Hub validator plus fixture-only artifact pin. It records the adapter, digest and installed/enabled state atomically in a dedicated state file, separate from generic settings. Replacing the artifact requires fresh verification and opt-in. Production pins remain empty; no catalog card, web route or release currently exposes these operations.

## Private HTTP prototype

A new local-only Hub card calls GET or POST /api/v1/hub/host-companion. A direct local administrator browser cookie is required; remote, proxy/SSO and member identities are excluded. The POST takes only the fixed action install or enable over same-origin JSON. Release data, if independently approved and reviewed, belongs at the one fixed packaged path. With no compiled pins or descriptor the API returns unavailable and the card is not shown. The private fixture exercises real loopback HTTP auth, Install and Enable; no live rollout is implied.

With the local On-Demand preview configured, sign in to the direct loopback HTTPS endpoint with the local password, then open ROM Hub and use Install, followed by Enable. Open an eligible game from the configured RomM library and choose On-Demand: Download & Play. Install and Enable never download media or launch a game. The existing native launch checks still apply, including the host platform, exact origin, selected library, and per-session job. This private prototype has no production package pin.
