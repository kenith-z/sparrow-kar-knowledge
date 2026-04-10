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
    """确保目录存在，不存在时递归创建。"""
    path.mkdir(parents=True, exist_ok=True)


def init_workspace(root: Path) -> None:
    """初始化知识库目录骨架和占位文件。"""
    # 先补齐运行知识库所需的基础目录。
    root.mkdir(parents=True, exist_ok=True)
    for name in [RAW_DIR_NAME, WIKI_DIR_NAME, OUTPUTS_DIR_NAME, LOGS_DIR_NAME, BACKUP_DIR_NAME, CONFIG_DIR_NAME]:
        make_dir(root / name)

    # 再为需要纳入版本控制的空目录写入 .gitkeep。
    for folder in [RAW_DIR_NAME, WIKI_DIR_NAME, OUTPUTS_DIR_NAME, LOGS_DIR_NAME, BACKUP_DIR_NAME]:
        marker = root / folder / '.gitkeep'
        if not marker.exists():
            marker.write_text('# placeholder file to keep directory in version control\n', encoding='utf-8')


def write_text(path: Path, text: str) -> None:
    """以 UTF-8 编码写入文本文件，并自动创建父目录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def read_text(path: Path) -> str:
    """以 UTF-8 编码读取文本文件。"""
    return path.read_text(encoding='utf-8')


def list_raw_files(root: Path, extensions: Iterable[str] = ('.md', '.txt')) -> list[Path]:
    """递归列出 raw/ 下指定扩展名的素材文件。"""
    raw_dir = root / RAW_DIR_NAME
    if not raw_dir.exists():
        return []
    # 统一在 raw/ 下递归扫描，避免调用方重复处理路径细节。
    return [p for p in raw_dir.rglob('*') if p.suffix.lower() in extensions and p.is_file()]
