import argparse
import logging
from pathlib import Path

from file_ops import init_workspace
from wiki_manager import initialize_knowledge_base
from llm_client import create_llm_client, LLMClientError
from builder import WikiBuilder
from qa import QASystem
from health import HealthChecker
from search_engine import SearchEngine
from output_formatter import OutputFormatter


# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
)
logger = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(
        description='个人知识库管理系统 CLI。',
        epilog='示例：python kb.py init . --name "我的知识库"'
    )
    subparsers = parser.add_subparsers(dest='command', required=True)

    # init 命令
    init_parser = subparsers.add_parser('init', help='初始化知识库骨架')
    init_parser.add_argument('path', nargs='?', default='.', help='目标目录，默认为当前目录')
    init_parser.add_argument('--name', default='个人知识库', help='知识库标题')
    init_parser.add_argument('--description', default='基于 LLM 的个人知识库管理系统。', help='知识库描述')
    init_parser.add_argument(
        '--topics', nargs='*', default=None,
        help='关注的子方向，多个用空格分隔，默认使用模板主题'
    )

    # build 命令
    build_parser = subparsers.add_parser('build', help='全量构建 wiki')
    build_parser.add_argument('--path', default='.', help='知识库路径')
    build_parser.add_argument('--backend', default='openai', help='LLM 后端: openai, anthropic, ollama')
    build_parser.add_argument('--clean', action='store_true', help='构建前清空现有 wiki')

    # update 命令
    update_parser = subparsers.add_parser('update', help='增量更新 wiki')
    update_parser.add_argument('--path', default='.', help='知识库路径')
    update_parser.add_argument('--backend', default='openai', help='LLM 后端')

    # ask 命令
    ask_parser = subparsers.add_parser('ask', help='提问并生成回答')
    ask_parser.add_argument('question', nargs='+', help='问题内容')
    ask_parser.add_argument('--path', default='.', help='知识库路径')
    ask_parser.add_argument('--backend', default='openai', help='LLM 后端')
    ask_parser.add_argument('-o', '--output', help='保存输出的格式: markdown, marp, json')
    ask_parser.add_argument('--no-save', action='store_true', help='不保存到 outputs/')

    # search 命令
    search_parser = subparsers.add_parser('search', help='搜索 wiki')
    search_parser.add_argument('query', nargs='+', help='搜索关键词')
    search_parser.add_argument('--path', default='.', help='知识库路径')

    # health 命令
    health_parser = subparsers.add_parser('health', help='健康检查')
    health_parser.add_argument('--path', default='.', help='知识库路径')
    health_parser.add_argument('--backend', default='openai', help='LLM 后端')
    health_parser.add_argument('--fix', action='store_true', help='尝试自动修复')

    # archive 命令
    archive_parser = subparsers.add_parser('archive', help='归档 outputs 内容到 wiki')
    archive_parser.add_argument('--path', default='.', help='知识库路径')

    args = parser.parse_args()
    command = args.command
    path = Path(getattr(args, 'path', '.')).resolve()

    try:
        if command == 'init':
            init_workspace(path)
            topics = args.topics if args.topics else []
            initialize_knowledge_base(path, args.name, args.description, topics)
            print(f'✅ 已初始化知识库：{path}')
            print('📝 请将原始素材放入 raw/，然后运行：')
            print('   python kb.py build')
            return

        elif command == 'build':
            try:
                root = Path(args.path or '.')
                llm_client = create_llm_client(args.backend, config_file=str(root / 'config/llm_config.json'))
            except LLMClientError as e:
                logger.error(str(e))
                print(f'❌ {e}')
                return
            
            builder = WikiBuilder(root, llm_client)
            builder.build_full(clean=args.clean)
            print('✅ wiki 构建完成')

        elif command == 'update':
            try:
                root = Path(args.path or '.')
                llm_client = create_llm_client(args.backend, config_file=str(root / 'config/llm_config.json'))
            except LLMClientError as e:
                logger.error(str(e))
                print(f'❌ {e}')
                return
            
            builder = WikiBuilder(root, llm_client)
            builder.update_incremental()
            print('✅ wiki 更新完成')

        elif command == 'ask':
            try:
                root = Path(args.path or '.')
                llm_client = create_llm_client(args.backend, config_file=str(root / 'config/llm_config.json'))
            except LLMClientError as e:
                logger.error(str(e))
                print(f'❌ {e}')
                return
            
            question = ' '.join(args.question)
            qa_system = QASystem(root, llm_client)
            answer, output_path = qa_system.answer_question(
                question,
                format_type=args.output or 'markdown',
                save=not args.no_save
            )
            
            print('📚 回答内容：\n')
            print(answer)
            print()
            
            if output_path:
                print(f'✅ 答案已保存到：{output_path}')
                
                # 提示可能的新洞见
                insights = qa_system.get_suggested_insights(question, answer)
                if insights:
                    print(f'\n💡 建议添加新页面: {", ".join(insights)}')

        elif command == 'search':
            query = ' '.join(args.query)
            search_engine = SearchEngine(path)
            results = search_engine.search(query, limit=10)
            
            if results:
                print('🔍 搜索结果：\n')
                for i, result in enumerate(results, 1):
                    print(f"{i}. **{result['page']}** (相关性: {result['score']})")
                    print(f"   {result['summary']}\n")
            else:
                print('❌ 未找到相关页面')

        elif command == 'health':
            try:
                root = Path(args.path or '.')
                llm_client = create_llm_client(args.backend, config_file=str(root / 'config/llm_config.json'))
            except LLMClientError as e:
                logger.error(str(e))
                print(f'❌ {e}')
                return
            
            checker = HealthChecker(root, llm_client)
            report = checker.run_checks(auto_fix=args.fix)
            
            print(f'✅ 健康检查完成，发现 {report["total_issues"]} 个问题')
            if report['total_issues'] > 0:
                print('详见: wiki/HEALTH_REPORT.md')

        elif command == 'archive':
            print('⚠️  archive 命令尚未完全实现')

        else:
            print(f'❌ 未知命令: {command}')

    except Exception as e:
        logger.error(f'执行命令失败: {e}')
        print(f'❌ 错误: {e}')


if __name__ == '__main__':
    main()
