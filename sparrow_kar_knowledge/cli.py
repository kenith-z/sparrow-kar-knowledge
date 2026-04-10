import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys

from .archive import ArchiveManager, LLMArchiveSelector
from .builder import WikiBuilder
from .constants import LLM_CONFIG_FILE, LOGS_DIR_NAME, WIKI_DIR_NAME
from .file_ops import init_workspace, read_text
from .health import HealthChecker, get_pending_raw_update_files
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
    """把 CLI 传入路径统一解析为绝对路径。"""
    return Path(path_value or '.').resolve()


def _load_llm_config(root: Path) -> dict:
    """读取并校验 `config/llm_config.json` 的基础 JSON 结构。"""
    config_path = root / LLM_CONFIG_FILE
    if not config_path.exists():
        return {}

    try:
        data = json.loads(read_text(config_path))
    except json.JSONDecodeError as e:
        raise LLMClientError(f'配置文件 {config_path} 不是合法 JSON: {e}')

    if not isinstance(data, dict):
        raise LLMClientError(f'配置文件 {config_path} 的根节点必须是对象。')

    return data


def _precheck_llm_backend(root: Path, backend: str) -> None:
    """在真正创建客户端前做本地配置预检。"""
    if backend == 'mock':
        return

    config = _load_llm_config(root)
    backend_config = config.get(backend, {})
    config_path = root / LLM_CONFIG_FILE

    if backend_config is None:
        backend_config = {}
    if not isinstance(backend_config, dict):
        raise LLMClientError(f'配置文件 {config_path} 中 `{backend}` 配置必须是对象。')

    def _config_value(name: str) -> str:
        """统一提取并清理配置值，避免重复做空串判断。"""
        return str(backend_config.get(name, '') or '').strip()

    if 'model' in backend_config and not _config_value('model'):
        raise LLMClientError(f'配置文件 {config_path} 中 `{backend}.model` 不能为空。')

    if backend in {'openai', 'anthropic'}:
        env_name = f'{backend.upper()}_API_KEY'
        if 'api_key' in backend_config and not _config_value('api_key'):
            raise LLMClientError(f'配置文件 {config_path} 中 `{backend}.api_key` 不能为空。')

        if not _config_value('api_key') and not os.getenv(env_name, '').strip():
            raise LLMClientError(
                f'缺少 {backend} 的 API Key。请在 {config_path} 中配置 `{backend}.api_key`，'
                f'或设置环境变量 {env_name}。'
            )

    if backend == 'ollama' and 'base_url' in backend_config and not _config_value('base_url'):
        raise LLMClientError(f'配置文件 {config_path} 中 `ollama.base_url` 不能为空。')


def _create_root_llm_client(root: Path, backend: str):
    """先做配置预检，再构造指定后端的 LLM 客户端。"""
    _precheck_llm_backend(root, backend)
    return create_llm_client(backend, config_file=str(root / LLM_CONFIG_FILE))


def _configure_file_logging(root: Path) -> None:
    """为当前知识库目录配置滚动日志文件。"""
    logs_dir = root / LOGS_DIR_NAME
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / 'kb.log'
    root_logger = logging.getLogger()
    log_file_path = str(log_file.resolve())

    # 避免重复添加同一个文件处理器。
    for handler in root_logger.handlers:
        if isinstance(handler, logging.FileHandler) and getattr(handler, 'baseFilename', '') == log_file_path:
            return

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=1_048_576,
        backupCount=3,
        encoding='utf-8',
    )
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    root_logger.addHandler(file_handler)


def _print_pending_raw_update_warning(root: Path) -> None:
    """在查询类命令前提示 raw 与索引可能不一致。"""
    pending_files = get_pending_raw_update_files(root)
    if not pending_files:
        return

    preview = ', '.join(path.name for path in pending_files[:3])
    if len(pending_files) > 3:
        preview = f'{preview} 等'

    print(
        f'警告：检测到 {len(pending_files)} 个 raw 素材在上次 build/update 后有新增或修改：{preview}。'
    )
    print('建议先运行 `python kb.py update`，以免搜索和问答结果滞后。')


def _print_archive_plan(plan: dict) -> int:
    """打印归档预览，并返回真正可执行的归档目标数量。"""
    entries = plan.get('plan', [])
    unmatched_outputs = plan.get('unmatched_outputs', [])
    actionable_entries = 0

    if entries:
        print('archive 预览：\n')
        for index, entry in enumerate(entries, 1):
            output_name = entry.get('output', '(unknown)')
            question = entry.get('question', '')
            excerpt = str(entry.get('excerpt', '') or '').strip().splitlines()
            preview_line = excerpt[0][:120] if excerpt else '暂无摘要'
            targets = entry.get('targets', [])
            target_labels = []
            # 已归档目标只用于提示，不再计入可执行数量。
            for target in targets:
                page_name = target.get('page', '(unknown)')
                if target.get('already_archived'):
                    target_labels.append(f'{page_name} [已归档]')
                else:
                    actionable_entries += 1
                    target_labels.append(str(page_name))

            print(f'{index}. {output_name}')
            if question:
                print(f'   问题: {question}')
            print(f'   目标页面: {", ".join(target_labels)}')
            print(f'   摘要: {preview_line}')
            print()

    if unmatched_outputs:
        print(f'未匹配输出: {", ".join(unmatched_outputs)}')

    return actionable_entries


def _print_dry_run_report(report: dict) -> None:
    """格式化输出 build/update 的 dry-run 结果。"""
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
    """CLI 主入口，负责解析参数并分发子命令。"""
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
    archive_parser.add_argument('--yes', action='store_true', help='跳过确认，直接执行归档')

    args = parser.parse_args()
    command = args.command
    path = _resolve_root(getattr(args, 'path', '.'))

    try:
        # 每个子命令都在这里完成参数解释、客户端创建和结果输出。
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

            # 查询前先提醒 raw 变更，避免用户误以为结果已经同步。
            _print_pending_raw_update_warning(root)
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
            _print_pending_raw_update_warning(path)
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
            root = _resolve_root(args.path)
            if args.backend:
                try:
                    llm_client = _create_root_llm_client(root, args.backend)
                    selector = LLMArchiveSelector(llm_client, root / WIKI_DIR_NAME)
                except LLMClientError as e:
                    logger.error(str(e))
                    print(f'错误：{e}')
                    return

            manager = ArchiveManager(root, selector=selector)
            # 先预览归档计划，再决定是否真正落盘。
            plan = manager.plan()
            actionable_entries = _print_archive_plan(plan)
            if actionable_entries == 0:
                print('没有可归档的新记录')
                return

            if not args.yes:
                # 非交互环境下必须显式使用 --yes，避免脚本静默写回 wiki。
                if not sys.stdin.isatty():
                    print('检测到待归档内容。当前为非交互环境，请追加 `--yes` 后重新执行。')
                    return
                confirmed = input('输入 yes 确认将以上内容归档到 wiki: ').strip().lower()
                if confirmed != 'yes':
                    print('已取消 archive 操作')
                    return

            result = manager.archive().to_dict()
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
