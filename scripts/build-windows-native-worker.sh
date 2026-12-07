#!/bin/sh
# Rebuild only the reviewed open-source Android x64 worker (#122).
# Requires a pristine upstream checkout and the user's verified link-time libc++.
set -eu
: "${WRAPPER_SOURCE:?Set the pristine pinned Wrapper checkout}"
: "${ANDROID_NDK_HOME:?Set the verified Android NDK r23b directory}"
: "${APPLE_LIBCXX:?Set the profile-verified x86_64 libc++_shared.so}"
: "${BUILD_DIR:?Set a new output directory outside the checkout}"
ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
test "$(git -C "$WRAPPER_SOURCE" rev-parse HEAD)" = c87379dc611e48d92d7dbd55d70ec337b0b12dab
test -z "$(git -C "$WRAPPER_SOURCE" status --porcelain)"
test ! -e "$BUILD_DIR"
mkdir -p "$BUILD_DIR/source"
git -C "$WRAPPER_SOURCE" archive HEAD | tar -x -C "$BUILD_DIR/source"
cd "$BUILD_DIR/source"
git apply "$ROOT/vendor/windows-native/session-validation.patch"
cmake -S . -B "$BUILD_DIR/android" -G Ninja \
 -DCMAKE_BUILD_TYPE=Release \
 "-DCMAKE_C_FLAGS=-ffile-prefix-map=$BUILD_DIR/source=/usr/src/qrip-wrapper -ffile-prefix-map=$BUILD_DIR/android/_deps=/usr/src/qrip-deps -ffile-prefix-map=$ANDROID_NDK_HOME=/opt/android-ndk-r23b" \
 "-DCMAKE_CXX_FLAGS=-ffile-prefix-map=$BUILD_DIR/source=/usr/src/qrip-wrapper -ffile-prefix-map=$BUILD_DIR/android/_deps=/usr/src/qrip-deps -ffile-prefix-map=$ANDROID_NDK_HOME=/opt/android-ndk-r23b" \
 -DCMAKE_TOOLCHAIN_FILE="$ANDROID_NDK_HOME/build/cmake/android.toolchain.cmake" \
 -DANDROID_USE_LEGACY_TOOLCHAIN_FILE=ON -DANDROID_ABI=x86_64 -DANDROID_PLATFORM=android-21 \
 -DANDROID_STL=c++_shared -DAPPLE_LIBCXX="$APPLE_LIBCXX"
cmake --build "$BUILD_DIR/android" --target apple-music-worker -j 2
c++ -std=c++17 -Wall -Wextra -Werror -I native -I "$BUILD_DIR/android/generated" \
 -I "$BUILD_DIR/android/_deps/json-src/single_include" tests/qrip_session_validation_tests.cpp -o "$BUILD_DIR/validation-tests"
"$BUILD_DIR/validation-tests"
"$ANDROID_NDK_HOME/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-strip" --strip-debug \
 -o "$BUILD_DIR/apple-music-worker" "$BUILD_DIR/android/apple-music-worker"
sha256sum "$BUILD_DIR/apple-music-worker"
