param(
    [Parameter(Mandatory=$true)][string]$SourceJob,
    [Parameter(Mandatory=$true)][string]$Dxf,
    [Parameter(Mandatory=$true)][string]$Brief,
    [Parameter(Mandatory=$true)][string]$Work,
    [Parameter(Mandatory=$true)][string]$Delivery,
    [string]$Python = 'python',
    [ValidateRange(1,16)][int]$Workers = 4,
    [double]$MinCoverageRatio = 0.0,
    [string]$StyleRecipe = '',
    [string]$Style = '',
    [string]$CadCache = '',
    [switch]$Benchmark,
    [string]$PlantingDesign = '',
    [switch]$StrictAesthetic,
    [ValidateSet('fast','balanced','strict')][string]$Profile = 'strict'
)

$ErrorActionPreference = 'Stop'
$scriptsDir = $PSScriptRoot
$workDir = [IO.Path]::GetFullPath($Work)
$deliveryDir = [IO.Path]::GetFullPath($Delivery)
$jobPath = Join-Path $workDir 'print-job.json'
$receiptPath = Join-Path $workDir 'native.json'
$auditPath = Join-Path $workDir 'audit.json'
$manifestPath = Join-Path $workDir 'delivery-manifest.json'
$clock = [Diagnostics.Stopwatch]::StartNew()
function Assert-CommandSucceeded([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed with code $LASTEXITCODE" }
}
$oldEncoding = $env:PYTHONUTF8
$oldThreads = $env:OPENBLAS_NUM_THREADS
try {
    $env:PYTHONUTF8 = '1'
    $env:OPENBLAS_NUM_THREADS = '1'
    $prepare = @((Join-Path $scriptsDir 'prepare_print_board.py'),$SourceJob,$Dxf,$Brief,$workDir,$deliveryDir,'--workers',$Workers,'--speed-profile',$Profile)
    if ($Benchmark) { $prepare += '--benchmark' }
    if ($MinCoverageRatio -gt 0) { $prepare += @('--min-coverage-ratio', $MinCoverageRatio) }
    if ($StyleRecipe -ne '') { $prepare += @('--style-recipe', $StyleRecipe) }
    if ($Style -ne '') { $prepare += @('--style', $Style) }
    if ($CadCache -ne '') { $prepare += @('--cad-cache', $CadCache) }
    if ($PlantingDesign -ne '') { $prepare += @('--planting-design', $PlantingDesign) }
    & $Python @prepare
    Assert-CommandSucceeded 'CAD and asset preparation'
    $preparationSeconds = $clock.Elapsed.TotalSeconds
    $stage = & node (Join-Path $scriptsDir 'stage_layered_psd.cjs') $jobPath
    Assert-CommandSucceeded 'PSD stack staging'
    $stageRecord = $stage | ConvertFrom-Json
    & (Join-Path $scriptsDir 'invoke_photoshop.ps1') -ScriptPath (Join-Path $scriptsDir 'finish_layered_psd.jsx') -JobPath (Join-Path $workDir 'native-job.json') -ReceiptPath $receiptPath
    $verifyStart = $clock.Elapsed.TotalSeconds
    $verify = @((Join-Path $scriptsDir 'verify_print_board.py'),$workDir,$Dxf,'--report',$auditPath,'--verify-level',$Profile)
    if ($CadCache -ne '') { $verify += @('--cad-cache', $CadCache) }
    if ($MinCoverageRatio -gt 0) { $verify += @('--min-coverage-ratio', $MinCoverageRatio) }
    if ($StrictAesthetic) { $verify += '--strict-aesthetic' }
    & $Python @verify
    Assert-CommandSucceeded 'PSD and CAD readback'
    $clock.Stop()
    $registration = Get-Content -LiteralPath (Join-Path $workDir 'registration.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $receipt = Get-Content -LiteralPath $receiptPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $report = Get-Content -LiteralPath $auditPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $result = [ordered]@{ total_seconds=$clock.Elapsed.TotalSeconds; prepare_command_seconds=$preparationSeconds; verification_seconds=($clock.Elapsed.TotalSeconds-$verifyStart); preparation=$registration.performance; stage=$stageRecord; photoshop=$receipt; verification=$report; delivery_manifest=$manifestPath }
    [IO.File]::WriteAllText((Join-Path $workDir 'production.json'),($result | ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($false))
    $manifest = @((Join-Path $scriptsDir 'audit_delivery_manifest.py'),$workDir,$SourceJob,$Dxf,'--brief',$Brief,'--native',$receiptPath,'--audit',$auditPath,'--production',(Join-Path $workDir 'production.json'),'--output',$manifestPath)
    & $Python @manifest
    Assert-CommandSucceeded 'Delivery provenance manifest'
    Write-Output "Verified $($report.output) in $([Math]::Round($clock.Elapsed.TotalSeconds,2)) seconds."
} finally {
    $env:PYTHONUTF8 = $oldEncoding
    $env:OPENBLAS_NUM_THREADS = $oldThreads
}
