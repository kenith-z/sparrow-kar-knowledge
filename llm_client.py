import os
import json
import logging
from pathlib import Path
from typing import Optional


logger = logging.getLogger(__name__)


class LLMClientError(Exception):
    pass


class LLMClient:
    """抽象 LLM 客户端基类"""
    def __init__(self, backend: str = 'openai', api_key: Optional[str] = None, model: Optional[str] = None) -> None:
        self.backend = backend
        self.api_key = api_key or os.getenv(f'{backend.upper()}_API_KEY')
        self.model = model

    def answer(self, prompt: str, **kwargs) -> str:
        """调用 LLM 获取答案"""
        raise NotImplementedError('LLM 后端尚未实现。')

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
            result = self.answer(prompt)
            data = json.loads(result)
            return data.get('pages', [])[:top_k]
        except (json.JSONDecodeError, KeyError):
            return []


class OpenAIClient(LLMClient):
    """OpenAI 客户端实现"""
    def __init__(self, api_key: Optional[str] = None, model: str = 'gpt-3.5-turbo', base_url: Optional[str] = None) -> None:
        super().__init__('openai', api_key, model)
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

    def answer(self, prompt: str, **kwargs) -> str:
        """调用 OpenAI API"""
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
    def __init__(self, api_key: Optional[str] = None, model: str = 'claude-3-haiku-20240307') -> None:
        super().__init__('anthropic', api_key, model)
        if not self.api_key:
            raise LLMClientError('缺少 ANTHROPIC_API_KEY 环境变量')
        try:
            import anthropic
            self.client = anthropic.Anthropic(api_key=self.api_key)
        except ImportError:
            raise LLMClientError('请安装 anthropic 库: pip install anthropic')

    def answer(self, prompt: str, **kwargs) -> str:
        """调用 Anthropic API"""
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
    def __init__(self, model: str = 'llama2', base_url: str = 'http://localhost:11434') -> None:
        super().__init__('ollama', model=model)
        self.base_url = base_url
        try:
            import requests
            self.requests = requests
        except ImportError:
            raise LLMClientError('请安装 requests 库: pip install requests')

    def answer(self, prompt: str, **kwargs) -> str:
        """调用本地 Ollama 服务"""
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
    }
    
    if backend not in backends:
        raise LLMClientError(f'不支持的后端: {backend}，可选: {list(backends.keys())}')
    
    # 尝试从配置文件读取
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
