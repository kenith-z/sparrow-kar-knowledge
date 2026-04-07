from pathlib import Path
from typing import Iterable

from .constants import (
    BACKUP_DIR_NAME,
    CONFIG_DIR_NAME,
    LOGS_DIR_NAME,
    OUTPUTS_DIR_NAME,
    RAW_DIR_NAME,
    WIKI_DIR_NAME,
)


def make_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def init_workspace(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for name in [RAW_DIR_NAME, WIKI_DIR_NAME, OUTPUTS_DIR_NAME, LOGS_DIR_NAME, BACKUP_DIR_NAME, CONFIG_DIR_NAME]:
        make_dir(root / name)

    for folder in [RAW_DIR_NAME, WIKI_DIR_NAME, OUTPUTS_DIR_NAME, LOGS_DIR_NAME, BACKUP_DIR_NAME]:
        marker = root / folder / '.gitkeep'
        if not marker.exists():
            marker.write_text('# placeholder file to keep directory in version control\n', encoding='utf-8')


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def read_text(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def list_raw_files(root: Path, extensions: Iterable[str] = ('.md', '.txt')) -> list[Path]:
    raw_dir = root / RAW_DIR_NAME
    if not raw_dir.exists():
        return []
    return [p for p in raw_dir.rglob('*') if p.suffix.lower() in extensions and p.is_file()]
