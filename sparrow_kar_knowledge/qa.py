from pathlib import Path
import logging

from .constants import WIKI_DIR_NAME
from .file_ops import read_text
from .llm_client import LLMClient
from .output_formatter import OutputFormatter
from .search_engine import SearchEngine


logger = logging.getLogger(__name__)


class QASystem:
    """问答系统"""
    
    def __init__(self, root: Path, llm_client: LLMClient) -> None:
        self.root = root
        self.llm_client = llm_client
        self.search_engine = SearchEngine(root)
        self.wiki_dir = root / WIKI_DIR_NAME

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
        value = (name or '').strip()
        if value.lower().endswith('.md'):
            value = value[:-3]
        return value.lower()

    def _generate_answer_with_context(self, question: str, search_results: list[dict]) -> str:
        """使用精选结果作为上下文生成答案。"""
        # 获取相关页面的完整内容
        relevant_pages = {}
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
                    relevant_pages[page_name] = page_content[:2000]  # 限制长度
                    break
                except Exception as e:
                    logger.warning(f'读取页面 {page_path.name} 失败: {e}')

        if not relevant_pages:
            logger.warning('未能读取到任何候选页面内容')
            return '抱歉，已找到候选页面，但读取上下文失败。请检查 wiki 页面文件是否存在且可读。'
        
        # 构建 prompt
        selected_page_names = ', '.join(relevant_pages.keys())
        context_text = '\n\n'.join(
            f'【{name}】\n{content}' for name, content in relevant_pages.items()
        )
        
        prompt = f"""根据以下知识库内容，回答用户的问题。
如果知识库中没有相关信息，请明确说明。

知识库内容：
{context_text}

用户问题：{question}

本次使用页面：{selected_page_names}

请提供详细、有条理的答案，并在适当的地方引用知识库中的内容。
如果内容涉及多个相关主题，请分别说明。"""
        
        logger.info(f'生成的 prompt 长度: {len(prompt)}')
        logger.info(f'上下文包含的页面: {list(relevant_pages.keys())}')
        
        try:
            answer = self.llm_client.answer(prompt, max_tokens=2000)
            return answer
        except Exception as e:
            logger.error(f'生成答案失败: {e}')
            return f'生成答案时出错: {e}'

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
