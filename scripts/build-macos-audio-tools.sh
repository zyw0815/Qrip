#!/bin/bash
# Build-time only: users receive these native tools inside the app (#104).
# Native FFmpeg codecs are retained; optional Homebrew libraries are not linked.
set -euo pipefail
[[ $(uname -s) == Darwin && $(uname -m) == arm64 ]] || { echo 'This recipe requires Apple Silicon macOS.' >&2; exit 2; }
PROJECT=$(cd "$(dirname "$0")/.." && pwd)
OUTPUT=${QRIP_AUDIO_OUTPUT:-$PROJECT/python/dist/audio-tools}
CACHE=${QRIP_AUDIO_CACHE:-$PROJECT/python/build/audio-downloads}
VERSION=8.1.4
LAME_VERSION=3.100
LAME_SHA256=ddfe36cab873794038ae2c1210557ad34857a4b6bdc515785d1da9e175b1da1e
SOURCE_SHA256=8155bdaf6640bfcec206d543a152832d1737a225eb64edf7d9e4f912f0f04bac
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
export MACOSX_DEPLOYMENT_TARGET=11.0
export PKG_CONFIG_PATH=
export PKG_CONFIG_LIBDIR=/nonexistent
SDK=$(xcrun --sdk macosx --show-sdk-path)
export SDKROOT="$SDK"
CC=$(xcrun --find clang)
CXX=$(xcrun --find clang++)
mkdir -p "$OUTPUT" "$CACHE"
OUTPUT=$(cd "$OUTPUT" && pwd)
CACHE=$(cd "$CACHE" && pwd)
ARCHIVE=${QRIP_FFMPEG_ARCHIVE:-$CACHE/ffmpeg-$VERSION.tar.xz}
if [[ ! -f "$ARCHIVE" ]]; then
  curl --fail --location --proto '=https' --proto-redir '=https' --retry 3 \
    "https://ffmpeg.org/releases/ffmpeg-$VERSION.tar.xz" -o "$ARCHIVE"
fi
printf '%s  %s\n' "$SOURCE_SHA256" "$ARCHIVE" | shasum -a 256 -c -
LAME_ARCHIVE=${QRIP_LAME_ARCHIVE:-$CACHE/lame-$LAME_VERSION.tar.gz}
if [[ ! -f "$LAME_ARCHIVE" ]]; then
  curl --fail --location --proto '=https' --proto-redir '=https' --retry 3 \
    "https://downloads.sourceforge.net/project/lame/lame/$LAME_VERSION/lame-$LAME_VERSION.tar.gz" -o "$LAME_ARCHIVE"
fi
printf '%s  %s\n' "$LAME_SHA256" "$LAME_ARCHIVE" | shasum -a 256 -c -
# Fresh verified source prevents a previous local edit becoming a public binary.
WORK=$(mktemp -d /private/tmp/qrip-audio.XXXXXX)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/tmp"
export TMPDIR="$WORK/tmp"
tar -xf "$ARCHIVE" -C "$WORK"
tar -xf "$LAME_ARCHIVE" -C "$WORK"
cd "$WORK/lame-$LAME_VERSION"
CC="$CC" CFLAGS="-O2 -fPIC -mmacosx-version-min=11.0 -isysroot $SDK" \
  LDFLAGS="-mmacosx-version-min=11.0 -isysroot $SDK" ./configure --prefix=/usr/local \
  --disable-shared --enable-static --disable-frontend --disable-decoder --disable-analyzer-hooks \
  --disable-nasm --disable-gtktest --disable-dependency-tracking
make -j"${QRIP_BUILD_JOBS:-8}"
make install DESTDIR="$WORK/lame-stage"
cp COPYING "$OUTPUT/COPYING.LAME"
cd "$WORK/ffmpeg-$VERSION"
printf 'Compiler: '; "$CC" --version
printf 'SDK: %s\nDeployment target: %s\n' "$SDK" "$MACOSX_DEPLOYMENT_TARGET"
./configure --prefix=/usr/local --arch=arm64 --cpu=generic --target-os=darwin \
  --cc="$CC" --cxx="$CXX" --host-cc="$CC" --sysroot="$SDK" --pkg-config=/usr/bin/false \
  --host-cflags="-mmacosx-version-min=11.0 -isysroot $SDK" \
  --host-ldflags="-mmacosx-version-min=11.0 -isysroot $SDK" \
  --extra-cflags="-mmacosx-version-min=11.0 -isysroot $SDK -I../lame-stage/usr/local/include" \
  --extra-ldflags="-mmacosx-version-min=11.0 -isysroot $SDK -L../lame-stage/usr/local/lib" \
  --disable-autodetect --enable-zlib --enable-libmp3lame --disable-shared --enable-static --disable-doc --disable-debug \
  --disable-ffplay --disable-videotoolbox --disable-audiotoolbox
make -j"${QRIP_BUILD_JOBS:-8}"
make install DESTDIR="$WORK/staged"
for tool in ffmpeg ffprobe; do
  binary="$WORK/staged/usr/local/bin/$tool"
  vtool -show-build "$binary"
  minimum=$(vtool -show-build "$binary" | awk '$1 == "minos" { print $2 }')
  [[ "$minimum" == 11.* ]] || { echo "Unexpected audio-tool minimum macOS: $minimum" >&2; exit 1; }
  "$binary" -version
  if otool -L "$binary" | tail -n +2 | grep -vE '^[[:space:]]+(/usr/lib/|/System/Library/)' ; then
    echo 'Refusing an audio tool linked to a developer library.' >&2; exit 1
  fi
  if strings "$binary" | grep '/Users/' > "$WORK/host-paths.txt"; then
    echo 'Refusing an audio tool containing developer-home paths.' >&2; exit 1
  fi
  install -m 755 "$binary" "$OUTPUT/$tool"
done
cp COPYING.LGPLv2.1 "$OUTPUT/COPYING.LGPLv2.1"
printf 'FFmpeg %s\nSource: https://ffmpeg.org/releases/ffmpeg-%s.tar.xz\nSHA256: %s\nLicense: COPYING.LGPLv2.1\nBuild recipe: scripts/build-macos-audio-tools.sh in the Qrip source repository.\nBuilt with Apple clang, deployment target 11.0, native codecs and Apple system zlib; no Homebrew dependencies.\n' \
  "$VERSION" "$VERSION" "$SOURCE_SHA256" > "$OUTPUT/SOURCE_NOTICE.txt"
printf 'LAME %s\nSource: https://downloads.sourceforge.net/project/lame/lame/%s/lame-%s.tar.gz\nSHA256: %s\nLicense: COPYING.LAME\nStatically linked MP3 encoder, same macOS 11 deployment target.\n' \
  "$LAME_VERSION" "$LAME_VERSION" "$LAME_VERSION" "$LAME_SHA256" >> "$OUTPUT/SOURCE_NOTICE.txt"
echo "Audio tools staged in $OUTPUT"
