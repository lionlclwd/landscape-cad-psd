param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$CliArgs
)
$ErrorActionPreference = 'Stop'
$scriptsDir = $PSScriptRoot
$skillRoot = Split-Path $scriptsDir -Parent
$projectRoot = Split-Path $skillRoot -Parent
$pyCandidates = @(
    (Join-Path $skillRoot '.venv\Scripts\python.exe'),
    (Join-Path $projectRoot '.venv\Scripts\python.exe')
)
$pyCandidates += @(Get-Command py,python -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object Source)
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
try {
    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding = $utf8NoBom
    $OutputEncoding = $utf8NoBom
} catch {}
foreach ($candidate in $pyCandidates) {
    if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
    $prefix = @()
    if ([IO.Path]::GetFileName($candidate) -eq 'py.exe') { $prefix = @('-3') }
    & $candidate @prefix -E -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>$null
    if ($LASTEXITCODE -eq 0) {
        & $candidate @prefix (Join-Path $scriptsDir 'landscape_cli.py') @CliArgs
        exit $LASTEXITCODE
    }
}
throw 'No usable Python 3.11+ interpreter found for the landscape skill.'
