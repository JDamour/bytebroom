#!/usr/bin/env python3
"""Build bytebroom.skill (a zip with a top-level `bytebroom/` folder) for agents
that take a skill as an uploaded file.

  python tools/package.py                 # writes dist/bytebroom.skill
  python tools/package.py --out some.zip
"""
import argparse
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INCLUDE = ["SKILL.md", "LICENSE", "scripts", "references"]
SKIP_PARTS = {"__pycache__"}


def files():
    for name in INCLUDE:
        p = REPO / name
        if p.is_file():
            yield p
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and not SKIP_PARTS & set(f.parts) and f.suffix != ".pyc":
                    yield f


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(REPO / "dist" / "bytebroom.skill"))
    out = Path(ap.parse_args().out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files():
            z.write(f, "bytebroom/" + f.relative_to(REPO).as_posix())
    print("wrote %s" % out)


if __name__ == "__main__":
    main()
