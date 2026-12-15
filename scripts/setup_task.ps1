# 매일 브리핑을 Windows 작업 스케줄러에 등록(또는 시각 갱신)한다. 한 번 실행, brief_time을 바꾸면 다시 실행.
#   powershell -ExecutionPolicy Bypass -File scripts\setup_task.ps1
# 시각은 config/settings.json 의 brief_time (없으면 기본 08:00).
# 놓친 날은 보충한다(0.4.4, 사용자 요청으로 '보충 없음' 결정 변경):
#  1) StartWhenAvailable: 그 시각에 PC가 꺼져 있었으면 켜진 뒤 작업 스케줄러가 바로 실행
#  2) 로그온 트리거: 로그온 2분 뒤 run_brief.py --if-missed — 시각이 지났는데 오늘 브리핑이 없을 때만
#     만든다(실패했거나 네트워크가 없어 못 돈 날도 잡는다). 이미 있으면 아무것도 안 한다.
# 절전 깨우기(WakeToRun)는 쓰지 않는다.
$ErrorActionPreference = "Stop"
$repo = Split-Path $PSScriptRoot -Parent
$python = Join-Path $repo ".venv\Scripts\python.exe"
$pythonw = Join-Path $repo ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $python)) { throw "가상환경이 없어요: $python" }

$envName = & $python -c "import sys; sys.path.insert(0, r'$repo'); from aios.config import load_settings; print(load_settings()['env'])"
if ($envName.Trim() -ne "prod") { throw "개발 폴더(env=dev)에서는 등록하지 않아요. env를 "prod"로 둔 폴더에서 실행하세요." }

$at = & $python -c "import sys; sys.path.insert(0, r'$repo'); from aios.config import load_settings; print(load_settings()['brief_time'])"
if ($LASTEXITCODE -ne 0) { throw "config/settings.json 을 읽지 못했어요" }
$at = $at.Trim()

$exe = if (Test-Path $pythonw) { $pythonw } else { $python }   # 콘솔 창 없이
$action = New-ScheduledTaskAction -Execute $exe -Argument "scripts\run_brief.py --if-missed" -WorkingDirectory $repo
$daily = New-ScheduledTaskTrigger -Daily -At $at
$logon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$logon.Delay = "PT2M"   # 로그온 직후 네트워크가 잡힐 시간
$trigger = @($daily, $logon)
$settings = New-ScheduledTaskSettingsSet -RunOnlyIfNetworkAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
$settings.StartWhenAvailable = $true
$settings.WakeToRun = $false

Register-ScheduledTask -TaskName "ai-os daily brief" -Action $action -Trigger $trigger -Settings $settings `
    -Description "ai-os: 메일·일정·프로젝트 수집 → 분류 → 오늘 브리핑 (읽기 전용)" -Force | Out-Null
Write-Host "등록: 'ai-os daily brief' 매일 $at + 로그온 보충 ($exe scripts\run_brief.py --if-missed). 실행 기록: logs\runs.jsonl"
