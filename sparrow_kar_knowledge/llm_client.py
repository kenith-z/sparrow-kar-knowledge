import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Optional


logger = logging.getLogger(__name__)


class LLMClientError(Exception):
    pass


class LLMClient:
    """抽象 LLM 客户端基类"""

    def __init__(
        self,
        backend: str = 'openai',
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        max_retries: int = 2,
        retry_base_delay: float = 0.5,
    ) -> None:
        """初始化通用后端参数、认证信息和调用统计。"""
        self.backend = backend
        self.api_key = api_key or os.getenv(f'{backend.upper()}_API_KEY')
        self.model = model
        self.max_retries = max(0, int(max_retries))
        self.retry_base_delay = max(0.0, float(retry_base_delay))
        self._stats = {
            'total_requests': 0,
            'successful_requests': 0,
            'failed_requests': 0,
            'total_attempts': 0,
            'retry_attempts': 0,
            'total_prompt_chars': 0,
            'last_error': '',
        }

    def answer(self, prompt: str, **kwargs) -> str:
        """调用 LLM 获取答案（带重试和统计）"""
        # 允许单次调用覆盖默认重试参数，但最终仍做边界保护。
        retries = kwargs.pop('max_retries', self.max_retries)
        base_delay = kwargs.pop('retry_base_delay', self.retry_base_delay)
        retries = max(0, int(retries))
        base_delay = max(0.0, float(base_delay))

        self._stats['total_requests'] += 1
        self._stats['total_prompt_chars'] += len(prompt or '')

        max_attempts = retries + 1
        last_error: Exception | None = None

        # 统一在基类里处理重试和统计，子类只专注一次实际调用。
        for attempt in range(1, max_attempts + 1):
            self._stats['total_attempts'] += 1
            try:
                result = self._answer_once(prompt, **kwargs)
                self._stats['successful_requests'] += 1
                self._stats['last_error'] = ''
                return result.strip() if isinstance(result, str) else str(result)
            except Exception as e:
                last_error = e
                if attempt >= max_attempts:
                    break

                self._stats['retry_attempts'] += 1
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(
                    'LLM 调用失败，准备重试 (%s/%s): %s',
                    attempt,
                    max_attempts,
                    e,
                )
                if delay > 0:
                    time.sleep(delay)

        self._stats['failed_requests'] += 1
        self._stats['last_error'] = str(last_error) if last_error else 'unknown'

        if isinstance(last_error, LLMClientError):
            raise last_error
        raise LLMClientError(f'{self.backend} 调用失败: {last_error}')

    def _answer_once(self, prompt: str, **kwargs) -> str:
        """单次调用，不包含重试。"""
        raise NotImplementedError('LLM 后端尚未实现。')

    def get_stats(self) -> dict:
        """获取调用统计。"""
        return dict(self._stats)

    def reset_stats(self) -> None:
        """重置调用统计。"""
        for key in self._stats:
            self._stats[key] = '' if key == 'last_error' else 0

    def summarize(self, texts: list[str]) -> str:
        """总结一组文本"""
        combined = '\n\n'.join(texts)
        prompt = f"请用 100 字以内总结以下内容:\n\n{combined}"
        return self.answer(prompt)

    def select_relevant_pages(self, question: str, page_summaries: dict[str, str], top_k: int = 5) -> list[str]:
        """根据问题从页面摘要中选择最相关的页面"""
        summaries_text = '\n'.join(
            f"- {page}: {summary}" for page, summary in page_summaries.items()
        )
        prompt = f"""根据以下问题，从页面列表中选出最相关的 {min(top_k, len(page_summaries))} 个页面。
返回 JSON 格式的页面列表，例: {{"pages": ["页面1", "页面2"]}}

问题: {question}

页面摘要:
{summaries_text}

请只返回 JSON，不要其他文字。"""
        try:
            result = self.answer(prompt, max_tokens=800)
            cleaned = self._extract_json_text(result)
            data = json.loads(cleaned)
            raw_pages = data.get('pages', [])
            if not isinstance(raw_pages, list):
                return []

            normalized_lookup = {
                self._normalize_page_name(name): name for name in page_summaries.keys()
            }
            selected_pages: list[str] = []
            for item in raw_pages:
                candidate = str(item).strip()
                normalized = self._normalize_page_name(candidate)
                matched = normalized_lookup.get(normalized)
                if matched and matched not in selected_pages:
                    selected_pages.append(matched)

            return selected_pages[:top_k]
        except (json.JSONDecodeError, KeyError, TypeError, LLMClientError):
            return []

    @staticmethod
    def _extract_json_text(text: str) -> str:
        """从可能带 Markdown 包装的文本中截取 JSON 主体。"""
        cleaned = (text or '').strip()
        if cleaned.startswith('```'):
            parts = cleaned.split('```')
            if len(parts) >= 2:
                cleaned = parts[1].strip()
                if cleaned.startswith('json'):
                    cleaned = cleaned[4:].strip()

        start_idx = cleaned.find('{')
        end_idx = cleaned.rfind('}')
        if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
            return cleaned[start_idx:end_idx + 1]

        return cleaned

    @staticmethod
    def _normalize_page_name(name: str) -> str:
        """把页面名统一归一化为不带后缀的小写形式。"""
        value = (name or '').strip()
        if value.lower().endswith('.md'):
            value = value[:-3]
        return value.lower()


