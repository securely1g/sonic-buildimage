# SONiC build infrastructure 0.0.46

This release uses [sonic-net/sonic-build-infra at `be56281e`](https://github.com/sonic-net/sonic-build-infra/commit/be56281eb6c0a868f663ca0167e12c95d014e108) for the Trixie toolchain, pinned package inputs and DEB writer used by the VS installer. The five WPA manuals used by the SGML tool tests come from the buildimage gitlink in sonic-net/sonic-wpa-supplicant. Their SHA-256 checksums are unchanged.

The registered and installed MODULE both request the official rules_go 0.65.0.sonic.3 release so standalone kernel consumers resolve the same version as sonic-buildimage.
