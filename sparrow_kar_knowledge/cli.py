import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import sys
from datetime import datetime

from .archive import ArchiveManager, LLMArchiveSelector
from .builder import WikiBuilder
from .constants import (
    APP_VERSION,
    BACKUP_DIR_NAME,
    CONFIG_DIR_NAME,
    HEALTH_REPORT_JSON_FILE,
    HEALTH_REPORT_MD_FILE,
    INDEX_FILE,
    INDEX_JSON_FILE,
    KNOWLEDGE_BASE_FILE,
    LAST_UPDATE_FILE,
    LLM_CONFIG_EXAMPLE_FILE,
    LLM_CONFIG_FILE,
    LOGS_DIR_NAME,
    OUTPUTS_DIR_NAME,
    RAW_DIR_NAME,
    WIKI_DIR_NAME,
)
from .file_ops import (
    get_unique_subdirectory,
    init_workspace,
    list_backup_directories,
    list_raw_files,
    list_unsupported_raw_files,
    read_text,
)
from .health import HealthChecker, get_pending_raw_update_files
from .llm_client import LLMClientError, create_llm_client
from .qa import QASystem
from .search_engine import SearchEngine
from .wiki_manager import initialize_knowledge_base, iter_managed_wiki_pages, rebuild_index_from_wiki


logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
)
logger = logging.getLogger(__name__)


def _resolve_root(path_value: str | None) -> Path:
    """把 CLI 传入路径统一解析为绝对路径。"""
    return Path(path_value or '.').resolve()


def _require_existing_root(root: Path) -> bool:
    """确保知识库根目录存在。"""
    if root.exists() and root.is_dir():
        return True
    print(f'错误：知识库路径不存在或不是目录：{root}')
    return False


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


def _read_last_update_time(root: Path) -> float | None:
    """读取最后一次 build/update 时间戳。"""
    last_update_file = root / LAST_UPDATE_FILE
    if not last_update_file.exists():
        return None
    try:
        return float(read_text(last_update_file).strip())
    except (OSError, ValueError):
        return None


def _format_timestamp(timestamp: float | None) -> str:
    """格式化 Unix 时间戳。"""
    if timestamp is None:
        return '从未执行'
    return datetime.fromtimestamp(timestamp).strftime('%Y-%m-%d %H:%M:%S')


def _list_output_files(root: Path) -> list[Path]:
    """列出 outputs/ 中的普通输出文件。"""
    outputs_dir = root / OUTPUTS_DIR_NAME
    if not outputs_dir.exists():
        return []
    return sorted(
        [
            path
            for path in outputs_dir.iterdir()
            if path.is_file() and path.name != '.gitkeep'
        ]
    )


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


def _choose_build_behavior(root: Path, requested_clean: bool) -> str | None:
    """当 wiki 已有页面时，要求用户明确选择 build 行为。"""
    existing_pages = iter_managed_wiki_pages(root)
    if not existing_pages:
        return 'build_clean' if requested_clean else 'build'

    preview = ', '.join(page.stem for page in existing_pages[:5])
    if len(existing_pages) > 5:
        preview = f'{preview} 等'

    if not sys.stdin.isatty():
        print(
            f'检测到 wiki 中已有 {len(existing_pages)} 个页面（{preview}）。'
            '当前为非交互环境，请显式改用 `python kb.py update`，或在交互环境下重新执行 build 并选择处理方式。'
        )
        return None

    print(f'检测到 wiki 中已有 {len(existing_pages)} 个页面：{preview}')
    print('请选择后续操作：')
    print('1. 全部重新构建')
    print('2. 降级为 update 进行增量更新')
    print('3. 取消本次 build')
    if requested_clean:
        print('当前已传入 --clean，推荐选择 1。')

    choice = input('请输入 1/2/3: ').strip()
    if choice == '1':
        return 'build_clean'
    if choice == '2':
        return 'update'

    print('已取消 build 操作')
    return None


