"""F3 일정 수집 (calendar.readonly) + 일정 추가·수정(calendar.events, 2026-12-14 — 화면에서 사용자가 넣거나 고친 것만). 연결된 계정들의 선택된 캘린더에서 오늘·내일 일정을 모아 저장.

- 범위: 오늘 00:00 ~ 모레 00:00 (로컬 시간). 반복 일정은 singleEvents로 펼친다.
- 저장: 계정별로 그 범위의 events를 지우고 다시 넣는다(취소·변경된 일정이 남지 않게).
- merged(): 모든 계정 일정을 하나로 합쳐 시간순. 종일 일정(YYYY-MM-DD)은 그날 맨 앞.
"""
from __future__ import annotations

import datetime as dt
import sqlite3


def window(today: dt.date, tz=None) -> tuple[dt.datetime, dt.datetime]:
    tz = tz or dt.datetime.now().astimezone().tzinfo
    start = dt.datetime.combine(today, dt.time.min, tz)
    return start, start + dt.timedelta(days=2)


def _when(t: dict) -> str:
    return t.get("dateTime") or t.get("date") or ""


def collect(conn: sqlite3.Connection, role: str, email: str, svc, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    start, end = window(today)
    with conn:
        conn.execute("INSERT INTO accounts(role, email) VALUES (?, ?) ON CONFLICT(role) DO UPDATE SET email = excluded.email",
                     (role, email))
    cals = [c for c in svc.calendarList().list().execute().get("items", []) if c.get("selected", True)]
    events = []
    for cal in cals:
        token = None
        while True:
            r = svc.events().list(calendarId=cal["id"], timeMin=start.isoformat(), timeMax=end.isoformat(),
                                  singleEvents=True, orderBy="startTime", pageToken=token, maxResults=250).execute()
            for e in r.get("items", []):
                if e.get("status") == "cancelled":
                    continue
                events.append((role, f"{cal['id']}:{e['id']}", e.get("summary") or "(제목 없음)", _when(e.get("start", {})),
                               _when(e.get("end", {})) or None, e.get("location"), cal.get("summary")))
            token = r.get("nextPageToken")
            if not token:
                break
    lo, hi = start.date().isoformat(), end.date().isoformat()
    with conn:
        conn.execute("DELETE FROM events WHERE account = ? AND substr(start_at, 1, 10) >= ? AND substr(start_at, 1, 10) < ?",
                     (role, lo, hi))
        conn.executemany("INSERT OR REPLACE INTO events(account, id, title, start_at, end_at, location, calendar) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", events)
    return {"events": len(events), "calendars": len(cals)}


def _sort_key(start_at: str):
    if len(start_at) == 10:  # 종일
        return (start_at, 0, "")
    t = dt.datetime.fromisoformat(start_at)
    local = t.astimezone() if t.tzinfo else t
    return (local.date().isoformat(), 1, local.isoformat())


def merged(conn: sqlite3.Connection, today: dt.date | None = None) -> dict:
    """{'today': [...], 'tomorrow': [...]} — 계정을 합쳐 시간순. 각 항목에 account 표시."""
    today = today or dt.date.today()
    days = {today.isoformat(): "today", (today + dt.timedelta(days=1)).isoformat(): "tomorrow"}
    out = {"today": [], "tomorrow": []}
    rows = [dict(r) for r in conn.execute("SELECT * FROM events")]
    for r in sorted(rows, key=lambda r: _sort_key(r["start_at"])):
        day = _sort_key(r["start_at"])[0]
        if day in days:
            r["all_day"] = len(r["start_at"]) == 10
            out[days[day]].append(r)
    return out


def upcoming(conn: sqlite3.Connection, today: dt.date | None = None, days: int = 7) -> list[dict]:
    """오늘부터 days일 동안의 일정을 날짜별로: [{'date': 'YYYY-MM-DD', 'items': [...]}, ...] (일정 있는 날만)."""
    today = today or dt.date.today()
    last = (today + dt.timedelta(days=days - 1)).isoformat()
    groups: dict[str, list] = {}
    for r in sorted((dict(r) for r in conn.execute("SELECT * FROM events")), key=lambda r: _sort_key(r["start_at"])):
        day = _sort_key(r["start_at"])[0]
        if today.isoformat() <= day <= last:
            r["all_day"] = len(r["start_at"]) == 10
            r["edit"] = edit_defaults(r)
            groups.setdefault(day, []).append(r)
    return [{"date": d, "items": v} for d, v in groups.items()]


def build_service(role: str):
    from googleapiclient.discovery import build

    from ..google_auth import get_credentials

    return build("calendar", "v3", credentials=get_credentials(role), cache_discovery=False)


def collect_all(conn: sqlite3.Connection, cfg, service_factory=build_service, today: dt.date | None = None) -> dict:
    from ..google_auth import NeedsLogin

    out = {}
    for acc in cfg.accounts:
        if not getattr(acc, "is_gmail", True):  # imap 계정(네이버 등)은 collect/imap.py가 맡는다
            continue
        try:
            out[acc.role] = collect(conn, acc.role, acc.email or "", service_factory(acc.role), today)
        except NeedsLogin as e:
            out[acc.role] = {"error": str(e), "needs_login": True}
        except Exception as e:  # noqa: BLE001
            out[acc.role] = {"error": f"{type(e).__name__}: {e}", "needs_login": False}
    return out


# ---------- 일정 추가 (사용자 승인 2026-12-14) ----------
# ai-os 화면의 폼에서 사용자가 직접 넣은 일정만 기본 캘린더(primary)에 만든다. 지우기·초대는 하지 않는다(고치기는 아래 update_event).
# 메일 내용이나 Claude 응답으로 일정을 자동으로 만들지 않는다(CLAUDE.md 1절).
def event_body(title: str, date: str, start: str = "", end: str = "", location: str = "", tz: str | None = None) -> dict:
    """폼 값 → Google 이벤트 본문. 시작 시각이 없으면 종일. 끝이 없으면 1시간."""
    title = (title or "").strip()
    if not title or len(title) > 200:
        raise ValueError("제목은 1~200자")
    try:
        d = dt.date.fromisoformat(date)
    except (TypeError, ValueError):
        raise ValueError("날짜는 YYYY-MM-DD") from None
    if not (dt.date.today() - dt.timedelta(days=365) <= d <= dt.date.today() + dt.timedelta(days=3 * 365)):
        raise ValueError("날짜는 1년 전 ~ 3년 뒤")
    body = {"summary": title}
    if (location or "").strip():
        body["location"] = location.strip()[:200]
    if not start:
        if end:
            raise ValueError("끝 시각만 넣을 수는 없어요 (시작 시각도 넣어 주세요)")
        body["start"] = {"date": d.isoformat()}
        body["end"] = {"date": (d + dt.timedelta(days=1)).isoformat()}
        return body
    tzinfo = dt.datetime.now().astimezone().tzinfo
    try:
        s = dt.datetime.combine(d, dt.time.fromisoformat(start), tzinfo)
        e = dt.datetime.combine(d, dt.time.fromisoformat(end), tzinfo) if end else s + dt.timedelta(hours=1)
    except ValueError:
        raise ValueError("시각은 HH:MM") from None
    if e <= s:
        e += dt.timedelta(days=1)  # 23:00~01:00 처럼 자정을 넘김
    body["start"] = {"dateTime": s.isoformat(timespec="seconds")}
    body["end"] = {"dateTime": e.isoformat(timespec="seconds")}
    if tz:
        body["start"]["timeZone"] = body["end"]["timeZone"] = tz
    return body


def add_event(conn: sqlite3.Connection, role: str, svc, body: dict) -> dict:
    """기본 캘린더에 만들고, 다음 수집을 기다리지 않게 DB에도 바로 넣는다."""
    if not conn.execute("SELECT 1 FROM accounts WHERE role = ?", (role,)).fetchone():
        raise ValueError(f"'{role}' 계정의 일정을 아직 모은 적이 없어요. 브리핑이 한 번 돈 뒤에 넣어 주세요")
    e = svc.events().insert(calendarId="primary", body=body, sendUpdates="none").execute()
    cal_id = (e.get("organizer") or {}).get("email") or "primary"
    with conn:
        conn.execute("INSERT OR REPLACE INTO events(account, id, title, start_at, end_at, location, calendar) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (role, f"{cal_id}:{e['id']}", e.get("summary") or body["summary"], _when(e.get("start", body["start"])),
                      _when(e.get("end", body["end"])) or None, e.get("location"), None))
    return e


