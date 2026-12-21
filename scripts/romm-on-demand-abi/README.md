# Native RomM-On-Demand ABI proof

This hosted workflow (manual or harness-only pull request) builds the official RomM-On-Demand
**v1.1.0** tag at `d2967c60596eba4451b16b88ba9c0f2bf56d0b78` from a
checked SHA-256 source archive. It tests the installed shared library from
a separately linked C client on native Windows x64/ARM64 and macOS
Intel/Apple Silicon. Each job checks the architecture, ABI/version, and
offline create/disconnected/destroy lifecycle, without any RomM credentials.

The earlier Linux integration run used the moving upstream main revision
`97734a1ab1e9c2362f8fda686e31c0d0d966e1ba`. That is useful interim
evidence, not proof that the tag works across every target. Run the Linux
integration at the same v1.1.0 tag before claiming cross-platform proof.

A manual `workflow_dispatch` receipt run is build-only: the macOS jobs are
skipped, and the Windows jobs build the library and C client without running
the lifecycle check. Such a receipt records that the pinned tag still builds;
it is not lifecycle proof. Lifecycle evidence comes only from the pull
request smoke path, where every matrix job runs the offline lifecycle.

A green job proves only native link/load and the offline lifecycle, not
a ROMarr package install, store approval, authenticated range reads,
an emulator handoff, streaming, or gameplay. This workflow does not
enable the ROMarr loader on either OS or publish assets. Test the real
desktop package and an open homebrew fixture separately before a support
claim. Linux/SteamOS host and package tests are also separate.
