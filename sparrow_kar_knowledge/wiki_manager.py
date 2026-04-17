import json
from pathlib import Path
import re

from .constants import (
    DEFAULT_TOPICS,
    HEALTH_REPORT_JSON_FILE,
    HEALTH_REPORT_MD_FILE,
    INDEX_FILE,
    INDEX_JSON_FILE,
    KNOWLEDGE_BASE_FILE,
    LLM_CONFIG_EXAMPLE_FILE,
    WIKI_DIR_NAME,
)
from .file_ops import read_text, write_text


def knowledge_base_template(title: str, description: str, topics: list[str]) -> str:
    """生成 `config/KNOWLEDGE_BASE.md` 的默认模板内容。"""
    # 将关注主题格式化为 Markdown 列表，便于用户直接修改。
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


def llm_config_example_template() -> str:
    """生成 `config/llm_config.example.json` 示例内容。"""
    return '''{
  "openai": {
    "api_key": "sk-your-openai-key",
    "model": "gpt-5.4",
    "base_url": "https://api.openai.com/v1"
  },
  "anthropic": {
    "api_key": "sk-ant-your-anthropic-key",
    "model": "claude-opus-4.1"
  },
  "ollama": {
    "model": "llama3.1",
    "base_url": "http://localhost:11434"
  }
}
'''


def index_template() -> str:
    """生成 `wiki/INDEX.md` 的初始占位内容。"""
    return '# 知识库目录\n\n- 这是一个自动生成的索引文件。\n\n请在 `kb.py` 中运行 `build` 或 `update` 后刷新。\n'


def initialize_knowledge_base(root: Path, title: str, description: str, topics: list[str]) -> None:
    """初始化知识库说明书和初始索引文件。"""
    # 统一转成绝对路径，避免调用方用相对路径时写入位置不一致。
    root = root.resolve()
    knowledge_base_path = root / KNOWLEDGE_BASE_FILE
    llm_config_example_path = root / LLM_CONFIG_EXAMPLE_FILE
    index_path = root / WIKI_DIR_NAME / INDEX_FILE
    # 同时生成知识库说明和空索引，保证 init 后可直接 build。
    write_text(knowledge_base_path, knowledge_base_template(title, description, topics or DEFAULT_TOPICS))
    write_text(llm_config_example_path, llm_config_example_template())
    write_text(index_path, index_template())


EXCLUDED_WIKI_FILES = {
    INDEX_FILE,
    INDEX_JSON_FILE,
    HEALTH_REPORT_MD_FILE,
    HEALTH_REPORT_JSON_FILE,
    '.gitkeep',
}


def iter_managed_wiki_pages(root: Path) -> list[Path]:
    """返回需要参与索引和恢复的 wiki 页面。"""
    wiki_dir = root / WIKI_DIR_NAME
    if not wiki_dir.exists():
        return []
    return [
        page
        for page in sorted(wiki_dir.iterdir())
        if page.is_file() and page.suffix.lower() == '.md' and page.name not in EXCLUDED_WIKI_FILES
    ]


def extract_page_summary(content: str) -> str:
    """从 wiki 页面正文提取摘要。"""
    lines = [line.rstrip() for line in content.splitlines()]
    title_seen = False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if not title_seen and stripped.startswith('# '):
            title_seen = True
            continue
        if title_seen and stripped.startswith('>'):
            return stripped[1:].strip()
        if title_seen:
            return stripped[:200]
    return ''


def extract_page_keywords(content: str) -> list[str]:
    """从 wiki 页面中提取简易关键词。"""
    keywords: list[str] = []
    keywords.extend(re.findall(r'\[\[([^\]]+)\]\]', content)[:5])
    keywords.extend(re.findall(r'^## (.+)$', content, re.MULTILINE)[:5])

    deduplicated: list[str] = []
    seen: set[str] = set()
    for keyword in keywords:
        normalized = keyword.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduplicated.append(normalized)
    return deduplicated[:5]


def build_index_data_from_wiki(root: Path) -> dict:
    """根据当前 wiki 页面重建本地索引数据。"""
    pages = []
    for page in iter_managed_wiki_pages(root):
        content = read_text(page)
        pages.append({
            'name': page.stem,
            'summary': extract_page_summary(content),
            'keywords': extract_page_keywords(content),
        })
    return {'pages': pages}


def write_index_files(root: Path, index_data: dict) -> None:
    """把索引数据写入 `INDEX.md` 和 `INDEX.json`。"""
    deduplicated_pages: list[dict] = []
    seen_pages: set[str] = set()
    for page in index_data.get('pages', []):
        page_name = str(page.get('name', '')).strip()
        if not page_name or page_name in seen_pages:
            continue
        deduplicated_pages.append({
            'name': page_name,
            'summary': str(page.get('summary', '')).strip(),
            'keywords': list(page.get('keywords', [])),
        })
        seen_pages.add(page_name)

    normalized_index = {'pages': deduplicated_pages}
    wiki_dir = root / WIKI_DIR_NAME
    write_text(wiki_dir / INDEX_JSON_FILE, json.dumps(normalized_index, ensure_ascii=False, indent=2))

    index_md_lines = ['# 知识库目录\n']
    for page in normalized_index['pages']:
        index_md_lines.append(f"- **[[{page['name']}]]**: {page['summary']}\n")
    write_text(wiki_dir / INDEX_FILE, '\n'.join(index_md_lines))


def rebuild_index_from_wiki(root: Path) -> dict:
    """从现有 wiki 页面重建索引并落盘。"""
    index_data = build_index_data_from_wiki(root)
    write_index_files(root, index_data)
    return index_data


def remove_index_files(root: Path) -> None:
    """删除知识库索引文件，供全量重建或恢复前清理。"""
    wiki_dir = root / WIKI_DIR_NAME
    for filename in [INDEX_FILE, INDEX_JSON_FILE]:
        target = wiki_dir / filename
        if target.exists():
            target.unlink()
