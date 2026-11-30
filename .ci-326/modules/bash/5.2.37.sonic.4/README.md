# bash 5.2.37.sonic.4

This version uses the [src/bash packaging files](https://github.com/sonic-net/sonic-buildimage/tree/92b9d5b55f0d0f93a0dbb441eb48d67f6f4cb9f7/src/bash) from the merged SONiC buildimage revision. The packaging tree matches 5.2.37.sonic.3 at Git tree `4afe509e2abd60ccb9d14c7aae2ecc061c2e86c6`.

# Native Bash 5.2.37

Builds the existing Debian 5.2.37-2 and SONiC plugin sources with native C/C++ rules on Linux AMD64 and ARM64. The original source archives and patch order remain fixed.

The platform selects the declared Trixie compiler, shared locked development libraries, hardening flags and installed bashbug machine identity. Runtime TAR, detached symbols and package metadata retain the existing public labels: `bash.runtime`, `bash.runtime.debug_symbols`, `bash.runtime_metadata`, `bash.control` and `bash.runtime_receipt`.

Presubmit builds these interfaces on both architectures and checks installation content, ELF identity, symbols and metadata without running target programs. AMD64 additionally executes the original SONiC plugin and shell CLI checks.
