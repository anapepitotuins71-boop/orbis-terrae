#!/usr/bin/env python3
"""Build the zip of the full skill that claude.ai accepts (Customize > Skills > Upload a skill).

claude.ai refuses a skill with more than 200 files ("Zip contains too many files (maximum 200)"), with a zip inside ("Zip cannot
contain nested zip files"; an .npz is a zip) or over 30 MB uncompressed. So this build, compared with skills/orbis-terrae:
  - leaves out tests/, regions/_template/ and caches;
  - joins the JSON files of all region packs in regions/packs.json (scripts/regions.py reads both forms);
  - gzips the world grids of data/geoprior (scripts/_grids.py reads both forms).
Everything else is copied as it is. The folder and the `name` of SKILL.md must match; to replace a skill already uploaded, pass its name.

Only the standard library and numpy. Usage: uv run --with numpy tools/build_claude_skill.py [--name geo-sleuth] [--out dist/claude-skill]
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "orbis-terrae"
MAX_FILES, MAX_BYTES, MAX_NAME, MAX_DESCRIPTION = 200, 30_000_000, 64, 1024
SKIP_PARTS = {"__pycache__", ".geo-cache", "tests", "_template"}


def grid_gz(path: Path) -> bytes:
    """The same arrays, stored without their own compression and gzipped as a whole."""
    buf = io.BytesIO()
    with np.load(path) as z:
        np.savez(buf, **{k: z[k] for k in z.files})
    return gzip.compress(buf.getvalue(), 9, mtime=0)


def collect(name: str) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    packs: dict[str, dict] = {}
    for f in sorted(SKILL.rglob("*")):
        rel = f.relative_to(SKILL)
        if not f.is_file() or SKIP_PARTS & set(rel.parts) or f.suffix == ".pyc":
            continue
        if rel.parts[0] == "regions" and len(rel.parts) > 2 and f.suffix == ".json":
            packs.setdefault(rel.parts[1], {})["/".join(rel.parts[2:])] = json.loads(f.read_text(encoding="utf-8"))
        elif f.suffix == ".npz":
            files[rel.as_posix() + ".gz"] = grid_gz(f)
        else:
            files[rel.as_posix()] = f.read_bytes()
    files["regions/packs.json"] = json.dumps(packs, ensure_ascii=False, separators=(",", ":")).encode()
    text, n = re.subn(r'\A(---\nname: )"?[a-z0-9-]+"?\n', rf'\g<1>"{name}"\n', files["SKILL.md"].decode())
    if n != 1:
        sys.exit("SKILL.md must start with its frontmatter, `name` first.")
    files["SKILL.md"] = text.encode()
    files["LICENSE"] = (ROOT / "LICENSE").read_bytes()
    return files


def problems(name: str, files: dict[str, bytes]) -> list[str]:
    """What claude.ai would refuse. Folders are counted too: some reports say they use up the same limit."""
    out = []
    folders = {p.as_posix() for f in files for p in Path(name, f).parents if p.as_posix() != "."}
    if len(files) + len(folders) > MAX_FILES:
        out.append(f"{len(files)} files and {len(folders)} folders (limit {MAX_FILES})")
    total = sum(map(len, files.values()))
    if total > MAX_BYTES:
        out.append(f"{total} bytes uncompressed (limit {MAX_BYTES})")
    out += [f"{f} is a zip" for f, b in files.items() if zipfile.is_zipfile(io.BytesIO(b))]
    if len(name) > MAX_NAME or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) or re.search("claude|anthropic", name):
        out.append(f"name '{name}' is not allowed")
    m = re.search(r"^description: (.*)$", files["SKILL.md"].decode().split("---\n", 2)[1], re.M)
    if not m or not 0 < len(m[1]) <= MAX_DESCRIPTION or re.search("[<>]", m[1]):
        out.append(f"the description must have 1 to {MAX_DESCRIPTION} characters on one line and no < or >")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", default="orbis-terrae", help="skill name and folder inside the zip")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "claude-skill")
    args = ap.parse_args()
    files = collect(args.name)
    bad = problems(args.name, files)
    if bad:
        sys.exit("claude.ai would refuse this skill: " + "; ".join(bad))
    args.out.mkdir(parents=True, exist_ok=True)
    z = args.out / f"{args.name}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, data in sorted(files.items()):
            zf.writestr(f"{args.name}/{rel}", data)
    print(f"{z}: {len(files)} files, {sum(map(len, files.values())) / 1e6:.1f} MB ({z.stat().st_size / 1e6:.1f} MB zipped)")


if __name__ == "__main__":
    main()
