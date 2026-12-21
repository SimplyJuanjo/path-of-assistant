param([ValidateRange(0, 2)][int]$RetriesLeft = 2)
$ErrorActionPreference = "Stop"
$BackendDir = Join-Path $PSScriptRoot "backend"
$PythonwExe = Join-Path $BackendDir ".venv\Scripts\pythonw.exe"
$PythonExe = Join-Path $BackendDir ".venv\Scripts\python.exe"
$OverlayScript = Join-Path $BackendDir "overlay_app.py"
$PortFile = Join-Path $BackendDir "data\server_port.txt"

# Windows venv launchers can run the system interpreter as a child. Verify this
# installation before sending a POST, even if another local app uses the same port.
function Test-OverlayServerOwner([int]$ProcessId) {
    foreach ($depth in 0..1) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$ProcessId" -ErrorAction SilentlyContinue
        if (-not $process) { break }
        if ($process.ExecutablePath -in @($PythonExe, $PythonwExe, "$BackendDir\.venv\Scripts\uvicorn.exe")) {
            return $true
        }
        $ProcessId = $process.ParentProcessId
    }
    return $false
}

# Serialize cold launches until the native window exists. On a warm launch the
# backend's idempotent endpoint also restores an existing hidden window.
$mutex = [Threading.Mutex]::new($false, 'Local\PathOfAssistantOverlayLaunch')
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { return }

    $saved = if (Test-Path -LiteralPath $PortFile) { [IO.File]::ReadAllText($PortFile).Trim() }
    $ports = @($env:PORT, $saved) + (8765..8775) |
        Where-Object { $_ -match '^\d{1,5}$' -and [int]$_ -gt 0 -and [int]$_ -le 65535 } |
        ForEach-Object { [int]$_ } | Select-Object -Unique
    $listeners = Get-NetTCPConnection -LocalPort $ports -State Listen -ErrorAction SilentlyContinue
    $freePort = $null
    foreach ($port in $ports) {
        $listener = $listeners | Where-Object LocalPort -eq $port | Select-Object -First 1
        if (-not $listener) {
            if (-not $freePort) { $freePort = $port }
            continue
        }
        if (-not (Test-OverlayServerOwner $listener.OwningProcess)) { continue }
        $url = "http://127.0.0.1:$port"
        $health = Invoke-RestMethod "$url/api/health" -MaximumRedirection 0 -TimeoutSec 5
        if ($health.status -eq "ok" -and $health.backend_engine -like "*-cli" -and $health.passive_tree.nodes) {
            Invoke-RestMethod "$url/api/overlay/launch" -Method Post -MaximumRedirection 0 -TimeoutSec 10 | Out-Null
            return
        }
    }

    if (-not $freePort) { throw "No free port for Path of Assistant." }
    $exe = if (Test-Path -LiteralPath $PythonwExe) { $PythonwExe } else { $PythonExe }
    if (-not (Test-Path -LiteralPath $exe)) { throw "Run setup first. Missing $exe" }
    # This is the interactive WebView2 window. -WindowStyle Hidden would hide it too.
    $overlay = Start-Process -FilePath $exe -WorkingDirectory $BackendDir -PassThru `
        -ArgumentList "`"$OverlayScript`" --port $freePort"
    for ($i = 0; $i -lt 100 -and -not $overlay.HasExited; $i++) {
        if (Get-Process -Name pythonw,python -ErrorAction SilentlyContinue |
                Where-Object MainWindowTitle -eq "Path of Assistant Overlay") { break }
        Start-Sleep -Milliseconds 200
    }
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}

# The hidden launcher watches only the window it started, outside the startup lock.
# Normal exits (including Quit and Alt+F4) and borrowed servers are left alone.
if ($overlay -is [System.Diagnostics.Process]) {
    $overlay.WaitForExit()
    $code = $overlay.ExitCode
    $overlay.Dispose()
    if ($code -eq 0) { return }
    $entry = "$(Get-Date -Format s) [launcher] Unexpected exit $code, retries left $RetriesLeft"
    Add-Content -LiteralPath (Join-Path $BackendDir 'data\overlay.log') -Value $entry -Encoding UTF8 -ErrorAction SilentlyContinue
    if ($RetriesLeft -gt 0) {
        Start-Sleep -Seconds 3
        if (!(Get-Process -Name 'PathOfExile*' -ErrorAction SilentlyContinue)) { return }
        if (Get-Process -Name pythonw,python -ErrorAction SilentlyContinue |
                Where-Object MainWindowTitle -eq "Path of Assistant Overlay") { return }
        & $PSCommandPath -RetriesLeft ($RetriesLeft - 1)
    }
}
