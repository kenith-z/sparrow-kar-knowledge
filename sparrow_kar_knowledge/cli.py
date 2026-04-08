import argparse
import logging
from pathlib import Path

from .archive import LLMArchiveSelector, archive_outputs
from .builder import WikiBuilder
from .constants import LLM_CONFIG_FILE, LOGS_DIR_NAME, WIKI_DIR_NAME
from .file_ops import init_workspace
from .health import HealthChecker
from .llm_client import LLMClientError, create_llm_client
from .qa import QASystem
from .search_engine import SearchEngine
from .wiki_manager import initialize_knowledge_base


# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
)
logger = logging.getLogger(__name__)


def _resolve_root(path_value: str | None) -> Path:
    return Path(path_value or '.').resolve()


def _create_root_llm_client(root: Path, backend: str):
    return create_llm_client(backend, config_file=str(root / LLM_CONFIG_FILE))


def _configure_file_logging(root: Path) -> None:
    logs_dir = root / LOGS_DIR_NAME
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / 'kb.log'
    root_logger = logging.getLogger()
    log_file_path = str(log_file.resolve())

    for handler in root_logger.handlers:
        if isinstance(handler, logging.FileHandler) and getattr(handler, 'baseFilename', '') == log_file_path:
            return

    file_handler = logging.FileHandler(log_file, encoding='utf-8')
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    root_logger.addHandler(file_handler)


