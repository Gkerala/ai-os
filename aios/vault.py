"""세컨드 브레인 보관함: 기록 태그, 폴더(종류)별 목록, 그래프 데이터."""
from __future__ import annotations

import re
import sqlite3

KIND_ORDER = ("decision", "memo", "brief")
MAX_TAG = 30


def parse_tags(text: str) -> list[str]:
    """'회고, #주간 회의' → ['회고', '주간', '회의']. 쉼표·공백으로 나누고 '#'은 뗀다. 순서 유지, 중복 제거."""
    out: list[str] = []
    for raw in re.split(r"[,\s]+", text or ""):
        tag = raw.strip().lstrip("#").strip()[:MAX_TAG]
        if tag and tag not in out:
            out.append(tag)
    return out


def set_tags(conn: sqlite3.Connection, record_id: int, tags: list[str]) -> None:
    with conn:
        conn.execute("DELETE FROM record_tags WHERE record_id = ?", (record_id,))
        conn.executemany("INSERT INTO record_tags(record_id, tag) VALUES (?, ?)", [(record_id, t) for t in tags])


def tags_of(conn: sqlite3.Connection, record_id: int) -> list[str]:
    return [r[0] for r in conn.execute("SELECT tag FROM record_tags WHERE record_id = ? ORDER BY rowid", (record_id,))]


def folders(conn: sqlite3.Connection) -> dict[str, int]:
    counts = dict(conn.execute("SELECT kind, count(*) FROM records GROUP BY kind").fetchall())
    return {k: counts.get(k, 0) for k in KIND_ORDER}


def tag_counts(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    return [tuple(r) for r in conn.execute(
        "SELECT tag, count(*) n FROM record_tags GROUP BY tag ORDER BY n DESC, tag")]


def notes(conn: sqlite3.Connection, kind: str | None = None, tag: str | None = None, limit: int = 200) -> list[dict]:
    sql, args = "SELECT r.* FROM records r", []
    where = []
    if tag:
        sql += " JOIN record_tags rt ON rt.record_id = r.id"
        where.append("rt.tag = ?")
        args.append(tag)
    if kind in KIND_ORDER:
        where.append("r.kind = ?")
        args.append(kind)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY r.date DESC, r.id DESC LIMIT ?"
    rows = [dict(r) for r in conn.execute(sql, (*args, limit))]
    tags = {}
    for rid, t in conn.execute("SELECT record_id, tag FROM record_tags ORDER BY rowid"):
        tags.setdefault(rid, []).append(t)
    for r in rows:
        r["tags"] = tags.get(r["id"], [])
    return rows


def related(conn: sqlite3.Connection, record_id: int, limit: int = 10) -> list[dict]:
    """태그를 함께 쓰는 다른 기록 (겹치는 태그가 많은 순)."""
    return [dict(r) for r in conn.execute(
        "SELECT r.id, r.kind, r.date, r.title, count(*) shared FROM record_tags a "
        "JOIN record_tags b ON b.tag = a.tag AND b.record_id != a.record_id "
        "JOIN records r ON r.id = b.record_id WHERE a.record_id = ? "
        "GROUP BY r.id ORDER BY shared DESC, r.date DESC LIMIT ?", (record_id, limit))]


def graph(conn: sqlite3.Connection) -> dict:
    """노드 = 기록(종류별 색) + 태그(허브). 링크 = 기록–태그."""
    nodes = [{"id": f"r{r['id']}", "label": r["title"], "kind": r["kind"], "href": f"/record/{r['id']}"}
             for r in conn.execute("SELECT id, kind, title FROM records ORDER BY id")]
    hubs = [{"id": f"t:{tag}", "label": f"#{tag}", "kind": "tag", "href": f"/vault?tag={tag}", "size": n}
            for tag, n in tag_counts(conn)]
    links = [{"source": f"r{rid}", "target": f"t:{tag}"}
             for rid, tag in conn.execute("SELECT record_id, tag FROM record_tags")]
    return {"nodes": nodes + hubs, "links": links}
