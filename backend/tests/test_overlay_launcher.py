"""Isolated Windows shortcut and standalone backend lifecycle checks."""

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import overlay_app


ROOT = Path(__file__).resolve().parents[2]


def test_standalone_backend_stops_on_pipe_eof(tmp_path, monkeypatch):
    """Run real uvicorn against a disposable app, without opening WebView2 or user data."""
    backend = tmp_path / "temporary overlay"
    (backend / "app").mkdir(parents=True)
    shutil.copyfile(ROOT / "backend/overlay_server.py", backend / "overlay_server.py")
    (backend / "app/__init__.py").touch()
    (backend / "app/main.py").write_text("""
from contextlib import asynccontextmanager
from pathlib import Path
import os
from fastapi import FastAPI

@asynccontextmanager
async def lifespan(app):
    yield
    Path('shutdown').write_text(str(os.getpid()))

app = FastAPI(lifespan=lifespan)

@app.get('/api/overlay/state')
def state():
    return {'pid': os.getpid()}
""", encoding="utf-8")
    monkeypatch.setattr(overlay_app, "BACKEND_DIR", backend)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/api/overlay/state"
    proc = overlay_app._ensure_backend_running(port)
    assert proc is not None
    try:
        assert (backend / "data/server_port.txt").read_text() == str(port)
        pid = overlay_app._http_get_json(url)["pid"]
        # A second client borrows the server and cannot own its shutdown.
        assert overlay_app._ensure_backend_running(port) is None
        overlay_app._stop_owned_backend(None)
        assert proc.poll() is None
    finally:
        overlay_app._stop_owned_backend(proc)
    assert proc.returncode == 0
    assert (backend / "shutdown").read_text() == str(pid)
    with socket.socket() as sock:
        sock.settimeout(0.25)
        assert sock.connect_ex(("127.0.0.1", port)) != 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop launcher")
def test_shortcut_reuses_only_its_own_backend(tmp_path):
    folder = tmp_path / "path with spaces"
    (folder / "backend/.venv/Scripts").mkdir(parents=True)
    (folder / "backend/.venv/Scripts/pythonw.exe").touch()
    launcher = (ROOT / "launch_overlay.ps1").read_text()
    (folder / "launch_overlay.ps1").write_text(
        launcher.replace("PathOfAssistantOverlayLaunch", f"OverlayLauncherTest{os.getpid()}")
    )
    # Do not make any network requests or start a real window.
    script = r"""
$ErrorActionPreference = 'Stop'
$env:PORT = '59991'
$expectedExe = Join-Path $PWD 'backend\.venv\Scripts\python.exe'
function Get-NetTCPConnection { @{LocalPort = 59991; OwningProcess = 3} }
function Get-CimInstance {
    param($ClassName, $Filter)
    if ($Filter -eq 'ProcessId=3') { return @{ExecutablePath = 'C:\Python\python.exe'; ParentProcessId = 2} }
    return @{ExecutablePath = $expectedExe}
}
function Invoke-RestMethod {
    param($Uri, $Method)
    if ($Uri -eq 'http://127.0.0.1:59991/api/health') {
        return @{status='ok'; backend_engine='codex-cli'; passive_tree=@{nodes=5000}}
    }
    if ($Uri -ne 'http://127.0.0.1:59991/api/overlay/launch' -or $Method -ne 'Post') { throw $Uri }
    $global:posted = $true
}
function Start-Process {
    param($FilePath, $WorkingDirectory, $ArgumentList, [switch]$PassThru)
    if ($ArgumentList -ne ('"' + $WorkingDirectory + '\overlay_app.py" --port 8765')) { throw $ArgumentList }
    $global:launched = $true
    return @{HasExited=$true}
}
& .\launch_overlay.ps1
if (-not $global:posted -or $global:launched) { throw 'Did not reuse server' }
$global:posted = $false
$expectedExe = 'C:\Other\Scripts\python.exe'
& .\launch_overlay.ps1
if ($global:posted -or -not $global:launched) { throw 'Used a foreign server' }
"""
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        cwd=folder, creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
