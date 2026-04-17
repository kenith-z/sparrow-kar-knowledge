from collections import defaultdict
from datetime import datetime
import json
import logging
import re
from pathlib import Path

from .constants import (
    HEALTH_REPORT_JSON_FILE,
    HEALTH_REPORT_MD_FILE,
    INDEX_FILE,
    INDEX_JSON_FILE,
    LAST_UPDATE_FILE,
    WIKI_DIR_NAME,
)
from .file_ops import list_raw_files, read_text, write_text
from .llm_client import LLMClient, LLMClientError
from .wiki_manager import rebuild_index_from_wiki


logger = logging.getLogger(__name__)


EXCLUDED_WIKI_FILES = {
    INDEX_FILE,
    INDEX_JSON_FILE,
    HEALTH_REPORT_MD_FILE,
    HEALTH_REPORT_JSON_FILE,
    '.gitkeep',
}

SUMMARY_PLACEHOLDER = '摘要：待补充。'


def get_pending_raw_update_files(root: Path) -> list[Path]:
    """返回自上次 build/update 之后新增或修改的 raw 素材。"""
    raw_files = sorted(list_raw_files(root))
    if not raw_files:
        return []

    last_update_file = root / LAST_UPDATE_FILE
    last_update_time = 0.0
    if last_update_file.exists():
        try:
            last_update_time = float(read_text(last_update_file).strip())
        except (OSError, ValueError):
            last_update_time = 0.0

    pending_files: list[Path] = []
    for raw_file in raw_files:
        try:
            if raw_file.stat().st_mtime > last_update_time:
                pending_files.append(raw_file)
        except OSError:
            continue
    return pending_files


