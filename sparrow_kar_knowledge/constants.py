from pathlib import Path

APP_VERSION = '0.2.0'
ROOT_DIR = Path('.')
RAW_DIR_NAME = 'raw'
WIKI_DIR_NAME = 'wiki'
OUTPUTS_DIR_NAME = 'outputs'
LOGS_DIR_NAME = 'logs'
BACKUP_DIR_NAME = 'wiki_backup'
CONFIG_DIR_NAME = 'config'
HELP_DIR_NAME = 'help'
KNOWLEDGE_BASE_FILE = Path(CONFIG_DIR_NAME) / 'KNOWLEDGE_BASE.md'
LLM_CONFIG_FILE = Path(CONFIG_DIR_NAME) / 'llm_config.json'
LLM_CONFIG_EXAMPLE_FILE = Path(CONFIG_DIR_NAME) / 'llm_config.example.json'
RAW_MANIFEST_FILE = Path(CONFIG_DIR_NAME) / '.raw_manifest.json'
INDEX_FILE = 'INDEX.md'
INDEX_JSON_FILE = 'INDEX.json'
HEALTH_REPORT_MD_FILE = 'HEALTH_REPORT.md'
HEALTH_REPORT_JSON_FILE = 'HEALTH_REPORT.json'
LAST_UPDATE_FILE = Path(CONFIG_DIR_NAME) / '.last_update'
SUPPORTED_RAW_EXTENSIONS = ('.md', '.txt')

DEFAULT_TOPICS = [
    '主题一：知识库目标',
    '主题二：原始素材采集',
    '主题三：Wiki 自动维护',
    '主题四：问答与输出',
]
