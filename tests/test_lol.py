"""롤 휴면: 저축 일수 계산(lol_decay), Riot API 받기(가짜 http), 개요 카드·/lol 화면·설정 저장."""
import datetime as dt

from fastapi.testclient import TestClient

from aios import db, jobs
from aios.web.app import create_app
from aios_lol import lol, lol_decay, riot

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def ago(days, hours=0):
    return NOW - dt.timedelta(days=days, hours=hours)


# ---------- 계산 ----------
def test_below_diamond_no_decay():
    d = lol_decay.compute("EMERALD", [ago(1)], NOW)
    assert d["applies"] is False and d["days_left"] is None


def test_diamond_full_bank_after_many_games():
    games = [ago(2, h) for h in range(5)]  # 이틀 전(한국 12-14 저녁) 5판 → 꽉 참(28) → 날짜 두 번 바뀜 → 26일
    d = lol_decay.compute("DIAMOND", games, NOW)
    assert d["exact"] is True and d["days_left"] == 26
    # 휴면은 26번째 날짜 바뀜(한국 자정)에 시작: 12-17 00시 + 25일 = 01-11 00시
    assert d["decay_at"].astimezone(lol_decay.KST) == dt.datetime(2027, 1, 11, 0, 0, tzinfo=lol_decay.KST)


def test_diamond_bank_runs_out():
    d = lol_decay.compute("DIAMOND", [ago(40)], NOW)  # 꽉 찬 채로 40일 전 1판 → 0
    assert d["days_left"] == 0 and d["decay_at"] is None and d["exact"] is True


def test_no_games_in_window_is_zero():
    d = lol_decay.compute("DIAMOND", [], NOW)
    assert d["applies"] and d["days_left"] == 0


def test_master_rules():
    d = lol_decay.compute("MASTER", [ago(3) - dt.timedelta(minutes=10 * i) for i in range(16)], NOW)  # 10분 간격 16판 → 0에서 시작해도 꽉 참 → 3일 = 11
    assert d["cap"] == 14 and d["per_game"] == 1 and d["lp_per_day"] == 75
    assert d["days_left"] == 11 and d["exact"] is True


def test_estimate_when_never_saturated():
    # 처음 꽉 참: 28+7→28, 20일 쉼 → 8+7=15, 10일 쉼 → 5. 처음 0: 7, 20일 쉼 → 0+7, 10일 쉼 → 0
    d = lol_decay.compute("DIAMOND", [ago(30), ago(10)], NOW)
    assert d["exact"] is False
    assert d["days_left"] == 0 and d["days_max"] == 5


def test_counts_by_date_not_24h():
    """사용자 확인 2026-12-16: 오후 10시 1일 → 1판 → 2일 → 새벽 1시(날짜 바뀐 뒤) 1일."""
    k = lol_decay.KST
    game = dt.datetime(2026, 12, 16, 22, 0, tzinfo=k)
    run = lambda now: lol_decay._run(1, [game], now, 1, 14, 0)
    assert run(dt.datetime(2026, 12, 16, 23, 30, tzinfo=k)) == 2
    assert run(dt.datetime(2026, 12, 17, 1, 0, tzinfo=k)) == 1
    assert run(dt.datetime(2026, 12, 18, 0, 0, tzinfo=k)) == 0  # 그다음 자정에 0 → 휴면 시작


def test_future_games_ignored():
    d = lol_decay.compute("DIAMOND", [NOW + dt.timedelta(days=1)], NOW)
    assert d["days_left"] == 0


# ---------- 받기 ----------
class FakeRiot:
    def __init__(self, tier="DIAMOND", ends=None):
        self.calls = []
        self.tier = tier
        self.ends = ends or {"KR_2": ago(1), "KR_1": ago(3)}

    def __call__(self, url, key):
        self.calls.append(url)
        assert key == "RGAPI-test"
        if "/accounts/by-riot-id/" in url:
            return {"puuid": "p1"}
        if "/entries/by-puuid/" in url:
            return [{"queueType": "RANKED_FLEX_SR", "tier": "GOLD"},
                    {"queueType": "RANKED_SOLO_5x5", "tier": self.tier, "rank": "II", "leaguePoints": 40,
                     "inactive": False, "wins": 10, "losses": 8}]
        if url.split("?")[0].endswith("/ids"):
            assert "queue=420" in url
            return list(self.ends)
        mid = url.rsplit("/", 1)[1]
        return {"info": {"gameEndTimestamp": int(self.ends[mid].timestamp() * 1000)}}


