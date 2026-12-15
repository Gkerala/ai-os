# 메일 분류 평가 세트

`emails.jsonl` 13건 — 모두 **합성 메일**(실제 사람·회사 아님). 메일 6칸 분류 기준(`CLAUDE.md` 3절)의 예를 본떠 만들었다.
이름·주소·금액·링크는 `[이름]`·`[이메일]`·`[금액]`·`[링크]`처럼 자리 표시로 둔다.

| 라벨 | 건수 |
|---|---|
| reply_needed | 5 |
| action_needed | 3 |
| read_only | 2 |
| spam_suspect | 3 |

기준: `reply_needed` 재현율 ≥ 0.9, 위쪽 두 칸(reply_needed + action_needed) 재현율 ≥ 0.9.

실행 (실제 `claude -p`를 부름, 구독 사용량 소모):

```
.venv\Scripts\python -m pytest evals -q
```

내 받은 편지함으로 평가 세트를 늘리려면 개인 저장소(플러그인 쪽)에 두고, 이름·주소·금액·링크·인증번호를 꼭 익명화한다.
