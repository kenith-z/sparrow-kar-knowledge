# 系统架构文档

## 总体设计

本项目遵循"三个文件夹 + 一个说明书 + 一个 AI"的极简设计哲学。

```
个人知识库 = raw/ + wiki/ + outputs/ + config/KNOWLEDGE_BASE.md + LLM
```

### 三个文件夹的职责

| 文件夹 | 用途 | 权限 | 说明 |
|------|------|------|------|
| `raw/` | 原始素材 | LLM 只读 | 用户采集的所有原始文档，AI 不能修改 |
| `wiki/` | 知识网络 | AI 读写 | AI 维护的结构化知识页面，体现知识的组织和关联 |
| `outputs/` | 问答结果 | AI 可写 | 系统生成的答案、分析、报告等 |

### config/KNOWLEDGE_BASE.md 的作用

这个文件是知识库的"规则手册"：

```markdown
# 知识库主题
例如：AI 产品设计与技术原理

# 目录结构
- raw/: 原始素材
- wiki/: AI 维护的知识网络
- outputs/: 问答与摘要结果

# 工作规则
1. 每个话题一个 .md 文件
2. 第一段必须有摘要
3. 相关概念用 [[链接]] 连接
4. 维护 INDEX.md

# 我关注的方向
- 方向1
- 方向2
- ...
```

AI 依据这个文件来理解知识库的目标、规范和用户关注的方向。

### LLM 的角色

LLM 扮演"知识库管理员"的角色：

- 📖 **阅读**：理解 `raw/` 中的素材
- 🏗️ **组织**：将素材聚类为概念，创建 `wiki/` 页面
- 🔗 **链接**：建立页面间的关联
- 🤔 **问答**：根据 `wiki/` 回答用户问题
- 🏥 **维护**：检查和修复知识网络的问题

## 核心模块

## UML 视图

### 1. 核心类图

```mermaid
classDiagram
    class CLI {
        +main()
    }

    class WikiBuilder {
        +build_full(clean, dry_run)
        +update_incremental(dry_run)
    }

    class QASystem {
        +answer_question(question, format_type, save)
        +get_suggested_insights(question, answer)
    }

    class SearchEngine {
        +build_index()
        +search(query, limit)
        +get_page_summary(page_name)
    }

    class HealthChecker {
        +run_checks(auto_fix)
        +check_broken_links()
        +check_stale_pages()
    }

    class ArchiveManager {
        +plan()
        +archive()
    }

    class OutputFormatter {
        +format_markdown(content, title, system_prompt)
        +format_marp(content, title)
        +format_json(data)
        +save_answer(root, question, answer, format_type)
    }

    class LLMClient {
        <<abstract>>
        +answer(prompt, **kwargs)
        +select_relevant_pages(question, page_summaries, top_k)
        +summarize(texts)
    }

    class OpenAIClient
    class AnthropicClient
    class OllamaClient
    class MockClient

    CLI --> WikiBuilder
    CLI --> QASystem
    CLI --> HealthChecker
    CLI --> ArchiveManager
    QASystem --> SearchEngine
    QASystem --> OutputFormatter
    QASystem --> LLMClient
    WikiBuilder --> LLMClient
    HealthChecker --> LLMClient
    ArchiveManager --> LLMClient
    OpenAIClient --|> LLMClient
    AnthropicClient --|> LLMClient
    OllamaClient --|> LLMClient
    MockClient --|> LLMClient
```

说明：
- 这张图对应当前 CLI 主链路，体现命令路由、问答、构建、归档和健康检查之间的依赖关系。
- `LLMClient` 是统一抽象层，所有具体后端都通过继承它接入主流程。

### 2. ask 命令时序图

```mermaid
sequenceDiagram
    participant User as 用户
    participant CLI as cli.py
    participant QA as QASystem
    participant Search as SearchEngine
    participant LLM as LLMClient
    participant Out as OutputFormatter

    User->>CLI: python kb.py ask "问题"
    CLI->>CLI: 解析参数/预检配置/提醒 raw 待同步
    CLI->>QA: answer_question(question)
    QA->>Search: build_index()
    QA->>Search: search(question)
    Search-->>QA: 候选页面
    QA->>LLM: select_relevant_pages(...)
    LLM-->>QA: 精选页面
    QA->>QA: 按预算截断上下文
    QA->>LLM: answer(prompt)
    alt LLM 成功
        LLM-->>QA: 生成答案
    else LLM 失败
        QA->>QA: 退化为搜索摘要说明
    end
    QA->>Out: save_answer(...)
    Out-->>QA: 输出文件路径
    QA-->>CLI: 答案 + 路径
    CLI-->>User: 打印结果
```

