# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Verify Linux AppHost diagnostic defaults with strace; pass the pwsh path."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


PWSH = str(Path(sys.argv.pop(1)).resolve())
ROOT = Path(__file__).resolve().parents[3]
OUTPUT = ROOT / "tmp" / "apphost-diagnostics" / "verification"
ENVIRONMENT_COMMAND = (
    '"PS:$env:POWERSHELL_DIAGNOSTICS_OPTOUT/DN:$env:DOTNET_EnableDiagnostics"'
)
IPC_PATTERNS = {
    "powershell": re.compile(r"bind\(.*CoreFxPipe_PSHost\.[^\n]*= 0"),
    "dotnet": re.compile(r"bind\(.*dotnet-diagnostic-[^\n]*= 0"),
    "debug-in": re.compile(r"mknodat\(.*clr-debug-pipe-[^\n]*-in\"[^\n]*= 0"),
    "debug-out": re.compile(r"mknodat\(.*clr-debug-pipe-[^\n]*-out\"[^\n]*= 0"),
}


class AppHostDiagnosticsTests(unittest.TestCase):
    def setUp(
        self,
    ) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="i-", dir=ROOT / "tmp")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.environment = os.environ.copy()
        for name in (
            "POWERSHELL_DIAGNOSTICS_OPTOUT",
            "DOTNET_EnableDiagnostics",
            "COMPlus_EnableDiagnostics",
            "DOTNET_EnableDiagnostics_IPC",
            "DOTNET_DiagnosticPorts",
            "__PWSH_LOGIN_CHECKED",
        ):
            self.environment.pop(name, None)
        self.environment["TMPDIR"] = str(self.directory)
        self.environment["XDG_CONFIG_HOME"] = str(self.directory / "config")
        self.environment["XDG_CACHE_HOME"] = str(self.directory / "cache")
        self.environment["DOTNET_PROCESSOR_COUNT"] = "4"
        self.output = OUTPUT / self.id().split(".")[-1]
        self.output.mkdir(parents=True, exist_ok=True)
        self.trace_count = 0

    def trace(
        self,
        arguments: list[str],
        overrides: dict[str, str] | None = None,
        input_text: str | None = None,
    ) -> tuple[str, str]:
        environment = self.environment | (overrides or {})
        self.trace_count += 1
        prefix = f"trace-{os.getpid()}-{self.trace_count}"
        result = subprocess.run(
            [
                "strace", "-ff", "-s", "256",
                "-e", "trace=%file,%network,%process",
                "-o", str(self.output / prefix),
                *arguments,
            ],
            env=environment,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=60,
        )
        (self.output / "stdout.txt").write_text(result.stdout)
        (self.output / "stderr.txt").write_text(result.stderr)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        trace = "\n".join(path.read_text() for path in self.output.glob(prefix + ".*"))
        return result.stdout, trace

    def command(
        self,
        script: str = ENVIRONMENT_COMMAND,
    ) -> list[str]:
        return [PWSH, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]

    def assert_disabled(
        self,
        trace: str,
    ) -> None:
        for name, pattern in IPC_PATTERNS.items():
            self.assertIsNone(pattern.search(trace), f"Created {name} diagnostic IPC")

    def assert_login_chain(
        self,
        trace: str,
    ) -> None:
        # Login profiles may launch their own commands; inspect PowerShell's exec chain.
        steps = re.findall(r'execve\("(' + re.escape(PWSH) + r'|/bin/sh)"[^\n]*= 0', trace)
        self.assertEqual([PWSH, "/bin/sh", PWSH], steps)

    def test_noninteractive_defaults_and_process_count(
        self,
    ) -> None:
        output, trace = self.trace(self.command())
        self.assertIn("PS:1/DN:0", output)
        self.assert_disabled(trace)
        self.assertEqual(1, len(re.findall(r"execve\([^\n]*= 0", trace)))

    def test_interactive_defaults(
        self,
    ) -> None:
        output, trace = self.trace(
            [PWSH, "-NoLogo", "-NoProfile"],
            input_text=ENVIRONMENT_COMMAND + "\nexit\n",
        )
        self.assertIn("PS:1/DN:0", output)
        self.assert_disabled(trace)

    def test_noninteractive_file_defaults(
        self,
    ) -> None:
        script = self.directory / "script.ps1"
        script.write_text(ENVIRONMENT_COMMAND)
        output, trace = self.trace([PWSH, "-NoProfile", "-NonInteractive", "-File", str(script)])
        self.assertIn("PS:1/DN:0", output)
        self.assert_disabled(trace)

    def test_profile_observes_defaults(
        self,
    ) -> None:
        config = self.directory / "config" / "powershell"
        config.mkdir(parents=True)
        (config / "Microsoft.PowerShell_profile.ps1").write_text(
            "'PROFILE'; " + ENVIRONMENT_COMMAND
        )
        output, trace = self.trace([PWSH, "-NonInteractive", "-Command", "'READY'"])
        self.assertIn("PROFILE", output)
        self.assertIn("PS:1/DN:0", output)
        self.assert_disabled(trace)

    def test_normal_shell_defaults(
        self,
    ) -> None:
        output, trace = self.trace(["/bin/bash", "-c", 'exec "$@"', "test", *self.command()])
        self.assertIn("PS:1/DN:0", output)
        self.assert_disabled(trace)

    def test_login_flag_and_attempt_exec(
        self,
    ) -> None:
        output, trace = self.trace([PWSH, "-Login", *self.command()[1:]])
        self.assertIn("PS:1/DN:0", output)
        self.assert_disabled(trace)
        self.assert_login_chain(trace)

    def test_login_argv_zero(
        self,
    ) -> None:
        output, trace = self.trace(
            ["/bin/bash", "-c", 'exec -a -pwsh "$@"', "test", *self.command()]
        )
        self.assertIn("PS:1/DN:0", output)
        self.assert_disabled(trace)
        self.assert_login_chain(trace)

    def test_attempt_exec_recursion_guard(
        self,
    ) -> None:
        output, trace = self.trace(
            [PWSH, "-Login", *self.command()[1:]],
            overrides={"__PWSH_LOGIN_CHECKED": "1"},
        )
        self.assertIn("PS:1/DN:0", output)
        self.assert_disabled(trace)
        self.assertEqual(1, len(re.findall(r"execve\([^\n]*= 0", trace)))

    def test_explicit_overrides_restore_each_diagnostic_channel(
        self,
    ) -> None:
        for powershell, dotnet in (("0", "0"), ("1", "1"), ("0", "1")):
            with self.subTest(powershell=powershell, dotnet=dotnet):
                output, trace = self.trace(
                    self.command(),
                    overrides={
                        "POWERSHELL_DIAGNOSTICS_OPTOUT": powershell,
                        "DOTNET_EnableDiagnostics": dotnet,
                    },
                )
                self.assertIn(f"PS:{powershell}/DN:{dotnet}", output)
                self.assertEqual(powershell == "0", bool(IPC_PATTERNS["powershell"].search(trace)))
                for name in ("dotnet", "debug-in", "debug-out"):
                    self.assertEqual(dotnet == "1", bool(IPC_PATTERNS[name].search(trace)))

    def test_individual_overrides_preserve_other_defaults(
        self,
    ) -> None:
        for overrides, expected in (
            ({"POWERSHELL_DIAGNOSTICS_OPTOUT": "0"}, "PS:0/DN:0"),
            ({"DOTNET_EnableDiagnostics": "1"}, "PS:1/DN:1"),
            ({"POWERSHELL_DIAGNOSTICS_OPTOUT": "", "DOTNET_EnableDiagnostics": ""}, "PS:/DN:"),
        ):
            with self.subTest(overrides=overrides):
                output, _ = self.trace(self.command(), overrides=overrides)
                self.assertIn(expected, output)

    def test_dotnet_diagnostic_process_info_request(
        self,
    ) -> None:
        # .NET 11 ds-protocol.h: 20-byte header, Process/GetProcessInfo = 0x04/0x00.
        script = r"""
$ErrorActionPreference = 'Stop'
$path = (Get-ChildItem "$env:TMPDIR/dotnet-diagnostic-$PID-*-socket").FullName
$socket = [Net.Sockets.Socket]::new([Net.Sockets.AddressFamily]::Unix, [Net.Sockets.SocketType]::Stream, [Net.Sockets.ProtocolType]::Unspecified)
try {
    $socket.ReceiveTimeout = 5000
    $socket.Connect([Net.Sockets.UnixDomainSocketEndPoint]::new($path))
    $header = [byte[]]::new(20)
    [Text.Encoding]::ASCII.GetBytes('DOTNET_IPC_V1').CopyTo($header, 0)
    $header[14] = 20
    $header[16] = 4
    if ($socket.Send($header) -ne 20) { throw 'Incomplete request' }
    $response = [byte[]]::new(28)
    $offset = 0
    while ($offset -lt $response.Length) {
        $count = $socket.Receive($response, $offset, $response.Length - $offset, [Net.Sockets.SocketFlags]::None)
        if ($count -eq 0) { throw 'Incomplete response' }
        $offset += $count
    }
    if ($response[16] -ne 255 -or $response[17] -ne 0 -or [BitConverter]::ToInt64($response, 20) -ne $PID) {
        throw 'Unexpected ProcessInfo response'
    }
    'DOTNET_IPC:OK'
} finally { $socket.Dispose() }
"""
        output, _ = self.trace(self.command(script), overrides={"DOTNET_EnableDiagnostics": "1"})
        self.assertIn("DOTNET_IPC:OK", output)

    def test_child_override_restores_powershell_remoting(
        self,
    ) -> None:
        quoted = PWSH.replace("'", "''")
        script = r"""
$ErrorActionPreference = 'Stop'
$info = [Diagnostics.ProcessStartInfo]::new('__PWSH__')
$info.UseShellExecute = $false
foreach ($argument in @('-NoProfile', '-NonInteractive', '-Command', 'Start-Sleep 30')) { $info.ArgumentList.Add($argument) }
$info.Environment['POWERSHELL_DIAGNOSTICS_OPTOUT'] = '0'
$child = [Diagnostics.Process]::Start($info)
$runspace = $null
$remote = $null
try {
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while (-not (Get-PSHostProcessInfo -Id $child.Id)) {
        if ([DateTime]::UtcNow -ge $deadline) { throw 'PSHost pipe did not become available' }
        Start-Sleep -Milliseconds 100
    }
    $connection = [Management.Automation.Runspaces.NamedPipeConnectionInfo]::new($child.Id)
    $runspace = [runspacefactory]::CreateRunspace($connection)
    $runspace.Open()
    $remote = [powershell]::Create()
    $remote.Runspace = $runspace
    $value = $remote.AddScript('$PID').Invoke()
    if ($value.Count -ne 1 -or $value[0] -ne $child.Id) { throw 'Unexpected remote process ID' }
    'PSHOST_IPC:OK'
} finally {
    if ($remote) { $remote.Dispose() }
    if ($runspace) { $runspace.Dispose() }
    if (-not $child.HasExited) { $child.Kill() }
    $child.WaitForExit()
    $child.Dispose()
}
""".replace("__PWSH__", quoted)
        output, trace = self.trace(self.command(script))
        self.assertIn("PSHOST_IPC:OK", output)
        self.assertIsNotNone(IPC_PATTERNS["powershell"].search(trace))
        self.assertIsNone(IPC_PATTERNS["dotnet"].search(trace))

    def test_children_inherit_defaults(
        self,
    ) -> None:
        quoted = PWSH.replace("'", "''")
        script = ENVIRONMENT_COMMAND + f"; & '{quoted}' -NoProfile -NonInteractive -Command '{ENVIRONMENT_COMMAND}'"
        output, trace = self.trace(self.command(script))
        self.assertEqual(2, output.count("PS:1/DN:0"))
        self.assert_disabled(trace)

    def test_native_children_inherit_defaults(
        self,
    ) -> None:
        output, trace = self.trace(self.command(
            "& /usr/bin/printenv POWERSHELL_DIAGNOSTICS_OPTOUT DOTNET_EnableDiagnostics"
        ))
        self.assertEqual("1\n0\n", output)
        self.assert_disabled(trace)


if __name__ == "__main__":
    unittest.main(verbosity=2)
