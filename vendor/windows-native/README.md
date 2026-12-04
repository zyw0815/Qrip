# Reviewed public Windows/WSL x64 input (issue #107)

`wrapper-x86_64-c87379d.tar.xz` is a data-only, allowlisted build input, not an
application installer or a used WSL disk. It contains the three open-source
Wrapper executables, an official Ubuntu CA bundle, licenses and provenance.
Android system files are obtained separately from the fixed upstream source
archive and checked against the complete existing x86_64 profile.

The executable SHA256 values are unchanged from the native Windows validation:

| File | SHA256 |
| --- | --- |
| wrapperd | 25ee55bf92abd1779d1c59eca796eaab43afd8f0849334a85f15de9da31d11ce |
| worker-launch | 7810d3c6e72fd4f9cbe325aa789962fc46705bf369c7dd7485a5512180e8f729 |
| apple-music-worker | 618957492ac2b99183a9387af9130e0fb7d78f37e7572e7eeb6879d187b1ea49 |

Source: <https://github.com/glomatico/wrapper-v2/tree/c87379dc611e48d92d7dbd55d70ec337b0b12dab>.
The historical native build used Rust 1.91.1 and Android NDK r23b
(23.1.7779620), with the pinned nlohmann/json and Dobby revisions documented in
`scripts/windows-runtime-pins.json`. Its CMake build checks the selected profile's
LLVM libc++ ABI at link time. That library is **not** embedded in this archive.
The upstream build is therefore not represented as a public-input-only build;
CI uses this reviewed, hash-pinned prebuilt input instead. Runtime libraries
remain a separately verified, local user import.

The CA bundle is extracted from the untouched, checksum-pinned Ubuntu 24.04.5
WSL distribution, not from a developer's live trust store. This replaces the
previous Windows CA data; the three executable files do not change. macOS Lima
and its runtime/CA pins remain separate.

`BUILD_PROVENANCE.json` records the source revision, toolchain, ABI link note
and exact CA origin. The archive includes Wrapper's license, upstream third-party
notices (including nlohmann/json and Dobby) and Android system redistribution
notices. No APK/APKM, extracted Apple library, account, session, used disk or
music is included. The CI downloader verifies the archive and every selected
file; staging and the package hooks reject additions and architecture changes.