说明：
- 图中包含当前实现里的上下文预算控制、失败降级和保存输出这三步。
- 如果用户传 `--no-save`，则 `OutputFormatter.save_answer(...)` 这一步会被跳过。

### 3. archive 命令时序图

```mermaid
sequenceDiagram
    participant User as 用户
    participant CLI as cli.py
    participant AM as ArchiveManager
    participant Selector as ArchiveSelector/LLMArchiveSelector
    participant Wiki as wiki/*.md

    User->>CLI: python kb.py archive [--yes]
    CLI->>AM: plan()
    AM->>Selector: select_pages(...) 
    Selector-->>AM: 目标页面
    AM-->>CLI: 归档预览计划
    CLI-->>User: 展示输出摘要/目标页/已归档状态
    alt 用户确认或 --yes
        CLI->>AM: archive()
        AM->>Wiki: 追加归档记录 + metadata
        Wiki-->>AM: 写入完成
        AM-->>CLI: 归档结果统计
        CLI-->>User: 打印处理结果
    else 用户取消
        CLI-->>User: 取消归档
    end
```

说明：
- 这张图对应当前代码中的“先预览、后确认、再写入”流程。
- 归档时会写入 `ARCHIVE_ID`、`source: ai-generated` 和 `archived_date`，用于幂等和来源追踪。

### 1. LLM 客户端 (`sparrow_kar_knowledge/llm_client.py`)

**职责**：抽象不同 LLM 后端的接口

```
┌─────────────────────────────┐
│    LLMClient (抽象类)       │
├─────────────────────────────┤
│ + answer(prompt) -> str     │
│ + summarize(texts) -> str   │
│ + select_relevant_pages()   │
└──────────┬──────────────────┘
           │
    ┌──────┴─────────┬──────────────────┐
    │                │                  │
┌───▼────┐   ┌──────▼────┐   ┌────────▼─┐
│OpenAI  │   │Anthropic  │   │ Ollama   │
│Client  │   │ Client    │   │ Client   │
└────────┘   └───────────┘   └──────────┘
```

**支持的后端**：
- OpenAI / OpenAI 兼容接口
- Anthropic Claude
- 本地 Ollama 模型
- 离线 Mock 后端（用于命令链路验证）

### 2. 文件操作 (`sparrow_kar_knowledge/file_ops.py`)

**职责**：抽象文件系统操作

```python
# 核心函数
init_workspace(root)          # 初始化目录结构
write_text(path, text)        # 写文件
read_text(path) -> str        # 读文件
list_raw_files(root) -> List  # 列出原始文件
```

### 3. Wiki 管理 (`sparrow_kar_knowledge/wiki_manager.py`)

**职责**：管理 wiki 页面的格式规范和索引

```python
class WikiManager:
    - knowledge_base_template()  # 生成 config/KNOWLEDGE_BASE.md
    - index_template()           # 生成 INDEX.md
    - initialize_knowledge_base() # 初始化知识库
```

生成的页面格式：

```markdown
# 概念名

> 摘要：...[2-3句]

## 来源
- [[来源页面]]

## 核心内容
...

## 相关概念
- [[概念1]]
- [[概念2]]
```

### 4. Wiki 构建 (`sparrow_kar_knowledge/builder.py`)

**职责**：实现 build 和 update 命令的逻辑

```
WikiBuilder
├── build_full(clean=False)
│   ├── 读取所有 raw/ 文件
│   ├── 调用 LLM 进行聚类
│   ├── 生成 wiki 页面
│   ├── 把本轮页面集合作为 authoritative 结果
│   ├── 清理未保留的旧页面
│   └── 更新 INDEX 文件 / 输出 dry-run 预览
│
└── update_incremental()
    ├── 扫描 raw/ 变化
    ├── 比较 .raw_manifest.json 检测删除/重命名
    ├── 仅处理新增/修改的文件
    ├── 优先复用现有 wiki 页面做 update_page
    └── 避免全量重写 / 支持 dry-run 预览
```

