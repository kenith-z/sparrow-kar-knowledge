from pathlib import Path
from datetime import datetime

from .constants import OUTPUTS_DIR_NAME
from .file_ops import write_text


class OutputFormatter:
    """输出格式化工具"""
    
    @staticmethod
    def format_markdown(content: str, title: str = '', system_prompt: str = '') -> str:
        """格式化为 Markdown"""
        lines = []
        if title:
            lines.append(f'# {title}\n')
        if system_prompt:
            lines.append(f'> {system_prompt}\n')
        lines.append(content)
        return '\n'.join(lines)

    @staticmethod
    def format_marp(content: str, title: str = '') -> str:
        """格式化为 MARP 幻灯片"""
        slides = content.split('\n---\n')
        lines = [
            '---',
            'marp: true',
            'theme: default',
            'paginate: true',
            '---',
            '',
        ]
        if title:
            lines.extend(['# ' + title, '', '---', ''])
        
        for slide in slides:
            lines.append(slide.strip())
            lines.append('')
            lines.append('---')
            lines.append('')
        
        return '\n'.join(lines)

    @staticmethod
    def format_json(data: dict) -> str:
        """格式化为 JSON"""
        import json
        return json.dumps(data, ensure_ascii=False, indent=2)

    @staticmethod
    def save_answer(root: Path, question: str, answer: str, format_type: str = 'markdown') -> Path:
        """保存问答结果到 outputs/"""
        outputs_dir = root / OUTPUTS_DIR_NAME
        outputs_dir.mkdir(parents=True, exist_ok=True)
        
        # 生成文件名：时间戳 + 问题摘要
        timestamp = datetime.now().strftime('%Y%m%d_%H%M')
        question_summary = question[:20].replace('/', '_').replace('\\', '_')
        
        # 确定文件扩展名
        ext_map = {
            'markdown': '.md',
            'marp': '.md',
            'json': '.json',
        }
        ext = ext_map.get(format_type, '.md')
        
        filename = f'{timestamp}_{question_summary}{ext}'
        filepath = outputs_dir / filename
        
        # 处理重复文件名
        counter = 1
        while filepath.exists():
            name_parts = filename.rsplit('.', 1)
            filename = f'{name_parts[0]}_{counter}.{name_parts[1]}'
            filepath = outputs_dir / filename
            counter += 1
        
        # 格式化并保存
        if format_type == 'markdown':
            formatted = OutputFormatter.format_markdown(answer, title=question)
        elif format_type == 'marp':
            formatted = OutputFormatter.format_marp(answer, title=question)
        elif format_type == 'json':
            formatted = OutputFormatter.format_json(answer if isinstance(answer, dict) else {'content': answer})
        else:
            formatted = answer
        
        write_text(filepath, formatted)
        return filepath

    @staticmethod
    def format_search_results(results: list[dict]) -> str:
        """格式化搜索结果为 Markdown"""
        if not results:
            return '未找到相关页面。'
        
        lines = ['# 搜索结果\n']
        for i, result in enumerate(results, 1):
            lines.append(f"## {i}. {result['page']} (相关性: {result['score']})")
            lines.append(f"\n{result['summary']}\n")
            if result.get('keywords'):
                lines.append(f"**关键词**: {', '.join(result['keywords'])}\n")
        
        return '\n'.join(lines)