def _print_status(root: Path) -> None:
    """输出知识库状态概览。"""
    raw_files = list_raw_files(root)
    unsupported_raw_files = list_unsupported_raw_files(root)
    wiki_pages = iter_managed_wiki_pages(root)
    output_files = _list_output_files(root)
    backup_dirs = list_backup_directories(root)
    pending_files = get_pending_raw_update_files(root)
    last_update_time = _read_last_update_time(root)

    print('知识库状态：\n')
    print(f'- 根目录: {root}')
    print(f'- raw 素材数: {len(raw_files)}')
    print(f'- wiki 页面数: {len(wiki_pages)}')
    print(f'- outputs 文件数: {len(output_files)}')
    print(f'- 备份目录数: {len(backup_dirs)}')
    print(f'- 最近一次 build/update: {_format_timestamp(last_update_time)}')
    print(f'- 待同步 raw 文件数: {len(pending_files)}')
    print(f'- KNOWLEDGE_BASE.md: {"存在" if (root / KNOWLEDGE_BASE_FILE).exists() else "缺失"}')
    print(f'- llm_config.json: {"存在" if (root / LLM_CONFIG_FILE).exists() else "缺失"}')
    print(f'- llm_config.example.json: {"存在" if (root / LLM_CONFIG_EXAMPLE_FILE).exists() else "缺失"}')
    print(f'- wiki/INDEX.md: {"存在" if (root / WIKI_DIR_NAME / INDEX_FILE).exists() else "缺失"}')
    print(f'- wiki/INDEX.json: {"存在" if (root / WIKI_DIR_NAME / INDEX_JSON_FILE).exists() else "缺失"}')

    if unsupported_raw_files:
        preview = ', '.join(path.name for path in unsupported_raw_files[:5])
        if len(unsupported_raw_files) > 5:
            preview = f'{preview} 等'
        print(f'- 未支持的 raw 文件: {len(unsupported_raw_files)} 个（{preview}）')

    if backup_dirs:
        latest_backups = ', '.join(path.name for path in backup_dirs[:3])
        print(f'- 最近备份: {latest_backups}')

    if pending_files:
        preview = ', '.join(path.name for path in pending_files[:3])
        if len(pending_files) > 3:
            preview = f'{preview} 等'
        print(f'- 待同步预览: {preview}')