class HealthChecker:
    """Wiki 健康检查。"""

    def __init__(self, root: Path, llm_client: LLMClient) -> None:
        """初始化健康检查器和运行期状态。"""
        self.root = root
        self.llm_client = llm_client
        self.wiki_dir = root / WIKI_DIR_NAME
        self.issues: list[dict] = []
        self.fixed_actions: list[dict] = []

    def run_checks(self, auto_fix: bool = False) -> dict:
        """运行所有健康检查。"""
        logger.info('开始 wiki 健康检查...')

        self.fixed_actions = []
        self._run_all_checks()

        if auto_fix and self.issues:
            self.fixed_actions = self._attempt_fixes()
            if self.fixed_actions:
                rebuild_index_from_wiki(self.root)
                logger.info('检测到自动修复操作，重新执行健康检查...')
                self._run_all_checks()

        return self._generate_report()

    def _run_all_checks(self) -> None:
        """按固定顺序执行全部健康检查项。"""
        self.issues = []
        self.check_broken_links()
        self.check_orphaned_pages()
        self.check_missing_summaries()
        self.check_duplicated_content()
        self.check_unreferenced_raw_files()
        self.check_pending_raw_updates()
        self.check_stale_pages()
        self.check_contradictions_with_llm()

    def _iter_wiki_pages(self) -> list[Path]:
        """返回所有需要参与检查的 wiki 页面。"""
        if not self.wiki_dir.exists():
            return []
        return [
            page
            for page in sorted(self.wiki_dir.iterdir())
            if page.is_file() and page.name not in EXCLUDED_WIKI_FILES and page.suffix.lower() == '.md'
        ]

    @staticmethod
    def _extract_links(content: str) -> list[str]:
        """提取页面中的 `[[链接]]` 目标。"""
        return re.findall(r'\[\[([^\]]+)\]\]', content)

    @staticmethod
    def _normalize_wiki_name(name: str) -> str:
        """把 wiki 页面名统一转换为可比较的规范形式。"""
        value = Path(name.strip()).name
        if value.lower().endswith('.md'):
            value = value[:-3]
        return value.lower()

    @staticmethod
    def _normalize_raw_name(name: str) -> str:
        """把 raw 文件名统一转换为可比较的规范形式。"""
        return Path(name.strip()).name.lower()

    @staticmethod
    def _strip_trailing_punctuation(name: str) -> str:
        """去掉链接末尾常见的中英文标点。"""
        return re.sub(r'[。！？!?,，、；;：:]+$', '', name.strip())

    def _get_wiki_lookup(self) -> dict[str, Path]:
        """构建规范页面名到 wiki 路径的映射。"""
        return {self._normalize_wiki_name(page.name): page for page in self._iter_wiki_pages()}

    def _get_raw_lookup(self) -> dict[str, Path]:
        """构建 raw 文件名与去后缀名两套索引映射。"""
        lookup: dict[str, Path] = {}
        for raw_file in list_raw_files(self.root):
            raw_name = raw_file.name
            lookup[self._normalize_raw_name(raw_name)] = raw_file
            lookup[self._normalize_wiki_name(raw_name)] = raw_file
        return lookup

    def _resolve_link(self, link: str, wiki_lookup: dict[str, Path], raw_lookup: dict[str, Path]) -> tuple[str, Path] | None:
        """把一个链接解析为 wiki 或 raw 的实际文件路径。"""
        wiki_path = wiki_lookup.get(self._normalize_wiki_name(link))
        if wiki_path is not None:
            return 'wiki', wiki_path

        raw_path = raw_lookup.get(self._normalize_raw_name(link))
        if raw_path is None:
            raw_path = raw_lookup.get(self._normalize_wiki_name(link))
        if raw_path is not None:
            return 'raw', raw_path

        return None

    @staticmethod
    def _extract_summary_text(content: str) -> str:
        """提取页面标题之后的标准摘要文本。"""
        lines = [line.rstrip() for line in content.splitlines()]
        title_seen = False
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            if not title_seen and stripped.startswith('# '):
                title_seen = True
                continue
            if title_seen:
                if stripped.startswith('>'):
                    return stripped[1:].strip()
                return ''
        return ''

    @staticmethod
    def _build_summary_from_content(content: str, max_chars: int = 80) -> str:
        """从正文推断一个可用于自动修复的摘要。"""
        lines = []
        for raw_line in content.splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            if stripped.startswith('>'):
                return stripped[1:].strip()[:max_chars]
            lines.append(stripped)

        # 退化为拼接首批正文行，作为摘要候选。
        summary = ' '.join(lines)
        return summary[:max_chars].strip() or SUMMARY_PLACEHOLDER

    def check_broken_links(self) -> None:
        """检查损坏的 [[链接]]。"""
        logger.info('检查链接完整性...')

        wiki_lookup = self._get_wiki_lookup()
        raw_lookup = self._get_raw_lookup()

        for page_file in self._iter_wiki_pages():
            try:
                content = read_text(page_file)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
                continue

            for link in self._extract_links(content):
                if self._resolve_link(link, wiki_lookup, raw_lookup) is not None:
                    continue
                self.issues.append({
                    'type': 'broken_link',
                    'page': page_file.name,
                    'detail': f'引用了不存在的页面或素材: [[{link}]]',
                    'severity': 'warning',
                })

    def check_orphaned_pages(self) -> None:
        """检查孤立页面。"""
        logger.info('检查孤立页面...')

        wiki_lookup = self._get_wiki_lookup()
        referenced_pages: set[str] = set()

        for page_file in self._iter_wiki_pages():
            page_name = self._normalize_wiki_name(page_file.name)
            try:
                content = read_text(page_file)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
                continue

            for link in self._extract_links(content):
                resolved = self._resolve_link(link, wiki_lookup, {})
                if resolved is None or resolved[0] != 'wiki':
                    continue
                target_name = self._normalize_wiki_name(resolved[1].name)
                if target_name != page_name:
                    referenced_pages.add(target_name)

        for page_name, page_path in wiki_lookup.items():
            if page_name not in referenced_pages:
                self.issues.append({
                    'type': 'orphaned_page',
                    'page': page_path.name,
                    'detail': '该页面没有被其他页面引用',
                    'severity': 'info',
                })

    def check_missing_summaries(self) -> None:
        """检查缺少摘要的页面。"""
        logger.info('检查页面摘要...')

        for page_file in self._iter_wiki_pages():
            try:
                content = read_text(page_file)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
                continue

            if self._extract_summary_text(content):
                continue

            self.issues.append({
                'type': 'missing_summary',
                'page': page_file.name,
                'detail': '页面缺少摘要（标题后首个非空段应使用 > 引用）',
                'severity': 'warning',
            })

    def check_duplicated_content(self) -> None:
        """检查重复内容。"""
        logger.info('检查重复内容...')

        signatures: dict[str, list[str]] = defaultdict(list)
        for page_file in self._iter_wiki_pages():
            try:
                content = read_text(page_file)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
                continue

            # 通过粗粒度内容签名快速识别明显重复的页面。
            normalized = re.sub(r'\s+', ' ', content.strip().lower())
            signature = normalized[:800]
            signatures[signature].append(page_file.name)

        for pages in signatures.values():
            if len(pages) <= 1:
                continue
            for page in pages:
                others = [other for other in pages if other != page]
                self.issues.append({
                    'type': 'duplicated_content',
                    'page': page,
                    'detail': f'可能与以下页面内容重复: {", ".join(others)}',
                    'severity': 'info',
                })

    def check_unreferenced_raw_files(self) -> None:
        """检查未被 wiki 引用的 raw 素材。"""
        logger.info('检查未引用的 raw 素材...')

        raw_lookup = self._get_raw_lookup()
        referenced_raw: set[Path] = set()

        for page_file in self._iter_wiki_pages():
            try:
                content = read_text(page_file)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
                continue

            for link in self._extract_links(content):
                resolved = self._resolve_link(link, {}, raw_lookup)
                if resolved is not None and resolved[0] == 'raw':
                    referenced_raw.add(resolved[1])

        # raw_lookup 中同一文件会有多种键，需要先按绝对路径去重。
        unique_raw_files = {path.resolve() for path in raw_lookup.values()}
        for raw_file in sorted(unique_raw_files):
            if raw_file in referenced_raw:
                continue
            self.issues.append({
                'type': 'unreferenced_raw_source',
                'page': raw_file.name,
                'detail': '该 raw 素材尚未在任何 wiki 页面中引用',
                'severity': 'warning',
            })

    def check_pending_raw_updates(self) -> None:
        """检查 raw 中存在但尚未同步到 wiki/索引的新增或变更素材。"""
        logger.info('检查待同步的 raw 素材...')

        for raw_file in get_pending_raw_update_files(self.root):
            self.issues.append({
                'type': 'pending_raw_update',
                'page': raw_file.name,
                'detail': '该 raw 素材在上次 build/update 后发生新增或修改，建议先运行 `python kb.py update` 同步 wiki 与索引',
                'severity': 'warning',
            })

    def check_stale_pages(self) -> None:
        """检查原始素材已更新但 wiki 页面未同步的情况。"""
        logger.info('检查过时页面...')

        wiki_lookup = self._get_wiki_lookup()
        raw_lookup = self._get_raw_lookup()

        for page_file in self._iter_wiki_pages():
            try:
                content = read_text(page_file)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
                continue

            # 只要页面引用的任一 raw 更新时间更新，就视为该页面可能过时。
            page_mtime = page_file.stat().st_mtime
            linked_raw_files: list[Path] = []
            for link in self._extract_links(content):
                resolved = self._resolve_link(link, wiki_lookup, raw_lookup)
                if resolved is not None and resolved[0] == 'raw':
                    linked_raw_files.append(resolved[1])

            if not linked_raw_files:
                continue

            newest_raw = max(linked_raw_files, key=lambda raw_path: raw_path.stat().st_mtime)
            if newest_raw.stat().st_mtime <= page_mtime:
                continue

            raw_time = datetime.fromtimestamp(newest_raw.stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')
            page_time = datetime.fromtimestamp(page_mtime).strftime('%Y-%m-%d %H:%M:%S')
            self.issues.append({
                'type': 'outdated_page',
                'page': page_file.name,
                'detail': f'页面最后更新时间早于来源素材 {newest_raw.name}（raw: {raw_time}, wiki: {page_time}）',
                'severity': 'warning',
            })

    def check_contradictions_with_llm(self) -> None:
        """调用 LLM 检测页面间的潜在矛盾。"""
        logger.info('检查潜在矛盾...')

        page_files = self._iter_wiki_pages()
        if len(page_files) < 2:
            return

        page_snippets = []
        for page_file in page_files[:8]:
            try:
                content = read_text(page_file)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
                continue
            page_snippets.append(f'【{page_file.name}】\n{content[:1200]}')

        if len(page_snippets) < 2:
            return

        prompt = f"""请检查以下 wiki 页面内容，找出是否存在事实冲突、表述矛盾或明显不一致。
如果没有问题，返回 {{"issues": []}}。

请返回 JSON：
{{
  "issues": [
    {{
      "pages": ["页面1.md", "页面2.md"],
      "detail": "冲突描述",
      "severity": "warning"
    }}
  ]
}}

页面内容：
{chr(10).join(page_snippets)}
"""

        try:
            response = self.llm_client.answer(prompt, max_tokens=1200)
            payload = self._extract_json_text(response)
            data = json.loads(payload)
        except (LLMClientError, json.JSONDecodeError, OSError, TypeError) as e:
            logger.info(f'LLM 矛盾检测跳过: {e}')
            return

        for issue in data.get('issues', []):
            pages = issue.get('pages', [])
            page_label = ', '.join(pages) if isinstance(pages, list) else str(pages)
            detail = str(issue.get('detail', '')).strip()
            if not detail:
                continue
            self.issues.append({
                'type': 'contradiction',
                'page': page_label or 'multiple',
                'detail': detail,
                'severity': issue.get('severity', 'warning'),
            })

    @staticmethod
    def _extract_json_text(response: str) -> str:
        """从 LLM 响应中抽取最可能的 JSON 主体。"""
        cleaned = (response or '').strip()
        if cleaned.startswith('```'):
            parts = cleaned.split('```')
            if len(parts) >= 2:
                cleaned = parts[1].strip()
                if cleaned.startswith('json'):
                    cleaned = cleaned[4:].strip()

        start_idx = cleaned.find('{')
        end_idx = cleaned.rfind('}')
        if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
            return cleaned[start_idx:end_idx + 1]
        return cleaned

    def _generate_report(self) -> dict:
        """生成健康检查报告。"""
        report = {
            'timestamp': datetime.now().isoformat(),
            'total_issues': len(self.issues),
            'issues_by_type': defaultdict(int),
            'fixed_actions': self.fixed_actions,
            'issues': self.issues,
        }

        for issue in self.issues:
            report['issues_by_type'][issue['type']] += 1

        report['issues_by_type'] = dict(report['issues_by_type'])

        report_path = self.wiki_dir / HEALTH_REPORT_JSON_FILE
        write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2))

        md_report_path = self.wiki_dir / HEALTH_REPORT_MD_FILE
        write_text(md_report_path, self._format_report_markdown())

        logger.info(f'健康检查报告已生成，共发现 {len(self.issues)} 个问题')
        return report

    def _format_report_markdown(self) -> str:
        """生成 Markdown 格式的报告。"""
        lines = [
            '# Wiki 健康检查报告\n',
            f'检查时间: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}\n',
            f'总问题数: {len(self.issues)}\n',
        ]

        if self.fixed_actions:
            lines.append('## 自动修复\n')
            for action in self.fixed_actions:
                lines.append(f"- {action['page']}: {action['detail']}")
            lines.append('')

        issue_types = set(issue['type'] for issue in self.issues)
        for issue_type in sorted(issue_types):
            count = sum(1 for issue in self.issues if issue['type'] == issue_type)
            lines.append(f'- {issue_type}: {count}')

        lines.append('')

        if self.issues:
            lines.append('## 问题详情\n')
            for i, issue in enumerate(self.issues, 1):
                lines.append(f"### {i}. [{issue['severity'].upper()}] {issue['type']}")
                lines.append(f"**页面**: {issue['page']}")
                lines.append(f"**问题**: {issue['detail']}\n")
        else:
            lines.append('## 状态\nwiki 健康状况良好。\n')

        return '\n'.join(lines)

    def _attempt_fixes(self) -> list[dict]:
        """尝试执行安全的自动修复。"""
        logger.info('尝试自动修复问题...')

        wiki_lookup = self._get_wiki_lookup()
        raw_lookup = self._get_raw_lookup()
        fixed_actions: list[dict] = []

        for page_file in self._iter_wiki_pages():
            try:
                original_content = read_text(page_file)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
                continue

            link_fixed_content = self._fix_link_formatting(original_content, wiki_lookup, raw_lookup)
            updated_content = link_fixed_content
            if not self._extract_summary_text(updated_content):
                updated_content = self._inject_summary(updated_content)
                fixed_actions.append({
                    'page': page_file.name,
                    'detail': '补充了缺失摘要',
                })

            if updated_content != original_content:
                if link_fixed_content != original_content:
                    fixed_actions.append({
                        'page': page_file.name,
                        'detail': '规范化了页面中的 wiki/raw 链接格式',
                    })
                write_text(page_file, updated_content)

        return fixed_actions

    def _fix_link_formatting(self, content: str, wiki_lookup: dict[str, Path], raw_lookup: dict[str, Path]) -> str:
        """把可解析的链接统一替换为规范写法。"""
        def replace_link(match: re.Match[str]) -> str:
            raw_link = match.group(1)
            resolved = self._resolve_link(raw_link, wiki_lookup, raw_lookup)
            if resolved is None:
                relaxed_link = self._strip_trailing_punctuation(raw_link)
                if relaxed_link != raw_link:
                    resolved = self._resolve_link(relaxed_link, wiki_lookup, raw_lookup)
                    if resolved is not None:
                        raw_link = relaxed_link
            if resolved is None:
                return match.group(0)

            target_type, target_path = resolved
            if target_type == 'wiki':
                canonical = target_path.stem
            else:
                canonical = target_path.name
            return f'[[{canonical}]]'

        return re.sub(r'\[\[([^\]]+)\]\]', replace_link, content)

    def _inject_summary(self, content: str) -> str:
        """在缺少摘要时向页面标题后插入占位摘要。"""
        summary = self._build_summary_from_content(content)
        if summary != SUMMARY_PLACEHOLDER:
            summary = SUMMARY_PLACEHOLDER
        lines = content.splitlines()
        if not lines:
            return f'> {summary}\n'

        insert_at = 0
        while insert_at < len(lines) and not lines[insert_at].strip():
            insert_at += 1
        if insert_at < len(lines) and lines[insert_at].strip().startswith('# '):
            insert_at += 1

        while insert_at < len(lines) and not lines[insert_at].strip():
            insert_at += 1

        new_lines = lines[:insert_at] + ['', f'> {summary}', ''] + lines[insert_at:]
        return '\n'.join(new_lines).rstrip() + '\n'
