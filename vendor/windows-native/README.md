# Reviewed public Windows/WSL x64 input (issue #107)

`wrapper-x86_64-c87379d.tar.xz` is a data-only, allowlisted build input, not an
application installer or a used WSL disk. It contains the three open-source
Wrapper executables, an official Ubuntu CA bundle, licenses and provenance.
Android system files are obtained separately from the fixed upstream source
archive and checked against the complete existing x86_64 profile.

The daemon and launcher retain the native Windows-validated bytes. Issue #122
rebuilds only the Android x86_64 worker to classify post-authentication validation
failures and retry a failed API-token GET once:

| File | SHA256 |
| --- | --- |
| wrapperd | 25ee55bf92abd1779d1c59eca796eaab43afd8f0849334a85f15de9da31d11ce |
| worker-launch | 7810d3c6e72fd4f9cbe325aa789962fc46705bf369c7dd7485a5512180e8f729 |
| apple-music-worker | 895142b4ba0e96be7bb6f5a31a96ce7e98f292f96e4ffc662dfdd9fd3e28ec89 |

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
previous Windows CA data; only the worker changes for #122. macOS Lima
and its runtime/CA pins remain separate.

`BUILD_PROVENANCE.json` records the source revision, toolchain, ABI link note
and exact CA origin. The archive also includes the fixed
`session-validation.patch` (source changes and native tests). Reproduce the worker
with `scripts/build-windows-native-worker.sh`, a pristine pinned upstream checkout,
verified NDK r23b and a locally supplied, profile-matching x86_64 libc++. The
recorded rebuild used Debian 13 ARM64 and Rosetta to execute the Linux x64 NDK
tools, with fixed, pristine JSON/Dobby source caches. Native C++ failure/retry tests
ran there; this is not a claim of real Windows account acceptance.

Windows startup compares the installed worker digest before trusting an existing
managed service. Only an owned Qrip guest is updated, after validation of the
public payload and private libraries. Its account `data/` is preserved; an
in-progress verification continuation is allowed to finish before an update. The archive includes Wrapper's license, upstream third-party
notices (including nlohmann/json and Dobby) and Android system redistribution
notices. No APK/APKM, extracted Apple library, account, session, used disk or
music is included. The CI downloader verifies the archive and every selected
file; staging and the package hooks reject additions and architecture changes.
