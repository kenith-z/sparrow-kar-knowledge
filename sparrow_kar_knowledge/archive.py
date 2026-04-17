import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .constants import (
    HEALTH_REPORT_JSON_FILE,
    HEALTH_REPORT_MD_FILE,
    INDEX_FILE,
    INDEX_JSON_FILE,
    OUTPUTS_DIR_NAME,
    WIKI_DIR_NAME,
)
from .file_ops import read_text, write_text
from .llm_client import LLMClient
from .wiki_manager import rebuild_index_from_wiki


EXCLUDED_WIKI_FILES = {
    INDEX_FILE,
    INDEX_JSON_FILE,
    HEALTH_REPORT_MD_FILE,
    HEALTH_REPORT_JSON_FILE,
    ".gitkeep",
}

OUTPUT_EXTENSIONS = {".md", ".txt", ".json"}


class ArchiveSelector(Protocol):
    """可选扩展点：外部策略可接管页面选择。"""

    def select_pages(self, question: str, output_text: str, candidates: list[str]) -> list[str]:
        """从候选页面中返回适合归档的目标页面名列表。"""
        ...


class LLMArchiveSelector:
    """使用 LLM 从候选页面中精选归档目标。"""

    def __init__(self, llm_client: LLMClient, wiki_dir: Path, max_targets: int = 1) -> None:
        """初始化基于 LLM 的归档目标选择器。"""
        self.llm_client = llm_client
        self.wiki_dir = wiki_dir
        self.max_targets = max(1, max_targets)

    def select_pages(self, question: str, output_text: str, candidates: list[str]) -> list[str]:
        """基于候选页摘要，让 LLM 选择最适合写回的页面。"""
        page_summaries = self._build_page_summaries(candidates)
        if not page_summaries:
            return []

        # 优先使用问题标题，缺失时退化到输出正文片段作为选择依据。
        archive_question = question.strip() or output_text[:80].strip() or '归档输出'
        return self.llm_client.select_relevant_pages(
            archive_question,
            page_summaries,
            top_k=min(self.max_targets, len(page_summaries)),
        )

    def _build_page_summaries(self, candidates: list[str]) -> dict[str, str]:
        """从候选 wiki 页面中提取可供 LLM 选择的摘要。"""
        summaries: dict[str, str] = {}
        for candidate in candidates:
            page_path = self.wiki_dir / f'{candidate}.md'
            if not page_path.exists():
                continue
            try:
                summaries[candidate] = self._extract_summary(read_text(page_path))
            except OSError:
                continue
        return summaries

    @staticmethod
    def _extract_summary(content: str) -> str:
        """从 wiki 页面中提取第一优先级摘要文本。"""
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith('>'):
                return stripped[1:].strip()

        # 如果页面没有标准摘要，则退化到首个非标题段落。
        paragraphs = [paragraph.strip() for paragraph in content.split('\n\n') if paragraph.strip()]
        for paragraph in paragraphs:
            if not paragraph.startswith('#'):
                return paragraph[:200]
        return ''


@dataclass
class ArchiveResult:
    processed_outputs: int = 0
    archived_entries: int = 0
    skipped_already_archived: int = 0
    unmatched_files: list[str] = field(default_factory=list)
    touched_pages: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """转换为适合 CLI 输出和测试断言的字典结构。"""
        return {
            "processed_outputs": self.processed_outputs,
            "archived_entries": self.archived_entries,
            "skipped_already_archived": self.skipped_already_archived,
            "unmatched_files": self.unmatched_files,
            "touched_pages": self.touched_pages,
        }

