param([Parameter(Mandatory=$true)][string]$LinkPath, [Parameter(Mandatory=$true)][string]$Output)
$ErrorActionPreference = 'Stop'
$temporary = Join-Path ([IO.Path]::GetTempPath()) ("MapleVision-Link-" + [Guid]::NewGuid().ToString('N') + '.lnk')
if ($temporary -cmatch '[^\x00-\x7F]') { throw 'ASCII-only comparison path not available on this host' }
$sourceHash = (Get-FileHash -LiteralPath $LinkPath).Hash
[IO.File]::Copy($LinkPath, $temporary, $false)
if ((Get-FileHash -LiteralPath $temporary).Hash -cne $sourceHash) { throw 'ASCII copy changed link bytes' }
$reader = New-Object -ComObject WScript.Shell
$rows = foreach ($path in @($LinkPath, $temporary)) {
    $saved = $reader.CreateShortcut($path)
    [ordered]@{ path = $path; target = $saved.TargetPath; directory = $saved.WorkingDirectory; arguments = $saved.Arguments; sha256 = $sourceHash }
}
$rows | ConvertTo-Json | Set-Content -LiteralPath $Output -Encoding utf8
# Only the exclusive authored copy is removed. The published link remains unchanged.
if ((Get-FileHash -LiteralPath $temporary).Hash -cne $sourceHash) { throw 'ASCII diagnostic copy changed' }
[IO.File]::Delete($temporary)
