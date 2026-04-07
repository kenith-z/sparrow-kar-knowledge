from pathlib import Path
import logging
from collections import defaultdict
import json
from datetime import datetime

from llm_client import LLMClient
from file_ops import read_text, write_text
from config import WIKI_DIR_NAME


logger = logging.getLogger(__name__)


class HealthChecker:
    """Wiki 健康检查"""
    
    def __init__(self, root: Path, llm_client: LLMClient) -> None:
        self.root = root
        self.llm_client = llm_client
        self.wiki_dir = root / WIKI_DIR_NAME
        self.issues = []

    def run_checks(self, auto_fix: bool = False) -> dict:
        """运行所有健康检查"""
        logger.info('开始 wiki 健康检查...')
        
        self.issues = []
        self.check_broken_links()
        self.check_orphaned_pages()
        self.check_missing_summaries()
        self.check_duplicated_content()
        
        report = self._generate_report()
        
        if auto_fix and self.issues:
            self._attempt_fixes()
        
        return report

    def check_broken_links(self) -> None:
        """检查损坏的 [[链接]]"""
        logger.info('检查链接完整性...')
        
        from file_ops import list_raw_files
        
        page_files = [f for f in self.wiki_dir.iterdir() if f.is_file() and f.name not in ['INDEX.md', 'INDEX.json', 'HEALTH_REPORT.md', 'HEALTH_REPORT.json', '.gitkeep']]
        page_names = {f.name for f in page_files}
        
        # 获取raw中的文件
        raw_files = list_raw_files(self.root)
        raw_names = {f.name for f in raw_files}
        
        # 有效的目标：wiki页面 + raw文件
        valid_targets = page_names | raw_names
        
        broken_links = defaultdict(list)
        
        for page_file in page_files:
            if page_file.name == 'INDEX.md':
                continue
            
            try:
                content = read_text(page_file)
                import re
                links = re.findall(r'\[\[([^\]]+)\]\]', content)
                
                for link in links:
                    if link not in valid_targets:
                        # 检查是否有相似匹配（子串匹配）
                        similar_found = False
                        for target in valid_targets:
                            if link in target or target in link:
                                similar_found = True
                                break
                        if not similar_found:
                            broken_links[page_file.name].append(link)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
        
        for page, links in broken_links.items():
            for link in links:
                self.issues.append({
                    'type': 'broken_link',
                    'page': page,
                    'detail': f'引用了不存在的页面: [[{link}]]',
                    'severity': 'warning',
                })

    def check_orphaned_pages(self) -> None:
        """检查孤立页面（没有被其他页面引用）"""
        logger.info('检查孤立页面...')
        
        page_files = [f for f in self.wiki_dir.iterdir() if f.is_file() and f.name not in ['INDEX.md', 'INDEX.json', 'HEALTH_REPORT.md', 'HEALTH_REPORT.json', '.gitkeep']]
        page_names = {f.name for f in page_files}
        referenced_pages = set()
        
        for page_file in page_files:
            if page_file.name == 'INDEX.md':
                continue
            
            try:
                content = read_text(page_file)
                import re
                links = re.findall(r'\[\[([^\]]+)\]\]', content)
                referenced_pages.update(link for link in links if link in page_names)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
        
        orphaned = page_names - referenced_pages - {'INDEX.md'}
        
        for page in orphaned:
            self.issues.append({
                'type': 'orphaned_page',
                'page': page,
                'detail': '该页面没有被其他页面引用',
                'severity': 'info',
            })

    def check_missing_summaries(self) -> None:
        """检查缺少摘要的页面"""
        logger.info('检查页面摘要...')
        
        page_files = [f for f in self.wiki_dir.iterdir() if f.is_file() and f.name not in ['INDEX.md', 'INDEX.json', 'HEALTH_REPORT.md', 'HEALTH_REPORT.json', '.gitkeep']]
        
        for page_file in page_files:
            if page_file.name == 'INDEX.md':
                continue
            
            try:
                content = read_text(page_file)
                # 检查是否有 > 引用格式的摘要
                if not content.split('\n\n')[1].startswith('>'):
                    self.issues.append({
                        'type': 'missing_summary',
                        'page': page_file.name,
                        'detail': '页面缺少摘要（应在第二段使用 > 引用）',
                        'severity': 'warning',
                    })
            except (IndexError, Exception) as e:
                logger.warning(f'检查 {page_file.name} 的摘要时出错: {e}')

    def check_duplicated_content(self) -> None:
        """检查重复内容"""
        logger.info('检查重复内容...')
        
        page_files = [f for f in self.wiki_dir.iterdir() if f.is_file() and f.name not in ['INDEX.md', 'INDEX.json', 'HEALTH_REPORT.md', 'HEALTH_REPORT.json', '.gitkeep']]
        contents = {}
        
        for page_file in page_files:
            if page_file.name == 'INDEX.md':
                continue
            
            try:
                content = read_text(page_file)
                # 生成简单的哈希对比
                content_hash = hash(content[:500])
                if content_hash not in contents:
                    contents[content_hash] = []
                contents[content_hash].append(page_file.name)
            except Exception as e:
                logger.warning(f'读取 {page_file.name} 失败: {e}')
        
        for pages in contents.values():
            if len(pages) > 1:
                for page in pages:
                    self.issues.append({
                        'type': 'duplicated_content',
                        'page': page,
                        'detail': f'可能与以下页面内容重复: {", ".join([p for p in pages if p != page])}',
                        'severity': 'info',
                    })

    def _generate_report(self) -> dict:
        """生成健康检查报告"""
        report = {
            'timestamp': datetime.now().isoformat(),
            'total_issues': len(self.issues),
            'issues_by_type': defaultdict(int),
            'issues': self.issues,
        }
        
        for issue in self.issues:
            report['issues_by_type'][issue['type']] += 1
        
        report['issues_by_type'] = dict(report['issues_by_type'])
        
        # 保存报告
        report_path = self.wiki_dir / 'HEALTH_REPORT.json'
        write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2))
        
        # 生成可读的 Markdown 报告
        md_report = self._format_report_markdown()
        md_report_path = self.wiki_dir / 'HEALTH_REPORT.md'
        write_text(md_report_path, md_report)
        
        logger.info(f'健康检查报告已生成，共发现 {len(self.issues)} 个问题')
        
        return report

    def _format_report_markdown(self) -> str:
        """生成 Markdown 格式的报告"""
        lines = [
            '# Wiki 健康检查报告\n',
            f'检查时间: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}\n',
            f'总问题数: {len(self.issues)}\n',
        ]
        
        # 分类统计
        issue_types = set(issue['type'] for issue in self.issues)
        for issue_type in sorted(issue_types):
            count = sum(1 for issue in self.issues if issue['type'] == issue_type)
            lines.append(f'- {issue_type}: {count}')
        
        lines.append('')
        
        # 详细问题列表
        if self.issues:
            lines.append('## 问题详情\n')
            
            for i, issue in enumerate(self.issues, 1):
                lines.append(f"### {i}. [{issue['severity'].upper()}] {issue['type']}")
                lines.append(f"**页面**: {issue['page']}")
                lines.append(f"**问题**: {issue['detail']}\n")
        else:
            lines.append('## 状态\n✅ wiki 健康状况良好！\n')
        
        return '\n'.join(lines)

    def _attempt_fixes(self) -> None:
        """尝试自动修复问题"""
        logger.info('尝试自动修复问题...')
        
        # 这里可以实现更复杂的修复逻辑
        # 例如：删除孤立页面、修复链接等
        
        for issue in self.issues:
            if issue['type'] == 'orphaned_page':
                # 可选：询问用户是否删除孤立页面
                logger.info(f"建议删除孤立页面: {issue['page']}")
