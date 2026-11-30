# sonic-linux-kernel 0.0.7

This release upgrades the shared Bazel tools to sonic-build-infra 0.0.46. The
registered module and its standalone cache consumer select the same upstream
producer commit, `be56281eb6c0a868f663ca0167e12c95d014e108`.

It uses the source commit pinned by sonic-buildimage master,
`966f3fa27cb8298fd6875fe7b538c9ecb392284f` from sonic-net/sonic-linux-kernel.
It has the same Git tree as the 0.0.5 source,
`86e9ae21682cd2eec0101833489ef52fadbe6cf4`.

The source archive includes the SONiC configuration and patch series for Debian
Linux 6.12.94-1. The registry overlay carries the split compilation, installation
and packaging targets used by the VS installer from release 0.0.4. The source
repository provides the Make recipe, SONiC configuration and patches. Its Bazel
package target alone does not export the runtime TAR and control archive that
buildimage consumes.

Both AMD64 and ARM64 builds use the archive checksums from Debian's
[6.12.94-1 source package](https://snapshot.debian.org/package/linux/6.12.94-1/).
The registry presubmit builds the runtime, debug, headers and kbuild Debian
packages, the runtime TAR, package metadata, control archive and boot files.
It also runs the producer, installer and tool generation tests.

The overlay backports the Speakup host-generator fix proposed in
[sonic-net/sonic-linux-kernel#679](https://github.com/sonic-net/sonic-linux-kernel/pull/679)
so the pinned kernel builds when Bazel supplies absolute source paths longer than
255 bytes. The patch is included in the registry entry.
