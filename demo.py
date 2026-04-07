"""
演示脚本：展示知识库管理系统的功能

这个脚本使用 Mock LLM 后端演示完整的工作流程。
"""

import json
import sys
from pathlib import Path
import tempfile
import shutil

# 添加项目目录到 Python 路径
project_dir = Path(__file__).parent
sys.path.insert(0, str(project_dir))

from llm_client import LLMClient
from builder import WikiBuilder
from qa import QASystem
from health import HealthChecker
from search_engine import SearchEngine
from file_ops import write_text, init_workspace
from wiki_manager import initialize_knowledge_base


class MockLLMClient(LLMClient):
    """Mock LLM 客户端，用于演示"""
    
    def __init__(self):
        super().__init__('mock')
    
    def answer(self, prompt: str, **kwargs) -> str:
        """返回模拟答案"""
        
        # 模拟聚类和生成 wiki 页面
        if '原始材料' in prompt and '操作列表' in prompt:
            return json.dumps({
                "actions": [
                    {
                        "type": "create_page",
                        "filename": "Python异步编程.md",
                        "content": "# Python 异步编程\n\n> 异步编程是一种编程范式，允许在单个线程中处理多个并发操作。\n\n## 来源\n- 一文学会 Python 异步编程\n\n## 核心概念\n\n### async/await\n`async` 定义异步函数，`await` 暂停执行等待 coroutine。\n\n### 事件循环\n事件循环是异步编程的核心，管理所有待执行的任务。\n\n## 相关概念\n- [[Python装饰器]]\n- [[性能优化]]\n"
                    },
                    {
                        "type": "create_page",
                        "filename": "Python装饰器.md",
                        "content": "# Python 装饰器\n\n> 装饰器是一个函数，它接收另一个函数作为参数，并返回一个增强的函数。\n\n## 来源\n- 优雅的代码增强术：Python 装饰器完全指南\n\n## 应用场景\n\n### 日志记录\n在函数执行前后记录信息。\n\n### 性能监测\n测量函数执行时间。\n\n## 相关概念\n- [[Python异步编程]]\n"
                    },
                    {
                        "type": "create_page",
                        "filename": "FastAPI框架.md",
                        "content": "# FastAPI 框架\n\n> FastAPI 是一个现代的 Python 网络框架，用于构建 API。\n\n## 来源\n- FastAPI 从入门到生产\n\n## 特点\n\n- 高性能\n- 自动生成 API 文档\n- 类型检查\n- 异步支持\n\n## 相关概念\n- [[Python异步编程]]\n"
                    }
                ]
            })
        
        # 模拟问答
        elif '问题' in prompt and '知识库' in prompt:
            return '根据知识库内容，异步编程在 Python 中通过 async/await 语法实现。\\n\\n**核心机制**：\\n1. `async def` 定义异步函数\\n2. `await` 暂停执行，等待 coroutine 完成\\n3. 事件循环管理所有任务调度\\n\\n**优势**：\\n- 单线程处理多个并发操作\\n- 避免线程开销\\n- 适合 I/O 密集型任务\\n\\nFastAPI 框架充分利用了 Python 的异步特性，提供了高性能的 API 开发体验。'
        
        # 模拟关键词提取
        elif '提取' in prompt or '概念' in prompt:
            return json.dumps({
                "insights": [
                    {"concept": "事件循环", "description": "异步编程的核心机制"},
                    {"concept": "协程", "description": "异步函数的执行对象"}
                ]
            })
        
        return '这是一个示例回答。'


def demo_workflow():
    """演示完整工作流程"""
    
    print('=' * 60)
    print('🚀 个人知识库管理系统 - 功能演示')
    print('=' * 60)
    print()
    
    # 1. 创建临时知识库
    print('📁 [步骤 1] 初始化知识库...')
    with tempfile.TemporaryDirectory() as tmpdir:
        kb_root = Path(tmpdir)
        
        init_workspace(kb_root)
        initialize_knowledge_base(kb_root, 'Python 学习库', 'Python 相关技术知识库', [
            'Python 基础与进阶',
            '异步编程',
            '框架与工具'
        ])
        print(f'✅ 知识库已初始化到: {kb_root}')
        print()
        
        # 2. 添加原始素材
        print('📝 [步骤 2] 添加原始素材...')
        raw_dir = kb_root / 'raw'
        
        sample_files = {
            '异步编程入门.md': '# Python 异步编程\n\nasync/await 是现代 Python 编程的重要特性，允许在单个线程中处理多个并发操作。',
            '装饰器指南.md': '# Python 装饰器\n\n装饰器通过高阶函数实现代码重用和功能扩展，是 Python 中的重要设计模式。',
            'FastAPI教程.md': '# FastAPI 框架\n\nFastAPI 提供了高性能的异步 Web 框架，适合构建现代 API 服务。',
            'Pandas数据清洗.md': '# Pandas 数据处理\n\nPandas 是数据科学中的必备工具，提供了强大的数据清洗和转换功能。'
        }
        
        for filename, content in sample_files.items():
            write_text(raw_dir / filename, content)
        print(f'✅ 已添加 {len(sample_files)} 个原始文件')
        print()
        
        # 3. 构建 Wiki
        print('🔨 [步骤 3] 使用 LLM 构建 Wiki...')
        llm_client = MockLLMClient()
        builder = WikiBuilder(kb_root, llm_client)
        builder.build_full(clean=True)
        print('✅ Wiki 构建完成')
        print()
        
        # 4. 搜索功能演示
        print('🔍 [步骤 4] 测试搜索功能...')
        search_engine = SearchEngine(kb_root)
        results = search_engine.search('异步', limit=3)
        
        if results:
            print(f'找到 {len(results)} 个相关页面:')
            for result in results:
                print(f'  - {result["page"]} (相关性: {result["score"]})')
        print()
        
        # 5. 健康检查
        print('🏥 [步骤 5] 执行健康检查...')
        checker = HealthChecker(kb_root, llm_client)
        report = checker.run_checks()
        print(f'✅ 检查完成，发现 {report["total_issues"]} 个问题')
        
        if report['issues_by_type']:
            print('问题分类:')
            for issue_type, count in report['issues_by_type'].items():
                print(f'  - {issue_type}: {count}')
        print()
        
        # 6. 问答功能
        print('💬 [步骤 6] 测试问答功能...')
        qa_system = QASystem(kb_root, llm_client)
        question = 'Python 中的异步编程有什么优势?'
        answer, output_path = qa_system.answer_question(question, save=False)
        print(f'问题: {question}')
        print(f'回答: {answer[:200]}...')
        print()
        
        # 7. 显示生成的文件
        print('📊 [步骤 7] 生成的文件结构:')
        wiki_dir = kb_root / 'wiki'
        if wiki_dir.exists():
            print('wiki/ 目录内容:')
            for md_file in sorted(wiki_dir.glob('*.md')):
                size = md_file.stat().st_size
                print(f'  - {md_file.name} ({size} bytes)')
    
    print()
    print('=' * 60)
    print('✅ 演示完成！系统功能正常')
    print('=' * 60)
    print()
    print('📖 使用说明:')
    print('  1. 初始化: python kb.py init [路径]')
    print('  2. 构建:   python kb.py build --backend openai')
    print('  3. 提问:   python kb.py ask "你的问题"')
    print('  4. 搜索:   python kb.py search "关键词"')
    print('  5. 检查:   python kb.py health --backend openai')


if __name__ == '__main__':
    demo_workflow()
