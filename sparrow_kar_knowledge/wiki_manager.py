from pathlib import Path

from .constants import DEFAULT_TOPICS, INDEX_FILE, KNOWLEDGE_BASE_FILE, WIKI_DIR_NAME
from .file_ops import write_text


def knowledge_base_template(title: str, description: str, topics: list[str]) -> str:
    topic_lines = '\n'.join(f'- {topic}' for topic in topics)
    return f'''# {title}

## 知识库说明

{description}

## 目录结构

- `raw/`: 原始素材，一切 LLM 只读。
- `wiki/`: AI 管理的知识网络，所有页面由系统生成或更新。
- `outputs/`: 问答与摘要结果，由系统保存。

## 工作规则

1. `raw/` 仅存放原始材料，比如 `.md`, `.txt`。
2. `wiki/` 中每个主题一个 `.md` 文件，第一段为摘要。
3. 页面间使用 `[[链接]]` 建立关联。
4. `wiki/INDEX.md` 维护全量目录。
5. 用户只需采集素材和提问，其他由系统自动整理。

## 关注子方向

{topic_lines}

## 使用指南

- 运行 `python kb.py init` 初始化项目。
- 将原始素材放入 `raw/` 后运行 `python kb.py build`。
- 通过 `python kb.py ask "你的问题"` 提问。
'''


def index_template() -> str:
    return '# 知识库目录\n\n- 这是一个自动生成的索引文件。\n\n请在 `kb.py` 中运行 `build` 或 `update` 后刷新。\n'


def initialize_knowledge_base(root: Path, title: str, description: str, topics: list[str]) -> None:
    root = root.resolve()
    knowledge_base_path = root / KNOWLEDGE_BASE_FILE
    index_path = root / WIKI_DIR_NAME / INDEX_FILE
    write_text(knowledge_base_path, knowledge_base_template(title, description, topics or DEFAULT_TOPICS))
    write_text(index_path, index_template())
