"""주간 점검. 숫자만 보여 주고, --save면 logs/weekly.md(git 제외)에 덧붙인다.

    .venv\\Scripts\\python scripts/weekly_check.py [--save] [--end YYYY-MM-DD]
"""
import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aios import ROOT, db, weekly  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--end", default=dt.date.today().isoformat())
    a = ap.parse_args()
    c = db.connect()
    md = weekly.to_markdown(weekly.report(c, ROOT / "logs", dt.date.fromisoformat(a.end)))
    c.close()
    sys.stdout.reconfigure(encoding="utf-8")
    print(md)
    if a.save:
        out = ROOT / "logs" / "weekly.md"
        with out.open("a", encoding="utf-8") as f:
            f.write("\n" + md)
        print(f"→ {out} 에 덧붙임")
