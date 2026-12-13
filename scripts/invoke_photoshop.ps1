param(
    [Parameter(Mandatory = $true)]
    [string]$ScriptPath,
    [string]$ReceiptPath,
    [string]$JobPath,
    [ValidateRange(0, 2147483)]
    [int]$LockTimeoutSeconds = 300
)

$ErrorActionPreference = 'Stop'
$resolvedScript = (Resolve-Path -LiteralPath $ScriptPath).Path
if (-not (Test-Path -LiteralPath $resolvedScript -PathType Leaf) -or
    [IO.Path]::GetExtension($resolvedScript) -ne '.jsx') {
    throw 'ScriptPath must point to an existing JSX file.'
}
$resolvedJob = $null
if ($JobPath) {
    $resolvedJob = (Resolve-Path -LiteralPath $JobPath).Path
    if (-not (Test-Path -LiteralPath $resolvedJob -PathType Leaf)) {
        throw 'JobPath must point to an existing JSON file.'
    }
    $job = Get-Content -LiteralPath $resolvedJob -Raw -Encoding utf8
    if ([string]::IsNullOrWhiteSpace($job)) {
        throw 'JobPath must contain valid, nonempty JSON.'
    }
    $null = $job | ConvertFrom-Json
}

$mutexName = 'Local\CodexLandscapePhotoshopWriter'
$timer = [Diagnostics.Stopwatch]::StartNew()
$lockTimer = [Diagnostics.Stopwatch]::StartNew()
$executionTimer = $null
$writerMutex = $null
$lockAcquired = $false
$photoshop = $null
try {
    $writerMutex = [Threading.Mutex]::new($false, $mutexName)
    try {
        $lockAcquired = $writerMutex.WaitOne([TimeSpan]::FromSeconds($LockTimeoutSeconds))
    } catch [Threading.AbandonedMutexException] {
        # An abandoned mutex is acquired by the thread receiving this exception.
        $lockAcquired = $true
    }
    $lockTimer.Stop()
    if (-not $lockAcquired) {
        throw "Timed out after $LockTimeoutSeconds seconds waiting for the Photoshop writer lock. No Photoshop script was executed."
    }

    $executionTimer = [Diagnostics.Stopwatch]::StartNew()
    function Invoke-PsComWithRetry([scriptblock]$Action, [int]$MaxAttempts = 5, [int]$DelayMs = 400) {
        for ($attempt = 1; $attempt -le $MaxAttempts; $attempt++) {
            try {
                return (& $Action)
            } catch {
                $msg = $_.Exception.Message
                $isBusy = ($msg -match '0x8001010A|0x80010001|RPC_E_SERVERCALL_RETRYLATER|RPC_E_CALL_REJECTED')
                if ($isBusy -and $attempt -lt $MaxAttempts) {
                    Start-Sleep -Milliseconds ($DelayMs * $attempt)
                    continue
                }
                if ($isBusy) {
                    throw "Photoshop COM is busy (0x8001010A RPC_E_SERVERCALL_RETRYLATER). Close any open modal dialog (e.g. Color Picker or Save prompt) in Photoshop and retry."
                }
                throw
            }
        }
    }
    $photoshop = Invoke-PsComWithRetry { New-Object -ComObject Photoshop.Application }
    $version = Invoke-PsComWithRetry { $photoshop.Version }
    if ([string]::IsNullOrEmpty($version)) {
        $version = Invoke-PsComWithRetry { $photoshop.DoJavaScript('app.version') }
    }
    if ($resolvedJob) {
        $jobFile = ($resolvedJob.Replace('\','/') | ConvertTo-Json -Compress)
        $jsxPath = ($resolvedScript.Replace('\','/') | ConvertTo-Json -Compress)
        $runner = @"
var LANDSCAPE_JOB;
(function () {
    var input = new File($jobFile); input.encoding = 'UTF-8';
    if (!input.open('r')) throw Error('Cannot open job JSON');
    var text = input.read(); input.close(); LANDSCAPE_JOB = eval('(' + text + ')');
    var script = new File($jsxPath); script.encoding = 'UTF-8';
    if (!script.open('r')) throw Error('Cannot open JSX');
    var source = script.read().replace(/^#target[^\n]*/, ''); script.close();
    try { return String(eval(source)); }
    catch (e) { return 'JSX_ERROR ' + e.message + ' at ' + e.fileName + ' line ' + e.line; }
}());
"@
        $scriptResult = Invoke-PsComWithRetry { $photoshop.DoJavaScript($runner) }
        if ($scriptResult -like 'JSX_ERROR *') {
            throw "Photoshop JSX failed: $scriptResult"
        }
    } else {
        $scriptResult = Invoke-PsComWithRetry { $photoshop.DoJavaScriptFile($resolvedScript) }
    }
    $executionTimer.Stop()
    $timer.Stop()
    $receipt = [ordered]@{
        application = 'Adobe Photoshop'
        version = $version
        script = $resolvedScript
        elapsed_seconds = [Math]::Round($timer.Elapsed.TotalSeconds, 3)
        result = $scriptResult
        status = 'success'
        lock_name = $mutexName
        lock_wait_seconds = [Math]::Round($lockTimer.Elapsed.TotalSeconds, 3)
        execution_seconds = [Math]::Round($executionTimer.Elapsed.TotalSeconds, 3)
    }
    $json = $receipt | ConvertTo-Json -Depth 5
    if ($ReceiptPath) {
        $absoluteReceipt = [IO.Path]::GetFullPath($ReceiptPath)
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($absoluteReceipt)) | Out-Null
        [IO.File]::WriteAllText($absoluteReceipt, $json, [Text.UTF8Encoding]::new($false))
    }
    $json
}
finally {
    try {
        if ($null -ne $photoshop) {
            [Runtime.InteropServices.Marshal]::ReleaseComObject($photoshop) | Out-Null
        }
    } finally {
        if ($null -ne $writerMutex) {
            try {
                if ($lockAcquired) {
                    $writerMutex.ReleaseMutex()
                }
            } finally {
                $writerMutex.Dispose()
            }
        }
    }
}
