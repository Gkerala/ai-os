"""평가 세트로 실제 분류 품질 확인 (실제 claude -p 호출). 기본 테스트(`tests/`)에는 포함되지 않는다.

    .venv\\Scripts\\python -m pytest evals -q -s
"""
import json
from pathlib import Path

from aios.brief.classify import classify

HERE = Path(__file__).parent


def test_reply_needed_recall_at_least_90():
    items = [json.loads(line) for line in (HERE / "emails.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    out = classify(items)
    assert out is not None, "분류 실패(스키마 불일치 2회)"
    pos = [e for e in items if e["label"] == "reply_needed"]
    hit = [e for e in pos if out[e["id"]]["label"] == "reply_needed"]
    agree = sum(out[e["id"]]["label"] == e["label"] for e in items)
    # 메일 6칸(PRD F35): 위쪽 두 칸(답장 필요·확인 필요)을 아래 칸으로 떨어뜨리지 않는지
    top2 = ("reply_needed", "action_needed")
    pos2 = [e for e in items if e["label"] in top2]
    hit2 = [e for e in pos2 if out[e["id"]]["label"] in top2]
    spam = [e for e in items if e["label"] == "spam_suspect"]
    report = {"recall_reply_needed": round(len(hit) / len(pos), 3), "recall_top2": round(len(hit2) / len(pos2), 3),
              "recall_spam": round(sum(out[e["id"]]["label"] == "spam_suspect" for e in spam) / max(len(spam), 1), 3),
              "accuracy": round(agree / len(items), 3),
              "missed": [e["id"] for e in pos if e not in hit],
              "disagree": {e["id"]: [e["label"], out[e["id"]]["label"], out[e["id"]]["reason"]]
                           for e in items if out[e["id"]]["label"] != e["label"]}}
    (HERE / "last_result.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    assert len(hit) / len(pos) >= 0.9
    assert len(hit2) / len(pos2) >= 0.9