def test_fetch_and_reuse_known_games():
    fake = FakeRiot()
    data = riot.fetch("RGAPI-test", "이름#KR1", NOW, http=fake)
    assert data["tier"] == "DIAMOND" and data["lp"] == 40 and set(data["games"]) == {"KR_1", "KR_2"}
    fake.calls.clear()
    fake.ends["KR_3"] = ago(0, 2)
    riot.fetch("RGAPI-test", "이름#KR1", NOW, known=data, http=fake)
    assert not any("/accounts/" in u for u in fake.calls)  # puuid 다시 안 받음
    details = [u for u in fake.calls if "/matches/KR_" in u]
    assert details == [u for u in details if u.endswith("/KR_3")] and len(details) == 1


def test_bad_riot_id():
    try:
        riot.split_riot_id("태그없음")
    except riot.RiotError:
        return
    raise AssertionError("RiotError가 나야 해요")


# ---------- 화면 ----------
def client(tmp_path):
    path = tmp_path / "t.db"
    return path, TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path),
                            follow_redirects=False)


def test_card_asks_setup_when_empty(tmp_path):
    _, cl = client(tmp_path)
    r = cl.get("/")
    assert r.status_code == 200 and "롤 휴면" in r.text and "Riot ID를 넣으면" in r.text


class MultiRiot:
    """계정 여러 개: Riot ID 이름 → (puuid, 티어, {경기: 끝난 시각}). 'bad'로 시작하는 이름은 404."""
    def __init__(self, accounts):
        self.acc = accounts
        self.by_puuid = {v[0]: v for v in accounts.values()}

    def __call__(self, url, key):
        import urllib.parse
        if "/accounts/by-riot-id/" in url:
            name = urllib.parse.unquote(url.split("/by-riot-id/")[1].split("/")[0])
            if name.startswith("bad"):
                raise riot.RiotError("찾을 수 없어요 (Riot ID를 확인해 주세요)")
            return {"puuid": self.acc[name][0]}
        puuid = next((p for p in self.by_puuid if f"/{p}" in url), None)
        if "/entries/by-puuid/" in url:
            _, tier, _ = self.by_puuid[puuid]
            return [{"queueType": "RANKED_SOLO_5x5", "tier": tier, "rank": "I", "leaguePoints": 300}]
        if url.split("?")[0].endswith("/ids"):
            return list(self.by_puuid[puuid][2])
        mid = url.rsplit("/", 1)[1]
        ends = next(v[2] for v in self.acc.values() if mid in v[2])
        return {"info": {"gameEndTimestamp": int(ends[mid].timestamp() * 1000)}}


def burst(days, n, prefix):  # days일 전에 10분 간격 n판
    return {f"KR_{prefix}{i}": ago(days) - dt.timedelta(minutes=10 * i) for i in range(n)}


THREE = {"하나": ("p1", "MASTER", burst(2, 16, "a")),       # 꽉 참 → 12일
         "둘": ("p2", "GRANDMASTER", burst(10, 16, "b")),   # 꽉 참 → 4일
         "셋": ("p3", "MASTER", burst(20, 16, "c"))}        # 14일 넘게 쉼 → 0 (휴면 중)


def setup_ids(path, ids):
    c = db.connect(path)
    try:
        jobs.put(c, "lol_setup", {"riot_ids": ids})
    finally:
        c.close()


def view_of(path):
    c = db.connect(path)
    try:
        return lol.view(c, now=NOW)
    finally:
        c.close()


def test_setup_saves_three_and_card_sorts_by_urgency(tmp_path, monkeypatch):
    path, cl = client(tmp_path)
    monkeypatch.setattr(lol.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda s: None})())
    r = cl.post("/lol/setup", data={"riot_ids": "하나#KR1\n둘#KR1\n\n셋#KR1\n하나#KR1", "api_key": "RGAPI-test"})
    assert r.status_code == 303 and riot.read_key() == "RGAPI-test"
    lol.refresh_lol(path, tmp_path, now=NOW, http=MultiRiot(THREE))
    v = view_of(path)
    assert v["riot_ids"] == ["하나#KR1", "둘#KR1", "셋#KR1"]  # 같은 것은 한 번만
    assert [a["name"] for a in v["accounts"]] == ["셋", "둘", "하나"]  # 급한 순
    days = {a["name"]: a["decay"] for a in v["accounts"]}
    assert all(d["cap"] == 14 and d["exact"] for d in days.values())  # 마스터 이상 = 14일 기준
    assert days["셋"]["days_left"] == 0 and days["셋"]["level"] == "red"
    assert days["둘"]["days_int"] == 4 and days["둘"]["level"] == "yellow"
    assert days["하나"]["days_int"] == 12 and days["하나"]["level"] == "green"
    assert v["worst"]["name"] == "셋"
    page = cl.get("/lol").text
    assert "그랜드마스터" in page and "300 LP" in page and "RGAPI-test" not in page  # 키는 화면에 안 보임
    assert "하나#KR1\n둘#KR1\n셋#KR1" in page  # 설정 칸에 목록
    real_view = lol.view  # 홈 카드는 지금 시각으로 센다 — 날짜가 지나도 같게 NOW로 고정
    monkeypatch.setattr(lol, "view", lambda c, now=None: real_view(c, now=now or NOW))
    home = cl.get("/").text
    pos = [home.index(f'title="{n}#KR1"') for n in ("셋", "둘", "하나")]
    assert pos == sorted(pos)


