import datetime as dt
import json

from fastapi.testclient import TestClient

from aios import db, weekly
from aios.web.app import create_app

END = dt.date(2026, 12, 11)  # 금요일 → 지난 7일은 12/5(토)~12/11(금), 평일 5일


def write(path, rows):
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_report_counts(tmp_path):
    c = db.connect(tmp_path / "t.db")
    logs = tmp_path / "logs"
    logs.mkdir()
    ok = {"accounts": {"personal": "ok"}, "classify": "ok"}
    write(logs / "opens.jsonl", [
        {"at": "2026-12-07T10:05:00+09:00", "via": "pc"},
        {"at": "2026-12-07T21:00:00+09:00", "via": "phone"},   # 같은 날 두 번 → 하루
        {"at": "2026-12-08T10:00:00+09:00", "via": "phone"},
        {"at": "2026-12-06T12:00:00+09:00", "via": "pc"},      # 주말
        {"at": "2026-12-01T10:00:00+09:00", "via": "pc"},      # 기간 밖
    ])
    write(logs / "runs.jsonl", [
        {"at": "2026-12-08T10:00:03+09:00", "status": ok},
        {"at": "2026-12-09T10:00:03+09:00", "error": "RuntimeError: x"},
        {"at": "2026-12-10T10:00:03+09:00", "status": {"accounts": {"personal": "needs_login"}, "classify": "ok"}},
    ])
    write(logs / "claude_usage.jsonl", [
        {"at": "2026-12-08T10:00:01+09:00", "ok": True, "cost_usd_list": 0.1},
        {"at": "2026-12-09T10:00:01+09:00", "ok": False, "cost_usd_list": 0.05},
    ])
    c.execute("INSERT INTO briefs(date, json, created_at) VALUES ('2026-12-08', '{}', '2026-12-08T10:00:03+09:00')")
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    c.execute("INSERT INTO emails(account, id, thread_id, sender, subject, received_at, label, reason) VALUES "
              "('personal', 'm1', 't', 's', '제목', '2026-12-01T09:00:00+09:00', 'reply_needed', 'r'),"
              "('personal', 'm2', 't', 's', '제목', '2026-12-10T09:00:00+09:00', 'reply_needed', 'r')")
    c.execute("INSERT INTO records(kind, date, title, body, source_ref) VALUES ('decision', '2026-12-09', '결정', '', 'web')")
    c.commit()

    r = weekly.report(c, logs, END)
    assert (r["start"], r["weekdays"], r["open_weekdays"], r["open_days"]) == ("2026-12-05", 5, 2, 3)
    assert (r["opens"], r["phone_opens"]) == (4, 2)
    assert (r["runs"], r["failed_runs"], r["brief_days"]) == (3, 2, 1)
    assert (r["claude_calls"], r["claude_failed"], r["claude_list_usd"]) == (2, 1, 0.15)
    assert (r["unanswered"], r["stale_3d"], r["new_records"]) == (2, 1, 1)
    md = weekly.to_markdown(r)
    assert "2/5일" in md and "@" not in md  # 숫자만, 메일 주소 없음


def test_report_without_logs(tmp_path):
    r = weekly.report(db.connect(tmp_path / "t.db"), tmp_path / "nologs", END)
    assert r["opens"] == 0 and r["runs"] == 0


def test_home_logs_open(tmp_path):
    log = tmp_path / "logs" / "opens.jsonl"
    c = TestClient(create_app(tmp_path / "t.db", lambda *a: "없음", guard=False, opens_log=log, projects_root=tmp_path / "no-root"))
    c.get("/", headers={"user-agent": "Mozilla/5.0 (Linux; Android 14; SM-S911N) Mobile"})
    c.get("/", headers={"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    c.get("/tasks")  # 개요만 센다
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [r["via"] for r in rows] == ["phone", "pc"]
