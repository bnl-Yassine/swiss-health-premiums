"""Locate the project root (folder containing data/ and src/) whatever the working directory."""
from pathlib import Path


def _find_root(start: Path) -> Path:
    for folder in [start, *start.parents]:
        if (folder / "data").is_dir() and (folder / "src").is_dir():
            return folder
    return start


project_root = _find_root(Path.cwd().resolve())