def test_one_bad_account_does_not_block_others(tmp_path):
    path, _ = client(tmp_path)
    setup_ids(path, ["하나#KR1", "bad#KR1"])
    riot.save_key("RGAPI-test")
    lol.refresh_lol(path, tmp_path, now=NOW, http=MultiRiot(THREE))
    v = view_of(path)
    rows = {a["name"]: a for a in v["accounts"]}
    assert rows["하나"]["decay"]["days_int"] == 12
    assert "찾을 수 없어요" in rows["bad"]["error"] and rows["bad"]["data"] is None
    assert v["error"] is None


def test_old_single_setup_still_read(tmp_path):
    path, _ = client(tmp_path)
    c = db.connect(path)
    try:
        jobs.put(c, "lol_setup", {"riot_id": "하나#KR1"})  # 0.7.0 모양
        assert lol.riot_ids(c) == ["하나#KR1"]
    finally:
        c.close()


def test_setup_rejects_bad_id(tmp_path):
    path, cl = client(tmp_path)
    setup_ids(path, ["하나#KR1"])
    cl.post("/lol/setup", data={"riot_ids": "하나#KR1\n태그없음", "api_key": ""})
    c = db.connect(path)
    try:
        assert lol.riot_ids(c) == ["하나#KR1"]  # 그대로
        assert "이름#태그" in (jobs.get(c, "lol")["error"] or "")
    finally:
        c.close()


def test_expired_key_keeps_old_data(tmp_path):
    path, _ = client(tmp_path)
    setup_ids(path, ["하나#KR1", "둘#KR1"])
    riot.save_key("RGAPI-test")
    lol.refresh_lol(path, tmp_path, now=NOW, http=MultiRiot(THREE))

    def expired(url, key):
        raise riot.RiotKeyError("Riot API 키가 없거나 만료됐어요")
    lol.refresh_lol(path, tmp_path, now=NOW, http=expired)
    v = view_of(path)
    assert "만료" in v["error"] and all(a["data"]["tier"] for a in v["accounts"])


def test_below_diamond_card(tmp_path):
    path, cl = client(tmp_path)
    setup_ids(path, ["이름#KR1"])
    riot.save_key("RGAPI-test")
    lol.refresh_lol(path, tmp_path, now=NOW, http=FakeRiot(tier="EMERALD"))
    assert "휴면이 없어요" in cl.get("/").text


def test_remake_not_counted_and_old_cache_refetched():
    """다시하기(early surrender) 판은 저축에 안 들어간다. v1 캐시(다시하기가 시각으로 들어 있음)는 다시 받는다."""
    fake = FakeRiot(tier="MASTER", ends={"KR_9": ago(1), "KR_8": ago(2)})
    orig = fake.__call__

    def http(url, key):
        out = orig(url, key)
        if url.endswith("/KR_9"):
            out["info"]["participants"] = [{"gameEndedInEarlySurrender": True}]
        return out
    old = {"riot_id": "이름#KR1", "puuid": "p1", "games": {"KR_9": ago(1).isoformat(), "KR_8": ago(2).isoformat()}}
    data = riot.fetch("RGAPI-test", "이름#KR1", NOW, known=old, http=http)
    assert data["v"] == riot.CACHE_V and data["games"]["KR_9"] is None and data["games"]["KR_8"]
    view = lol.account_view("이름#KR1", data, None, NOW)
    assert view["decay"]["games"] == 1 and view["data"]["last_ago"] == "2일 전"


def test_card_shows_last_game(tmp_path):
    path, cl = client(tmp_path)
    setup_ids(path, ["하나#KR1"])
    riot.save_key("RGAPI-test")
    lol.refresh_lol(path, tmp_path, now=NOW, http=MultiRiot(THREE))
    c = db.connect(path)
    try:
        row = lol.view(c, now=NOW)["accounts"][0]
    finally:
        c.close()
    assert row["data"]["last_ago"] == "2일 전"
    assert "마지막 판" in cl.get("/").text