# ai-os

메일·일정을 매일 한 화면 브리핑으로 정리하고, 할 일·습관·식단과 결정 기록을 한곳에 쌓는 **내 PC용 개인 생활 OS**.
서버는 내 PC에서만 돌고, 데이터(SQLite)도 내 PC에만 남는다. 내 기능은 코어를 고치지 않고 **플러그인**으로 더한다.

> A personal "life OS" that runs on your own PC: a daily mail/calendar brief, tasks, habits, diet log and a decision journal,
> with a FastAPI web UI (Korean) and Claude (`claude -p`) for mail classification. Extend it with plugins instead of forking.

<p align="center"><img src="docs/flowchart.svg" alt="브리핑 시각 → 메일·일정·프로젝트 수집 → 메일 분류(실패 시 축소 브리핑) → 라벨 저장 → 제목 번역 → 브리핑 생성 → 저장 → 개요 화면 확인" width="620"></p>

## 기능
| 묶음 | 화면 | 내용 |
|---|---|---|
| 일 | 오늘 `/` | 브리핑 한 문장, 지금 할 일, 놓친 일, 일정, 진행도 |
| | 메일 `/mail` | 6칸 분류(답장 필요 · 확인 필요 · 읽기만 · 광고·뉴스레터 · 자동 알림 · 스팸·의심), 외국어 메일 번역 |
| | 일정 `/calendar` | Google 캘린더 보기, 일정 추가·수정(직접 입력한 것만) |
| | 할 일 · 진행 `/tasks` `/progress` | 칸반(요청 → 진행 → 검토 → 완료), 세부 항목 진행도, 분야·태그 |
| | 프로젝트 `/projects` | 폴더 아래 `docs/dev-flow/STATE.md`에서 현재 단계·다음 할 일 읽기 (선택) |
| 생활 | 습관 · 식단 · 영양제 | 반복 체크, 식사·체중·권장 섭취량(내장 영양표), 사진으로 음식 추정 |
| 기록 | 보관함 · 물어보기 | 결정 기록을 쌓고, 질문하면 기록을 근거로 답 |
| 도구 | 시스템 모니터 · 설정 | 모듈 켜기/끄기, 폰(원격)에서 보일지 |

