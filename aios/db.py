"""SQLite 저장소 (data/ai-os.db, git 제외).

스키마 버전은 PRAGMA user_version 으로 관리한다. 새 변경은 MIGRATIONS 끝에 추가만 하고,
이미 있는 항목은 고치지 않는다 (이미 만들어진 DB에 다시 적용되지 않기 때문).
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import ROOT

DB_PATH = ROOT / "data" / "ai-os.db"

MIGRATIONS: list[str] = [
    # 1: 기본 테이블
    """
    CREATE TABLE accounts (
        role        TEXT PRIMARY KEY,
        email       TEXT NOT NULL UNIQUE
    );

    CREATE TABLE emails (
        account     TEXT NOT NULL REFERENCES accounts(role),
        id          TEXT NOT NULL,              -- Gmail message id
        thread_id   TEXT NOT NULL,
        sender      TEXT NOT NULL DEFAULT '',
        subject     TEXT NOT NULL DEFAULT '',
        snippet     TEXT NOT NULL DEFAULT '',   -- 본문 앞부분만 (개인정보 최소화)
        received_at TEXT NOT NULL,              -- ISO 8601
        label       TEXT CHECK (label IN ('reply_needed', 'read_only', 'promo')),  -- NULL = 아직 분류 안 됨
        reason      TEXT,
        due         TEXT,                       -- YYYY-MM-DD
        replied     INTEGER NOT NULL DEFAULT 0,
        processed_at TEXT,
        PRIMARY KEY (account, id)
    );
    CREATE INDEX emails_unclassified ON emails(label) WHERE label IS NULL;
    CREATE INDEX emails_received ON emails(received_at);

    CREATE TABLE events (
        account     TEXT NOT NULL REFERENCES accounts(role),
        id          TEXT NOT NULL,
        title       TEXT NOT NULL DEFAULT '',
        start_at    TEXT NOT NULL,              -- ISO 8601 (종일 일정은 YYYY-MM-DD)
        end_at      TEXT,
        location    TEXT,
        calendar    TEXT,
        PRIMARY KEY (account, id)
    );
    CREATE INDEX events_start ON events(start_at);

    CREATE TABLE projects (
        path        TEXT PRIMARY KEY,
        stage       TEXT,
        next_step   TEXT,
        updated_at  TEXT
    );

    CREATE TABLE briefs (
        date        TEXT PRIMARY KEY,           -- YYYY-MM-DD
        json        TEXT NOT NULL,
        created_at  TEXT NOT NULL
    );

    CREATE TABLE records (
        id          INTEGER PRIMARY KEY,
        kind        TEXT NOT NULL CHECK (kind IN ('brief', 'memo', 'decision')),
        date        TEXT NOT NULL,
        title       TEXT NOT NULL,
        body        TEXT NOT NULL DEFAULT '',
        source_ref  TEXT                         -- 출처: 메일 id, 브리핑 날짜, 파일 경로 등
    );
    CREATE INDEX records_date ON records(date);

    -- 한국어 부분 검색: trigram 토크나이저 (3글자 이상 검색어)
    CREATE VIRTUAL TABLE records_fts USING fts5(
        title, body, content='records', content_rowid='id', tokenize='trigram'
    );
    CREATE TRIGGER records_ai AFTER INSERT ON records BEGIN
        INSERT INTO records_fts(rowid, title, body) VALUES (new.id, new.title, new.body);
    END;
    CREATE TRIGGER records_ad AFTER DELETE ON records BEGIN
        INSERT INTO records_fts(records_fts, rowid, title, body) VALUES ('delete', old.id, old.title, old.body);
    END;
    CREATE TRIGGER records_au AFTER UPDATE ON records BEGIN
        INSERT INTO records_fts(records_fts, rowid, title, body) VALUES ('delete', old.id, old.title, old.body);
        INSERT INTO records_fts(rowid, title, body) VALUES (new.id, new.title, new.body);
    END;

    CREATE TABLE state (
        key         TEXT PRIMARY KEY,           -- 예: gmail_history_id:personal, last_run_at
        value       TEXT NOT NULL
    );
    """,
    # 2: 할 일 진행 단계 + 기록 태그 (화면 개편, 2026-12-08)
    """
    CREATE TABLE tasks (
        id          INTEGER PRIMARY KEY,
        title       TEXT NOT NULL,
        status      TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('todo', 'doing', 'review', 'done')),
        due         TEXT,                       -- YYYY-MM-DD
        source      TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('mail', 'manual')),
        account     TEXT,                       -- source=mail 일 때만
        email_id    TEXT,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        UNIQUE (account, email_id)
    );
    CREATE INDEX tasks_status ON tasks(status);

    CREATE TABLE record_tags (
        record_id   INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
        tag         TEXT NOT NULL,
        PRIMARY KEY (record_id, tag)
    );
    CREATE INDEX record_tags_tag ON record_tags(tag);
    """,
    # 3: 할 일 세부 항목 — 체크한 수 / 전체로 진행도 % (2026-12-09)
    """
    CREATE TABLE task_items (
        id          INTEGER PRIMARY KEY,
        task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        title       TEXT NOT NULL,
        done        INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1)),
        created_at  TEXT NOT NULL
    );
    CREATE INDEX task_items_task ON task_items(task_id);
    """,
    # 4: PRD v2 — 설정(prefs, 소유: tools), 밖 폴더 캐시(ext_cache, 소유: jobs),
    #    세부 항목 출처(source/ext_ref: 복원 improvements.md 단방향 동기화, 소유: tasks) (2026-12-09)
    """
    CREATE TABLE prefs (
        key         TEXT PRIMARY KEY,
        value       TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    );
    CREATE TABLE ext_cache (
        key         TEXT PRIMARY KEY,           -- 캐시 이름 (코어: mail_fetch, 플러그인: 자기 이름)
        json        TEXT NOT NULL,
        fetched_at  TEXT NOT NULL,
        error       TEXT
    );
    ALTER TABLE task_items ADD COLUMN source TEXT NOT NULL DEFAULT 'manual';
    ALTER TABLE task_items ADD COLUMN ext_ref TEXT;
    CREATE UNIQUE INDEX task_items_ext ON task_items(task_id, ext_ref) WHERE ext_ref IS NOT NULL;
    """,
    # 5: 습관 (소유: habits) — 반복 항목. 일회성은 tasks(칸반) (PRD v2 F20~F23, 2026-12-09)
    """
    CREATE TABLE habits (
        id           INTEGER PRIMARY KEY,
        title        TEXT NOT NULL,
        kind         TEXT NOT NULL CHECK (kind IN ('check', 'count')),
        unit         TEXT,                      -- count: 'L', '분', 'kcal', '끼'
        target       REAL,                      -- count: 이 값 이상이면 달성
        days         TEXT NOT NULL DEFAULT '1111111',   -- 월~일, 1 = 하는 날
        source       TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'diet_kcal', 'diet_meals')),
        sort         INTEGER NOT NULL DEFAULT 0,
        from_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
        created_at   TEXT NOT NULL,
        archived_at  TEXT
    );
    CREATE TABLE habit_logs (
        habit_id    INTEGER NOT NULL REFERENCES habits(id) ON DELETE CASCADE,
        date        TEXT NOT NULL,              -- YYYY-MM-DD (PC 로컬 날짜)
        value       REAL,
        done        INTEGER NOT NULL CHECK (done IN (0, 1)),
        updated_at  TEXT NOT NULL,
        PRIMARY KEY (habit_id, date)
    );
    """,
    # 6: 메일 6칸 분류 (PRD F35, 2026-12-10). SQLite는 CHECK를 못 바꾸므로 표를 다시 만든다.
    #    옛 promo → newsletter(뉴스레터/자동 알림 중 위쪽 칸), 나머지 라벨은 그대로.
    """
    CREATE TABLE emails_v6 (
        account     TEXT NOT NULL REFERENCES accounts(role),
        id          TEXT NOT NULL,
        thread_id   TEXT NOT NULL,
        sender      TEXT NOT NULL DEFAULT '',
        subject     TEXT NOT NULL DEFAULT '',
        snippet     TEXT NOT NULL DEFAULT '',
        received_at TEXT NOT NULL,
        label       TEXT CHECK (label IN ('reply_needed', 'action_needed', 'read_only',
                                          'newsletter', 'notification', 'spam_suspect')),
        reason      TEXT,
        due         TEXT,
        replied     INTEGER NOT NULL DEFAULT 0,
        processed_at TEXT,
        PRIMARY KEY (account, id)
    );
    INSERT INTO emails_v6 (account, id, thread_id, sender, subject, snippet, received_at, label, reason, due, replied, processed_at)
        SELECT account, id, thread_id, sender, subject, snippet, received_at,
               CASE label WHEN 'promo' THEN 'newsletter' ELSE label END, reason, due, replied, processed_at FROM emails;
    DROP TABLE emails;
    ALTER TABLE emails_v6 RENAME TO emails;
    CREATE INDEX emails_unclassified ON emails(label) WHERE label IS NULL;
    CREATE INDEX emails_received ON emails(received_at);
    """,
    # 7: 할 일 분야 태그(1개) + 자유 태그 (PRD F37, 2026-12-10). 추가만.
    #    분야 목록은 설정 task_areas(aios/tasks.py set_areas)가 정하고 코드에서 검사한다.
    #    기존 할 일: 메일에서 옴 → mail, 습관으로 옮긴 할 일 → life, 그 밖은 etc.
    """
    ALTER TABLE tasks ADD COLUMN area TEXT NOT NULL DEFAULT 'etc';
    CREATE INDEX tasks_area ON tasks(area);
    CREATE TABLE task_tags (
        task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        tag         TEXT NOT NULL,
        PRIMARY KEY (task_id, tag)
    );
    CREATE INDEX task_tags_tag ON task_tags(tag);
    UPDATE tasks SET area = 'mail' WHERE source = 'mail';
    UPDATE tasks SET area = 'life' WHERE area = 'etc' AND id IN (SELECT from_task_id FROM habits WHERE from_task_id IS NOT NULL);
    """,
    # 8: 메일 칸을 사람이 직접 고침 (F36 보강, 2026-12-10). 추가만.
    #    label_by='user'면 다시 분류해도 덮어쓰지 않는다. label_model = 고치기 전 모델 라벨(정확도 기록용).
    """
    ALTER TABLE emails ADD COLUMN label_by TEXT CHECK (label_by IS NULL OR label_by = 'user');
    ALTER TABLE emails ADD COLUMN label_model TEXT;
    ALTER TABLE emails ADD COLUMN relabeled_at TEXT;
    """,
    # 9: 식단 (소유: diet) — 영양표·프로필·식사(계획/먹음)·체중 (PRD F26~F29, 사용자 지시 2026-12-10). 추가만.
    #    meals의 영양값은 저장 시점 값(영양표가 바뀌어도 과거 기록 유지). eaten=0은 계획, 1은 먹음(합산 대상).
    """
    CREATE TABLE foods (
        id          INTEGER PRIMARY KEY,
        name_ko     TEXT NOT NULL,
        name_en     TEXT,
        aliases     TEXT,
        kcal        REAL NOT NULL,              -- 100 g당
        carb        REAL, protein REAL, fat REAL, sugar REAL,
        serving_g   REAL NOT NULL DEFAULT 200,  -- 1인분 g
        source      TEXT NOT NULL CHECK (source IN ('usda_fndds', 'mfds', 'custom')),
        source_id   TEXT NOT NULL,
        approx      INTEGER NOT NULL DEFAULT 0,
        created_at  TEXT NOT NULL,
        UNIQUE (source, source_id)
    );
    CREATE TABLE diet_profile (
        id          INTEGER PRIMARY KEY CHECK (id = 1),
        birth       TEXT,
        sex         TEXT CHECK (sex IN ('m', 'f')),
        height_cm   REAL,
        weight_kg   REAL,
        activity    INTEGER CHECK (activity BETWEEN 1 AND 5),
        goal        TEXT CHECK (goal IN ('lose', 'keep', 'gain')),
        target_kg   REAL,
        body_fat    REAL,
        kcal_override REAL,
        updated_at  TEXT NOT NULL
    );
    CREATE TABLE meals (
        id          INTEGER PRIMARY KEY,
        date        TEXT NOT NULL,
        meal        TEXT NOT NULL CHECK (meal IN ('breakfast', 'lunch', 'dinner', 'snack')),
        food_id     INTEGER REFERENCES foods(id) ON DELETE SET NULL,
        name        TEXT NOT NULL,
        grams       REAL NOT NULL,
        kcal        REAL NOT NULL,
        carb        REAL, protein REAL, fat REAL, sugar REAL,
        eaten       INTEGER NOT NULL DEFAULT 1 CHECK (eaten IN (0, 1)),
        via         TEXT NOT NULL DEFAULT 'manual' CHECK (via IN ('manual', 'plan', 'photo')),
        created_at  TEXT NOT NULL
    );
    CREATE INDEX meals_date ON meals(date);
    CREATE TABLE weights (
        id          INTEGER PRIMARY KEY,
        date        TEXT NOT NULL,
        kg          REAL NOT NULL,
        created_at  TEXT NOT NULL
    );
    CREATE INDEX weights_date ON weights(date);
    """,
    # 10: 영양제 (소유: supplements) — 알약별 남은 수(NULL = 모름), 습관 연결, 먹은 날 기록 (사용자 지시 2026-12-10). 추가만.
    #     습관을 체크하면 연결된 알약마다 1회분(per_dose)을 뺀다. supplement_takes가 같은 날 두 번 빼지 않게 막는다.
    """
    CREATE TABLE supplements (
        id          INTEGER PRIMARY KEY,
        name        TEXT NOT NULL,
        brand       TEXT,
        unit        TEXT NOT NULL DEFAULT '알',
        per_dose    REAL NOT NULL DEFAULT 1 CHECK (per_dose > 0),  -- 한 번에 먹는 수
        remaining   REAL CHECK (remaining IS NULL OR remaining >= 0),  -- NULL = 모름
        habit_id    INTEGER REFERENCES habits(id) ON DELETE SET NULL,
        sort        INTEGER NOT NULL DEFAULT 0,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    );
    CREATE TABLE supplement_takes (
        supplement_id INTEGER NOT NULL REFERENCES supplements(id) ON DELETE CASCADE,
        date          TEXT NOT NULL,
        deducted      REAL NOT NULL DEFAULT 0,  -- 그때 남은 수에서 실제로 뺀 양(모름이었으면 0)
        created_at    TEXT NOT NULL,
        PRIMARY KEY (supplement_id, date)
    );
    """,
    # 11: 영양제 '언제 먹나' 메모 (사용자 지시 2026-12-10). 추가만.
    """
    ALTER TABLE supplements ADD COLUMN timing TEXT;
    """,
    # 12: 프로필 상세 입력 — 허리둘레·골격근량·목표 날짜·식이 메모 (사용자 지시 2026-12-10). 추가만.
    """
    ALTER TABLE diet_profile ADD COLUMN waist_cm REAL;
    ALTER TABLE diet_profile ADD COLUMN muscle_kg REAL;
    ALTER TABLE diet_profile ADD COLUMN target_date TEXT;
    ALTER TABLE diet_profile ADD COLUMN diet_note TEXT;
    """,
    # 13: 영양제 성분 — 1회분(per_dose)에 든 영양소 양, 단위는 aios/nutrients.py 목록 기준 (사용자 지시 2026-12-10). 추가만.
    """
    CREATE TABLE supplement_nutrients (
        supplement_id INTEGER NOT NULL REFERENCES supplements(id) ON DELETE CASCADE,
        nutrient      TEXT NOT NULL,
        amount        REAL NOT NULL CHECK (amount >= 0),
        PRIMARY KEY (supplement_id, nutrient)
    );
    """,
    # 14: 습관으로 먹는 음식(예: 우유) — 체크한 날 영양 합계에 넣는다 (사용자 지시 2026-12-10). 추가만.
    #     habit_nutrients.amount는 체크 한 번(grams만큼 먹음)에 든 양. 수치형 습관에서 ml·g로 기록하면 기록값/grams 배로 셈.
    """
    CREATE TABLE habit_foods (
        habit_id    INTEGER PRIMARY KEY REFERENCES habits(id) ON DELETE CASCADE,
        food_id     INTEGER REFERENCES foods(id) ON DELETE SET NULL,
        name        TEXT NOT NULL,
        grams       REAL NOT NULL CHECK (grams > 0),
        updated_at  TEXT NOT NULL
    );
    CREATE TABLE habit_nutrients (
        habit_id    INTEGER NOT NULL REFERENCES habits(id) ON DELETE CASCADE,
        nutrient    TEXT NOT NULL,
        amount      REAL NOT NULL CHECK (amount >= 0),
        PRIMARY KEY (habit_id, nutrient)
    );
    """,
    # 15: 체중 아침·저녁 (사용자 지시 2026-12-10) — 하루 아침 1개·저녁 1개. 추가만.
    #     기존 기록은 기록 시각(created_at, 현지 시각)으로 정한다: 정오 전 아침, 이후 저녁, 시각을 못 읽으면 아침.
    #     같은 칸에 여러 개 남은 옛 기록은 지우지 않는다 — 읽을 때 그 칸의 마지막 값을 쓴다.
    """
    ALTER TABLE weights ADD COLUMN slot TEXT CHECK (slot IS NULL OR slot IN ('am', 'pm'));
    UPDATE weights SET slot = CASE WHEN substr(created_at, 11, 1) = 'T' AND CAST(substr(created_at, 12, 2) AS INTEGER) >= 12
                                   THEN 'pm' ELSE 'am' END;
    CREATE INDEX weights_date_slot ON weights(date, slot);
    """,
    # 16: 메일 상세 화면 + 번역 (F39, 사용자 결정 2026-12-13) — 추가만.
    #     본문 전체(글자만)는 따로 둔다: emails를 통째로 읽는 곳(브리핑)이 무거워지지 않게.
    #     subject_ko: 외국어 메일의 한국어 제목(분류 호출에서 받음). 한국어 메일은 NULL.
    """
    CREATE TABLE email_bodies (
        account     TEXT NOT NULL,
        id          TEXT NOT NULL,
        body        TEXT NOT NULL,
        truncated   INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (account, id)
    );
    ALTER TABLE emails ADD COLUMN subject_ko TEXT;
    """,
    # 17: 식사 양 단위 g/ml (사용자 요청 2026-12-14 — 액체류는 ml로 넣기). 추가만.
    #     grams는 그대로 계산 기준(1 ml ≈ 1 g, 습관 '체크 1번 양(g·ml)'과 같은 근사). unit은 화면 표시용.
    """
    ALTER TABLE meals ADD COLUMN unit TEXT NOT NULL DEFAULT 'g' CHECK (unit IN ('g', 'ml'));
    """,
    # 18: 마시는 음식 표시 (사용자 요청 2026-12-14 — 액체류는 알아서 ml). 추가만.
    #     liquid=1인 음식은 식사에 넣을 때 단위가 ml. 내장 음식은 이름으로(diet.is_liquid), 찾은 음식은 Claude 답·확인 화면으로 정한다.
    #     이미 넣은 그 음식들의 식사도 ml로 표시(양·영양값은 그대로).
    """
    ALTER TABLE foods ADD COLUMN liquid INTEGER NOT NULL DEFAULT 0 CHECK (liquid IN (0, 1));
    UPDATE foods SET liquid = 1 WHERE source = 'custom' AND source_id IN ('std:milk', 'std:black_coffee')
        OR name_ko IN ('우유', '아메리카노', '식혜');
    UPDATE meals SET unit = 'ml' WHERE food_id IN (SELECT id FROM foods WHERE liquid = 1);
    """,
    # 19: 밖에서 온 할 일의 출처 표시 (플러그인이 만든 할 일, 2026-12-14). 추가만.
    #     예: 'gh-issue:<repo>#<번호>'. 밖 항목 하나에 할 일 하나.
    """
    ALTER TABLE tasks ADD COLUMN ext_ref TEXT;
    CREATE UNIQUE INDEX tasks_ext_ref ON tasks(ext_ref) WHERE ext_ref IS NOT NULL;
    """,
    # 20: 습관 N일마다 반복 (사용자 요청 2026-12-15 — 베개 수건 2일에 1회). 추가만.
    #     every가 있으면 요일(days) 대신 start_on부터 every일 간격으로 하는 날.
    """
    ALTER TABLE habits ADD COLUMN every INTEGER CHECK (every IS NULL OR every BETWEEN 2 AND 60);
    ALTER TABLE habits ADD COLUMN start_on TEXT;
    """,
    # 21: 영양표 나트륨·칼륨 (사용자 요청 2026-12-15). 100 g(ml)당 mg, NULL = 모름. 추가만.
    #     내장 음식은 nutrition/food_minerals.csv에서 채우고, 개인 음식은 고치기 화면에서 넣는다.
    """
    ALTER TABLE foods ADD COLUMN sodium REAL CHECK (sodium IS NULL OR sodium >= 0);
    ALTER TABLE foods ADD COLUMN potassium REAL CHECK (potassium IS NULL OR potassium >= 0);
    """,
    # 22: 음식 1개 무게 (사용자 요청 2026-12-15 — 식사 양을 '개'로도 넣기). g(마시는 것은 ml), NULL = 모름. 추가만.
    #     모르면 1개 = 1인분(serving_g)으로 계산하고, '개'로 넣으며 1개 무게를 적으면 그 음식에 기억한다.
    #     식사 기록(meals)은 그대로 g·ml로 저장한다.
    """
    ALTER TABLE foods ADD COLUMN piece_g REAL CHECK (piece_g IS NULL OR (piece_g >= 1 AND piece_g <= 3000));
    """,
]


def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    """DB를 열고 최신 스키마까지 올린다. 여러 번 열어도 안전하다."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        migrate(conn)
    except Exception:
        conn.close()
        raise
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> int:
    current = schema_version(conn)
    for version, sql in enumerate(MIGRATIONS[current:], start=current + 1):
        # 한 버전은 통째로 적용되거나 통째로 안 된다
        try:
            conn.executescript(f"BEGIN; {sql} PRAGMA user_version = {version}; COMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.rollback()
            raise
    return schema_version(conn)


@contextmanager
def transaction(conn: sqlite3.Connection):
    with conn:
        yield conn


def get_state(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO state(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def search_records(conn: sqlite3.Connection, query: str, limit: int = 5) -> list[sqlite3.Row]:
    """기록 검색. 3글자 이상이면 trigram FTS로 먼저 찾고, 모자라면 띄어쓰기를 무시한 LIKE로 채운다
    ("주간회의"로 "주간 회의"도 찾음)."""
    q = query.strip()
    if not q:
        return []
    rows: list[sqlite3.Row] = []
    if len(q) >= 3:
        phrase = '"' + q.replace('"', '""') + '"'
        rows = conn.execute(
            "SELECT r.* FROM records_fts f JOIN records r ON r.id = f.rowid "
            "WHERE records_fts MATCH ? ORDER BY rank LIMIT ?",
            (phrase, limit),
        ).fetchall()
    if len(rows) < limit:
        seen = {r["id"] for r in rows}
        like = "%" + "".join(q.split()).replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        more = conn.execute(
            "SELECT * FROM records WHERE replace(title, ' ', '') LIKE ? ESCAPE '!' "
            "OR replace(body, ' ', '') LIKE ? ESCAPE '!' ORDER BY date DESC, id DESC LIMIT ?",
            (like, like, limit),
        ).fetchall()
        rows += [r for r in more if r["id"] not in seen][: limit - len(rows)]
    return rows
