param(
    [string]$Model = "",
    [string]$Device = "",
    [string]$ComputeType = "",
    [int]$Port = 0,
    [int]$EnginePort = 0,
    [switch]$NoWarmup
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$serverPy = Join-Path $scriptDir "server.py"
$configJson = Join-Path $scriptDir "config.json"

$cfg = Get-Content -Path $configJson -Raw -Encoding UTF8 | ConvertFrom-Json

$effectiveModel = if (-not [string]::IsNullOrWhiteSpace($Model)) { $Model } elseif ($env:STT_MODEL) { $env:STT_MODEL } else { [string]$cfg.model }
$effectiveDevice = if (-not [string]::IsNullOrWhiteSpace($Device)) { $Device } elseif ($env:STT_DEVICE) { $env:STT_DEVICE } else { [string]$cfg.device }
$effectiveComputeType = if (-not [string]::IsNullOrWhiteSpace($ComputeType)) { $ComputeType } elseif ($env:STT_COMPUTE_TYPE) { $env:STT_COMPUTE_TYPE } else { [string]$cfg.compute_type }
$effectivePort = if ($Port -gt 0) { $Port } elseif ($env:STT_PORT) { [int]$env:STT_PORT } else { [int]$cfg.port }

$effectiveEngineUrl = if ($env:STT_ENGINE_URL) { $env:STT_ENGINE_URL.TrimEnd('/') } else { ([string]$cfg.engine_url).TrimEnd('/') }
if ($EnginePort -gt 0) {
    $uriBuilder = [System.UriBuilder]$effectiveEngineUrl
    $uriBuilder.Port = $EnginePort
    $effectiveEngineUrl = $uriBuilder.Uri.ToString().TrimEnd('/')
}
$engineUri = [System.Uri]$effectiveEngineUrl
$effectiveEnginePort = $engineUri.Port

$wslVenv = if ($cfg.wsl_venv) { [string]$cfg.wsl_venv } else { "~/venvs/local-stt-bridge" }
if ($wslVenv.StartsWith("~/")) {
    $wslVenvExpr = "`$HOME/" + $wslVenv.Substring(2)
} else {
    $wslVenvExpr = $wslVenv
}

$startupTimeoutSec = if ($cfg.engine_startup_timeout_sec) { [int]$cfg.engine_startup_timeout_sec } else { 180 }

function Convert-ToWslPath([string]$winPath) {
    $full = [System.IO.Path]::GetFullPath($winPath)
    if ($full -match '^([A-Za-z]):\\(.*)$') {
        $drive = $Matches[1].ToLowerInvariant()
        $rest = $Matches[2] -replace '\\', '/'
        return "/mnt/$drive/$rest"
    }
    throw "Cannot convert path to WSL path: $winPath"
}

function Test-SttEngine([string]$baseUrl) {
    try {
        $h = curl.exe -s --max-time 2 "$baseUrl/health"
        return ($null -ne $h -and $h -match '"status"\s*:\s*"ok"')
    } catch {
        return $false
    }
}

$startedWslEngine = $false
$engineProc = $null

try {
    if (Test-SttEngine $effectiveEngineUrl) {
        Write-Host "[start_stt] WSL2 STT engine is already running on $effectiveEngineUrl."
    } else {
        $venvCheck = wsl.exe bash -lc "test -x $wslVenvExpr/bin/python && echo OK || echo MISSING"
        if ($venvCheck -notmatch "OK") {
            $wslRepoDir = Convert-ToWslPath $scriptDir
            throw "WSL2 venv not found at $wslVenv. Run: wsl bash $wslRepoDir/setup_wsl_env.sh"
        }

        $wslRepoDir = Convert-ToWslPath $scriptDir
        $warmupArg = if ($NoWarmup) { " --no-warmup" } else { "" }
        $engineCmd = "cd '$wslRepoDir' && PYTHONUNBUFFERED=1 $wslVenvExpr/bin/python -u '$wslRepoDir/engine_server.py' --config '$wslRepoDir/config.json' --port $effectiveEnginePort --model '$effectiveModel' --device '$effectiveDevice' --compute-type '$effectiveComputeType'$warmupArg >/tmp/local_stt_engine.log 2>&1"

        Write-Host "[start_stt] Starting WSL2 faster-whisper engine (model=$effectiveModel, device=$effectiveDevice, compute_type=$effectiveComputeType, port=$effectiveEnginePort)..."
        $engineProc = Start-Process -FilePath "wsl.exe" `
            -ArgumentList "bash -lc `"$engineCmd`"" `
            -PassThru -WindowStyle Hidden
        $startedWslEngine = $true

        $ready = $false
        for ($i = 0; $i -lt $startupTimeoutSec; $i++) {
            if (Test-SttEngine $effectiveEngineUrl) {
                $ready = $true
                break
            }
            if ($engineProc.HasExited) {
                $logTail = ""
                try { $logTail = (wsl.exe bash -lc "tail -n 30 /tmp/local_stt_engine.log 2>/dev/null || true") -join "`n" } catch {}
                throw "WSL2 STT engine exited prematurely (exit code $($engineProc.ExitCode)).`n$logTail"
            }
            Start-Sleep -Seconds 1
        }
        if (-not $ready) {
            $logTail = ""
            try { $logTail = (wsl.exe bash -lc "tail -n 30 /tmp/local_stt_engine.log 2>/dev/null || true") -join "`n" } catch {}
            throw "WSL2 STT engine did not respond on $effectiveEngineUrl within $startupTimeoutSec seconds.`n$logTail"
        }
        Write-Host "[start_stt] WSL2 STT engine ready on $effectiveEngineUrl."
    }

    $pyArgs = @(
        $serverPy,
        "--config", $configJson,
        "--port", "$effectivePort",
        "--engine-url", $effectiveEngineUrl,
        "--model", $effectiveModel,
        "--device", $effectiveDevice,
        "--compute-type", $effectiveComputeType
    )

    Write-Host "[start_stt] Starting LocalSTTBridge on 0.0.0.0:$effectivePort (Ctrl+C to stop)..."
    & python @pyArgs
} finally {
    if ($startedWslEngine) {
        Write-Host "[start_stt] Stopping WSL2 STT engine..."
        try { wsl.exe bash -lc "pkill -f 'engine_server.py.*--port $effectiveEnginePort' 2>/dev/null || true" | Out-Null } catch {}
        if ($engineProc -and -not $engineProc.HasExited) {
            try { Stop-Process -Id $engineProc.Id -Force -ErrorAction SilentlyContinue } catch {}
        }
    }
}