**LLM Prompt 示例**：

```
你是知识库管理员。规则：[规则列表]

原始材料：
[文件内容片段]

请生成以下 JSON：
{
  "actions": [
    {
      "type": "create_page",
      "filename": "页面名.md",
      "content": "# 页面名\n\n> 摘要\n\n..."
    }
  ]
}
```

### 5. 搜索引擎 (`sparrow_kar_knowledge/search_engine.py`)

**职责**：构建和维护倒排索引

**工作流程**：

```
构建索引
├── 扫描所有 wiki 页面
├── 分词（简单中英文支持）
├── 构建倒排表：词 -> 页面集合
└── 存储摘要和关键词

搜索查询
├── 分词查询
├── 查表得到候选页面
├── 按相关性评分排序
└── 返回 Top-K 结果
```

**示例**：

```python
search_engine = SearchEngine(root)
results = search_engine.search("Python 异步", limit=5)
# 返回：[{"page": "Python异步编程", "score": 3, "summary": "..."}]
```

### 6. 问答系统 (`sparrow_kar_knowledge/qa.py`)

**职责**：实现 ask 命令的完整流程

```
QASystem
├── answer_question(question)
│   ├── 第1步：search_engine.search(question)
│   │        → 获取相关页面列表
│   ├── 第2步：llm.select_relevant_pages()
│   │        → 精选 3-5 个最相关的页面
│   ├── 第3步：读取完整页面内容
│   ├── 第4步：组装 prompt 调用 LLM
│   └── 第5步：保存答案到 outputs/
│
└── get_suggested_insights(question, answer)
    └── 从答案中提取可作为新页面的洞见
```

**两阶段检索**：

1. **快速阶段**：使用倒排索引快速定位候选页面
2. **精选阶段**：调用 LLM 从候选页面中精选最相关的

这样做的优势：
- ✅ 避免把整个 wiki 提给 LLM（成本低）
- ✅ 提供精确的上下文（质量高）

### 7. 健康检查 (`sparrow_kar_knowledge/health.py`)

**职责**：检查 wiki 的质量问题

**检查项**：

```
HealthChecker
├── check_broken_links()
│   └── 找出引用了不存在页面或素材的 [[链接]]
├── check_orphaned_pages()
│   └── 找出没被任何页面引用的页面
├── check_missing_summaries()
│   └── 检查页面开头是否有摘要
├── check_duplicated_content()
│   └── 检测内容相似或重复的页面
├── check_unreferenced_raw_files()
│   └── 找出未被 wiki 引用的 raw 素材
├── check_stale_pages()
│   └── 检查原始素材更新后未同步的页面
└── check_contradictions_with_llm()
    └── 通过 LLM 检测潜在矛盾，失败时自动降级
```

补充：
- `health --fix` 修改页面后，会立即重建 `INDEX.md` / `INDEX.json`，保证索引与正文一致。

**输出**：

```
wiki/HEALTH_REPORT.md       # 可读格式
wiki/HEALTH_REPORT.json     # 结构化数据
{
  "timestamp": "2025-02-18T14:32:00",
  "total_issues": 5,
  "issues": [
    {
      "type": "broken_link",
      "page": "页面名",
      "detail": "...",
      "severity": "warning"
    }
  ]
}
```

### 8. 输出格式化 (`sparrow_kar_knowledge/output_formatter.py`)

**职责**：生成不同格式的输出

```python
OutputFormatter
├── format_markdown(content)  # → .md 文件
├── format_marp(content)      # → 幻灯片 .md
├── format_json(data)         # → JSON
└── save_answer()             # 保存到 outputs/
```

### 9. 归档回流 (`sparrow_kar_knowledge/archive.py`)

**职责**：将 `outputs/` 中的优质结果归档回 wiki 页面

