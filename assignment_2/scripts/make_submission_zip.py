#!/usr/bin/env python3
"""Create Group_<N>_SourceCode_Assignment2.zip (source only - never keys or results).

    python3 scripts/make_submission_zip.py 7      ->  Group_7_SourceCode_Assignment2.zip
"""
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INCLUDE = ["README.md", "INSTRUCTIONS.md", "docker-compose.yml", ".dockerignore", ".gitignore",
           "common", "edge", "cloud", "scripts", "tests"]
EXCLUDE_PARTS = {"__pycache__", "secrets", "results", ".venv"}


def main():
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        sys.exit("usage: python3 scripts/make_submission_zip.py <group-number>")
    name = f"Group_{sys.argv[1]}_SourceCode_Assignment2"
    target = ROOT / f"{name}.zip"
    count = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in INCLUDE:
            path = ROOT / item
            files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
            for f in files:
                rel = f.relative_to(ROOT)
                if EXCLUDE_PARTS & set(rel.parts) or f.suffix in (".pyc", ".zip", ".pdf"):
                    continue
                zf.write(f, Path(name) / rel)
                count += 1
    print(f"wrote {target.name} ({count} files, no secrets, no results)")


if __name__ == "__main__":
    main()
