from pathlib import Path
import logging

from .constants import WIKI_DIR_NAME
from .file_ops import read_text
from .llm_client import LLMClient
from .output_formatter import OutputFormatter
from .search_engine import SearchEngine


logger = logging.getLogger(__name__)


CONTEXT_CHAR_BUDGET = 5000
PAGE_CHAR_LIMIT = 2000


class QASystem:
    """问答系统"""

    def __init__(
        self,
        root: Path,
        llm_client: LLMClient,
        context_char_budget: int = CONTEXT_CHAR_BUDGET,
        page_char_limit: int = PAGE_CHAR_LIMIT,
    ) -> None:
        """初始化问答系统及其搜索、上下文预算参数。"""
        self.root = root
        self.llm_client = llm_client
        self.search_engine = SearchEngine(root)
        self.wiki_dir = root / WIKI_DIR_NAME
        self.context_char_budget = max(500, int(context_char_budget))
        self.page_char_limit = max(500, int(page_char_limit))

    def answer_question(
        self,
        question: str,
        format_type: str = 'markdown',
        save: bool = True,
    ) -> tuple[str, Path | None]:
        """回答问题"""
        logger.info(f'处理问题: {question}')
        
        # 第一步：本地检索候选页面
        self.search_engine.build_index()  # 确保索引是最新的
        search_results = self.search_engine.search(question, limit=10)
        logger.info(f'搜索到 {len(search_results)} 个相关页面')
        if search_results:
            for result in search_results[:3]:
                logger.info(f'  - {result["page"]} (分数: {result["score"]})')
        
        if not search_results:
            logger.warning('没有找到相关页面')
            answer = '抱歉，知识库中没有找到相关内容。请尝试：\n1. 检查原始文件是否已添加到 raw/ 目录\n2. 运行 `python kb.py build` 生成 wiki\n3. 使用更具体的关键词搜索'
        else:
            # 第二步：LLM 精选页面
            selected_results = self._select_relevant_results(question, search_results, top_k=5)
            logger.info(f'LLM 精选后使用 {len(selected_results)} 个页面生成答案')

            # 第三步：使用精选上下文生成答案
            answer = self._generate_answer_with_context(question, selected_results)
        
        # 第四步：保存答案
        output_path = None
        if save:
            output_path = OutputFormatter.save_answer(self.root, question, answer, format_type)
            logger.info(f'答案已保存到: {output_path}')
        
        return answer, output_path

    def _select_relevant_results(self, question: str, search_results: list[dict], top_k: int) -> list[dict]:
        """从候选搜索结果中使用 LLM 精选页面。"""
        if not search_results:
            return []

        page_summaries = {
            result.get('page', ''): result.get('summary', '')
            for result in search_results
            if result.get('page')
        }

        selected_pages: list[str] = []
        try:
            selected_pages = self.llm_client.select_relevant_pages(
                question,
                page_summaries,
                top_k=min(top_k, len(page_summaries)),
            )
        except Exception as e:
            logger.warning(f'LLM 精选页面失败，回退本地排序: {e}')

        if not selected_pages:
            return search_results[:top_k]

        indexed_results = {
            self._normalize_page_name(result.get('page', '')): result
            for result in search_results
            if result.get('page')
        }

        final_results: list[dict] = []
        seen_pages: set[str] = set()

        for page in selected_pages:
            matched = indexed_results.get(self._normalize_page_name(page))
            if not matched:
                continue
            page_name = matched.get('page', '')
            if page_name and page_name not in seen_pages:
                final_results.append(matched)
                seen_pages.add(page_name)

        return final_results[:top_k] if final_results else search_results[:top_k]

    @staticmethod
    def _normalize_page_name(name: str) -> str:
        """规范化页面名，兼容带 `.md` 或大小写差异的输入。"""
        value = (name or '').strip()
        if value.lower().endswith('.md'):
            value = value[:-3]
        return value.lower()

    def _generate_answer_with_context(self, question: str, search_results: list[dict]) -> str:
        """使用精选结果作为上下文生成答案。"""
        relevant_pages: dict[str, str] = {}
        accumulated_chars = 0
        truncated_pages: list[str] = []
        omitted_pages: list[str] = []

        # 按相关度顺序逐页装配上下文，超预算时停止追加。
        for result in search_results:
            page_name = result['page']
            candidate_paths = [self.wiki_dir / page_name]
            if not Path(page_name).suffix:
                candidate_paths.append(self.wiki_dir / f'{page_name}.md')

            for page_path in candidate_paths:
                if not page_path.exists():
                    continue

                try:
                    page_content = read_text(page_path)
                    # 单页先做局部截断，再参与总预算计算。
                    snippet = page_content[:self.page_char_limit]
                    if len(page_content) > len(snippet):
                        truncated_pages.append(page_name)

                    # 总预算优先保证已纳入页面完整性，超出则直接省略后续页面。
                    if accumulated_chars >= self.context_char_budget:
                        omitted_pages.append(page_name)
                        break

                    if accumulated_chars + len(snippet) > self.context_char_budget:
                        omitted_pages.append(page_name)
                        break

                    relevant_pages[page_name] = snippet
                    accumulated_chars += len(snippet)
                    break
                except Exception as e:
                    logger.warning(f'读取页面 {page_path.name} 失败: {e}')

        if not relevant_pages:
            logger.warning('未能读取到任何候选页面内容')
            return self._build_degraded_answer(search_results)
        
        selected_page_names = ', '.join(relevant_pages.keys())
        context_text = '\n\n'.join(
            f'【{name}】\n{content}' for name, content in relevant_pages.items()
        )
        # 将截断/省略情况显式写进 prompt，方便模型和用户理解上下文边界。
        truncation_note = self._build_truncation_note(truncated_pages, omitted_pages)

        prompt = f"""{truncation_note}根据以下知识库内容，回答用户的问题。
如果知识库中没有相关信息，请明确说明。

知识库内容：
{context_text}

用户问题：{question}

本次使用页面：{selected_page_names}

请提供详细、有条理的答案，并在适当的地方引用知识库中的内容。
如果内容涉及多个相关主题，请分别说明。
因篇幅限制，部分内容可能被省略或截断。"""

        logger.info(f'生成的 prompt 长度: {len(prompt)}')
        logger.info(f'上下文包含的页面: {list(relevant_pages.keys())}')

        try:
            answer = self.llm_client.answer(prompt, max_tokens=2000)
            return answer
        except Exception as e:
            logger.error(f'生成答案失败: {e}')
            return self._build_degraded_answer(search_results)

    def _build_degraded_answer(self, search_results: list[dict]) -> str:
        """在 LLM 不可用时退化为本地搜索摘要说明。"""
        if not search_results:
            return 'AI 生成暂时不可用，未找到候选页面。请稍后重试。'
        detail_lines = ['AI 生成暂时不可用，以下候选页面仍可提供线索：']
        # 只展示最相关的少量结果，避免降级输出再次过长。
        for result in search_results[:5]:
            summary = result.get('summary') or '暂无摘要'
            detail_lines.append(f"- {result['page']} (相关性 {result.get('score', 0)}): {summary}")
        return '\n'.join(detail_lines)

    @staticmethod
    def _build_truncation_note(truncated_pages: list[str], omitted_pages: list[str]) -> str:
        """构造上下文截断说明，插入到最终 prompt 顶部。"""
        if not truncated_pages and not omitted_pages:
            return ''

        lines = ['注意：为保持 prompt 可控，部分页面内容已被截断或未包含在内。']
        if truncated_pages:
            lines.append(f"已截断页面：{', '.join(truncated_pages)}")
        if omitted_pages:
            lines.append(f"已省略页面：{', '.join(omitted_pages)}")
        return '\n'.join(lines) + '\n'

    def get_suggested_insights(self, question: str, answer: str) -> list[str]:
        """从答案中提取可以作为 wiki 新页面的洞见"""
        prompt = f"""分析以下问题的答案，提取 2-3 个可以创建新 wiki 页面的核心洞见或概念。

问题: {question}

答案: {answer}

返回 JSON 格式的建议列表，例:
{{
  "insights": [
    {{"concept": "概念名", "description": "简短描述"}},
    ...
  ]
}}

只返回 JSON，不要其他文本。"""
        
        try:
            import json
            response = self.llm_client.answer(prompt, max_tokens=1000)
            response = response.strip()
            if response.startswith('```'):
                response = response.split('```')[1].strip()
                if response.startswith('json'):
                    response = response[4:].strip()
            
            data = json.loads(response)
            return [insight['concept'] for insight in data.get('insights', [])]
        except Exception as e:
            logger.warning(f'提取洞见失败: {e}')
            return []
