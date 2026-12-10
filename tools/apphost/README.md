# Linux AppHost templates

These unbound templates come from `dotnet/runtime` **v11.0.0**, commit
`deae2e32bf0e018e09d64597b7c59b62b73bb3ce`. The source manifest of the
.NET SDK 11.0.100 used by PowerShell maps its runtime to this commit.
When upgrading .NET, update the pinned source and regenerate both templates.

`disable-diagnostics.patch` changes only Linux AppHost startup, before
`exe_start()` loads hostfxr/CoreCLR. `setenv(..., 0)` supplies
`POWERSHELL_DIAGNOSTICS_OPTOUT=1` and `DOTNET_EnableDiagnostics=0` only when
absent. Failures use the host's existing error reporting and `HostApiFailed`
exit code. PowerShell and CoreCLR diagnostic implementations are unchanged.

The release build supports Linux x64, Linux ARM64 and macOS ARM64. The Unix
project selects the two Linux templates in `SelectPowerShellAppHost`, before
SDK `_GetAppHostPaths`, after its dependencies resolve `AppHostRuntimeIdentifier`.
The SDK's `CreateAppHost` still binds `pwsh.dll`. Daily builds consume the
checked-in templates without building native code or replacing SDK/NuGet files.
Other RIDs and platforms continue to use the SDK's official templates.

## Rebuilding

Run from the repository root with Bash, Git, Make, CMake >= 3.26 and a C/C++
compiler. The runtime build bootstraps its required .NET SDK/Arcade tools.
`DOTNET_INSTALL_DIR` can point to the SDK version requested by runtime's
`global.json` (11.0.100-rc.1.26425.128 for this commit). Source, tool
bootstrap and NuGet restore are isolated under `tmp/apphost`; an existing
checkout can be selected with `--runtime-source /absolute/path`.

The script configures the upstream `host.native` subset using
`/p:ConfigureOnly=true`, then builds its CMake `apphost` target and copies the
stripped, unbound result. It does not compile CoreCLR, managed runtime libraries
or unused host products. Upstream C# bootstrap-task analyzers are disabled with
`/p:RunAnalyzers=false`; native compiler checks remain enabled.

Select one RID per invocation and provide its matching toolchain/sysroot.
Use a clean compiler environment; inherited Conda/micromamba flags can select
host headers/libraries or incompatible architecture options. For example:

```bash
export DOTNET_INSTALL_DIR=/path/to/dotnet-sdk
export PATH=/path/to/cmake/bin:/usr/bin:/bin
unset CFLAGS CXXFLAGS CPPFLAGS LDFLAGS CPATH LIBRARY_PATH LD_LIBRARY_PATH CMAKE_PREFIX_PATH
unset OMP_NUM_THREADS OMP_THREAD_LIMIT
```

For the checked-in x64 template, GCC 11.4.0 was used with an Ubuntu 18.04 sysroot.
Download and unpack these packages into `tmp/apphost/x64-rootfs` with
`dpkg-deb -x` (no root access is needed):