# ---------- 일정 수정 (사용자 요청 2026-12-14) ----------
# ai-os 화면에서 사용자가 직접 고친 일정만: 제목·날짜·시작/끝·장소. 초대·변경 메일은 보내지 않는다(sendUpdates="none").
# 취소·삭제는 하지 않는다. 메일·브리핑 결과로 자동 수정하지 않는다(CLAUDE.md 1절).
def split_event_id(event_key: str) -> tuple[str, str]:
    """events.id "<calendarId>:<eventId>" → (calendarId, eventId). 가장 오른쪽 ':' 기준."""
    cal_id, sep, ev_id = (event_key or "").rpartition(":")
    if not sep or not cal_id or not ev_id:
        raise ValueError("일정 id 형식이 아니에요")
    return cal_id, ev_id


def update_event(conn: sqlite3.Connection, role: str, svc, cal_id: str, event_id: str, body: dict) -> dict:
    """events.patch로 고치고, 다음 수집을 기다리지 않게 로컬 events 행도 바로 갱신한다.

    body는 event_body() 결과. patch는 안쪽 객체를 합치므로 종일↔시각 전환 때 남는 칸을 null로 비우고,
    장소를 비웠으면 장소도 지운다.
    """
    patch = {k: (dict(v) if isinstance(v, dict) else v) for k, v in body.items()}
    for k in ("start", "end"):
        if k not in patch:  # 날짜·시각을 안 바꿨으면 보내지 않는다(여러 날·다른 시간대 일정 보존)
            continue
        if "date" in patch[k]:
            patch[k].update(dateTime=None, timeZone=None)
        else:
            patch[k]["date"] = None
    patch.setdefault("location", "")
    e = svc.events().patch(calendarId=cal_id, eventId=event_id, body=patch, sendUpdates="none").execute()
    sets = {"title": e.get("summary") or body["summary"], "location": e.get("location") or body.get("location") or None}
    if "start" in body:
        sets["start_at"] = _when(e.get("start") or body["start"])
        sets["end_at"] = _when(e.get("end") or body["end"]) or None
    with conn:
        conn.execute(f"UPDATE events SET {', '.join(f'{k} = ?' for k in sets)} WHERE account = ? AND id = ?",
                     (*sets.values(), role, f"{cal_id}:{event_id}"))
    return e


def _local(s: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(s)
    return t.astimezone() if t.tzinfo else t


def edit_defaults(row: dict) -> dict:
    """수정 폼 기본값: 저장된 시각을 이 PC 시간대로 바꾼 날짜·시작·끝(event_body가 로컬로 해석하므로). 종일이면 시각 빈칸.

    multi_day: 24시간 이상(종일은 2일 이상) 이어지는 일정 — 폼이 하루짜리로 줄이지 않게 날짜·시각을 잠근다.
    """
    s, e = row["start_at"], row.get("end_at") or ""
    if len(s) == 10:
        multi = len(e) == 10 and (dt.date.fromisoformat(e) - dt.date.fromisoformat(s)).days > 1
        return {"date": s, "start": "", "end": "", "multi_day": multi}
    ls = _local(s)
    out = {"date": ls.date().isoformat(), "start": ls.strftime("%H:%M"), "end": "", "multi_day": False}
    if len(e) > 10:
        le = _local(e)
        out["end"] = le.strftime("%H:%M")
        out["multi_day"] = le - ls >= dt.timedelta(days=1)
    return out
