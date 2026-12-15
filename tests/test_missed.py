import datetime as dt

import pytest

from aios import db
from aios.brief import missed

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 12, 10, 10, 0, tzinfo=KST)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    yield c
    c.close()


def add(conn, i, days_ago, label="reply_needed", replied=0, due=None):
    t = (NOW - dt.timedelta(days=days_ago)).isoformat()
    conn.execute("INSERT INTO emails(account, id, thread_id, received_at, label, replied, due) VALUES ('personal', ?, ?, ?, ?, ?, ?)",
                 (i, i, t, label, replied, due))
    conn.commit()


def ids(rows):
    return [r["id"] for r in rows]


def test_unanswered_over_3_days(conn):
    add(conn, "old", 4)
    add(conn, "edge", 3)          # 정확히 3일 → 아직 아님
    add(conn, "new", 1)
    add(conn, "replied", 5, replied=1)
    add(conn, "info", 6, label="read_only")
    m = missed.find(conn, NOW)
    assert ids(m["unanswered"]) == ["old"] and m["unanswered"][0]["days"] == 4
    assert m["overdue"] == []


def test_overdue_any_label_and_not_duplicated(conn):
    add(conn, "past", 5, due="2026-12-08")                  # reply_needed+지남 → overdue에만
    add(conn, "info_past", 1, label="read_only", due="2026-12-09")
    add(conn, "today", 1, due="2026-12-10")                  # 오늘 마감은 아직 안 지남
    add(conn, "done", 5, replied=1, due="2026-12-01")
    m = missed.find(conn, NOW)
    assert ids(m["overdue"]) == ["past", "info_past"]
    assert m["overdue"][0]["days_over"] == 2
    assert m["unanswered"] == []
