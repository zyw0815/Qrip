# Reviewed public macOS/Lima ARM64 input (issue #108)

`wrapper-arm64-c87379d.tar.xz` is a data-only build input: three open-source
Linux ARM64 Wrapper executables, public root certificates and the Wrapper
Unlicense. It is not an Apple installer, signed-in environment or used disk.

The fixed source is [Wrapper c87379d](https://github.com/glomatico/wrapper-v2/tree/c87379dc611e48d92d7dbd55d70ec337b0b12dab).
The worker additionally contains the supplied `auth-diagnostic.patch`: an ARM64
error-code reference ABI fix and opt-in category-only diagnostics. The source
patch, exact build commands, historical toolchain and public certificate origins
are in `BUILD_PROVENANCE.json`. Existing executable and CA pins are unchanged.
This is an audited prebuilt input: the original native link step required a
locally supplied profile libc++ library, which is **not** embedded here. CI
assembles public inputs, not proprietary source or runtime libraries.

| File | SHA256 |
| --- | --- |
| bin/wrapperd | d25dc3afe0d88cc855d6aba2d620494792e0ce05def6fd7124545be6df7a0459 |
| bin/worker-launch | c05add40eeaf5109c96f78dfbb67f10f646d7aeadf0350acecf9f7b44115ccea |
| bin/apple-music-worker | 2163dbcd0b74737cdf93f6fe03787c518779fe2bbd8b11686b0108514510f642 |
| ca-certificates.crt | a2b5345685fc99558464b184c2ee1a611e8f69fa7c0c04a469732c7deda1ac88 |

The CA bundle was reconstructed byte-for-byte from 148 Mozilla PEMs in the pinned
official Debian package, followed by the public Apple Root CA. All 149 unique
root fingerprints were accounted for; it is not a developer-added trust store.
`CA_CERTIFICATES_COPYRIGHT.txt` retains the original Debian/Mozilla attribution
and MPL-2.0 text separately from the Wrapper license.

`scripts/fetch-macos-apple-runtime.py` independently obtains the pristine Debian
image and selected Android system files from fixed HTTPS inputs, verifies every
size/hash/member/architecture and creates a deterministic public runtime archive.
The fixed upstream Android archive retains the patched ARM64 vDSO-compatible
linker and original notices; do not substitute an unpatched Google linker.
Staging reuses the existing exact-member importer and builds Lima's host launcher
from clean pinned source. Source patches, provenance and native dependency license
texts are shipped beside the runtime. Apple components stay a separate local
user import. Windows resources and runtime/CA pins are independent.
