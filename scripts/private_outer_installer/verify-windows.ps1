param([Parameter(Mandatory = $true)][string]$BuildDirectory)
$ErrorActionPreference = 'Stop'
$build = Get-Item -LiteralPath $BuildDirectory
$report = Get-Content -Raw -Encoding utf8 -LiteralPath (Join-Path $build 'installer-build.json') | ConvertFrom-Json
$setup = Join-Path $build $report.installer.filename
if ((Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash -ine $report.installer.sha256) {
    throw 'Installer bytes are different from the compiled executable'
}
$local = [Environment]::GetFolderPath('LocalApplicationData')
$programs = [Environment]::GetFolderPath('Programs')
$target = Join-Path $local 'MapleVision-Offline-Preview'
$link = Join-Path $programs 'Maple Vision 离线预览.lnk'
$data = Join-Path $local ("MapleVision/private-carrier-v1/" + $report.carrier_manifest_sha256)
$evidence = Join-Path $build 'native-first-install.jsonl'
if (Test-Path -LiteralPath $evidence) { throw 'Evidence output already exists' }
foreach ($path in @($target, $link, $data)) {
    if (Test-Path -LiteralPath $path) { throw "Hosted fixture requires a fresh profile: $path" }
}

function Run-Setup([string]$Case, [int]$ExpectedExit) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $process = Start-Process -FilePath $setup -ArgumentList '/S' -PassThru
    try {
        if (-not $process.WaitForExit(420000)) {
            $process.Kill()
            throw "Timed out waiting for actual installer exit in $Case"
        }
        $actual = $process.ExitCode
    } finally {
        $process.Dispose()
    }
    [ordered]@{ case = $Case; actual_exit = $actual; elapsed_ms = $timer.ElapsedMilliseconds } |
        ConvertTo-Json -Compress | Add-Content -LiteralPath $evidence -Encoding utf8
    if ($actual -ne $ExpectedExit) {
        Get-ChildItem -LiteralPath ([IO.Path]::GetTempPath()) -Filter 'MapleVision-installer-error-*.txt' -File |
            ForEach-Object { Get-Content -LiteralPath $_.FullName | Add-Content -LiteralPath (Join-Path $build 'native-first-install.jsonl.diagnostics') }
        throw "Unexpected installer exit $actual for $Case"
    }
}

Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
public static class NewFixtureDirectory {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
    public static extern bool CreateDirectoryW(string path, System.IntPtr security);
}
'@
function New-FixtureDirectory([string]$Path) {
    if (-not [NewFixtureDirectory]::CreateDirectoryW($Path, [IntPtr]::Zero)) {
        throw "Cannot exclusively allocate fixture directory: $Path"
    }
}
function New-FixtureFile([string]$Path, [string]$Text) {
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($Text)
        $stream.Write($bytes, 0, $bytes.Length)
    } finally { $stream.Dispose() }
}

# Both collision cases own an exclusive authored sentinel. Remove just that
# verified file and its empty directory, never recursively clean a profile.
New-FixtureDirectory $target
$foreign = Join-Path $target 'existing-user-data.txt'
New-FixtureFile $foreign 'keep this unregistered directory'
$foreignHash = (Get-FileHash -LiteralPath $foreign).Hash
Run-Setup 'existing-program-directory' 2
if ((Get-FileHash -LiteralPath $foreign).Hash -cne $foreignHash -or (Test-Path -LiteralPath $link)) {
    throw 'The existing program or shortcut changed'
}
[System.IO.File]::Delete($foreign)
[System.IO.Directory]::Delete($target, $false)
New-FixtureFile $link 'keep this user shortcut'
$linkHash = (Get-FileHash -LiteralPath $link).Hash
Run-Setup 'existing-start-menu-shortcut' 2
if ((Get-FileHash -LiteralPath $link).Hash -cne $linkHash -or (Test-Path -LiteralPath $target)) {
    throw 'The existing shortcut was replaced or a program was installed'
}
[System.IO.File]::Delete($link)