class OpenAIClient(LLMClient):
    """OpenAI 客户端实现"""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = 'gpt-3.5-turbo',
        base_url: Optional[str] = None,
        max_retries: int = 2,
        retry_base_delay: float = 0.5,
    ) -> None:
        """初始化 OpenAI 客户端并兼容新旧 SDK。"""
        super().__init__(
            'openai',
            api_key,
            model,
            max_retries=max_retries,
            retry_base_delay=retry_base_delay,
        )
        self.base_url = base_url
        if not self.api_key:
            raise LLMClientError('缺少 OPENAI_API_KEY 环境变量')
        try:
            import openai
            self.openai = openai
            # 尝试使用新版本API
            if hasattr(openai, 'OpenAI'):
                self.client = openai.OpenAI(api_key=self.api_key, base_url=self.base_url)
                self.use_new_api = True
            else:
                # 旧版本API
                self.openai.api_key = self.api_key
                if self.base_url:
                    self.openai.api_base = self.base_url
                self.use_new_api = False
        except ImportError:
            raise LLMClientError('请安装 openai 库: pip install openai')

    def _answer_once(self, prompt: str, **kwargs) -> str:
        """调用 OpenAI API（单次）"""
        try:
            if self.use_new_api:
                # 新版本API (v1.x)
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": "你是一个知识库管理员，帮助用户整理和学习知识。"},
                        {"role": "user", "content": prompt}
                    ],
                    temperature=0.7,
                    max_tokens=kwargs.get('max_tokens', 2000),
                )
                return response.choices[0].message.content.strip()
            else:
                # 旧版本API (v0.x)
                response = self.openai.ChatCompletion.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": "你是一个知识库管理员，帮助用户整理和学习知识。"},
                        {"role": "user", "content": prompt}
                    ],
                    temperature=0.7,
                    max_tokens=kwargs.get('max_tokens', 2000),
                )
                return response.choices[0].message.content.strip()
        except Exception as e:
            raise LLMClientError(f'OpenAI API 调用失败: {e}')