def _print_dry_run_report(report: dict) -> None:
    mode_label = '全量构建' if report.get('mode') == 'build' else '增量更新'
    print(f'{mode_label} dry-run 预览：')

    if report.get('clean_requested'):
        would_remove = report.get('would_remove_pages', [])
        print(f"- clean: 是，预计清理页面 {len(would_remove)} 个")
        if would_remove:
            print(f"- 将清理: {', '.join(would_remove)}")
        if report.get('would_backup'):
            print(f"- 预计备份到: {report.get('backup_target')}")

    changed_files = report.get('changed_files', [])
    if changed_files:
        print(f"- 变化素材: {', '.join(changed_files)}")

    raw_files = report.get('raw_files', [])
    if raw_files:
        print(f"- 输入素材: {', '.join(raw_files)}")

    actions = report.get('actions', [])
    if actions:
        print(f"- 预计执行动作: {len(actions)} 个")
        for action in actions:
            filename = action.get('filename', '(unknown)')
            summary = action.get('summary', '')
            print(f"  - {action.get('type', 'unknown')}: {filename}")
            if summary:
                print(f"    摘要: {summary[:80]}")
    else:
        print('- 没有需要执行的动作')

    index_pages = report.get('index_pages', [])
    if index_pages:
        print(f"- 预计索引页面: {', '.join(index_pages)}")

    print('- dry-run 不会修改 wiki、索引、时间戳或备份目录')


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
    build_parser.add_argument('--backend', default='openai', help='LLM 后端: openai, anthropic, ollama, mock')
    build_parser.add_argument('--clean', action='store_true', help='构建前清空现有 wiki')
    build_parser.add_argument('--dry-run', action='store_true', help='只预览将执行的动作，不写入文件')

    # update 命令
    update_parser = subparsers.add_parser('update', help='增量更新 wiki')
    update_parser.add_argument('--path', default='.', help='知识库路径')
    update_parser.add_argument('--backend', default='openai', help='LLM 后端: openai, anthropic, ollama, mock')
    update_parser.add_argument('--dry-run', action='store_true', help='只预览将执行的动作，不写入文件')

    # ask 命令
    ask_parser = subparsers.add_parser('ask', help='提问并生成回答')
    ask_parser.add_argument('question', nargs='+', help='问题内容')
    ask_parser.add_argument('--path', default='.', help='知识库路径')
    ask_parser.add_argument('--backend', default='openai', help='LLM 后端: openai, anthropic, ollama, mock')
    ask_parser.add_argument('-o', '--output', help='保存输出的格式: markdown, marp, json')
    ask_parser.add_argument('--no-save', action='store_true', help='不保存到 outputs/')

    # search 命令
    search_parser = subparsers.add_parser('search', help='搜索 wiki')
    search_parser.add_argument('query', nargs='+', help='搜索关键词')
    search_parser.add_argument('--path', default='.', help='知识库路径')

    # health 命令
    health_parser = subparsers.add_parser('health', help='健康检查')
    health_parser.add_argument('--path', default='.', help='知识库路径')
    health_parser.add_argument('--backend', default='openai', help='LLM 后端: openai, anthropic, ollama, mock')
    health_parser.add_argument('--fix', action='store_true', help='尝试自动修复')

    # archive 命令
    archive_parser = subparsers.add_parser('archive', help='归档 outputs 内容到 wiki')
    archive_parser.add_argument('--path', default='.', help='知识库路径')
    archive_parser.add_argument('--backend', help='可选 LLM 后端: openai, anthropic, ollama, mock')

    args = parser.parse_args()
    command = args.command
    path = _resolve_root(getattr(args, 'path', '.'))

    try:
        if command == 'init':
            init_workspace(path)
            _configure_file_logging(path)
            logger.info('执行命令: init')
            topics = args.topics if args.topics else []
            initialize_knowledge_base(path, args.name, args.description, topics)
            print(f'已初始化知识库：{path}')
            print('请将原始素材放入 raw/，然后运行：')
            print('   python kb.py build')
            return

        elif command == 'build':
            _configure_file_logging(path)
            logger.info('执行命令: build')
            try:
                root = _resolve_root(args.path)
                llm_client = _create_root_llm_client(root, args.backend)
            except LLMClientError as e:
                logger.error(str(e))
                print(f'错误：{e}')
                return
            
            builder = WikiBuilder(root, llm_client)
            report = builder.build_full(clean=args.clean, dry_run=args.dry_run)
            if args.dry_run:
                _print_dry_run_report(report)
            else:
                print('wiki 构建完成')

        elif command == 'update':
            _configure_file_logging(path)
            logger.info('执行命令: update')
            try:
                root = _resolve_root(args.path)
                llm_client = _create_root_llm_client(root, args.backend)
            except LLMClientError as e:
                logger.error(str(e))
                print(f'错误：{e}')
                return
            
            builder = WikiBuilder(root, llm_client)
            report = builder.update_incremental(dry_run=args.dry_run)
            if args.dry_run:
                _print_dry_run_report(report)
            else:
                print('wiki 更新完成')

        elif command == 'ask':
            _configure_file_logging(path)
            logger.info('执行命令: ask')
            try:
                root = _resolve_root(args.path)
                llm_client = _create_root_llm_client(root, args.backend)
            except LLMClientError as e:
                logger.error(str(e))
                print(f'错误：{e}')
                return
            
            question = ' '.join(args.question)
            qa_system = QASystem(root, llm_client)
            answer, output_path = qa_system.answer_question(
                question,
                format_type=args.output or 'markdown',
                save=not args.no_save
            )
            
            print('回答内容：\n')
            print(answer)
            print()
            
            if output_path:
                print(f'答案已保存到：{output_path}')
                
                # 提示可能的新洞见
                insights = qa_system.get_suggested_insights(question, answer)
                if insights:
                    print(f'\n建议添加新页面: {", ".join(insights)}')

        elif command == 'search':
            _configure_file_logging(path)
            logger.info('执行命令: search')
            query = ' '.join(args.query)
            search_engine = SearchEngine(path)
            results = search_engine.search(query, limit=10)
            
            if results:
                print('搜索结果：\n')
                for i, result in enumerate(results, 1):
                    print(f"{i}. **{result['page']}** (相关性: {result['score']})")
                    print(f"   {result['summary']}\n")
            else:
                print('未找到相关页面')

        elif command == 'health':
            _configure_file_logging(path)
            logger.info('执行命令: health')
            try:
                root = _resolve_root(args.path)
                llm_client = _create_root_llm_client(root, args.backend)
            except LLMClientError as e:
                logger.error(str(e))
                print(f'错误：{e}')
                return
            
            checker = HealthChecker(root, llm_client)
            report = checker.run_checks(auto_fix=args.fix)
            
            print(f'健康检查完成，发现 {report["total_issues"]} 个问题')
            if report['total_issues'] > 0:
                print('详见: wiki/HEALTH_REPORT.md')

        elif command == 'archive':
            _configure_file_logging(path)
            logger.info('执行命令: archive')
            selector = None
            if args.backend:
                try:
                    root = _resolve_root(args.path)
                    llm_client = _create_root_llm_client(root, args.backend)
                    selector = LLMArchiveSelector(llm_client, root / WIKI_DIR_NAME)
                except LLMClientError as e:
                    logger.error(str(e))
                    print(f'错误：{e}')
                    return

            result = archive_outputs(path, selector=selector)
            print('archive 归档完成')
            print(f"处理输出文件: {result['processed_outputs']}")
            print(f"新增归档记录: {result['archived_entries']}")
            print(f"已跳过已归档记录: {result['skipped_already_archived']}")
            if result['touched_pages']:
                print(f"更新页面: {', '.join(result['touched_pages'])}")
            if result['unmatched_files']:
                print(f"未匹配输出: {', '.join(result['unmatched_files'])}")

        else:
            print(f'未知命令: {command}')

    except Exception as e:
        logger.error(f'执行命令失败: {e}')
        print(f'错误: {e}')


if __name__ == '__main__':
    main()