$dataBase = Join-Path $local 'MapleVision'
if (Test-Path -LiteralPath $dataBase) { throw 'Cannot allocate an independent retained-data fixture' }
New-FixtureFile $dataBase 'preserve invalid state parent'
$parentHash = (Get-FileHash -LiteralPath $dataBase).Hash
Run-Setup 'invalid-existing-data-parent' 2
if ((Get-FileHash -LiteralPath $dataBase).Hash -cne $parentHash -or (Test-Path -LiteralPath $target) -or (Test-Path -LiteralPath $link)) { throw 'Invalid state parent was used' }
[System.IO.File]::Delete($dataBase)
New-FixtureDirectory $dataBase
$dataParent = Join-Path $dataBase 'private-carrier-v1'
New-FixtureDirectory $dataParent
New-FixtureDirectory $data
$retained = Join-Path $data 'existing-player-record.dat'
New-FixtureFile $retained 'preserve existing carrier state'
$dataHash = (Get-FileHash -LiteralPath $retained).Hash
Run-Setup 'existing-user-state' 2
if ((Get-FileHash -LiteralPath $retained).Hash -cne $dataHash -or
    (Test-Path -LiteralPath $target) -or (Test-Path -LiteralPath $link)) {
    throw 'Existing player state changed or installer created a conflicting entry'
}
[System.IO.File]::Delete($retained)
[System.IO.Directory]::Delete($data, $false)
[System.IO.Directory]::Delete($dataParent, $false)
[System.IO.Directory]::Delete($dataBase, $false)

Run-Setup 'first-install' 0
$ws = New-Object -ComObject WScript.Shell
$shortcut = $ws.CreateShortcut($link)
[ordered]@{
    kind = 'actual_published_shortcut'; target = $shortcut.TargetPath
    working_directory = $shortcut.WorkingDirectory; arguments = $shortcut.Arguments
    expected_target = (Join-Path $target '打开 Maple Vision.cmd'); expected_working_directory = $target
    raw_sha256 = (Get-FileHash -LiteralPath $link).Hash
} | ConvertTo-Json -Compress | Add-Content -LiteralPath $evidence -Encoding utf8
[System.IO.File]::Copy($link, (Join-Path $build 'native-first-install.jsonl.link-bytes'), $false)
& "$PSScriptRoot/observe-wscript.ps1" -LinkPath $link -Output (Join-Path $build 'native-first-install.jsonl.wscript-comparison')
$entry = Join-Path $target '打开 Maple Vision.cmd'
$shellReceipt = Join-Path $build 'native-first-install.jsonl.unicode-shell'
python -I -B -X utf8 "$PSScriptRoot/read_shortcut.py" "$link" "$entry" "$target" --output "$shellReceipt"
if ($LASTEXITCODE -ne 0) { throw 'Persisted Unicode Shell link does not bind the expected program, working directory and empty arguments' }
$nativeShell = Get-Content -Raw -Encoding utf8 -LiteralPath $shellReceipt | ConvertFrom-Json
$installed = @"
import sys
from pathlib import Path
sys.path.insert(0, str(Path('scripts').resolve()))
import private_player_carrier as carrier
carrier.verify_carrier(Path(sys.argv[1]), sys.argv[2])
"@
$installed | python -I -B -X utf8 - $target $report.carrier_manifest_sha256
if ($LASTEXITCODE -ne 0) { throw 'Installed material set differs from original carrier' }
$linkHash = (Get-FileHash -LiteralPath $link).Hash
Run-Setup 'repeat-first-install' 2
$installed | python -I -B -X utf8 - $target $report.carrier_manifest_sha256
if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $link).Hash -cne $linkHash -or
    (Test-Path -LiteralPath $data)) { throw 'Repeat installer changed data, carrier or shortcut' }
$launch = Join-Path $build 'native-first-install-shell'
python -I -B -X utf8 "$PSScriptRoot/verify_installed_shortcut.py" "$link" "$target" $report.carrier_manifest_sha256 "$launch"
if ($LASTEXITCODE -ne 0) { throw 'Actual Shell activation of the installed shortcut did not qualify' }
Run-Setup 'repeat-after-real-manager-exit' 2
$reopen = Join-Path $build 'native-first-install-shell-reopen'
python -I -B -X utf8 "$PSScriptRoot/verify_installed_shortcut.py" "$link" "$target" $report.carrier_manifest_sha256 "$reopen" --reopen-from (Join-Path $launch 'shell-launch.json')
if ($LASTEXITCODE -ne 0) { throw 'Installed shortcut failed to reopen the same closed manager profile' }
[ordered]@{
    scope = 'actual_hosted_windows_per_user_silent_first_install'
    passed = $true; installer_sha256 = $report.installer.sha256
    carrier_manifest_sha256 = $report.carrier_manifest_sha256; installer_source = $env:GITHUB_SHA
    verified_carrier_files = $report.files; shortcut_target = $nativeShell.fields.target
    shortcut_working_directory = $nativeShell.fields.working_directory; shortcut_sha256 = $linkHash
    windows_version = [Environment]::OSVersion.VersionString
    clean_machine_verified = $false; wizard_interaction_verified = $false
    shortcut_execution_verified = $true; same_closed_profile_reopened = $true; ready_for_user_acceptance = $false
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $build 'native-first-install.json') -Encoding utf8
