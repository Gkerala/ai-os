import sqlite3

import pytest

from aios import db


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def test_schema_created(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table')")}
    assert {"accounts", "emails", "events", "projects", "briefs", "records", "records_fts", "state"} <= tables
    assert db.schema_version(conn) == len(db.MIGRATIONS)


def test_reopen_keeps_data_and_does_not_remigrate(tmp_path):
    path = tmp_path / "t.db"
    c = db.connect(path)
    c.execute("INSERT INTO records(kind, date, title, body) VALUES ('decision', '2026-11-25', '루틴 고정', 'morning routine')")
    c.commit()
    db.set_state(c, "last_run_at", "2026-12-07T10:00:00+09:00")
    c.close()

    c2 = db.connect(path)  # 두 번째 열기: 마이그레이션이 다시 돌면 CREATE TABLE에서 실패함
    assert c2.execute("SELECT title FROM records").fetchone()["title"] == "루틴 고정"
    assert db.get_state(c2, "last_run_at") == "2026-12-07T10:00:00+09:00"
    c2.close()


def test_state_upsert(conn):
    assert db.get_state(conn, "gmail_history_id:personal") is None
    assert db.get_state(conn, "x", "기본") == "기본"
    db.set_state(conn, "gmail_history_id:personal", "100")
    db.set_state(conn, "gmail_history_id:personal", "250")
    assert db.get_state(conn, "gmail_history_id:personal") == "250"


def test_email_primary_key_prevents_duplicates(conn):
    conn.execute("INSERT INTO accounts VALUES ('personal', 'me@example.com')")
    row = ("personal", "m1", "t1", "2026-12-07T09:00:00+09:00")
    conn.execute("INSERT INTO emails(account, id, thread_id, received_at) VALUES (?, ?, ?, ?)", row)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO emails(account, id, thread_id, received_at) VALUES (?, ?, ?, ?)", row)


def test_email_needs_known_account_and_valid_label(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO emails(account, id, thread_id, received_at) VALUES ('ghost', 'm', 't', 'x')")
    conn.execute("INSERT INTO accounts VALUES ('personal', 'me@example.com')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO emails(account, id, thread_id, received_at, label) VALUES ('personal', 'm', 't', 'x', 'urgent')"
        )


def _add(conn, title, body, date="2026-12-01", kind="decision"):
    conn.execute("INSERT INTO records(kind, date, title, body) VALUES (?, ?, ?, ?)", (kind, date, title, body))
    conn.commit()


def test_korean_partial_search(conn):
    _add(conn, "독서 모임 판정", "12/1 기준 미달이면 모임 해산 후 중단 대기")
    _add(conn, "아침 루틴 고정", "morning routine 고정, weekly review 유지")
    hits = db.search_records(conn, "해산")
    assert [h["title"] for h in hits] == ["독서 모임 판정"]
    assert [h["title"] for h in db.search_records(conn, "routine")] == ["아침 루틴 고정"]


def test_short_query_falls_back_to_like(conn):
    _add(conn, "독서 모임 판정", "중단 대기")
    assert [h["title"] for h in db.search_records(conn, "독서")] == ["독서 모임 판정"]
    assert db.search_records(conn, "  ") == []


def test_search_follows_update_and_delete(conn):
    _add(conn, "업로드 시각", "오후 6시")
    conn.execute("UPDATE records SET body = '오후 9시로 변경' WHERE title = '업로드 시각'")
    conn.commit()
    assert db.search_records(conn, "오후 6시") == []
    assert len(db.search_records(conn, "9시로 변경")) == 1
    conn.execute("DELETE FROM records")
    conn.commit()
    assert db.search_records(conn, "9시로 변경") == []


def test_search_query_with_quotes_is_safe(conn):
    _add(conn, '따옴표 "테스트" 기록', "본문")
    assert len(db.search_records(conn, '"테스트"')) == 1


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    db.connect(path).close()
    bad = "CREATE TABLE half_done(x); CREATE TABLE broken(;"
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + [bad])
    with pytest.raises(sqlite3.Error):
        db.connect(path)
    monkeypatch.undo()
    c = db.connect(path)
    assert db.schema_version(c) == len(db.MIGRATIONS)
    assert c.execute("SELECT 1 FROM sqlite_master WHERE name = 'half_done'").fetchone() is None
    c.close()


def test_default_db_lives_in_ignored_data_dir():
    from aios import ROOT
    assert db.DB_PATH.parent == ROOT / "data"
    assert "data/" in (ROOT / ".gitignore").read_text(encoding="utf-8")