- [libc6_2.27-3ubuntu1.6_amd64.deb](https://mirrors.aliyun.com/ubuntu/pool/main/g/glibc/libc6_2.27-3ubuntu1.6_amd64.deb)
- [libc6-dev_2.27-3ubuntu1.6_amd64.deb](https://mirrors.aliyun.com/ubuntu/pool/main/g/glibc/libc6-dev_2.27-3ubuntu1.6_amd64.deb)
- [linux-libc-dev_4.15.0-213.224_amd64.deb](https://mirrors.aliyun.com/ubuntu/pool/main/l/linux/linux-libc-dev_4.15.0-213.224_amd64.deb)

Make the unpacked sysroot relocatable before building:

```bash
sysroot="$PWD/tmp/apphost/x64-rootfs"
while IFS= read -r -d '' link; do
    target=$(readlink "$link")
    if [[ "$target" == /* ]]; then
        ln -sfn "$(realpath -m --relative-to="$(dirname "$link")" "$sysroot$target")" "$link"
    fi
done < <(find "$sysroot" -type l -print0)

ROOTFS_DIR="$sysroot" tools/apphost/build.sh --rid linux-x64 \
    --cmake-arg "-DCMAKE_EXE_LINKER_FLAGS=-B$sysroot/usr/lib/x86_64-linux-gnu"
```

`-B` makes native GCC resolve startup objects and libraries from the sysroot.
The resulting x64 template requires at most `GLIBC_2.16`, matching the SDK's
original template, and has no custom runtime library paths.

For the ARM64 template, use the [Arm GNU 10.3-2021.07 Linux cross toolchain](https://developer.arm.com/-/media/Files/downloads/gnu-a/10.3-2021.07/binrel/gcc-arm-10.3-2021.07-x86_64-aarch64-none-linux-gnu.tar.xz).
Extract it under `tmp/apphost/toolchains`. Download the ARM64 variants of the
same three Ubuntu packages from `https://mirrors.aliyun.com/ubuntu-ports/pool/`,
unpack into `tmp/apphost/arm64-rootfs`, and make their symlinks relative using
the same procedure as x64. Then:

```bash
toolchain="$PWD/tmp/apphost/toolchains/gcc-arm-10.3-2021.07-x86_64-aarch64-none-linux-gnu"
sysroot="$PWD/tmp/apphost/arm64-rootfs"
export PATH="$toolchain/bin:$PATH"
export ROOTFS_DIR="$sysroot"
export TOOLCHAIN=aarch64-none-linux-gnu
export CLR_CC="$toolchain/bin/aarch64-none-linux-gnu-gcc"
export CLR_CXX="$toolchain/bin/aarch64-none-linux-gnu-g++"
compiler_headers=$("$CLR_CC" -print-file-name=include)
fixed_headers=$("$CLR_CC" -print-file-name=include-fixed)
CFLAGS="-nostdinc -isystem $sysroot/usr/include"
CFLAGS+=" -isystem $sysroot/usr/include/aarch64-linux-gnu"
CFLAGS+=" -isystem $compiler_headers -idirafter $fixed_headers"
export CFLAGS
export CXXFLAGS=-static-libstdc++
tools/apphost/build.sh --rid linux-arm64 \
    --cmake-arg "-DCMAKE_EXE_LINKER_FLAGS=-B$sysroot/usr/lib/aarch64-linux-gnu"
```

The compiler's bundled libc and fixed libc headers are newer than this sysroot.
`-nostdinc` selects the sysroot's headers plus compiler built-in headers explicitly;
fixed headers provide compiler constants as a final fallback. The multiarch
include directory matches the Ubuntu packages. The C++ compiler
probe links its standard library statically to avoid its bundled shared library's
newer glibc requirement. AppHost itself is C and links no C++ standard library.
The resulting ARM64 template requires at most `GLIBC_2.17`, matching the SDK's
original template; its native library dependencies are unchanged.

Download SHA256 values:

```text
5b813d4512491cd8fb30b2eb9192349ee75ffe3c9f21ae136cc7b2429f70c3b2  libc6_2.27-3ubuntu1.6_amd64.deb
96ae7d2cf38f0547ca3cccb3344c8802fdf5bcd71c4b6d9aed09558ac8cc87db  libc6-dev_2.27-3ubuntu1.6_amd64.deb
06d9f16644d3a1b2ab7dd01730e833d516b6f575d975855f496eea6463fef2f6  linux-libc-dev_4.15.0-213.224_amd64.deb
0b4348723ff763cb5d256283a362fb1f4db0658df9331c19b29c63a94cbb00dc  libc6_2.27-3ubuntu1.6_arm64.deb
69586108d590bdd350d115c1b4a58763d930b9776bd554fd14462ffbbd305d19  libc6-dev_2.27-3ubuntu1.6_arm64.deb
9e350db851f6cf12ae14d6a611ec2102e7d03004e9ea143c67e541fe7cf11f47  linux-libc-dev_4.15.0-213.224_arm64.deb
1e33d53dea59c8de823bbdfe0798280bdcd138636c7060da9d77a97ded095a84  gcc-arm-10.3-2021.07-x86_64-aarch64-none-linux-gnu.tar.xz
```

Checked-in template SHA256 values:

```text
89c3184a07d7f2e84284f14e0d97fd141a2eb64f8eb2e190ca85dd60220c703c  linux-x64/apphost
018295a109b8e556a0719327ce68dc8e6bdd914d35722498e280da9cd3094fca  linux-arm64/apphost
```

## Verification and overrides

On Linux with Python 3.10+ and strace available:

```bash
python test/powershell/Host/AppHostDiagnostics.py /absolute/path/to/pwsh
```

The tests use short temporary paths under repository `tmp` to respect Unix
socket path limits. Traces are retained under `tmp/apphost-diagnostics/verification`.
They cover interactive/ordinary/login shells, profiles, scripts, the existing
`AttemptExecPwshLogin` chain, independent overrides, child inheritance and real
PSHost/.NET IPC requests. Default non-login startup has one successful exec;
login startup retains PowerShell's existing exec chain.

To restore both channels, set variables **before launching** the executable:

```bash
POWERSHELL_DIAGNOSTICS_OPTOUT=0 DOTNET_EnableDiagnostics=1 pwsh
```

Either variable can be overridden independently. Explicit empty values are also
preserved; their meaning remains that of the original diagnostic implementations.
These defaults become process environment variables and are inherited by all
children, including other .NET executables. A child can override them before
launch. Changing a variable after CoreCLR startup cannot re-enable already
initialized runtime diagnostics. `DOTNET_EnableDiagnostics=0` also disables
CoreCLR debugger/profiler/EventPipe support, as specified by the upstream switch.

Starting `dotnet pwsh.dll` bypasses AppHost and therefore its defaults.
The template does not prevent the creation of unrelated temporary files or
remove diagnostic files left by older processes.

Reference: [upstream AppHost workflow](https://github.com/dotnet/runtime/blob/deae2e32bf0e018e09d64597b7c59b62b73bb3ce/docs/workflow/testing/host/using-apphost.md).