class AnthropicClient(LLMClient):
    """Anthropic Claude 客户端实现"""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = 'claude-3-haiku-20240307',
        max_retries: int = 2,
        retry_base_delay: float = 0.5,
    ) -> None:
        """初始化 Anthropic 客户端。"""
        super().__init__(
            'anthropic',
            api_key,
            model,
            max_retries=max_retries,
            retry_base_delay=retry_base_delay,
        )
        if not self.api_key:
            raise LLMClientError('缺少 ANTHROPIC_API_KEY 环境变量')
        try:
            import anthropic
            self.client = anthropic.Anthropic(api_key=self.api_key)
        except ImportError:
            raise LLMClientError('请安装 anthropic 库: pip install anthropic')

    def _answer_once(self, prompt: str, **kwargs) -> str:
        """调用 Anthropic API（单次）"""
        try:
            message = self.client.messages.create(
                model=self.model,
                max_tokens=kwargs.get('max_tokens', 2000),
                messages=[
                    {"role": "user", "content": prompt}
                ]
            )
            return message.content[0].text.strip()
        except Exception as e:
            raise LLMClientError(f'Anthropic API 调用失败: {e}')


class OllamaClient(LLMClient):
    """本地 Ollama 客户端实现"""

    def __init__(
        self,
        model: str = 'llama2',
        base_url: str = 'http://localhost:11434',
        max_retries: int = 2,
        retry_base_delay: float = 0.5,
    ) -> None:
        """初始化本地 Ollama HTTP 客户端。"""
        super().__init__(
            'ollama',
            model=model,
            max_retries=max_retries,
            retry_base_delay=retry_base_delay,
        )
        self.base_url = base_url
        try:
            import requests
            self.requests = requests
        except ImportError:
            raise LLMClientError('请安装 requests 库: pip install requests')

    def _answer_once(self, prompt: str, **kwargs) -> str:
        """调用本地 Ollama 服务（单次）"""
        try:
            response = self.requests.post(
                f'{self.base_url}/api/generate',
                json={
                    'model': self.model,
                    'prompt': prompt,
                    'stream': False,
                },
                timeout=30
            )
            response.raise_for_status()
            return response.json().get('response', '').strip()
        except Exception as e:
            raise LLMClientError(f'Ollama 调用失败: {e}')


