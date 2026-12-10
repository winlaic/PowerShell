#!/usr/bin/env bash
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$script_dir/../.." && pwd -P)
runtime_commit=deae2e32bf0e018e09d64597b7c59b62b73bb3ce
runtime_version=11.0.0
work_dir="$repo_root/tmp/apphost"
runtime_source="$work_dir/runtime"
rid=
cmake_args=()

log() {
    if [[ -t 1 ]]; then
        printf '\033[90m%s\033[0m | \033[32m[INFO] \033[0m | apphost | %s\n' "$(date '+%Y-%m-%d %H:%M:%S.%3N')" "$*"
    else
        printf '%s | [INFO]  | apphost | %s\n' "$(date '+%Y-%m-%d %H:%M:%S.%3N')" "$*"
    fi
}

usage() {
    printf '%s\n' \
        'Usage: tools/apphost/build.sh --rid linux-x64|linux-arm64 [--runtime-source PATH] [--cmake-arg ARG]' \
        'Requires CMake >= 3.26, a C/C++ compiler, and the SDK required by dotnet/runtime.' \
        'For cross builds, set ROOTFS_DIR and the upstream TOOLCHAIN/CLR_CC/CLR_CXX variables.'
}

while (($#)); do
    case "$1" in
        --rid)
            case "${2:-}" in
                linux-x64|linux-arm64) rid=$2 ;;
                *) usage >&2; exit 2 ;;
            esac
            shift 2
            ;;
        --runtime-source)
            runtime_source=${2:?--runtime-source requires a path}
            shift 2
            ;;
        --cmake-arg)
            cmake_args+=(--cmakeargs "${2:?--cmake-arg requires an argument}")
            shift 2
            ;;
        --help|-h)
            usage
            exit 0
            ;;
        *) usage >&2; exit 2 ;;
    esac
done

if [[ -z "$rid" ]]; then
    usage >&2
    exit 2
fi

log "Building the $rid AppHost template for .NET $runtime_version."
mkdir -p "$work_dir"
export TMPDIR="$repo_root/tmp"
export NUGET_PACKAGES="$work_dir/packages"

if [[ ! -d "$runtime_source/.git" ]]; then
    log "Fetching dotnet/runtime commit $runtime_commit."
    git clone --depth 1 --branch "v$runtime_version" --filter=blob:none --no-checkout https://github.com/dotnet/runtime.git "$runtime_source"
    git -C "$runtime_source" sparse-checkout init --cone --sparse-index
    git -C "$runtime_source" sparse-checkout set eng src/native src/coreclr/pal src/installer src/tasks src/libraries/Common src/libraries/System.Runtime.InteropServices/gen
    git -C "$runtime_source" checkout --detach "$runtime_commit"
fi
runtime_source=$(cd -- "$runtime_source" && pwd -P)

if [[ "$(git -C "$runtime_source" rev-parse HEAD)" != "$runtime_commit" ]]; then
    printf 'Expected dotnet/runtime commit %s at %s.\n' "$runtime_commit" "$runtime_source" >&2
    exit 1
fi

patch_file="$script_dir/disable-diagnostics.patch"
if git -C "$runtime_source" apply --reverse --check "$patch_file" 2>/dev/null; then
    log 'The diagnostic-default patch is already applied.'
else
    git -C "$runtime_source" apply --check "$patch_file"
    git -C "$runtime_source" apply "$patch_file"
    log 'Applied the diagnostic-default patch.'
fi

arch=${rid#linux-}
# The upstream cross toolchain also reads this during CMake's automatic regeneration.
export TARGET_BUILD_ARCH="$arch"
# The subset also bootstraps upstream C# build tasks; only native host code is changed.
args=(
    host.native --configuration Release --arch "$arch" --os linux --gcc --ninja false
    /p:RunAnalyzers=false /p:ConfigureOnly=true /p:VersionSuffix=
    "${cmake_args[@]}"
)
if [[ -n "${ROOTFS_DIR:-}" ]]; then
    args+=(--cross)
else
    case "$(uname -m):$arch" in
        x86_64:x64|aarch64:arm64) ;;
        *) printf 'Set ROOTFS_DIR to the matching cross-build sysroot for %s.\n' "$rid" >&2; exit 1 ;;
    esac
fi

log "Configuring the host.native subset for $rid."
(cd -- "$runtime_source" && ./build.sh "${args[@]}")
build_dir="$runtime_source/artifacts/obj/$rid.Release"
log 'Compiling the native apphost target.'
cmake --build "$build_dir" --target apphost --parallel "$(nproc)"
output="$build_dir/apphost/standalone/apphost"
if [[ ! -f "$output" ]]; then
    printf 'AppHost was not produced at %s.\n' "$output" >&2
    exit 1
fi
mkdir -p "$script_dir/$rid"
install -m 0755 "$output" "$script_dir/$rid/apphost"
log "Saved $script_dir/$rid/apphost."
