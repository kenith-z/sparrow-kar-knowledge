import json
import os
import re
import shutil
from pathlib import Path
from datetime import datetime
import logging

from .constants import (
    BACKUP_DIR_NAME,
    HEALTH_REPORT_JSON_FILE,
    HEALTH_REPORT_MD_FILE,
    INDEX_FILE,
    INDEX_JSON_FILE,
    KNOWLEDGE_BASE_FILE,
    LAST_UPDATE_FILE,
    RAW_DIR_NAME,
    RAW_MANIFEST_FILE,
    WIKI_DIR_NAME,
)
from .file_ops import get_unique_subdirectory, list_raw_files, read_text, write_text
from .llm_client import LLMClient
from .wiki_manager import iter_managed_wiki_pages, remove_index_files, write_index_files


logger = logging.getLogger(__name__)


class LLMResponseParseError(ValueError):
    """LLM 返回的动作 JSON 无法解析。"""


class RawManifestDriftError(ValueError):
    """增量更新前检测到 raw 删除或重命名。"""


class WikiBuilder:
    """Wiki 页面构建和更新"""
    
    def __init__(self, root: Path, llm_client: LLMClient) -> None:
        """初始化构建器并缓存当前 raw 目录下的素材列表。"""
        self.root = root
        self.llm_client = llm_client
        self.raw_dir = root / RAW_DIR_NAME
        self.wiki_dir = root / WIKI_DIR_NAME
        self.raw_files = list_raw_files(root)

    def build_full(self, clean: bool = False, dry_run: bool = False) -> dict:
        """全量构建 wiki"""
        logger.info('开始全量构建 wiki%s...', '（dry-run）' if dry_run else '')

        existing_pages = self._get_existing_managed_pages()
        backup_candidates = self._get_backup_target_pages()
        backup_dir = get_unique_subdirectory(self.root / BACKUP_DIR_NAME)
        report = {
            'mode': 'build',
            'dry_run': dry_run,
            'clean_requested': clean,
            'would_backup': False,
            'backup_target': '',
            'would_remove_pages': [],
            'raw_files': [file_path.name for file_path in self.raw_files],
            'actions': [],
            'index_pages': [],
            'timestamp_written': False,
            'manifest_written': False,
            'repair_attempted': False,
            'repair_succeeded': False,
        }
        index_data = {'pages': []}
        actions: list[dict] = []
        desired_pages: set[str] = set()

        try:
            if self.raw_files:
                raw_contents = {}
                for file_path in self.raw_files:
                    try:
                        content = read_text(file_path)
                        raw_contents[file_path.name] = content[:5000]
                    except Exception as e:
                        logger.warning(f'读取 {file_path} 失败: {e}')

                knowledge_base_path = self.root / KNOWLEDGE_BASE_FILE
                kb_content = read_text(knowledge_base_path) if knowledge_base_path.exists() else ''
                prompt = self._build_prompt_for_clustering(kb_content, raw_contents)
                response = self.llm_client.answer(prompt, max_tokens=8000)
                actions, parse_meta = self._parse_llm_response(response)
                report['repair_attempted'] = parse_meta['repair_attempted']
                report['repair_succeeded'] = parse_meta['repair_succeeded']
                if not self._collect_target_page_names(actions):
                    raise LLMResponseParseError(
                        '全量构建未生成任何 wiki 页面动作，已终止本次写入，避免清空现有知识库。'
                    )
            else:
                logger.warning('raw/ 目录没有找到文件，将按空知识库写入索引并清理旧页面')

            desired_pages = self._collect_target_page_names(actions)
            removable_pages = (
                list(existing_pages.values())
                if clean
                else [path for name, path in existing_pages.items() if name not in desired_pages]
            )
            report['would_remove_pages'] = [page.name for page in removable_pages]
            report['would_backup'] = bool(backup_candidates and (actions or removable_pages or not self.raw_files))
            report['backup_target'] = str(backup_dir) if report['would_backup'] else ''

            report['actions'] = self._apply_actions(actions, index_data, dry_run=True)
            report['index_pages'] = [page['name'] for page in index_data['pages']]

            if not dry_run:
                if report['would_backup']:
                    self._backup_pages(backup_candidates, backup_dir)
                    logger.info(f'已备份现有 wiki 到 {backup_dir}')

                if clean:
                    self._remove_backup_target_pages(backup_candidates)
                else:
                    self._remove_pages(removable_pages)

                self._clear_stale_generated_files()
                self._apply_actions(actions, index_data, dry_run=False)
                self._update_index(index_data)
                self._write_raw_manifest()
                last_update_file = self.root / LAST_UPDATE_FILE
                write_text(last_update_file, str(datetime.now().timestamp()))
                report['timestamp_written'] = True
                report['manifest_written'] = True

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

        removed_raw_paths, added_raw_paths = self._detect_raw_manifest_drift()
        if removed_raw_paths:
            removed_preview = ', '.join(removed_raw_paths[:3])
            if len(removed_raw_paths) > 3:
                removed_preview = f'{removed_preview} 等'
            message = (
                '检测到 raw 中存在删除或重命名的文件，增量更新无法安全收敛：'
                f'{removed_preview}。请改用 `python kb.py build --clean`。'
            )
            logger.error(message)
            raise RawManifestDriftError(message)

        # 检测变化的文件
        changed_files = []
        for file_path in self.raw_files:
            if os.path.getmtime(file_path) > last_update_time:
                changed_files.append(file_path)

        if added_raw_paths:
            added_lookup = {self._raw_manifest_key(path): path for path in self.raw_files}
            for added_path in added_raw_paths:
                matched = added_lookup.get(added_path)
                if matched and matched not in changed_files:
                    changed_files.append(matched)

        report = {
            'mode': 'update',
            'dry_run': dry_run,
            'changed_files': [file_path.name for file_path in changed_files],
            'actions': [],
            'index_pages': [],
            'timestamp_written': False,
            'manifest_written': False,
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
            raw_actions, parse_meta = self._parse_llm_response(response)
            actions = self._resolve_incremental_actions(raw_actions, changed_files)
            if raw_actions and not actions:
                raise LLMResponseParseError('LLM 返回了增量动作，但全部因空内容或非法文件名被拒绝，已终止本次写入。')
            if actions and not self._collect_target_page_names(actions):
                raise LLMResponseParseError('LLM 返回了增量动作，但缺少合法的页面文件名或内容，已终止本次写入。')
            index_data = self._load_existing_index()
            report['repair_attempted'] = parse_meta['repair_attempted']
            report['repair_succeeded'] = parse_meta['repair_succeeded']
            report['actions'] = self._apply_actions(actions, index_data, dry_run=dry_run)
            report['index_pages'] = [page['name'] for page in index_data['pages']]

            if not dry_run:
                self._update_index(index_data)
                self._write_raw_manifest()
                write_text(last_update_file, str(datetime.now().timestamp()))
                report['timestamp_written'] = True
                report['manifest_written'] = True

            logger.info('增量更新%s完成', '预览' if dry_run else '')
            return report
        except Exception as e:
            logger.error(f'增量更新失败: {e}')
            raise

    def _get_backup_target_pages(self) -> list[Path]:
        """返回需要进入备份的 wiki 页面列表。"""
        if not self.wiki_dir.exists():
            return []
        return [
            md_file
            for md_file in self.wiki_dir.glob('*.md')
            if md_file.name != INDEX_FILE
        ]

    def _get_existing_managed_pages(self) -> dict[str, Path]:
        """返回当前受管理 wiki 页面映射。"""
        return {page.name: page for page in iter_managed_wiki_pages(self.root)}

    @staticmethod
    def _backup_pages(pages: list[Path], backup_dir: Path) -> None:
        """把旧页面备份到指定目录。"""
        if not pages:
            return
        backup_dir.mkdir(parents=True, exist_ok=True)
        for page in pages:
            shutil.copy(page, backup_dir / page.name)

    @staticmethod
    def _remove_pages(pages: list[Path]) -> None:
        """删除指定页面。"""
        for page in pages:
            if page.exists():
                page.unlink()

    def _remove_backup_target_pages(self, pages: list[Path]) -> None:
        """删除需要随全量重建清理的旧 wiki 文件。"""
        self._remove_pages(pages)
        remove_index_files(self.root)

    def _clear_stale_generated_files(self) -> None:
        """清理重建后不再可信的生成文件。"""
        for filename in [HEALTH_REPORT_MD_FILE, HEALTH_REPORT_JSON_FILE]:
            target = self.wiki_dir / filename
            if target.exists():
                target.unlink()

    def _apply_actions(self, actions: list[dict], index_data: dict, dry_run: bool) -> list[dict]:
        """执行或预览 LLM 返回的页面动作，并同步更新索引数据。"""
        previews = []
        for action in actions:
            action_type = action.get('type', 'unknown')
            filename = self._normalize_action_filename(action.get('filename', ''))
            content = str(action.get('content', '') or '')
            page_name = Path(filename).stem if filename else ''

            if action_type in {'create_page', 'update_page'} and filename and content.strip():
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

    def _collect_target_page_names(self, actions: list[dict]) -> set[str]:
        """收集本轮动作将产生的目标页面名。"""
        names: set[str] = set()
        for action in actions:
            action_type = action.get('type', 'unknown')
            if action_type not in {'create_page', 'update_page'}:
                continue
            filename = self._normalize_action_filename(action.get('filename', ''))
            if filename:
                names.add(filename)
        return names

    @staticmethod
    def _normalize_action_filename(filename: str) -> str:
        """把 LLM 返回的文件名统一规范为 `.md` 页面名。"""
        raw_value = str(filename or '').strip().strip('`')
        cleaned = Path(raw_value).name.strip().rstrip(' .')
        cleaned = re.sub(r'[\\/:*?"<>|]+', '_', cleaned)
        if not cleaned:
            return ''
        if cleaned in {'.', '..'}:
            return ''

        suffix = Path(cleaned).suffix.lower()
        if suffix == '.md':
            if not Path(cleaned).stem.strip():
                return ''
            return cleaned
        if suffix:
            stem = Path(cleaned).stem.strip().rstrip(' .')
            return f'{stem}.md' if stem else ''
        return f'{cleaned}.md'

    def _resolve_incremental_actions(self, actions: list[dict], changed_files: list[Path]) -> list[dict]:
        """把增量动作对齐到现有 wiki 页面，尽量避免误建新页。"""
        if not actions:
            return []

        existing_pages = self._get_existing_managed_pages()
        existing_by_key = {
            self._normalize_page_key(path.stem): path.name
            for path in existing_pages.values()
        }
        raw_page_map = self._map_existing_pages_by_raw()
        changed_raw_keys = {
            self._normalize_raw_reference(path.name)
            for path in changed_files
        }
        changed_raw_keys.update({
            self._normalize_raw_reference(path.stem)
            for path in changed_files
        })

        resolved_actions: list[dict] = []
        for action in actions:
            content = str(action.get('content', '') or '')
            if not content.strip():
                logger.warning('跳过空内容的增量动作: %s', action)
                continue

            normalized_filename = self._normalize_action_filename(action.get('filename', ''))
            title = self._extract_title_from_content(content)
            candidate_keys = []
            if normalized_filename:
                candidate_keys.append(self._normalize_page_key(Path(normalized_filename).stem))
            if title:
                candidate_keys.append(self._normalize_page_key(title))

            target_filename = ''
            for candidate_key in candidate_keys:
                matched = existing_by_key.get(candidate_key)
                if matched:
                    target_filename = matched
                    break

            if not target_filename:
                related_raw_keys = self._extract_raw_keys_from_content(content) & changed_raw_keys
                related_pages = {
                    page_name
                    for raw_key in related_raw_keys
                    for page_name in raw_page_map.get(raw_key, set())
                }
                if len(related_pages) == 1:
                    target_filename = next(iter(related_pages))

            if target_filename:
                resolved_actions.append({
                    'type': 'update_page',
                    'filename': target_filename,
                    'content': content,
                })
                continue

            if not normalized_filename:
                fallback_title = self._normalize_action_filename(title)
                normalized_filename = fallback_title
            if not normalized_filename:
                logger.warning('跳过缺少合法文件名的增量动作: %s', action)
                continue

            resolved_actions.append({
                'type': action.get('type', 'create_page'),
                'filename': normalized_filename,
                'content': content,
            })

        return resolved_actions

    @staticmethod
    def _normalize_page_key(name: str) -> str:
        """把页面标题或文件名归一化，便于匹配现有 wiki 页面。"""
        value = str(name or '').strip()
        if value.lower().endswith('.md'):
            value = value[:-3]
        return value.lower()

    @staticmethod
    def _normalize_raw_reference(name: str) -> str:
        """把 raw 链接统一为可比较的规范形式。"""
        value = Path(str(name or '').strip()).name.lower()
        if value.endswith('.md') or value.endswith('.txt'):
            return value
        return value

    def _map_existing_pages_by_raw(self) -> dict[str, set[str]]:
        """根据 wiki 页中的来源链接构建 raw -> page 的映射。"""
        mapping: dict[str, set[str]] = {}
        for page in iter_managed_wiki_pages(self.root):
            try:
                content = read_text(page)
            except OSError:
                continue
            for raw_key in self._extract_raw_keys_from_content(content):
                mapping.setdefault(raw_key, set()).add(page.name)
        return mapping

    def _extract_raw_keys_from_content(self, content: str) -> set[str]:
        """从页面内容中提取可能指向 raw 的链接键。"""
        raw_keys: set[str] = set()
        for link in re.findall(r'\[\[([^\]]+)\]\]', content or ''):
            normalized = self._normalize_raw_reference(link)
            if normalized:
                raw_keys.add(normalized)
            stem = Path(str(link).strip()).stem.lower()
            if stem:
                raw_keys.add(stem)
        return raw_keys

    @staticmethod
    def _extract_title_from_content(content: str) -> str:
        """从 Markdown 内容中提取一级标题，作为页面名候选。"""
        for line in (content or '').splitlines():
            stripped = line.strip()
            if stripped.startswith('# '):
                return stripped[2:].strip()
        return ''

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

    def _load_raw_manifest(self) -> dict:
        """读取上次成功同步的 raw 清单。"""
        manifest_path = self.root / RAW_MANIFEST_FILE
        if not manifest_path.exists():
            return {'files': []}
        try:
            data = json.loads(read_text(manifest_path))
        except (json.JSONDecodeError, OSError):
            return {'files': []}
        if not isinstance(data, dict) or not isinstance(data.get('files', []), list):
            return {'files': []}
        return data

    def _write_raw_manifest(self) -> None:
        """写入当前 raw 文件清单，供增量更新检测删除/重命名。"""
        manifest_path = self.root / RAW_MANIFEST_FILE
        files = []
        for raw_file in self.raw_files:
            try:
                files.append({
                    'path': self._raw_manifest_key(raw_file),
                    'mtime': raw_file.stat().st_mtime,
                })
            except OSError:
                continue
        write_text(
            manifest_path,
            json.dumps({'files': files}, ensure_ascii=False, indent=2),
        )

    def _detect_raw_manifest_drift(self) -> tuple[list[str], list[str]]:
        """比较当前 raw 集合与上次快照，识别删除/重命名。"""
        previous_manifest = self._load_raw_manifest()
        previous_paths = {
            str(item.get('path', '')).strip()
            for item in previous_manifest.get('files', [])
            if str(item.get('path', '')).strip()
        }
        if not previous_paths:
            return [], []

        current_paths = {self._raw_manifest_key(path) for path in self.raw_files}
        removed_paths = sorted(previous_paths - current_paths)
        added_paths = sorted(current_paths - previous_paths)
        return removed_paths, added_paths

    def _raw_manifest_key(self, raw_file: Path) -> str:
        """生成 raw 文件在 manifest 中的稳定相对路径键。"""
        return raw_file.relative_to(self.raw_dir).as_posix()

    def _build_prompt_for_incremental_update(self, kb_content: str, changed_contents: dict) -> str:
        """构建用于增量更新的 prompt"""
        changed_text = '\n\n'.join(
            f'【{name}】\n{content[:2000]}...' for name, content in changed_contents.items()
        )
        related_pages_text = self._get_related_existing_pages_summary(changed_contents.keys())
        
        return f"""你是一个知识库管理员，需要对新增或修改的素材进行增量分析和更新。

知识库配置：
{kb_content}

新增/修改的素材内容：
{changed_text}

现有 wiki 页面列表：
{self._get_existing_pages_summary()}

与本次 raw 素材直接相关的现有页面：
{related_pages_text}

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
2. 如果相关主题在现有页面中已经存在，必须优先使用 update_page，并直接复用已有页面文件名
3. 只有完全不存在对应页面时，才允许 create_page
4. 文件名使用简洁中文，且统一使用 .md 后缀
5. 保持与其他页面的 [[链接]] 格式一致

只返回 JSON，不要其他文本。"""

    def _get_existing_pages_summary(self) -> str:
        """获取现有页面的摘要"""
        index_data = self._load_existing_index()
        summaries = []
        for page in index_data.get('pages', []):
            summaries.append(f"- {page['name']}: {page['summary'][:100]}...")
        return '\n'.join(summaries) if summaries else '暂无现有页面'

    def _get_related_existing_pages_summary(self, changed_sources: object) -> str:
        """返回与当前 raw 变更直接相关的现有页面摘要。"""
        source_keys: set[str] = set()
        for source in changed_sources:
            source_keys.add(self._normalize_raw_reference(str(source)))
            source_keys.add(Path(str(source)).stem.lower())

        raw_page_map = self._map_existing_pages_by_raw()
        related_page_names = sorted({
            page_name
            for source_key in source_keys
            for page_name in raw_page_map.get(source_key, set())
        })
        if not related_page_names:
            return '暂无直接相关的现有页面'

        lines = []
        for page_name in related_page_names:
            page_path = self.wiki_dir / page_name
            try:
                content = read_text(page_path)
            except OSError:
                continue
            summary = self._extract_summary(content)
            lines.append(f"- {page_name}: {summary[:100]}")
        return '\n'.join(lines) if lines else '暂无直接相关的现有页面'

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
        write_index_files(self.root, index_data)
