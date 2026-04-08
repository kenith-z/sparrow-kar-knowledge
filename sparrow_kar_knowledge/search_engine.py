import json
import re
from collections import defaultdict
from pathlib import Path
import logging

from .constants import HEALTH_REPORT_JSON_FILE, HEALTH_REPORT_MD_FILE, INDEX_FILE, INDEX_JSON_FILE, WIKI_DIR_NAME
from .file_ops import read_text

logger = logging.getLogger(__name__)


class SearchEngine:
    """简单的倒排索引搜索引擎"""
    
    def __init__(self, wiki_root: Path) -> None:
        self.wiki_root = wiki_root
        self.index: dict[str, set[str]] = defaultdict(set)  # 词 -> 页面集合
        self.page_summaries: dict[str, str] = {}  # 页面 -> 摘要
        self.page_keywords: dict[str, list[str]] = {}  # 页面 -> 关键词列表
        self.build_index()

    def build_index(self) -> None:
        """从 wiki 文件夹构建倒排索引"""
        wiki_dir = self.wiki_root / WIKI_DIR_NAME
        if not wiki_dir.exists():
            return
        
        self.index.clear()
        self.page_summaries.clear()
        self.page_keywords.clear()
        
        # 读取 INDEX.json（如果存在）以获取摘要和关键词
        index_json_path = wiki_dir / INDEX_JSON_FILE
        if index_json_path.exists():
            try:
                index_data = json.loads(read_text(index_json_path))
                for page_data in index_data.get('pages', []):
                    page_name = page_data.get('name', '')
                    self.page_summaries[page_name] = page_data.get('summary', '')
                    self.page_keywords[page_name] = page_data.get('keywords', [])
                    
                    # 对关键词进行索引
                    for keyword in page_data.get('keywords', []):
                        words = self._tokenize(keyword)
                        for word in words:
                            if len(word) > 1:
                                self.index[word].add(page_name)
                    
                    # 对页面名称进行索引
                    name_words = self._tokenize(page_name)
                    for word in name_words:
                        if len(word) > 1:
                            self.index[word].add(page_name)
            except (json.JSONDecodeError, KeyError):
                pass
        
        # 扫描所有 wiki 页面文件（不包括 INDEX 文件）
        for page_file in wiki_dir.iterdir():
            if page_file.is_file() and page_file.name not in [
                INDEX_FILE,
                INDEX_JSON_FILE,
                HEALTH_REPORT_MD_FILE,
                HEALTH_REPORT_JSON_FILE,
                '.gitkeep',
            ]:
                page_name = page_file.stem
                try:
                    content = read_text(page_file)
                    
                    # 提取第一段作为摘要（如果不存在）
                    if page_name not in self.page_summaries:
                        paragraphs = content.split('\n\n')
                        if len(paragraphs) > 1:
                            self.page_summaries[page_name] = paragraphs[1][:200]
                        else:
                            self.page_summaries[page_name] = paragraphs[0][:200]
                    
                    # 分词并添加到索引
                    words = self._tokenize(content)
                    for word in words:
                        if len(word) > 1:  # 过滤单个字符
                            self.index[word].add(page_name)
                except Exception as e:
                    logger.warning(f'处理页面文件 {page_file} 失败: {e}')

    def _tokenize(self, text: str) -> set[str]:
        """简单的中英文分词"""
        # 移除 Markdown 链接标记
        text = re.sub(r'\[\[([^\]]+)\]\]', r'\1', text)
        # 移除 Markdown 标记
        text = re.sub(r'[#*`_\-\[\]\(\){}]', ' ', text)
        
        # 分词
        words = set()
        i = 0
        while i < len(text):
            char = text[i]
            if char.isspace():
                i += 1
                continue
            
            # 英文单词
            if char.isascii() and char.isalnum():
                word = char
                i += 1
                while i < len(text) and text[i].isascii() and text[i].isalnum():
                    word += text[i]
                    i += 1
                if len(word) > 1:  # 只保留长度>1的词
                    words.add(word)
            
            # 中文词组
            elif self._is_chinese(char):
                word = char
                i += 1
                while i < len(text) and self._is_chinese(text[i]):
                    word += text[i]
                    i += 1
                if len(word) > 0:
                    words.add(word)
                    if len(word) > 2:
                        for ngram_size in range(2, len(word)):
                            for start in range(0, len(word) - ngram_size + 1):
                                words.add(word[start:start + ngram_size])
            
            else:
                i += 1
        
        return words

    @staticmethod
    def _is_chinese(char: str) -> bool:
        """判断是否为中文字符"""
        return '\u4e00' <= char <= '\u9fff'

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """搜索页面"""
        query_words = self._tokenize(query)
        
        # 找出匹配度最高的页面
        page_scores: dict[str, int] = defaultdict(int)
        for word in query_words:
            for page in self.index.get(word, set()):
                page_scores[page] += 1
        
        # 排序并返回结果
        results = []
        for page, score in sorted(page_scores.items(), key=lambda x: -x[1])[:limit]:
            results.append({
                'page': page,
                'score': score,
                'summary': self.page_summaries.get(page, ''),
                'keywords': self.page_keywords.get(page, []),
            })
        
        return results

    def get_page_summary(self, page_name: str) -> str:
        """获取页面摘要"""
        return self.page_summaries.get(page_name, '')

    def get_all_pages(self) -> list[str]:
        """获取所有页面名称"""
        return list(self.page_summaries.keys())
