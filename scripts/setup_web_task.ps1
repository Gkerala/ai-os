# 웹 화면을 Windows 로그인 때 자동으로 켜도록 작업 스케줄러에 등록한다. 한 번만 실행.
#   powershell -ExecutionPolicy Bypass -File scripts\setup_web_task.ps1
# 끄려면: Unregister-ScheduledTask -TaskName "ai-os web" -Confirm:$false
# 콘솔 창 없이(pythonw) 돌고, 꺼지면 1분 뒤 다시 켠다(최대 3번).
$ErrorActionPreference = "Stop"
$repo = Split-Path $PSScriptRoot -Parent
$pythonw = Join-Path $repo ".venv\Scripts\pythonw.exe"
$python = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path $pythonw)) { throw "가상환경이 없어요: $pythonw" }

$envName = & $python -c "import sys; sys.path.insert(0, r'$repo'); from aios.config import load_settings; print(load_settings()['env'])"
if ($envName.Trim() -ne "prod") { throw "개발 폴더(env=dev)에서는 등록하지 않아요. env를 'prod'로 둔 폴더에서 실행하세요." }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "scripts\web.py" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName "ai-os web" -Action $action -Trigger $trigger -Settings $settings `
    -Description "ai-os: 웹 화면(운영 포트 8765). 이 PC와 Tailscale 내 기기에서만 열림" -Force | Out-Null
Write-Host "등록: 'ai-os web' — 로그인할 때 자동 실행. 지금 켜기: Start-ScheduledTask -TaskName 'ai-os web'"
