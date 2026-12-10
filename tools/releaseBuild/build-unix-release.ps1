# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

param(
    [ValidateSet('linux-x64', 'linux-arm64', 'osx-arm64')]
    [string[]] $Runtime = @('linux-x64', 'linux-arm64', 'osx-arm64'),
    [string] $SdkRoot,
    [string] $OutputDirectory,
    [string] $NugetCache,
    [ValidateRange(1, [int]::MaxValue)]
    [int] $ProcessorCount = 16
)

$ErrorActionPreference = 'Stop'
$ErrorView = 'NormalView'
Set-StrictMode -Version Latest
$RepoRoot = (Resolve-Path "$PSScriptRoot/../..").Path
$SdkVersion = (Get-Content "$RepoRoot/global.json" -Raw | ConvertFrom-Json).sdk.version
if (-not $SdkRoot) { $SdkRoot = "/dev/shm/yelingxuan/powershell-dotnet/$SdkVersion" }
if (-not $OutputDirectory) { $OutputDirectory = "$RepoRoot/bin/release-unix" }
if (-not $NugetCache) { $NugetCache = "/dev/shm/yelingxuan/powershell-nuget" }
$OutputDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
$env:DOTNET_ROOT = $SdkRoot
$env:PATH = "$SdkRoot$([IO.Path]::PathSeparator)$env:PATH"
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$env:DOTNET_NOLOGO = '1'
$env:DOTNET_PROCESSOR_COUNT = $ProcessorCount.ToString()
$env:NUGET_PACKAGES = $NugetCache
$env:PS_RELEASE_BUILD = '1'
$Status = '失败'
$Result = 'Build did not complete.'
$Packages = [System.Collections.Generic.List[object]]::new()
New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
Start-Transcript -Path "$OutputDirectory/build.log" -Append | Out-Null
try {
    Write-Host '[Release] Starting Unix release builds.'
    Push-Location $RepoRoot
    try {
        $SourceCommit = git rev-parse HEAD
        if ($LASTEXITCODE -ne 0) { throw 'Cannot resolve source commit.' }
        $Version = git describe --long --abbrev=12
        if ($LASTEXITCODE -ne 0) { throw 'Cannot resolve source version.' }
        $Version = $Version -replace '^v', ''
        $InstalledSdk = dotnet --version
        if ($LASTEXITCODE -ne 0 -or $InstalledSdk -ne $SdkVersion) {
            throw "Expected SDK $SdkVersion; found $InstalledSdk."
        }
        Import-Module "$RepoRoot/build.psm1"
        Import-Module "$RepoRoot/tools/packaging/packaging.psm1"
        Switch-PSNugetConfig -Source NuGetOnly
        foreach ($Rid in $Runtime) {
            Write-Host "[Release] Building $Rid from $SourceCommit."
            $PublishPath = "$OutputDirectory/$Rid"
            Start-PSBuild -Configuration Release -Runtime $Rid -Output $PublishPath -Restore -ResGen
            if (-not (Test-Path "$PublishPath/pwsh")) { throw "Missing $Rid executable." }
            $Platform, $Architecture = $Rid -split '-'
            $NativeExtension = if ($Platform -eq 'osx') { 'dylib' } else { 'so' }
            foreach ($FileName in @('pwsh', "libcoreclr.$NativeExtension", "libpsl-native.$NativeExtension")) {
                file "$PublishPath/$FileName"
                if ($LASTEXITCODE -ne 0) { throw "Cannot inspect $Rid/$FileName." }
            }
            $PeInfo = Get-PEInfo -File "$PublishPath/System.Management.Automation.dll"
            $ExpectedOS = if ($Platform -eq 'osx') { 'Apple' } else { 'Linux' }
            $ExpectedArchitecture = if ($Architecture -eq 'arm64') { 'Arm64' } else { 'Amd64' }
            if (-not $PeInfo.CrossGen -or $PeInfo.OS.ToString() -ne $ExpectedOS -or
                $PeInfo.Architecture.ToString() -ne $ExpectedArchitecture) {
                throw "Unexpected ReadyToRun assembly for $Rid`: $($PeInfo | ConvertTo-Json -Compress)"
            }
            Write-Host "[Release] Verified ReadyToRun: $($PeInfo | ConvertTo-Json -Compress)"
            Save-PSOptions -PSOptionsPath "$PublishPath/psoptions.json"
            chmod 755 "$PublishPath/pwsh"
            if ($LASTEXITCODE -ne 0) { throw "Cannot set $Rid executable permissions." }
            if ($Rid -eq 'linux-x64' -and $IsLinux -and
                [Runtime.InteropServices.RuntimeInformation]::ProcessArchitecture.ToString() -eq 'X64') {
                Write-Host '[Release] Running Linux x64 smoke checks.'
                Remove-Item Env:DOTNET_PROCESSOR_COUNT
                & "$PublishPath/pwsh" -NoProfile -NonInteractive -Command {
                    $ErrorActionPreference = 'Stop'
                    $PSVersionTable | ConvertTo-Json
                    Get-Module -ListAvailable | Select-Object Name, Version | Format-Table
                    if ((1..100 | Measure-Object -Sum).Sum -ne 5050) { throw 'Pipeline check failed.' }
                    if ((@{ value = 42 } | ConvertTo-Json | ConvertFrom-Json).value -ne 42) { throw 'JSON check failed.' }
                    [IO.Path]::GetTempPath()
                }
                if ($LASTEXITCODE -ne 0) { throw "Linux x64 smoke checks failed: $LASTEXITCODE" }
                $env:DOTNET_PROCESSOR_COUNT = $ProcessorCount.ToString()
            }
            Write-Host "[Release] Packaging $Rid."
            $PackagePath = "$OutputDirectory/powershell-$Version-$Rid.tar.gz"
            tar -czf $PackagePath -C $PublishPath .
            if ($LASTEXITCODE -ne 0) { throw "Packaging $Rid failed: $LASTEXITCODE" }
            $Hash = (Get-FileHash $PackagePath -Algorithm SHA256).Hash.ToLowerInvariant()
            $Packages.Add([ordered]@{
                runtime = $Rid
                package = [IO.Path]::GetFileName($PackagePath)
                sha256 = $Hash
                bytes = (Get-Item $PackagePath).Length
            })
            Write-Host "[Release] Completed $Rid`: $PackagePath"
        }
        [ordered]@{ commit = $SourceCommit; sdk = $SdkVersion; configuration = 'Release'; packages = $Packages } |
            ConvertTo-Json -Depth 5 | Set-Content "$OutputDirectory/release-manifest.json"
        $Packages | ForEach-Object { "$($_.sha256)  $($_.package)" } | Set-Content "$OutputDirectory/SHA256SUMS"
        $Status = '成功'
        $Result = "Built $($Packages.Count) Release packages: $($Runtime -join ', ')."
        Write-Host "[Release] SUCCESS: $Result"
    } finally {
        Pop-Location
    }
} catch {
    $Result = $_.ToString()
    throw
} finally {
    Stop-Transcript | Out-Null
    $Content = @"
**任务：** PowerShell Unix Release 构建
**状态：** $Status
**结果：** $Result
**产物：** $OutputDirectory
**后续：** Linux arm64 和 macOS arm64 需在对应主机进行运行验证。
"@
    Send-LarkNotification -Title "PowerShell Release $Status" -Content $Content
}
