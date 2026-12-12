"""Everything the assistant is told, as editable files in ``frontdesk/prompts/``.

An edit takes effect on the next message; no restart needed.
"""

from functools import lru_cache
from pathlib import Path

FOLDER = Path(__file__).with_name("prompts")


@lru_cache(maxsize=16)
def _read(path: Path, modified: int) -> str:
    return path.read_text(encoding="utf-8").strip()


def read(name: str) -> str:
    path = FOLDER / name
    return _read(path, path.stat().st_mtime_ns)