def _run_doctor(root: Path, backend: str | None = None) -> int:
    """执行本地环境与知识库配置自检。"""
    checks: list[dict] = []

    def add_check(level: str, title: str, detail: str) -> None:
        checks.append({'level': level, 'title': title, 'detail': detail})

    required_dirs = [
        RAW_DIR_NAME,
        WIKI_DIR_NAME,
        OUTPUTS_DIR_NAME,
        LOGS_DIR_NAME,
        BACKUP_DIR_NAME,
        CONFIG_DIR_NAME,
    ]
    for directory_name in required_dirs:
        directory_path = root / directory_name
        if directory_path.exists() and directory_path.is_dir():
            add_check('ok', f'目录 {directory_name}', '存在')
        else:
            add_check('error', f'目录 {directory_name}', '缺失')

    knowledge_base_path = root / KNOWLEDGE_BASE_FILE
    if knowledge_base_path.exists():
        add_check('ok', 'KNOWLEDGE_BASE.md', '存在')
    else:
        add_check('error', 'KNOWLEDGE_BASE.md', '缺失，建议先运行 `python kb.py init`')

    llm_config_example_path = root / LLM_CONFIG_EXAMPLE_FILE
    if llm_config_example_path.exists():
        add_check('ok', 'llm_config.example.json', '存在')
    else:
        add_check('warning', 'llm_config.example.json', '缺失，建议保留示例配置模板')

    config_path = root / LLM_CONFIG_FILE
    if config_path.exists():
        try:
            _load_llm_config(root)
            add_check('ok', 'llm_config.json', 'JSON 结构合法')
        except LLMClientError as e:
            add_check('error', 'llm_config.json', str(e))
    else:
        add_check('warning', 'llm_config.json', '未检测到，可改用环境变量或参考示例配置')

    raw_files = list_raw_files(root)
    add_check('ok', 'raw 素材', f'检测到 {len(raw_files)} 个受支持素材')

    unsupported_raw_files = list_unsupported_raw_files(root)
    if unsupported_raw_files:
        preview = ', '.join(path.name for path in unsupported_raw_files[:5])
        if len(unsupported_raw_files) > 5:
            preview = f'{preview} 等'
        add_check('warning', 'raw 素材格式', f'存在 {len(unsupported_raw_files)} 个未支持文件：{preview}')

    wiki_pages = iter_managed_wiki_pages(root)
    add_check('ok', 'wiki 页面', f'检测到 {len(wiki_pages)} 个页面')

    if wiki_pages and not (root / WIKI_DIR_NAME / INDEX_FILE).exists():
        add_check('warning', 'wiki/INDEX.md', '存在 wiki 页面但缺少目录索引')
    if wiki_pages and not (root / WIKI_DIR_NAME / INDEX_JSON_FILE).exists():
        add_check('warning', 'wiki/INDEX.json', '存在 wiki 页面但缺少结构化索引')

    pending_files = get_pending_raw_update_files(root)
    if pending_files:
        add_check('warning', 'raw 同步状态', f'有 {len(pending_files)} 个 raw 文件尚未同步到 wiki')
    else:
        add_check('ok', 'raw 同步状态', '未检测到待同步 raw 文件')

    backups = list_backup_directories(root)
    add_check('ok', 'wiki 备份', f'检测到 {len(backups)} 个备份目录')

    if backend:
        try:
            _precheck_llm_backend(root, backend)
            add_check('ok', f'后端 {backend}', '本地配置预检通过')
        except LLMClientError as e:
            add_check('error', f'后端 {backend}', str(e))

    print('doctor 检查结果：\n')
    level_labels = {'ok': 'OK', 'warning': 'WARN', 'error': 'ERROR'}
    for check in checks:
        label = level_labels[check['level']]
        print(f"[{label}] {check['title']}: {check['detail']}")

    errors = sum(1 for check in checks if check['level'] == 'error')
    warnings = sum(1 for check in checks if check['level'] == 'warning')
    print()
    print(f'汇总: {errors} 个错误，{warnings} 个警告')
    return 1 if errors else 0


def _list_backup_pages(backup_dir: Path) -> list[Path]:
    """列出单个备份目录中的页面文件。"""
    return sorted(
        [path for path in backup_dir.iterdir() if path.is_file() and path.suffix.lower() == '.md']
    )


def _print_restore_backups(root: Path) -> int:
    """打印可用备份列表。"""
    backups = list_backup_directories(root)
    if not backups:
        print('未找到可恢复的 wiki 备份')
        return 0

    print('可恢复的 wiki 备份：\n')
    for backup_dir in backups:
        pages = _list_backup_pages(backup_dir)
        print(f'- {backup_dir.name}: {len(pages)} 个页面')
    return len(backups)


def _resolve_backup_directory(root: Path, backup_name: str) -> Path | None:
    """把用户输入的备份名解析成 `wiki_backup/` 下的目录。"""
    normalized = Path((backup_name or '').strip()).name
    if not normalized or normalized != (backup_name or '').strip():
        return None
    candidate = root / BACKUP_DIR_NAME / normalized
    if not candidate.exists() or not candidate.is_dir():
        return None
    return candidate


