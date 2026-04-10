# Repository Guidelines

## Product Model & Architecture Guardrails
本项目遵循“`raw/` + `wiki/` + `outputs/` + `config/KNOWLEDGE_BASE.md` + LLM”的极简模型。贡献代码时优先保持 Markdown 可读性和 Obsidian/VS Code 兼容性，不要轻易引入数据库、重型前端或复杂 RAG。`raw/` 是只读输入，`wiki/` 是 AI 维护的知识网络，`outputs/` 是问答与报告产物，`config/KNOWLEDGE_BASE.md` 是用户维护的知识库说明书；功能设计应默认“用户负责采集和提问，AI 负责整理和维护”，避免鼓励手工编辑 `wiki/`。

## Project Structure & Module Organization
`kb.py` 是根目录兼容入口，核心代码封装在 `sparrow_kar_knowledge/` 包内：`cli.py` 负责命令路由，`builder.py` 负责 `build/update`，`qa.py` 负责两阶段问答，`health.py` 负责健康检查，`search_engine.py` 维护倒排索引，`llm_client.py` 适配 OpenAI、Anthropic、Ollama，`output_formatter.py` 处理 Markdown/MARP/JSON 输出，`file_ops.py` 与 `wiki_manager.py` 负责文件和索引一致性，`constants.py` 维护路径常量。`help/` 中的 `思路.md`、`需求文档.md`、`ARCHITECTURE.md`、`QUICKSTART.md` 与根目录 `README.md` 是实现约束的主要来源。

## Build, Test, and Development Commands
- `python kb.py --help`：查看全部 CLI 子命令。
- `python kb.py init . --name "我的知识库"`：初始化骨架和 `config/KNOWLEDGE_BASE.md`。
- `python kb.py build --backend openai --clean`：全量重建 `wiki/`，清理前应保留备份语义。
- `python kb.py update --backend openai`：增量处理新增或修改的素材。
- `python kb.py search "异步编程"`：执行本地检索；`python kb.py ask "问题" --backend openai -o markdown`：问答并写入 `outputs/`。
- `python kb.py health --backend openai --fix`：检查断链、孤页、摘要缺失和重复内容。
- `python demo.py`：运行 Mock LLM 冒烟流程；`python -m compileall .`：做快速语法回归。

## Data Contracts & Naming
Wiki 页面应保持统一结构：标题、2 到 3 句摘要、`## 来源`、正文、`## 相关概念`，必要时保留“讨论与疑问”。相关主题使用 `[[概念名]]` 链接，并同步维护 `wiki/INDEX.md` 和 `wiki/INDEX.json`。输出文件继续使用 `YYYYMMDD_HHMM_问题摘要.md`；优质回答可以设计为回流到 `wiki/`，但当前 `archive` 仍属未完成能力。

## Coding Style & Testing
核心思路是奥卡姆剃刀原理（如无必要，勿增实体），遵循 PEP 8、4 空格缩进和 UTF-8编码。模块、函数、变量使用 `snake_case`，类名使用 `PascalCase`。保持职责分离，不要把 CLI、文件读写、检索和供应商分支混在一起；新增 LLM 后端时优先扩展 `sparrow_kar_knowledge/llm_client.py`。当前没有独立 `tests/` 目录，新增逻辑建议补到 `tests/test_<module>.py`，并至少验证 `build/search/ask/health` 中的一条主链路；涉及 LLM 的测试优先使用 openai接口。

## Commit, PR, and Security
提交信息建议用简短祈使句并带范围前缀，例如 `feat: add health report export`。PR 需写清变更目的、影响模块、已执行命令；若改了 CLI 输出、页面格式、索引结构或健康报告，请附示例输出。不要提交真实 API Key 或私有 `raw/` 内容，配置优先放环境变量或本地 `config/llm_config.json`。Windows powershell若出现中文或 emoji 编码问题，先执行 `chcp 65001`，或设置 `$env:PYTHONIOENCODING='utf-8'`，且忽略oh-my-posh的美化命令。
