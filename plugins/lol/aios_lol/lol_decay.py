"""롤 솔로랭크 휴면(decay) 계산: Riot API는 남은 일수를 주지 않아서, 솔랭 경기 시각으로 '저축 일수'를 다시 셈한다.

규칙 (2026-12-16 확인, 시즌마다 바뀔 수 있음 — 바뀌면 RULES만 고친다):
- 다이아: 솔랭 1판 +7일, 최대 28일. 다 쓰면 하루에 50 LP씩 잃는다.
- 마스터·그랜드마스터·챌린저: 1판 +1일, 최대 14일. 다 쓰면 하루 75 LP.
- 그 아래 티어는 휴면이 없다.

저축은 정수 일이고, 마지막 판에서 24시간이 아니라 **날짜가 바뀔 때**(하루 한 번 정해진 시각, RESET_HOUR_KST) 1일씩 준다
(사용자 확인 2026-12-16: 오후 10시 1일 → 1판 → 2일 → 새벽 1시에 1일). 저축이 0이 되는 날짜 바뀜에 휴면이 시작된다.

시작 값을 모르므로, 받은 기록의 첫 경기 직전 저축을 0으로 놓은 경우(lo)와 최대치로 놓은 경우(hi)를 둘 다 따라간다.
둘이 같아지면(그사이 꽉 차거나 바닥난 적이 있으면) 정확(exact). 아니면 진짜 값은 lo~hi 사이이고, 화면은 안전하게 lo를 보인다.
"""
from __future__ import annotations

import datetime as dt

RULES = {  # 티어: (1판에 더하는 일수, 최대 일수, 다 쓴 뒤 하루에 잃는 LP)
    "DIAMOND": (7, 28, 50),
    "MASTER": (1, 14, 75),
    "GRANDMASTER": (1, 14, 75),
    "CHALLENGER": (1, 14, 75),
}
KST = dt.timezone(dt.timedelta(hours=9))
RESET_HOUR_KST = 0  # 저축이 1일 줄어드는 시각(한국 시각). 실제 계정 값과 맞춰 정함 — lol_decay 주석·changelog 참고


def rule(tier: str | None):
    return RULES.get((tier or "").upper())


def day_index(t: dt.datetime, reset_hour: int = RESET_HOUR_KST) -> int:
    """reset_hour(한국 시각)를 날짜 경계로 본 '몇 번째 날'. 두 시각의 차이 = 그사이 날짜가 바뀐 횟수."""
    local = t.astimezone(KST) - dt.timedelta(hours=reset_hour)
    return local.date().toordinal()


def next_reset(now: dt.datetime, reset_hour: int = RESET_HOUR_KST) -> dt.datetime:
    local = now.astimezone(KST)
    r = local.replace(hour=reset_hour, minute=0, second=0, microsecond=0)
    return r if r > local else r + dt.timedelta(days=1)


def compute(tier: str | None, games: list[dt.datetime], now: dt.datetime, reset_hour: int = RESET_HOUR_KST) -> dict:
    """반환 {'applies', 'days_left'(정수), 'days_max', 'decay_at'(휴면이 시작되는 날짜 바뀜, datetime|None), 'exact',
    'games', 'per_game', 'cap', 'lp_per_day'}. games: 솔랭 경기가 끝난 시각들(시간대 있는 datetime, 순서 무관). now 이후는 무시."""
    r = rule(tier)
    if not r:
        return {"applies": False, "days_left": None, "days_max": None, "decay_at": None, "exact": True,
                "games": len(games), "per_game": None, "cap": None, "lp_per_day": None}
    per, cap, lp = r
    ts = sorted(g for g in games if g <= now)
    if not ts:  # 받은 기간에 솔랭이 없다 → 저축은 바닥 (기간이 cap보다 길게 받는다는 전제)
        return {"applies": True, "days_left": 0, "days_max": 0, "decay_at": None, "exact": True, "games": 0,
                "per_game": per, "cap": cap, "lp_per_day": lp}
    lo = _run(0, ts, now, per, cap, reset_hour)
    hi = _run(cap, ts, now, per, cap, reset_hour)
    bank = lo  # 모르면 적은 쪽(안전한 쪽)을 보인다
    decay_at = next_reset(now, reset_hour) + dt.timedelta(days=bank - 1) if bank > 0 else None
    return {"applies": True, "days_left": bank, "days_max": hi, "decay_at": decay_at, "exact": lo == hi,
            "games": len(ts), "per_game": per, "cap": cap, "lp_per_day": lp}


def _run(bank: int, ts: list[dt.datetime], now: dt.datetime, per: int, cap: int, reset_hour: int) -> int:
    """첫 경기 직전 저축이 bank였다고 보고 지금까지 따라간다: 날짜가 바뀔 때마다 -1(0 아래로는 안 감), 1판마다 +per(cap까지)."""
    prev = day_index(ts[0], reset_hour)
    for g in ts:
        d = day_index(g, reset_hour)
        bank = max(0, bank - (d - prev))
        bank = min(cap, bank + per)
        prev = d
    return max(0, bank - (day_index(now, reset_hour) - prev))