class ArchiveManager:
    """将 outputs/ 的结果归档回 wiki/ 页面。"""

    def __init__(
        self,
        root: Path,
        selector: ArchiveSelector | None = None,
        max_targets: int = 2,
        excerpt_chars: int = 1200,
    ) -> None:
        """初始化归档管理器。"""
        self.root = root
        self.selector = selector
        self.max_targets = max_targets
        self.excerpt_chars = excerpt_chars
        self.outputs_dir = root / OUTPUTS_DIR_NAME
        self.wiki_dir = root / WIKI_DIR_NAME

    def archive(self) -> ArchiveResult:
        """按照归档计划执行写回，并统计处理结果。"""
        result = ArchiveResult()
        output_files = self._list_output_files()
        wiki_pages = self._list_wiki_pages()
        tasks, unmatched = self._collect_tasks(output_files, wiki_pages)
        result.processed_outputs = len(output_files)
        result.unmatched_files = unmatched

        touched_pages: set[str] = set()
        # 先按计划展开任务，再逐页面执行写入，避免解析逻辑散落在写入循环里。
        for task in tasks:
            for target in task["targets"]:
                page_path = target["path"]
                page_content = read_text(page_path)
                marker = self._archive_marker(task["archive_id"])
                if marker in page_content:
                    result.skipped_already_archived += 1
                    continue

                updated_content = self._append_archive_entry(
                    page_content=page_content,
                    source_filename=task["output_path"].name,
                    question=task["question"],
                    output_text=task["output_text"],
                    archive_id=task["archive_id"],
                )
                write_text(page_path, updated_content)
                result.archived_entries += 1
                touched_pages.add(page_path.name)

        result.touched_pages = sorted(touched_pages)
        if result.touched_pages:
            rebuild_index_from_wiki(self.root)
        return result

    def plan(self) -> dict[str, list]:
        """生成可供 CLI 预览的归档计划，不实际写入。"""
        output_files = self._list_output_files()
        wiki_pages = self._list_wiki_pages()
        tasks, unmatched = self._collect_tasks(output_files, wiki_pages)

        entries = []
        # 将内部任务对象转换成更适合展示的轻量结构。
        for task in tasks:
            entries.append({
                "output": task["output_path"].name,
                "question": task["question"],
                "excerpt": task["excerpt"],
                "targets": [
                    {
                        "page": target["page_name"],
                        "already_archived": target["already_archived"],
                    }
                    for target in task["targets"]
                ],
            })
        return {"plan": entries, "unmatched_outputs": unmatched}

    def _list_output_files(self) -> list[Path]:
        """列出可参与归档的输出文件。"""
        if not self.outputs_dir.exists():
            return []
        files = [
            p
            for p in self.outputs_dir.iterdir()
            if p.is_file() and p.suffix.lower() in OUTPUT_EXTENSIONS and p.name != ".gitkeep"
        ]
        return sorted(files, key=lambda p: p.name)

    def _list_wiki_pages(self) -> dict[str, Path]:
        """构建 wiki 页面名到文件路径的映射。"""
        pages: dict[str, Path] = {}
        if not self.wiki_dir.exists():
            return pages

        for page in self.wiki_dir.iterdir():
            if not page.is_file() or page.suffix.lower() != ".md":
                continue
            if page.name in EXCLUDED_WIKI_FILES:
                continue
            pages[page.stem] = page

        return pages

    def _collect_tasks(self, output_files: list[Path], wiki_pages: dict[str, Path]) -> tuple[list[dict], list[str]]:
        """把输出文件解析成“可归档任务”和“未匹配文件”两部分。"""
        tasks: list[dict] = []
        unmatched: list[str] = []
        for output_path in output_files:
            question, output_text, explicit_links = self._read_output_payload(output_path)
            targets = self._resolve_targets(question, output_text, explicit_links, wiki_pages)

            if not targets:
                unmatched.append(output_path.name)
                continue

            archive_id = self._build_archive_id(output_path.name, output_text)
            marker = self._archive_marker(archive_id)
            target_infos: list[dict] = []
            # 同时记录目标页是否已经归档过，用于 plan 和幂等控制。
            for page_name in targets:
                page_path = wiki_pages.get(page_name)
                if page_path is None:
                    continue
                try:
                    content = read_text(page_path)
                except Exception:
                    continue
                target_infos.append({
                    "page_name": page_name,
                    "path": page_path,
                    "already_archived": marker in content,
                })

            if not target_infos:
                unmatched.append(output_path.name)
                continue

            tasks.append({
                "output_path": output_path,
                "question": question,
                "output_text": output_text,
                "targets": target_infos,
                "archive_id": archive_id,
                "excerpt": self._build_excerpt(output_text),
            })

        return tasks, unmatched

    def _read_output_payload(self, output_path: Path) -> tuple[str, str, list[str]]:
        """读取单个输出文件，并提取问题、正文和显式 wiki 链接。"""
        raw_text = read_text(output_path)
        text = raw_text

        if output_path.suffix.lower() == ".json":
            # JSON 输出优先读取 content 字段，兼容结构化问答文件。
            try:
                data = json.loads(raw_text)
                if isinstance(data, dict):
                    text = str(data.get("content", data))
                else:
                    text = str(data)
            except json.JSONDecodeError:
                text = raw_text
        else:
            text = self._strip_marp_front_matter(raw_text)

        question = self._extract_question(output_path, text)
        links = re.findall(r"\[\[([^\]]+)\]\]", text)
        normalized_text = text.strip()
        return question, normalized_text, links

    @staticmethod
    def _strip_marp_front_matter(text: str) -> str:
        """去掉 MARP 文档开头的 front matter。"""
        return re.sub(r"^---\s*\n.*?\n---\s*\n", "", text, count=1, flags=re.DOTALL)

    def _extract_question(self, output_path: Path, text: str) -> str:
        """优先从 Markdown 标题提取问题，失败时退回文件名。"""
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("# "):
                return line[2:].strip()

        stem = output_path.stem
        stem = re.sub(r"^\d{8}_\d{4}_", "", stem)
        stem = re.sub(r"_\d+$", "", stem)
        stem = stem.replace("_", " ").strip()
        return stem or output_path.name

    def _resolve_targets(
        self,
        question: str,
        output_text: str,
        explicit_links: list[str],
        wiki_pages: dict[str, Path],
    ) -> list[str]:
        """按显式链接、LLM、规则匹配三层策略解析归档目标。"""
        explicit_targets = self._targets_from_links(explicit_links, wiki_pages)
        if explicit_targets:
            return explicit_targets[: self.max_targets]

        if self.selector:
            candidates = sorted(wiki_pages.keys())
            try:
                selected = self.selector.select_pages(question, output_text, candidates)
            except Exception:
                selected = []
            selected = [name for name in selected if name in wiki_pages]
            if selected:
                return selected[: self.max_targets]

        return self._rule_based_select(question, output_text, wiki_pages)

    def _targets_from_links(self, links: list[str], wiki_pages: dict[str, Path]) -> list[str]:
        """从输出中的显式 `[[页面]]` 链接直接解析归档目标。"""
        results: list[str] = []
        seen: set[str] = set()
        for link in links:
            normalized = Path(link).name
            normalized = normalized[:-3] if normalized.lower().endswith(".md") else normalized
            if normalized in wiki_pages and normalized not in seen:
                results.append(normalized)
                seen.add(normalized)
        return results

    def _rule_based_select(self, question: str, output_text: str, wiki_pages: dict[str, Path]) -> list[str]:
        """在没有显式链接和 LLM 的情况下，按词项重叠做本地匹配。"""
        tokens = self._tokenize(f"{question}\n{output_text}")
        if not tokens:
            return []

        scores: dict[str, int] = {}
        # 标题命中权重更高，正文命中权重更低，保持规则简单可解释。
        for name, path in wiki_pages.items():
            content = read_text(path)
            haystack = content.lower()
            title = name.lower()
            score = 0
            for token in tokens:
                if token in title:
                    score += 5
                if token in haystack:
                    score += 1
            if score > 0:
                scores[name] = score

        ranked = sorted(scores.items(), key=lambda x: (-x[1], x[0]))
        return [name for name, _ in ranked[: self.max_targets]]

    @staticmethod
    def _tokenize(text: str) -> set[str]:
        """提取中英文词项，供规则匹配使用。"""
        tokens = set()
        for token in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9_]{2,}", text):
            tokens.add(token.lower())
        return tokens

    @staticmethod
    def _build_archive_id(source_filename: str, output_text: str) -> str:
        """基于输出文件名和正文内容生成稳定的归档幂等标识。"""
        digest = hashlib.sha1(output_text.encode("utf-8")).hexdigest()[:12]
        base = f"{source_filename}|{digest}"
        return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _archive_marker(archive_id: str) -> str:
        """生成写入 wiki 页面的归档标记注释。"""
        return f"<!-- ARCHIVE_ID:{archive_id} -->"

    def _append_archive_entry(
        self,
        page_content: str,
        source_filename: str,
        question: str,
        output_text: str,
        archive_id: str,
    ) -> str:
        """把一条归档记录追加到目标 wiki 页面末尾。"""
        now = datetime.now()
        now_text = now.strftime("%Y-%m-%d %H:%M:%S")
        iso_time = now.isoformat()
        # 统一写入来源、时间和 AI 生成标记，便于后续筛选或审计。
        excerpt = self._build_excerpt(output_text)
        lines = [
            f"### 归档记录：{question}",
            f"> 来源: outputs/{source_filename}",
            f"> 归档时间: {now_text}",
            f"> source: ai-generated",
            f"> archived_date: {iso_time}",
            "",
            self._archive_marker(archive_id),
            excerpt,
            "",
        ]
        entry = "\n".join(lines)

        if "## 讨论与疑问" in page_content:
            base = page_content.rstrip()
            return f"{base}\n\n{entry}"

        base = page_content.rstrip()
        return f"{base}\n\n## 讨论与疑问\n\n{entry}"

    def _build_excerpt(self, output_text: str) -> str:
        """为归档预览和写回正文生成长度受控的摘要片段。"""
        compact = output_text.strip()
        if len(compact) <= self.excerpt_chars:
            return compact
        return f"{compact[: self.excerpt_chars].rstrip()}..."


def archive_outputs(
    root: Path,
    selector: ArchiveSelector | None = None,
    max_targets: int = 2,
    excerpt_chars: int = 1200,
) -> dict:
    """兼容旧接口，直接执行归档并返回字典结果。"""
    manager = ArchiveManager(
        root=root,
        selector=selector,
        max_targets=max_targets,
        excerpt_chars=excerpt_chars,
    )
    return manager.archive().to_dict()