def _restore_backup(root: Path, backup_dir: Path) -> dict:
    """把指定备份恢复到 wiki/，并重建索引。"""
    wiki_dir = root / WIKI_DIR_NAME
    backup_pages = _list_backup_pages(backup_dir)
    current_pages = iter_managed_wiki_pages(root)
    safety_backup = ''

    if current_pages:
        safety_dir = get_unique_subdirectory(root / BACKUP_DIR_NAME, suffix='_before_restore')
        safety_dir.mkdir(parents=True, exist_ok=True)
        for page in current_pages:
            shutil.copy(page, safety_dir / page.name)
        safety_backup = safety_dir.name

    for page in current_pages:
        page.unlink()

    for special_file in [INDEX_FILE, INDEX_JSON_FILE, HEALTH_REPORT_MD_FILE, HEALTH_REPORT_JSON_FILE]:
        special_path = wiki_dir / special_file
        if special_path.exists():
            special_path.unlink()

    for backup_page in backup_pages:
        shutil.copy(backup_page, wiki_dir / backup_page.name)

    index_data = rebuild_index_from_wiki(root)
    last_update_file = root / LAST_UPDATE_FILE
    if last_update_file.exists():
        last_update_file.unlink()

    return {
        'restored_pages': [page.name for page in backup_pages],
        'restored_page_count': len(backup_pages),
        'index_page_count': len(index_data.get('pages', [])),
        'safety_backup': safety_backup,
    }


