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


class WikiBuilder:
    """Wiki 页面构建和更新"""
    
    def __init__(self, root: Path, llm_client: LLMClient) -> None:
        self.root = root
        self.llm_client = llm_client
        self.wiki_dir = root / WIKI_DIR_NAME
        self.raw_files = list_raw_files(root)

    def build_full(self, clean: bool = False) -> None:
        """全量构建 wiki"""
        logger.info('开始全量构建 wiki...')
        
        if clean and self.wiki_dir.exists():
            # 备份现有 wiki
            backup_dir = self.root / BACKUP_DIR_NAME / datetime.now().strftime('%Y%m%d_%H%M%S')
            backup_dir.mkdir(parents=True, exist_ok=True)
            for md_file in self.wiki_dir.glob('*.md'):
                if md_file.name != INDEX_FILE:
                    shutil.copy(md_file, backup_dir)
            logger.info(f'已备份现有 wiki 到 {backup_dir}')
            
            # 清空 wiki（保留 INDEX.md）
            for md_file in self.wiki_dir.glob('*.md'):
                if md_file.name != INDEX_FILE:
                    md_file.unlink()
        
        if not self.raw_files:
            logger.warning('raw/ 目录没有找到文件')
            return
        
        # 读取所有原始文件
        raw_contents = {}
        for file_path in self.raw_files:
            try:
                content = read_text(file_path)
                raw_contents[file_path.name] = content[:5000]  # 限制大小以节省 token
            except Exception as e:
                logger.warning(f'读取 {file_path} 失败: {e}')
        
        # 调用 LLM 进行聚类和生成
        knowledge_base_path = self.root / KNOWLEDGE_BASE_FILE
        kb_content = read_text(knowledge_base_path) if knowledge_base_path.exists() else ''
        
        prompt = self._build_prompt_for_clustering(kb_content, raw_contents)
        try:
            response = self.llm_client.answer(prompt, max_tokens=8000)
            actions = self._parse_llm_response(response)
            
            # 执行操作
            index_data = {'pages': []}
            for action in actions:
                if action['type'] == 'create_page':
                    page_name = action['filename'].replace('.md', '')
                    content = action['content']
                    filepath = self.wiki_dir / action['filename']
                    write_text(filepath, content)
                    logger.info(f'创建页面: {page_name}')
                    
                    # 提取摘要和关键词
                    summary = self._extract_summary(content)
                    keywords = self._extract_keywords(content)
                    self._upsert_index_page(index_data, page_name, summary, keywords)
            
            # 更新索引
            self._update_index(index_data)
            logger.info('全量构建完成')
            
            # 更新时间戳
            last_update_file = self.root / LAST_UPDATE_FILE
            write_text(last_update_file, str(datetime.now().timestamp()))
        except Exception as e:
            logger.error(f'构建失败: {e}')
            raise

    def update_incremental(self) -> None:
        """增量更新 wiki"""
        logger.info('开始增量更新 wiki...')
        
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
        
        if not changed_files:
            logger.info('没有检测到新的或修改的文件')
            return
        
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
            return
        
        # 调用 LLM 进行增量分析
        knowledge_base_path = self.root / KNOWLEDGE_BASE_FILE
        kb_content = read_text(knowledge_base_path) if knowledge_base_path.exists() else ''
        
        prompt = self._build_prompt_for_incremental_update(kb_content, changed_contents)
        try:
            response = self.llm_client.answer(prompt, max_tokens=8000)
            actions = self._parse_llm_response(response)
            
            # 执行增量操作
            index_data = self._load_existing_index()
            for action in actions:
                if action['type'] == 'create_page':
                    page_name = action['filename'].replace('.md', '')
                    content = action['content']
                    filepath = self.wiki_dir / action['filename']
                    write_text(filepath, content)
                    logger.info(f'创建页面: {page_name}')
                    
                    # 提取摘要和关键词
                    summary = self._extract_summary(content)
                    keywords = self._extract_keywords(content)
                    self._upsert_index_page(index_data, page_name, summary, keywords)
                elif action['type'] == 'update_page':
                    page_name = action['filename'].replace('.md', '')
                    content = action['content']
                    filepath = self.wiki_dir / action['filename']
                    write_text(filepath, content)
                    logger.info(f'更新页面: {page_name}')
                    summary = self._extract_summary(content)
                    keywords = self._extract_keywords(content)
                    self._upsert_index_page(index_data, page_name, summary, keywords)
            
            # 更新索引
            self._update_index(index_data)
            logger.info('增量更新完成')
            
            # 更新时间戳
            write_text(last_update_file, str(datetime.now().timestamp()))
            
        except Exception as e:
            logger.error(f'增量更新失败: {e}')
            raise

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
      "filename": "概念名",
      "content": "# 概念名\\n\\n> 摘要内容\\n\\n## 核心内容\\n详细内容\\n\\n## 相关概念\\n- [[相关概念1]]\\n\\n## 来源\\n- [[{list(raw_contents.keys())[0] if raw_contents else 'unknown'}]]"
    }}
  ]
}}

要求：
1. 每个独立的概念或话题一个页面
2. 文件名简洁中文
3. 第一段用 > 引用格式作为摘要
4. 用 [[链接]] 建立关联
5. 包含来源部分

只返回 JSON，不要其他文本。"""


    def _parse_llm_response(self, response: str) -> list[dict]:
        """解析 LLM 返回的 JSON"""
        try:
            # 移除可能的 markdown 代码块标记
            response = response.strip()
            if response.startswith('```'):
                parts = response.split('```')
                if len(parts) >= 3:
                    response = parts[1]
                    if response.startswith('json'):
                        response = response[4:]
                    response = response.strip()
                else:
                    # 如果代码块不完整，尝试提取内容
                    response = parts[0] if len(parts) > 0 else response
            
            # 尝试找到 JSON 的开始和结束
            start_idx = response.find('{')
            end_idx = response.rfind('}')
            
            if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                json_str = response[start_idx:end_idx + 1]
                logger.debug(f'提取的 JSON 字符串: {json_str[:200]}...')
                data = json.loads(json_str)
                return data.get('actions', [])
            else:
                logger.error(f'未找到有效的 JSON 结构: {response[:200]}...')
                return []
                
        except json.JSONDecodeError as e:
            logger.error(f'解析 LLM 返回失败: {e}')
            logger.error(f'原始响应: {response[:500]}...')
            return []
        except Exception as e:
            logger.error(f'解析过程中发生未知错误: {e}')
            return []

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