```
ArchiveManager
├── 扫描 outputs/ 中的 .md/.txt/.json
├── 优先使用显式 [[页面]] 链接定位目标
├── 可选使用 LLM 在候选页面中精选目标
├── 回退到本地规则匹配页面
├── 追加到页面的 ## 讨论与疑问
├── 写回后重建 INDEX.md / INDEX.json
└── 通过归档标记保证幂等
```

### 10. 主程序 (`kb.py` + `sparrow_kar_knowledge/cli.py`)

**职责**：CLI 入口和命令路由

```
kb.py
├── init        → 初始化知识库
├── status      → 查看知识库状态
├── doctor      → 检查目录与配置
├── build       → 全量构建 wiki（已有页面时先确认）
├── update      → 增量更新 wiki
├── ask         → 提问
├── search      → 搜索
├── health      → 健康检查
├── archive     → 归档输出
└── restore     → 恢复历史备份
```

## 数据流

### 初始化流程

```
用户运行 init
    ↓
create_workspace()
├── 创建目录结构
└── 生成 .gitkeep 文件
    ↓
initialize_knowledge_base()
├── 生成 config/KNOWLEDGE_BASE.md
├── 生成 config/llm_config.example.json
├── 生成 wiki/INDEX.md
└── 完成！
```

### 构建流程

```
用户运行 build
    ↓
WikiBuilder.build_full()
├── list_raw_files() → 读取所有 raw/ 文件
├── 调用 LLM
│   └── 输入：原始文件内容 + 知识库规则
│   └── 输出：JSON 操作列表
├── 执行操作
│   ├── 创建 wiki 页面
│   ├── 清理未保留的旧页面
│   ├── 提取摘要和关键词
│   └── 生成 INDEX.json
└── 更新索引
    ├── 写入 INDEX.md
    └── 写入 INDEX.json
```

如果 `wiki/` 已有页面，CLI 会先给出三选一：
1. 全部重新构建
2. 降级为 `update`
3. 取消本次 build

### 问答流程

```
用户提问
    ↓
QASystem.answer_question(question)
├── SearchEngine.search(question)
│   ├── 分词
│   ├── 查倒排表
│   └── 返回候选页面
├── LLM.select_relevant_pages()
│   └── 精选 3-5 页面
├── 读取完整页面内容
├── LLM.answer(prompt with context)
└── OutputFormatter.save_answer()
    └── 保存到 outputs/YYYYMMDD_HHMM_摘要.md
```

### 搜索流程

```
用户搜索关键词
    ↓
SearchEngine.search(query)
├── 分词 query
├── 查倒排表获取候选页面
├── 计算相关性分数
├── 排序
└── 返回 Top-K 结果
```

## 性能考虑

### Token 成本优化

1. **分阶段检索**：
   - 第1阶段：快速倒排索引（零成本）
   - 第2阶段：LLM 精选（小成本）

2. **内容截断**：
   - 原始文件：截断至 5000 字符
   - wiki 页面：截断至 2000 字符
   - 提示词：严格控制上下文大小

3. **缓存**：
   - 页面摘要存储在 INDEX.json
   - 关键词预提取，避免重复处理

### 时间效率

1. **增量更新**：
   - `update` 命令只处理变化的文件
   - 如果 raw 有删除或重命名，会拒绝继续并提示使用 `build --clean`
   - 相比 `build` 速度快得多

2. **索引预热**：
   - 首次搜索时构建索引
   - 后续搜索直接使用缓存

## 安全机制

### 备份策略

```
运行 build --clean
    ↓
立即备份 wiki/ 到 wiki_backup/YYYYMMDD_HHMSS/
    ↓
清空 wiki/
    ↓
生成新的 wiki 页面
```

### 权限控制

- ✅ `raw/` - 仅 LLM 读
- ✅ `wiki/` - LLM 读写
- ✅ `outputs/` - LLM 写
- ✅ `config/KNOWLEDGE_BASE.md` - 仅用户编辑
- ✅ `config/.last_update` / `config/.raw_manifest.json` - 系统自动维护

### 日志记录

所有操作记录到 `logs/`：

```json
{
  "timestamp": "2025-02-18T14:32:00",
  "command": "build",
  "status": "success",
  "details": "创建 3 个页面"
}
```