def main() -> int:
    """CLI 主入口，负责解析参数并分发子命令。"""
    parser = argparse.ArgumentParser(
        description='个人知识库管理系统 CLI。',
        epilog='示例：python kb.py init . --name "我的知识库"',
    )
    parser.add_argument('--version', action='version', version=f'%(prog)s {APP_VERSION}')
    subparsers = parser.add_subparsers(dest='command', required=True)

    init_parser = subparsers.add_parser('init', help='初始化知识库骨架')
    init_parser.add_argument('path', nargs='?', default='.', help='目标目录，默认为当前目录')
    init_parser.add_argument('--name', default='个人知识库', help='知识库标题')
    init_parser.add_argument('--description', default='基于 LLM 的个人知识库管理系统。', help='知识库描述')
    init_parser.add_argument(
        '--topics', nargs='*', default=None,
        help='关注的子方向，多个用空格分隔，默认使用模板主题',
    )

    build_parser = subparsers.add_parser('build', help='全量构建 wiki')
    build_parser.add_argument('--path', default='.', help='知识库路径')
    build_parser.add_argument('--backend', default='openai', help='LLM 后端: openai, anthropic, ollama, mock')
    build_parser.add_argument('--clean', action='store_true', help='构建前清空现有 wiki')
    build_parser.add_argument('--dry-run', action='store_true', help='只预览将执行的动作，不写入文件')

    update_parser = subparsers.add_parser('update', help='增量更新 wiki')
    update_parser.add_argument('--path', default='.', help='知识库路径')
    update_parser.add_argument('--backend', default='openai', help='LLM 后端: openai, anthropic, ollama, mock')
    update_parser.add_argument('--dry-run', action='store_true', help='只预览将执行的动作，不写入文件')

    ask_parser = subparsers.add_parser('ask', help='提问并生成回答')
    ask_parser.add_argument('question', nargs='+', help='问题内容')
    ask_parser.add_argument('--path', default='.', help='知识库路径')
    ask_parser.add_argument('--backend', default='openai', help='LLM 后端: openai, anthropic, ollama, mock')
    ask_parser.add_argument('-o', '--output', help='保存输出的格式: markdown, marp, json')
    ask_parser.add_argument('--no-save', action='store_true', help='不保存到 outputs/')

    search_parser = subparsers.add_parser('search', help='搜索 wiki')
    search_parser.add_argument('query', nargs='+', help='搜索关键词')
    search_parser.add_argument('--path', default='.', help='知识库路径')

    health_parser = subparsers.add_parser('health', help='健康检查')
    health_parser.add_argument('--path', default='.', help='知识库路径')
    health_parser.add_argument('--backend', default='openai', help='LLM 后端: openai, anthropic, ollama, mock')
    health_parser.add_argument('--fix', action='store_true', help='尝试自动修复')

    archive_parser = subparsers.add_parser('archive', help='归档 outputs 内容到 wiki')
    archive_parser.add_argument('--path', default='.', help='知识库路径')
    archive_parser.add_argument('--backend', help='可选 LLM 后端: openai, anthropic, ollama, mock')
    archive_parser.add_argument('--yes', action='store_true', help='跳过确认，直接执行归档')

    doctor_parser = subparsers.add_parser('doctor', help='检查知识库结构和 LLM 配置')
    doctor_parser.add_argument('--path', default='.', help='知识库路径')
    doctor_parser.add_argument('--backend', help='可选后端预检: openai, anthropic, ollama, mock')

    status_parser = subparsers.add_parser('status', help='查看知识库当前状态')
    status_parser.add_argument('--path', default='.', help='知识库路径')

    restore_parser = subparsers.add_parser('restore', help='从 wiki_backup 恢复 wiki 页面')
    restore_parser.add_argument('backup', nargs='?', help='要恢复的备份目录名，可先用 --list 查看')
    restore_parser.add_argument('--path', default='.', help='知识库路径')
    restore_parser.add_argument('--list', action='store_true', help='列出可恢复的备份')
    restore_parser.add_argument('--yes', action='store_true', help='跳过确认，直接执行恢复')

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
            return 0

        if not _require_existing_root(path):
            return 1

        if command == 'build':
            _configure_file_logging(path)
            logger.info('执行命令: build')
            build_behavior = _choose_build_behavior(path, args.clean)
            if build_behavior is None:
                return 1
            try:
                llm_client = _create_root_llm_client(path, args.backend)
            except LLMClientError as e:
                logger.error(str(e))
                print(f'错误：{e}')
                return 1

            builder = WikiBuilder(path, llm_client)
            if build_behavior == 'update':
                report = builder.update_incremental(dry_run=args.dry_run)
                mode = 'update'
            else:
                report = builder.build_full(clean=(build_behavior == 'build_clean'), dry_run=args.dry_run)
                mode = 'build'
            if args.dry_run:
                _print_dry_run_report(report)
            else:
                print('wiki 更新完成' if mode == 'update' else 'wiki 构建完成')
            return 0

        if command == 'update':
            _configure_file_logging(path)
            logger.info('执行命令: update')
            try:
                llm_client = _create_root_llm_client(path, args.backend)
            except LLMClientError as e:
                logger.error(str(e))
                print(f'错误：{e}')
                return 1

            builder = WikiBuilder(path, llm_client)
            report = builder.update_incremental(dry_run=args.dry_run)
            if args.dry_run:
                _print_dry_run_report(report)
            else:
                print('wiki 更新完成')
            return 0

        if command == 'ask':
            _configure_file_logging(path)
            logger.info('执行命令: ask')
            try:
                llm_client = _create_root_llm_client(path, args.backend)
            except LLMClientError as e:
                logger.error(str(e))
                print(f'错误：{e}')
                return 1

            _print_pending_raw_update_warning(path)
            question = ' '.join(args.question)
            qa_system = QASystem(path, llm_client)
            answer, output_path = qa_system.answer_question(
                question,
                format_type=args.output or 'markdown',
                save=not args.no_save,
            )

            print('回答内容：\n')
            print(answer)
            print()

            if output_path:
                print(f'答案已保存到：{output_path}')
                insights = qa_system.get_suggested_insights(question, answer)
                if insights:
                    print(f'\n建议添加新页面: {", ".join(insights)}')
            return 0

        if command == 'search':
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
            return 0

        if command == 'health':
            _configure_file_logging(path)
            logger.info('执行命令: health')
            try:
                llm_client = _create_root_llm_client(path, args.backend)
            except LLMClientError as e:
                logger.error(str(e))
                print(f'错误：{e}')
                return 1

            checker = HealthChecker(path, llm_client)
            report = checker.run_checks(auto_fix=args.fix)

            print(f'健康检查完成，发现 {report["total_issues"]} 个问题')
            if report['total_issues'] > 0:
                print('详见: wiki/HEALTH_REPORT.md')
            return 0

        if command == 'archive':
            _configure_file_logging(path)
            logger.info('执行命令: archive')
            selector = None
            if args.backend:
                try:
                    llm_client = _create_root_llm_client(path, args.backend)
                    selector = LLMArchiveSelector(llm_client, path / WIKI_DIR_NAME)
                except LLMClientError as e:
                    logger.error(str(e))
                    print(f'错误：{e}')
                    return 1

            manager = ArchiveManager(path, selector=selector)
            plan = manager.plan()
            actionable_entries = _print_archive_plan(plan)
            if actionable_entries == 0:
                print('没有可归档的新记录')
                return 0

            if not args.yes:
                if not sys.stdin.isatty():
                    print('检测到待归档内容。当前为非交互环境，请追加 `--yes` 后重新执行。')
                    return 1
                confirmed = input('输入 yes 确认将以上内容归档到 wiki: ').strip().lower()
                if confirmed != 'yes':
                    print('已取消 archive 操作')
                    return 1

            result = manager.archive().to_dict()
            print('archive 归档完成')
            print(f"处理输出文件: {result['processed_outputs']}")
            print(f"新增归档记录: {result['archived_entries']}")
            print(f"已跳过已归档记录: {result['skipped_already_archived']}")
            if result['touched_pages']:
                print(f"更新页面: {', '.join(result['touched_pages'])}")
            if result['unmatched_files']:
                print(f"未匹配输出: {', '.join(result['unmatched_files'])}")
            return 0

        if command == 'doctor':
            return _run_doctor(path, backend=args.backend)

        if command == 'status':
            _print_status(path)
            return 0

        if command == 'restore':
            _configure_file_logging(path)
            logger.info('执行命令: restore')
            if args.list:
                _print_restore_backups(path)
                return 0

            if not args.backup:
                print('错误：请提供备份目录名，或先运行 `python kb.py restore --list` 查看可用备份。')
                return 1

            backup_dir = _resolve_backup_directory(path, args.backup)
            if backup_dir is None:
                print(f'错误：未找到备份目录 `{args.backup}`')
                return 1

            backup_pages = _list_backup_pages(backup_dir)
            current_pages = iter_managed_wiki_pages(path)
            print('restore 预览：\n')
            print(f'- 备份目录: {backup_dir.name}')
            print(f'- 当前 wiki 页面数: {len(current_pages)}')
            print(f'- 备份页面数: {len(backup_pages)}')

            if backup_pages:
                preview = ', '.join(page.stem for page in backup_pages[:5])
                if len(backup_pages) > 5:
                    preview = f'{preview} 等'
                print(f'- 备份页面预览: {preview}')

            print('- 恢复后会重建 INDEX.md / INDEX.json，并清除上次更新时间戳')

            if not args.yes:
                if not sys.stdin.isatty():
                    print('restore 会覆盖当前 wiki 页面。当前为非交互环境，请追加 `--yes` 后重新执行。')
                    return 1
                confirmed = input('输入 yes 确认恢复该备份: ').strip().lower()
                if confirmed != 'yes':
                    print('已取消 restore 操作')
                    return 1

            result = _restore_backup(path, backup_dir)
            print('restore 恢复完成')
            print(f"恢复页面数: {result['restored_page_count']}")
            print(f"重建索引页面数: {result['index_page_count']}")
            if result['safety_backup']:
                print(f"当前 wiki 已先备份到: {result['safety_backup']}")
            return 0

        print(f'未知命令: {command}')
        return 1

    except Exception as e:
        logger.error(f'执行命令失败: {e}')
        print(f'错误: {e}')
        return 1