class MockClient(LLMClient):
    """离线 Mock 客户端实现，用于本地功能校验。"""

    def __init__(self, model: str = 'mock-v1') -> None:
        """初始化离线 mock 后端，默认不启用重试。"""
        super().__init__('mock', model=model, max_retries=0, retry_base_delay=0)

    def _answer_once(self, prompt: str, **kwargs) -> str:
        """按 prompt 特征返回固定结构，覆盖主要命令链路。"""
        if '返回 JSON 格式的页面列表' in prompt and '页面摘要' in prompt:
            pages = self._extract_pages_from_summary_prompt(prompt)
            return json.dumps({'pages': pages}, ensure_ascii=False)

        if '提取 2-3 个可以创建新 wiki 页面的核心洞见' in prompt:
            return json.dumps(
                {
                    'insights': [
                        {'concept': '核心概念梳理', 'description': '建议整理高频主题定义'},
                        {'concept': '知识关联补全', 'description': '建议补充页面间双向链接'},
                    ]
                },
                ensure_ascii=False,
            )

        # build/update 的 prompt 会进入这里，返回模拟动作列表。
        if '"actions"' in prompt and ('原始材料' in prompt or '新增/修改的素材内容' in prompt):
            actions = self._build_actions(prompt)
            return json.dumps({'actions': actions}, ensure_ascii=False)

        return '这是 mock 后端生成的本地回答，可用于命令链路校验。'

    def _build_actions(self, prompt: str) -> list[dict]:
        """从 build/update prompt 中提取素材块并生成模拟页面动作。"""
        blocks = self._extract_raw_blocks(prompt)
        actions: list[dict] = []

        for source_name, content in blocks:
            title = self._extract_title(source_name, content)
            filename = f'{title}.md'
            page_content = (
                f'# {title}\n\n'
                '> 这是由 mock 后端基于本地素材生成的摘要页面。\n\n'
                '## 来源\n'
                f'- [[{source_name}]]\n\n'
                '## 核心内容\n'
                '- 该内容用于离线功能验证，不依赖外部 API。\n\n'
                '## 相关概念\n'
                f'- [[{title}]]\n'
            )
            actions.append(
                {
                    'type': 'create_page',
                    'filename': filename,
                    'content': page_content,
                }
            )

        if actions:
            return actions

        # 如果 prompt 里没有可识别素材，则给出兜底页面，保证链路可继续测试。
        fallback_title = 'Mock示例页面'
        return [
            {
                'type': 'create_page',
                'filename': f'{fallback_title}.md',
                'content': (
                    f'# {fallback_title}\n\n'
                    '> mock 后端未检测到可解析素材，已生成默认页面。\n\n'
                    '## 来源\n'
                    '- [[unknown]]\n\n'
                    '## 核心内容\n'
                    '- 该页面用于保证 build/update 在离线模式下可运行。\n\n'
                    '## 相关概念\n'
                    '- [[离线校验]]\n'
                ),
            }
        ]

    @staticmethod
    def _extract_raw_blocks(prompt: str) -> list[tuple[str, str]]:
        """从 prompt 中提取 `【文件名】正文` 形式的素材块。"""
        pattern = re.compile(r'【([^\]】]+)】\n(.*?)(?=\n【|\Z)', re.DOTALL)
        blocks: list[tuple[str, str]] = []
        for name, content in pattern.findall(prompt):
            source_name = name.strip()
            if not source_name:
                continue
            blocks.append((source_name, content.strip()))
        return blocks

    @staticmethod
    def _extract_title(source_name: str, content: str) -> str:
        """优先用 Markdown 标题作为页面名，否则退回素材文件名。"""
        heading = re.search(r'^\s*#\s+(.+)$', content, flags=re.MULTILINE)
        raw_title = heading.group(1).strip() if heading else Path(source_name).stem.strip()
        sanitized = re.sub(r'[\\/:*?"<>|]', '_', raw_title).strip(' .')
        return sanitized or 'Untitled'

    @staticmethod
    def _extract_pages_from_summary_prompt(prompt: str) -> list[str]:
        """从页面摘要选择 prompt 中提取前若干个页面名作为 mock 结果。"""
        page_names = re.findall(r'^\s*-\s*([^:\n]+)\s*:', prompt, flags=re.MULTILINE)
        if not page_names:
            return []

        count_match = re.search(r'最相关的\s*(\d+)\s*个页面', prompt)
        top_k = int(count_match.group(1)) if count_match else 5
        top_k = max(1, top_k)

        selected: list[str] = []
        for name in page_names:
            candidate = name.strip()
            if candidate and candidate not in selected:
                selected.append(candidate)
            if len(selected) >= top_k:
                break

        return selected


def create_llm_client(backend: str = 'openai', config_file: str = 'config/llm_config.json', **kwargs) -> LLMClient:
    """工厂函数：创建 LLM 客户端
    
    Args:
        backend: LLM 后端名称 ('openai', 'anthropic', 'ollama')
        config_file: 配置文件路径，默认为 'config/llm_config.json'
        **kwargs: 其他参数，会覆盖配置文件中的设置
    """
    backends = {
        'openai': OpenAIClient,
        'anthropic': AnthropicClient,
        'ollama': OllamaClient,
        'mock': MockClient,
    }
    
    if backend not in backends:
        raise LLMClientError(f'不支持的后端: {backend}，可选: {list(backends.keys())}')
    
    # 先合并配置文件，再由显式 kwargs 覆盖，便于 CLI 注入局部参数。
    merged_kwargs = kwargs
    if config_file and os.path.exists(config_file):
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                config = json.load(f)
            backend_config = config.get(backend, {})
            # 合并配置，kwargs 优先级更高
            merged_kwargs = {**backend_config, **kwargs}
            logger.info(f'从配置文件 {config_file} 加载了 {backend} 配置')
        except (json.JSONDecodeError, IOError) as e:
            logger.warning(f'读取配置文件 {config_file} 失败: {e}，使用默认配置')
    
    return backends[backend](**merged_kwargs)