另外，`LLMClient` 还维护基础调用统计，包括请求次数、成功/失败次数、总尝试次数、重试次数和提示词字符数，便于观察调用成本与稳定性。

## 扩展点

### 支持新的文件格式

```python
# sparrow_kar_knowledge/file_ops.py 中修改 list_raw_files
def list_raw_files(root: Path, extensions: Iterable[str] = ('.md', '.txt', '.pdf')):
    # 支持更多扩展名
```

### 支持新的 LLM 后端

```python
# sparrow_kar_knowledge/llm_client.py 中新增
class CustomClient(LLMClient):
    def answer(self, prompt: str, **kwargs) -> str:
        # 调用自定义 LLM
```

### 自定义输出格式

```python
# sparrow_kar_knowledge/output_formatter.py 中新增
class OutputFormatter:
    @staticmethod
    def format_html(content: str) -> str:
        # 生成 HTML 输出
```

### 输出图表与文件监视

`matplotlib` 图表输出、`watchdog` 监视 `raw/` 变化等能力目前保留为扩展点，未纳入当前 CLI 主链路。

## 配置管理

### constants.py

```python
ROOT_DIR = Path('.')                  # 根目录
RAW_DIR_NAME = 'raw'                 # 原始文件夹
WIKI_DIR_NAME = 'wiki'               # wiki 文件夹
OUTPUTS_DIR_NAME = 'outputs'         # 输出文件夹
LOGS_DIR_NAME = 'logs'               # 日志文件夹
BACKUP_DIR_NAME = 'wiki_backup'      # 备份文件夹
CONFIG_DIR_NAME = 'config'           # 配置文件夹
KNOWLEDGE_BASE_FILE = Path(CONFIG_DIR_NAME) / 'KNOWLEDGE_BASE.md'
RAW_MANIFEST_FILE = Path(CONFIG_DIR_NAME) / '.raw_manifest.json'
INDEX_FILE = 'INDEX.md'
```

### config/KNOWLEDGE_BASE.md

用户可编辑的配置文件，定义：
- 知识库主题
- 工作规则
- 关注的子方向
- LLM 行为指导

## 示例：手动工作流

### 1. 初始化

```bash
python kb.py init ~/kb --name "学习库"
cd ~/kb
```

**生成的文件**：
```
config/KNOWLEDGE_BASE.md
config/llm_config.example.json
config/.last_update（首次 build/update 后生成）
config/.raw_manifest.json（首次 build/update 后生成）
raw/.gitkeep
wiki/.gitkeep
outputs/.gitkeep
logs/.gitkeep
wiki_backup/.gitkeep
```

### 2. 添加素材

```bash
echo "# Python 基础" > raw/01.md
echo "数据结构速记" > raw/02.txt
```

### 3. 构建 Wiki

```bash
python kb.py build --backend openai
```

**生成的文件**：
```
wiki/Python基础.md
wiki/数据结构.md
wiki/INDEX.md
wiki/INDEX.json
wiki/HEALTH_REPORT.md（可选）
```

### 4. 查询使用

```bash
python kb.py search "列表"
python kb.py ask "什么是列表数据结构?"
python kb.py health
```

## 最佳实践

1. **定期 health 检查**
   ```bash
   python kb.py health --backend openai --fix
   ```

2. **维护 config/KNOWLEDGE_BASE.md**
   - 定期更新关注方向
   - 保持规则描述清晰

3. **版本控制**
   ```bash
   git add raw/ wiki/ config/KNOWLEDGE_BASE.md
   git commit -m "更新知识库"
   ```

4. **定期备份**
   - wiki_backup/ 自动生成
   - 可以通过 `python kb.py restore --list` 查看可恢复备份
   - 但建议额外备份到云存储

5. **监测成本**
   - 注意 API 调用次数
   - 使用增量更新而非重复 build
   - 删除或重命名 raw 后，直接执行 `build --clean`

---

这个架构设计确保了：
- 🎯 **清晰的职责分离** - 每个模块各司其职
- 📈 **易于扩展** - 可轻松添加新功能
- 💰 **成本控制** - 智能使用 LLM
- 🔒 **数据安全** - 备份和权限控制
- 👤 **用户友好** - 简单的 CLI 接口
