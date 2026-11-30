# Native P4C 1.2.4.2 for SONiC

The retained compiler inputs and Debian packaging sources come directly from the P4 project’s Debian 11 repository on the openSUSE Build Service. Bazel verifies the same SHA-256 digests used in 1.2.4.2.sonic.7.

Build the existing SONiC compiler selection with native Bazel C++ targets and declared Bison, Flex, IR and Protobuf generation. The upstream compiler commit, Debian recipe and five SONiC patches retain their original identities. Original Protobuf 21.12, P4Runtime, Inja and AMD64 Z3 inputs stay fixed.

The original backend configuration and installed programs remain: eight compiler programs on both architectures, plus the original installed p4testgen on AMD64. Published interfaces are `p4lang-p4c.runtime`, matching `p4lang-p4c.runtime.debug_symbols`, producer `p4lang-p4c.runtime_metadata`, the existing BMv2 build tool `p4c_bm2_ss` (aliased as `p4c_bmv2`), the graph build tool `p4c_graphs`, `//p4include` (`//:p4include`) and `//p4include:v1model.p4`, and `//bazel:p4_library.bzl` (`p4_library`, `p4_graphs`). Legacy package aliases remain available.

Validation compares Bazel compilation actions, generated inputs and installation artifacts with the analyzed Make/CMake contract. The package contract checks installation paths and permissions, ELF architecture and dependencies, absence of installation RPATH, static Protobuf, matching Build IDs/debuglink CRC, and Debian metadata (`package_test` inspects target programs as files and runs no upstream runtime suite), while `p4_library_test` executes `p4_library`, `p4_graphs`, and `p4c_bm2_ss --pp` end-to-end against `//p4include` and `//p4include:v1model.p4`.
