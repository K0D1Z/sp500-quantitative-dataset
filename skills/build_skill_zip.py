"""
Build and validate the ready-to-upload Agensi.io skill ZIP archive.

Ensures SKILL.md is placed at the root of the ZIP archive, validates YAML
frontmatter (`name` and `description`), excludes cache/OS artifacts, and
verifies total size stays well under Agensi's 50 MB limit.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / "skills" / "sp500-pit-snapshot"
DEFAULT_OUTPUT_ZIP = REPO_ROOT / "dist" / "sp500-pit-snapshot.zip"
MAX_ZIP_BYTES = 50 * 1024 * 1024

IGNORED_NAMES = {".DS_Store", "__pycache__", ".pytest_cache"}
IGNORED_SUFFIXES = {".pyc", ".pyo"}
ALLOWED_TOP_LEVEL = {"SKILL.md", "LICENSE.md", "scripts", "references", "data"}


def validate_frontmatter(skill_md_path: Path) -> dict[str, str]:
    """Validate that SKILL.md begins with YAML frontmatter containing name and description."""
    text = skill_md_path.read_text(encoding="utf-8")
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, flags=re.DOTALL)
    if not match:
        raise ValueError(
            f"{skill_md_path} is missing YAML frontmatter delimited by '---'."
        )

    frontmatter_block = match.group(1)
    fields: dict[str, str] = {}
    for line in frontmatter_block.splitlines():
        if ":" in line and not line.startswith(" "):
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()

    for required in ("name", "description"):
        if not fields.get(required):
            raise ValueError(
                f"{skill_md_path} frontmatter is missing required field '{required}'."
            )
    return fields


def build_skill_zip(
    skill_dir: Path = SKILL_DIR, output_zip: Path = DEFAULT_OUTPUT_ZIP
) -> Path:
    """Package skill_dir into a flat-rooted ZIP file (SKILL.md at archive root)."""
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.exists():
        raise FileNotFoundError(f"SKILL.md not found at {skill_md}")

    validate_frontmatter(skill_md)

    output_zip.parent.mkdir(parents=True, exist_ok=True)
    included_files: list[Path] = []
    for path in sorted(skill_dir.rglob("*")):
        if path.is_dir():
            continue
        rel_parts = path.relative_to(skill_dir).parts
        if not rel_parts or rel_parts[0] not in ALLOWED_TOP_LEVEL:
            continue
        if any(part in IGNORED_NAMES for part in rel_parts):
            continue
        if path.suffix in IGNORED_SUFFIXES:
            continue
        included_files.append(path)

    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in included_files:
            arcname = file_path.relative_to(skill_dir).as_posix()
            zf.write(file_path, arcname=arcname)

    size_bytes = output_zip.stat().st_size
    if size_bytes > MAX_ZIP_BYTES:
        raise ValueError(
            f"Archive size {size_bytes} bytes exceeds Agensi 50 MB limit ({MAX_ZIP_BYTES})."
        )

    return output_zip


if __name__ == "__main__":
    zip_path = build_skill_zip()
    size_kb = zip_path.stat().st_size / 1024
    print(f"Built {zip_path} ({size_kb:.1f} KB)")
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            print(f"  - {info.filename} ({info.file_size} bytes)")
