import json
import os
import shutil
from pathlib import Path
from datetime import datetime
import logging

from .constants import (
    BACKUP_DIR_NAME,
    INDEX_FILE,
    INDEX_JSON_FILE,
    KNOWLEDGE_BASE_FILE,
    LAST_UPDATE_FILE,
    WIKI_DIR_NAME,
)
from .file_ops import list_raw_files, read_text, write_text
from .llm_client import LLMClient


logger = logging.getLogger(__name__)


class LLMResponseParseError(ValueError):
    """LLM 返回的动作 JSON 无法解析。"""


class WikiBuilder:
    """Wiki 页面构建和更新"""
    
    def __init__(self, root: Path, llm_client: LLMClient) -> None:
        """初始化构建器并缓存当前 raw 目录下的素材列表。"""
        self.root = root
        self.llm_client = llm_client
        self.wiki_dir = root / WIKI_DIR_NAME
        self.raw_files = list_raw_files(root)

    def build_full(self, clean: bool = False, dry_run: bool = False) -> dict:
        """全量构建 wiki"""
        logger.info('开始全量构建 wiki%s...', '（dry-run）' if dry_run else '')

        backup_dir = self.root / BACKUP_DIR_NAME / datetime.now().strftime('%Y%m%d_%H%M%S')
        removable_pages = self._get_clean_target_pages()
        report = {
            'mode': 'build',
            'dry_run': dry_run,
            'clean_requested': clean,
            'would_backup': bool(clean and removable_pages),
            'backup_target': str(backup_dir) if clean and removable_pages else '',
            'would_remove_pages': [page.name for page in removable_pages] if clean else [],
            'raw_files': [file_path.name for file_path in self.raw_files],
            'actions': [],
            'index_pages': [],
            'timestamp_written': False,
            'repair_attempted': False,
            'repair_succeeded': False,
        }

        if not self.raw_files:
            logger.warning('raw/ 目录没有找到文件')
            return report
        
        # 读取所有原始文件
        raw_contents = {}
        for file_path in self.raw_files:
            try:
                content = read_text(file_path)
                raw_contents[file_path.name] = content[:5000]  # 限制大小以节省 token
            except Exception as e:
                logger.warning(f'读取 {file_path} 失败: {e}')
        
        # 读取知识库说明，作为聚类和页面生成的约束上下文。
        knowledge_base_path = self.root / KNOWLEDGE_BASE_FILE
        kb_content = read_text(knowledge_base_path) if knowledge_base_path.exists() else ''
        
        prompt = self._build_prompt_for_clustering(kb_content, raw_contents)
        try:
            response = self.llm_client.answer(prompt, max_tokens=8000)
            actions, parse_meta = self._parse_llm_response(response)
            index_data = {'pages': []}
            report['repair_attempted'] = parse_meta['repair_attempted']
            report['repair_succeeded'] = parse_meta['repair_succeeded']
            report['actions'] = self._apply_actions(actions, index_data, dry_run=dry_run)
            report['index_pages'] = [page['name'] for page in index_data['pages']]

            if not dry_run:
                # clean 模式下先备份，再删除旧页面，最后更新索引和时间戳。
                if clean and self.wiki_dir.exists():
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    for md_file in removable_pages:
                        shutil.copy(md_file, backup_dir)
                    logger.info(f'已备份现有 wiki 到 {backup_dir}')

                    for md_file in removable_pages:
                        md_file.unlink()
                self._update_index(index_data)
                last_update_file = self.root / LAST_UPDATE_FILE
                write_text(last_update_file, str(datetime.now().timestamp()))
                report['timestamp_written'] = True

            logger.info('全量构建%s完成', '预览' if dry_run else '')
            return report
        except Exception as e:
            logger.error(f'构建失败: {e}')
            raise

    def update_incremental(self, dry_run: bool = False) -> dict:
        """增量更新 wiki"""
        logger.info('开始增量更新 wiki%s...', '（dry-run）' if dry_run else '')
        
        # 获取上次更新时间
        last_update_file = self.root / LAST_UPDATE_FILE
        last_update_time = 0.0
        if last_update_file.exists():
            try:
                last_update_time = float(read_text(last_update_file).strip())
                logger.info(f'上次更新时间: {datetime.fromtimestamp(last_update_time)}')
            except (ValueError, OSError):
                last_update_time = 0.0
        else:
            logger.info('未找到上次更新时间戳文件，将处理所有文件')
        
        # 检测变化的文件
        changed_files = []
        for file_path in self.raw_files:
            if os.path.getmtime(file_path) > last_update_time:
                changed_files.append(file_path)
        
        report = {
            'mode': 'update',
            'dry_run': dry_run,
            'changed_files': [file_path.name for file_path in changed_files],
            'actions': [],
            'index_pages': [],
            'timestamp_written': False,
            'repair_attempted': False,
            'repair_succeeded': False,
        }

        if not changed_files:
            logger.info('没有检测到新的或修改的文件')
            return report

        logger.info(f'检测到 {len(changed_files)} 个变化的文件')
        
        # 读取变化文件的内容
        changed_contents = {}
        for file_path in changed_files:
            try:
                content = read_text(file_path)
                changed_contents[file_path.name] = content
            except Exception as e:
                logger.warning(f'读取文件 {file_path} 失败: {e}')
        
        if not changed_contents:
            logger.warning('没有成功读取到任何变化内容')
            return report
        
        # 调用 LLM 进行增量分析
        knowledge_base_path = self.root / KNOWLEDGE_BASE_FILE
        kb_content = read_text(knowledge_base_path) if knowledge_base_path.exists() else ''
        
        prompt = self._build_prompt_for_incremental_update(kb_content, changed_contents)
        try:
            response = self.llm_client.answer(prompt, max_tokens=8000)
            actions, parse_meta = self._parse_llm_response(response)
            index_data = self._load_existing_index()
            report['repair_attempted'] = parse_meta['repair_attempted']
            report['repair_succeeded'] = parse_meta['repair_succeeded']
            report['actions'] = self._apply_actions(actions, index_data, dry_run=dry_run)
            report['index_pages'] = [page['name'] for page in index_data['pages']]

            if not dry_run:
                self._update_index(index_data)
                write_text(last_update_file, str(datetime.now().timestamp()))
                report['timestamp_written'] = True

            logger.info('增量更新%s完成', '预览' if dry_run else '')
            return report
        except Exception as e:
            logger.error(f'增量更新失败: {e}')
            raise

    def _get_clean_target_pages(self) -> list[Path]:
        """返回 clean 模式下需要清理的 wiki 页面列表。"""
        if not self.wiki_dir.exists():
            return []
        return [
            md_file
            for md_file in self.wiki_dir.glob('*.md')
            if md_file.name != INDEX_FILE
        ]

    def _apply_actions(self, actions: list[dict], index_data: dict, dry_run: bool) -> list[dict]:
        """执行或预览 LLM 返回的页面动作，并同步更新索引数据。"""
        previews = []
        for action in actions:
            action_type = action.get('type', 'unknown')
            filename = self._normalize_action_filename(action.get('filename', ''))
            content = action.get('content', '')
            page_name = Path(filename).stem if filename else ''

            if action_type in {'create_page', 'update_page'} and filename:
                # 每次动作都重新提取摘要和关键词，保证 INDEX.json 与页面正文一致。
                summary = self._extract_summary(content)
                keywords = self._extract_keywords(content)
                self._upsert_index_page(index_data, page_name, summary, keywords)
                previews.append({
                    'type': action_type,
                    'filename': filename,
                    'summary': summary,
                })

                if not dry_run:
                    # dry-run 只返回预览，不真正落盘。
                    filepath = self.wiki_dir / filename
                    write_text(filepath, content)
                    logger.info(f'{"创建" if action_type == "create_page" else "更新"}页面: {page_name}')
            else:
                previews.append({
                    'type': action_type,
                    'filename': filename,
                    'summary': '',
                })

        return previews

    @staticmethod
    def _normalize_action_filename(filename: str) -> str:
        """把 LLM 返回的文件名统一规范为 `.md` 页面名。"""
        cleaned = Path((filename or '').strip()).name
        if not cleaned:
            return ''

        suffix = Path(cleaned).suffix.lower()
        if suffix == '.md':
            return cleaned
        if suffix:
            return f'{Path(cleaned).stem}.md'
        return f'{cleaned}.md'

    def _build_prompt_for_clustering(self, kb_content: str, raw_contents: dict) -> str:
        """构建用于聚类的 prompt"""
        raw_text = '\n\n'.join(
            f'【{name}】\n{content[:1000]}...' if len(content) > 1000 else f'【{name}】\n{content}'
            for name, content in raw_contents.items()
        )
        
        return f"""你是一个个人知识库的管理员。

当前知识库的规则和主题：
{kb_content}

任务：分析以下原始材料，将其组织成 wiki 页面。

原始材料：
{raw_text}

请生成 JSON 格式的操作列表：
{{
  "actions": [
    {{
      "type": "create_page",
      "filename": "概念名.md",
      "content": "# 概念名\\n\\n> 摘要内容\\n\\n## 核心内容\\n详细内容\\n\\n## 相关概念\\n- [[相关概念1]]\\n\\n## 来源\\n- [[{list(raw_contents.keys())[0] if raw_contents else 'unknown'}]]"
    }}
  ]
}}

要求：
1. 每个独立的概念或话题一个页面
2. 文件名简洁中文，并统一使用 .md 后缀
3. 第一段用 > 引用格式作为摘要
4. 用 [[链接]] 建立关联
5. 包含来源部分

只返回 JSON，不要其他文本。"""


    def _parse_llm_response(self, response: str) -> tuple[list[dict], dict]:
        """解析 LLM 返回的 JSON，必要时尝试修复。"""
        actions = self._try_parse_actions(response, log_errors=True)
        if actions is not None:
            return actions, {'repair_attempted': False, 'repair_succeeded': False}

        repaired_response = self._repair_llm_response(response)
        if repaired_response:
            repaired_actions = self._try_parse_actions(repaired_response, log_errors=True)
            if repaired_actions is not None:
                logger.info('LLM 返回的动作 JSON 已自动修复')
                return repaired_actions, {'repair_attempted': True, 'repair_succeeded': True}

        raise LLMResponseParseError('LLM 返回的动作 JSON 无法解析，已终止本次写入，未更新时间戳。')

    def _try_parse_actions(self, response: str, log_errors: bool) -> list[dict] | None:
        """尝试从 LLM 响应中解析 actions 数组。"""
        cleaned_response = self._strip_markdown_fence(response)
        start_idx = cleaned_response.find('{')
        end_idx = cleaned_response.rfind('}')

        if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
            if log_errors:
                logger.error(f'未找到有效的 JSON 结构: {cleaned_response[:200]}...')
            return None

        # 仅截取最外层 JSON，兼容模型前后夹带说明文字的场景。
        json_str = cleaned_response[start_idx:end_idx + 1]
        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            if log_errors:
                logger.error(f'解析 LLM 返回失败: {e}')
                logger.error(f'原始响应: {cleaned_response[:500]}...')
            return None

        actions = data.get('actions', [])
        if not isinstance(actions, list):
            if log_errors:
                logger.error('LLM 返回的 JSON 缺少合法 actions 数组')
            return None
        return actions

    @staticmethod
    def _strip_markdown_fence(response: str) -> str:
        """去掉模型响应外层的 Markdown 代码块包装。"""
        cleaned = (response or '').strip()
        if cleaned.startswith('```'):
            parts = cleaned.split('```')
            if len(parts) >= 3:
                cleaned = parts[1]
                if cleaned.startswith('json'):
                    cleaned = cleaned[4:]
                cleaned = cleaned.strip()
        return cleaned

    def _repair_llm_response(self, response: str) -> str | None:
        """在动作 JSON 解析失败时，尝试让 LLM 进行一次结构修复。"""
        if not response or not response.strip():
            return None

        logger.warning('LLM 返回 JSON 解析失败，尝试自动修复...')
        # 修复 prompt 只关心把结构拉回合法 JSON，不负责改变语义。
        repair_prompt = f"""你是一个 JSON 修复器。下面是一段知识库操作 JSON，但它可能包含未转义的反斜杠、缺失的引号、截断的代码块或其他格式错误。

请在尽量不改变原始语义的前提下，将它修复为合法 JSON，并保持结构为：
{{
  "actions": [
    {{
      "type": "create_page 或 update_page",
      "filename": "页面名.md",
      "content": "完整 Markdown 内容"
    }}
  ]
}}

只返回修复后的 JSON，不要解释。

原始响应：
{response}
"""

        try:
            return self.llm_client.answer(repair_prompt, max_tokens=8000)
        except Exception as e:
            logger.error(f'自动修复 LLM 返回内容失败: {e}')
            return None

    def _load_existing_index(self) -> dict:
        """加载现有的索引数据"""
        index_json_path = self.wiki_dir / INDEX_JSON_FILE
        if index_json_path.exists():
            try:
                return json.loads(read_text(index_json_path))
            except (json.JSONDecodeError, OSError):
                pass
        return {'pages': []}

    def _build_prompt_for_incremental_update(self, kb_content: str, changed_contents: dict) -> str:
        """构建用于增量更新的 prompt"""
        changed_text = '\n\n'.join(
            f'【{name}】\n{content[:2000]}...' for name, content in changed_contents.items()
        )
        
        return f"""你是一个知识库管理员，需要对新增或修改的素材进行增量分析和更新。

知识库配置：
{kb_content}

新增/修改的素材内容：
{changed_text}

现有 wiki 页面列表：
{self._get_existing_pages_summary()}

请分析这些新增内容，判断需要执行的操作：

操作类型：
1. create_page: 创建全新概念的页面
2. update_page: 更新现有页面的内容

返回格式：
{{
  "actions": [
    {{
      "type": "create_page",
      "filename": "概念名.md",
      "content": "# 概念名\\n\\n> 摘要内容\\n\\n## 核心内容\\n详细内容\\n\\n## 相关概念\\n- [[相关概念1]]\\n\\n## 来源\\n- [[来源文件名]]"
    }},
    {{
      "type": "update_page", 
      "filename": "现有页面名.md",
      "content": "更新后的完整内容"
    }}
  ]
}}

要求：
1. 只处理真正新增的概念，避免重复创建
2. 对于现有概念的补充，使用 update_page
3. 文件名使用简洁中文
4. 保持与其他页面的 [[链接]] 格式一致

只返回 JSON，不要其他文本。"""

    def _get_existing_pages_summary(self) -> str:
        """获取现有页面的摘要"""
        index_data = self._load_existing_index()
        summaries = []
        for page in index_data.get('pages', []):
            summaries.append(f"- {page['name']}: {page['summary'][:100]}...")
        return '\n'.join(summaries) if summaries else '暂无现有页面'

    def _extract_summary(self, content: str) -> str:
        """从内容中提取摘要"""
        lines = content.split('\n')
        for line in lines:
            if line.startswith('>'):
                return line[1:].strip()
        
        # 如果没有找到摘要行，返回第一段
        paragraphs = content.split('\n\n')
        for para in paragraphs:
            if para.strip() and not para.startswith('#'):
                return para[:200].strip()
        
        return ''

    def _extract_keywords(self, content: str) -> list[str]:
        """从内容中提取关键词"""
        # 简单实现：可以调用 LLM 进行更智能的提取
        keywords = []
        # 查找 [[链接]] 中的关键词
        import re
        links = re.findall(r'\[\[([^\]]+)\]\]', content)
        keywords.extend(links[:5])
        
        # 查找标题
        titles = re.findall(r'^## (.+)$', content, re.MULTILINE)
        keywords.extend(titles[:5])
        
        return keywords[:5]

    def _upsert_index_page(self, index_data: dict, page_name: str, summary: str, keywords: list[str]) -> None:
        """按页面名更新或插入索引，避免重复记录。"""
        pages = index_data.setdefault('pages', [])
        for page in pages:
            if page.get('name') == page_name:
                page['summary'] = summary
                page['keywords'] = keywords
                return

        pages.append({
            'name': page_name,
            'summary': summary,
            'keywords': keywords,
        })

    def _update_index(self, index_data: dict) -> None:
        """更新 INDEX.md 和 INDEX.json"""
        deduplicated_pages: list[dict] = []
        seen_pages: set[str] = set()
        for page in index_data.get('pages', []):
            page_name = page.get('name')
            if not page_name or page_name in seen_pages:
                continue
            deduplicated_pages.append(page)
            seen_pages.add(page_name)

        index_data = {'pages': deduplicated_pages}
        # 更新 INDEX.json
        index_json_path = self.wiki_dir / INDEX_JSON_FILE
        write_text(index_json_path, json.dumps(index_data, ensure_ascii=False, indent=2))
        
        # 更新 INDEX.md
        index_md_lines = ['# 知识库目录\n']
        for page in index_data['pages']:
            page_name = page['name']
            summary = page['summary']
            index_md_lines.append(f"- **[[{page_name}]]**: {summary}\n")
        
        index_md_path = self.wiki_dir / INDEX_FILE
        write_text(index_md_path, '\n'.join(index_md_lines))
