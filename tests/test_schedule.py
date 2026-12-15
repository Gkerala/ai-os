from aios import ROOT

PS1 = (ROOT / "scripts" / "setup_task.ps1").read_text(encoding="utf-8")


def test_reads_brief_time_from_settings():
    assert "load_settings()['brief_time']" in PS1
    assert "New-ScheduledTaskTrigger -Daily -At $at" in PS1


def test_catches_up_missed_runs():
    """0.4.4: 놓친 날은 켜진 뒤 보충(사용자 요청). 절전 깨우기는 안 함."""
    assert "$settings.StartWhenAvailable = $true" in PS1
    assert "$settings.WakeToRun = $false" in PS1
    assert "New-ScheduledTaskTrigger -AtLogOn" in PS1 and "$trigger = @($daily, $logon)" in PS1
    assert "scripts\\run_brief.py --if-missed" in PS1


def test_re_register_updates_same_task():
    assert 'Register-ScheduledTask -TaskName "ai-os daily brief"' in PS1 and "-Force" in PS1
    assert "scripts\\run_brief.py" in PS1


def test_run_brief_logs_failures():
    src = (ROOT / "scripts" / "run_brief.py").read_text(encoding="utf-8")
    assert "log_failure(e)" in src and "RUN_LOG" in src


def _load_run_brief():
    import importlib.util
    spec = importlib.util.spec_from_file_location("run_brief", ROOT / "scripts" / "run_brief.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_missed_reason(tmp_path):
    import datetime as dt
    import json
    import sqlite3

    m = _load_run_brief()
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE briefs(date TEXT PRIMARY KEY, json TEXT, created_at TEXT)")
    tz = dt.timezone(dt.timedelta(hours=9))
    st = {"brief_time": "10:00"}
    assert "전" in m.missed_reason(conn, st, dt.datetime(2026, 12, 9, 9, 59, tzinfo=tz))
    assert m.missed_reason(conn, st, dt.datetime(2026, 12, 9, 10, 0, tzinfo=tz)) is None  # 정시·놓침 -> 실행
    conn.execute("INSERT INTO briefs VALUES (?, ?, ?)", ("2026-12-08", json.dumps({"date": "2026-12-08"}), "x"))
    assert m.missed_reason(conn, st, dt.datetime(2026, 12, 9, 15, 0, tzinfo=tz)) is None  # 어제 것만 있음
    conn.execute("INSERT INTO briefs VALUES (?, ?, ?)", ("2026-12-09", json.dumps({"date": "2026-12-09", "generated_at": "t"}), "x"))
    assert "이미" in m.missed_reason(conn, st, dt.datetime(2026, 12, 9, 15, 0, tzinfo=tz))