## 데이터가 머무는 곳
```mermaid
flowchart LR
    subgraph IN["내 PC 안에만"]
        H["건강 데이터<br/>식단 · 체중 · 프로필 · 습관"]
        T["토큰 secrets/ · 계정 config/"]
        M["메일 본문 · 일정 · 기록<br/>data/ai-os.db"]
    end
    subgraph OUT["밖으로 나가는 것 (claude -p만)"]
        O1["분류 · 요약용 메일 내용"]
        O2["음식 사진 한 장 (저장 안 함)"]
        O3["음식 이름 한 줄 (영양값 · 1개 무게)"]
    end
    M --> O1
```
- 메일은 **읽기만** 한다(`gmail.readonly`). 일정은 읽기 + 화면에서 직접 넣은 일정의 추가·수정(`calendar.events`)만.
- 웹 화면은 이 PC(`127.0.0.1`)와 [Tailscale](https://tailscale.com/) 사설망 기기만 들어올 수 있다. 그 밖은 403.
- `data/`, `secrets/`, `logs/`, `config/settings.json`, `config/accounts.json`은 git에 올라가지 않는다.

## 준비
필요한 것: Windows(작업 스케줄러 스크립트 기준, 웹은 다른 OS에서도 돔), Python 3.12+, [Claude Code](https://claude.com/claude-code)(`claude` 명령, 로그인된 상태), Google Cloud OAuth 클라이언트.

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy config\settings.example.json config\settings.json
copy config\accounts.example.json config\accounts.json
```

1. **Google OAuth** — Google Cloud 콘솔에서 프로젝트를 만들고 Gmail API·Calendar API를 켠 뒤, OAuth 클라이언트(데스크톱 앱)를 만들어
   JSON을 `secrets/google_client_secret.json`으로 저장한다. 동의 화면의 테스트 사용자에 내 계정을 넣는다.
2. **계정** — `config/accounts.json`에 계정마다 `role`(아무 이름)과 메일 주소를 적고, 계정마다 로그인한다.
   ```
   .venv\Scripts\python scripts\login.py --role personal
   .venv\Scripts\python scripts\login.py --check
   ```
   네이버 같은 IMAP 계정은 `"type": "imap"`으로 적고 앱 비밀번호를 `secrets/imap_password_<role>.txt`에 넣는다.
3. **실행**
   ```
   .venv\Scripts\python scripts\web.py          # http://127.0.0.1:8765
   .venv\Scripts\python scripts\run_brief.py    # 브리핑 한 번
   ```
4. **자동 실행 (Windows)** — 매일 브리핑과 로그인 시 웹 켜기를 작업 스케줄러에 등록한다.
   ```
   powershell -ExecutionPolicy Bypass -File scripts\setup_task.ps1
   powershell -ExecutionPolicy Bypass -File scripts\setup_web_task.ps1
   ```

## 설정 (`config/settings.json`)
| 키 | 기본값 | 뜻 |
|---|---|---|
| `brief_time` | `"08:00"` | 매일 브리핑 시각(24시간). 바꾸면 `setup_task.ps1` 다시 실행 |
| `projects_root` | `""` | 프로젝트 현황을 읽을 폴더. 복원 현황은 그 아래 `restore/<폴더>/docs/restore/`를 읽음. 비우면 둘 다 안 씀 |
| `web_remote` | `false` | `true`면 Tailscale 기기에서도 열림 |
| `web_port` | `8765` | 웹 포트 |
| `env` | `"prod"` | `"dev"`면 화면에 '개발' 표시, 작업 스케줄러 등록 거부 (개발용 사본 폴더에) |
| `task_areas` | 일 · 학업 · 생활 | 할 일 분야 `[{"key", "label", "color"}]`. 색: blue · red · purple · accent · yellow · green · muted. '기타'·'메일'은 늘 있음 |
| `plugins` / `plugin_paths` | `[]` | 플러그인 패키지 이름과 그 폴더 |

## 플러그인으로 내 기능 더하기
코어를 포크해 고치는 대신, 내 기능을 별도 패키지(개인 저장소 가능)로 만들어 설정에 적는다.

```json
{"plugins": ["my_aios"], "plugin_paths": ["C:/path/to/my-aios"]}
```

패키지는 `MODULES` 목록을 내고, 각 모듈은 필요한 것만 정의한다: 메뉴(`NAV`), 화면(`router`), 개요 카드(`cards`),
설정 항목(`PREF`), 템플릿 폴더(`TEMPLATES`), 주기 작업(`on_start`·`periodic`·`refresh`), 브리핑 수집(`collect`), 프로젝트 화면 칸(`project_sections`),
진행도 링크(`progress_links`). 전체 목록은 [`aios/plugins.py`](aios/plugins.py), 동작하는 예는 [`examples/hello_plugin`](examples/hello_plugin).

```
{"plugins": ["hello_aios"], "plugin_paths": ["examples/hello_plugin"]}
```

코어가 업데이트되면 `git pull`만 하면 된다. 플러그인은 그대로 둔다.

저장소 안 `plugins/` 폴더의 플러그인(건강 `plugins/health` · 시스템 모니터 `plugins/sysmon` · 프로젝트 `plugins/projects` ·
복원 현황 `plugins/restore` · 롤 솔랭 휴면 `plugins/lol`)은 설정 없이 늘 같이 읽힌다(`aios/plugins.py`의 `BUNDLED`). 화면 주소는 그대로다.
롤 휴면은 `/lol` 화면에서 계정과 Riot API 키를 넣어야 동작한다(키는 `secrets/riot_api_key.txt`에만 저장). 폴더를 지우면 그 기능이 사라진다.

## 테스트
```
.venv\Scripts\python -m pytest            # 단위 테스트 (외부 호출 없음)
.venv\Scripts\python -m pytest evals -q   # 메일 분류 평가 (실제 claude -p 호출, 합성 메일 13건)
```

## 라이선스
[MIT](LICENSE). 글꼴 Pretendard는 SIL OFL 1.1 ([`aios/web/static/fonts/LICENSE-Pretendard.txt`](aios/web/static/fonts/LICENSE-Pretendard.txt)).
내장 영양표는 USDA FoodData Central(FNDDS, 퍼블릭 도메인)과 식품의약품안전처 공공데이터를 정리한 값과 일반 표준값 근사다.
