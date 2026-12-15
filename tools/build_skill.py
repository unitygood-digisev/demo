"""Build the Claude Skill package: dist/sourcedraft-skill.zip

  python tools/build_skill.py

Layout inside the zip (top folder = skill name):
  sourcedraft/SKILL.md  references/  scripts/  sourcedraft/ (python package)  examples/q12_training/
"""

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_MODULES = {"web.py", "auth.py"}  # web server only; not usable in a chat sandbox


def files():
    for p in sorted((ROOT / "skill").rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            yield p, p.relative_to(ROOT / "skill")
    for p in sorted((ROOT / "sourcedraft").rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.name not in SKIP_MODULES:
            yield p, Path("sourcedraft") / p.relative_to(ROOT / "sourcedraft")
    for p in sorted((ROOT / "examples" / "q12_training").glob("*")):
        yield p, Path("examples") / "q12_training" / p.name


def build(out: Path = ROOT / "dist" / "sourcedraft-skill.zip") -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for src, rel in files():
            z.write(src, Path("sourcedraft") / rel)
    return out


if __name__ == "__main__":
    path = build()
    with zipfile.ZipFile(path) as z:
        print(f"{path}  {path.stat().st_size // 1024} KB  {len(z.namelist())} 個檔案")
