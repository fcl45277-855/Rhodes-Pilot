"""Offline guide lookup. Run from any directory."""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description="查找黑流树海攻略条目")
parser.add_argument("terms", nargs="+")
args = parser.parse_args()
hits = []
for file in (ROOT / "knowledge").rglob("*.md"):
    for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
        folded = line.casefold()
        if all(term.casefold() in folded for term in args.terms):
            priority = 0 if "integrated" in file.parts else (2 if "sources" in file.parts else 1)
            pos = folded.find(args.terms[0].casefold())
            hits.append((priority, file.relative_to(ROOT).as_posix(), number, line[max(0,pos-55):pos+180]))
hits.sort()
for _, path, number, snippet in hits[:12]:
    print(f"{path}:{number}  {snippet}")
print(f"共 {len(hits)} 处匹配" if hits else "没有同时匹配全部词的条目，可换成一个关键词。")

