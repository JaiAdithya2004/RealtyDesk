import sys
from pathlib import Path

from frontdesk.recommend.evaluate import evaluate, to_markdown

if __name__ == "__main__":
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    md = to_markdown(evaluate(seed))
    out = Path("eval/recommender_report.md")
    out.write_text(md, encoding="utf-8")
    print(md)
