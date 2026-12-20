#!/usr/bin/env python3
"""Create a clean copy-pasteable .zip of the project without git, license, or user_data."""
import argparse
import datetime as dt
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXCLUDE_DIRS = {
    ".git", "user_data", "bin", "dist", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".venv", "venv", "node_modules",
}
EXCLUDE_FILES = {
    ".gitignore", ".gitattributes", ".DS_Store", "Thumbs.db",
}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".zip", ".part", ".tmp"}


def should_skip(rel_path):
    parts = rel_path.parts
    if any(p in EXCLUDE_DIRS for p in parts[:-1]):
        return True
    name = parts[-1]
    low = name.lower()
    if name in EXCLUDE_FILES or name in EXCLUDE_DIRS:
        return True
    if low.startswith("license"):
        return True
    if rel_path.suffix.lower() in EXCLUDE_SUFFIXES:
        return True
    return False


def build_zip(out_path=None):
    dist_dir = ROOT / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    if out_path is None:
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = dist_dir / f"ai-va-{stamp}.zip"
    else:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

    count = 0
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in sorted(ROOT.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(ROOT)
            if should_skip(rel):
                continue
            zf.write(item, arcname=str(rel))
            count += 1
    return out_path, count


def main():
    ap = argparse.ArgumentParser(description="Package ai-va into a clean .zip")
    ap.add_argument("--out", help="Output zip path")
    args = ap.parse_args()
    out, count = build_zip(args.out)
    print(f"Created {out} ({count} files, {out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
