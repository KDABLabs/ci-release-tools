#!/usr/bin/env bash

# SPDX-FileCopyrightText: 2026 Klarälvdalens Datakonsult AB, a KDAB Group company <info@kdab.com>
# SPDX-License-Identifier: MIT

set -e

error_handler() {
    local exit_code=$?
    if [ $exit_code -ne 0 ]; then
        echo "Error: Build failed with exit code $exit_code"
    fi
}

trap error_handler EXIT

# Takes precedence over RUNPATH, so tools run during the build would load another Qt's libraries
unset LD_LIBRARY_PATH

USE_KDAB_PATCHES=0
if [ "$1" = "--kdab" ]; then
    USE_KDAB_PATCHES=1
    shift
fi

if [ $# -ne 4 ]; then
    echo "Usage: $0 [--kdab] <preset> <qt-version> <qtsrc-dir> <parent-install-dir>"
    echo "  preset: asan, asan_ubsan, ubsan, tsan, profile, debug, or static"
    echo "  --kdab: use the kdab/<qt-version> branch of each KDAB repo that has one,"
    echo "          instead of upstream Qt"
    exit 1
fi

PRESET="$1"
QT_VERSION="$2"
QTSRC_DIR="$3"
PARENT_INSTALL_DIR="$4"

# KDAB repos have patches
KDAB_REPOS=("qtbase" "qtshadertools" "qtdeclarative" "qtwayland")
QT_REPOS=("qtsvg" "qt5compat" "qttools" "qtscxml" "qtremoteobjects")

ORDERED_REPOS=("qtbase" "qtsvg" "qtshadertools" "qtdeclarative" "qtwayland" "qt5compat" "qttools" "qtscxml" "qtremoteobjects")

INSTALL_DIR="$PARENT_INSTALL_DIR"/qt-"$QT_VERSION"-"$PRESET"

case "$PRESET" in
    asan|asan_ubsan|ubsan|tsan|msan|profile|debug|static)
        ;;
    *)
        echo "Error: Invalid preset '$PRESET'. Must be one of: asan, asan_ubsan, ubsan, tsan, msan, profile, debug, static"
        exit 1
        ;;
esac

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

mkdir -p "$PARENT_INSTALL_DIR"

build_qt_module() {
    local repo="$1"

    cd "$QTSRC_DIR/$repo"
    mkdir -p "build-${PRESET}" && cd "build-${PRESET}"
    "${INSTALL_DIR}/bin/qt-cmake" ..
    ninja -v && ninja install && cp compile_commands.json .. && cd ..
}

checkout_upstream() {
    local repo_dir="$1"
    local remote="$2"

    if git -C "$repo_dir" rev-parse --verify --quiet "$remote/$QT_VERSION" >/dev/null; then
        git -C "$repo_dir" checkout -B "$QT_VERSION" "$remote/$QT_VERSION"
    else
        git -C "$repo_dir" checkout --detach "$QT_VERSION"
    fi
}

KDAB_BRANCHES_USED=0
for repo in "${KDAB_REPOS[@]}"; do
    REPO_DIR="$QTSRC_DIR/$repo"
    if [ ! -d "$REPO_DIR" ]; then
        git clone "kdab:/KDAB/$repo.git" "$REPO_DIR"
        git -C $REPO_DIR remote add github "https://github.com/qt/$repo.git"
        git -C $REPO_DIR fetch github
    else
        echo "Updating KDAB repo '$repo'"
        git -C $REPO_DIR fetch origin
        git -C $REPO_DIR fetch github
        git -C $REPO_DIR clean -fdx
    fi
    if [ "$USE_KDAB_PATCHES" = 1 ] && git -C $REPO_DIR rev-parse --verify --quiet "origin/kdab/$QT_VERSION" >/dev/null; then
        git -C $REPO_DIR checkout -B "kdab/$QT_VERSION" "origin/kdab/$QT_VERSION"
        KDAB_BRANCHES_USED=1
    else
        checkout_upstream "$REPO_DIR" github
    fi
done

if [ "$USE_KDAB_PATCHES" = 1 ] && [ "$KDAB_BRANCHES_USED" = 0 ]; then
    echo "Error: --kdab given, but no KDAB repo has a 'kdab/$QT_VERSION' branch"
    exit 1
fi

for repo in "${QT_REPOS[@]}"; do
    REPO_DIR="$QTSRC_DIR/$repo"
    if [ ! -d "$REPO_DIR" ]; then
        git clone "https://github.com/qt/$repo.git" "$REPO_DIR"
    else
        echo "Updating Qt repo '$repo'"
        git -C $REPO_DIR fetch origin
        git -C $REPO_DIR clean -fdx
    fi
    checkout_upstream "$REPO_DIR" origin
done

git -C "$QTSRC_DIR/qttools" submodule update --init --recursive

echo "Building Qt $QT_VERSION with preset '$PRESET' in '$PARENT_INSTALL_DIR' from source at '$QTSRC_DIR'"

cd "$QTSRC_DIR"/
cp "$SCRIPT_DIR/CMakePresets.json" qtbase/
cd qtbase

BUILD_DIR="build-${PRESET}"
rm -rf "${INSTALL_DIR}"
rm -rf "${BUILD_DIR}"
cmake --preset="$PRESET" -DCMAKE_INSTALL_PREFIX="$INSTALL_DIR"
cmake --build "$BUILD_DIR"/ --verbose
cmake --install "$BUILD_DIR"/
cp "${BUILD_DIR}"/compile_commands.json $QTSRC_DIR/qtbase/

for repo in "${ORDERED_REPOS[@]}"; do
    if [ "$repo" = "qtbase" ]; then
        continue
    fi

    build_qt_module "$repo"
done

strip -s "$INSTALL_DIR"/bin/* || true
