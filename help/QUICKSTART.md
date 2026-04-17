# 快速入门指南

这是一个 5 分钟的快速开始教程。

## 1️⃣ 初始化知识库

```bash
# 在你想创建知识库的地方运行
python kb.py init ~/my_kb --name "我的知识库" --description "个人学习和研究笔记"

cd ~/my_kb
```

你会看到以下目录被创建：

```
my_kb/
├── config/
│   ├── KNOWLEDGE_BASE.md        # 配置文件（可编辑）
│   ├── llm_config.example.json  # LLM 配置模板
│   ├── .last_update             # 最近一次 build/update 时间戳
│   └── .raw_manifest.json       # raw 快照（自动维护）
├── raw/              # 放置你的原始文档
├── wiki/             # AI 维护的知识网络（自动生成）
├── outputs/          # 问答结果
├── logs/             # 系统日志
└── wiki_backup/      # 备份文件
```

## 2️⃣ 添加素材

将你的文章、笔记等 Markdown / 纯文本素材放入 `raw/` 目录：

```bash
# 例如：
cp ~/Downloads/article.md ./raw/
cp ~/Documents/note.txt ./raw/
```

当前支持的格式：`.md`, `.txt`

## 3️⃣ 配置 LLM

选择一个 LLM 后端并配置参数：

### 方式 A：使用配置文件（推荐）

初始化后会生成 `config/llm_config.example.json`。复制其内容到 `config/llm_config.json` 后再填写真实参数：

```json
{
  "openai": {
    "api_key": "sk-your-openai-key",
    "model": "gpt-5.4",
    "base_url": "https://api.openai.com/v1"
  },
  "anthropic": {
    "api_key": "sk-ant-your-anthropic-key",
    "model": "claude-opus-4.1"
  },
  "ollama": {
    "model": "llama3.1",
    "base_url": "http://localhost:11434"
  }
}
```

> 💡 **自定义 API 地址**：如果使用代理服务或兼容 OpenAI 的本地部署，可以修改 `base_url` 字段。

### 方式 B：环境变量（向后兼容）

```bash
export OPENAI_API_KEY="sk-..."
export ANTHROPIC_API_KEY="sk-ant-..."
```

PowerShell:

```powershell
$env:OPENAI_API_KEY="sk-..."
$env:ANTHROPIC_API_KEY="sk-ant-..."
```

### 方式 C：本地 Ollama

```bash
# 先启动 Ollama 服务
ollama serve
# 然后在另一个终端运行命令（无需 API Key）
```

> 💡 不知道如何获取 API Key？
> - [OpenAI API Keys](https://platform.openai.com/api-keys)
> - [Anthropic API Keys](https://console.anthropic.com/)
> - [Ollama 本地部署](https://ollama.ai/)

### 方式 D：离线 Mock（本地命令校验）

```bash
python kb.py build --backend mock
python kb.py ask "根据知识库总结重点" --backend mock
```

适合在没有外部 API 和密钥时验证 `kb.py` 命令链路。

## 4️⃣ 构建 Wiki

使用 LLM 将原始素材组织成结构化知识网络：

```bash
# 使用 OpenAI
python kb.py build --backend openai

# 先预览动作，不实际写入
python kb.py build --backend openai --clean --dry-run

# 或使用其他后端
python kb.py build --backend anthropic
python kb.py build --backend ollama
python kb.py build --backend mock
```

如果 `wiki/` 已经存在页面，执行 `build` 时会先要求你选择：
1. 全部重新构建
2. 降级为 `update`
3. 取消本次构建

日常新增和修改素材，优先运行 `python kb.py update`。
只有在需要重做知识网络，或 `raw/` 发生删除、重命名、大范围重组时，再使用 `python kb.py build --clean`。

系统会：
1. ✅ 读取 `raw/` 中的所有文件
2. ✅ 调用 LLM 进行智能分析和聚类
3. ✅ 在 `wiki/` 中生成结构化的 `.md` 文件
4. ✅ 创建 `wiki/INDEX.md` 总目录
5. ✅ 生成 `wiki/INDEX.json` 搜索索引

预计耗时：几秒到几分钟（取决于素材量和 API 速度）

## 5️⃣ 提问与搜索

### 快速搜索（无需 LLM）

```bash
python kb.py search "关键词"
```

输出会显示匹配的页面和摘要。

### 用 AI 回答问题

```bash
python kb.py ask "根据知识库，怎样开始学习 Python?"
```

系统会：
1. 🔍 搜索候选页面
2. 🤖 调用 LLM 精选最相关页面
3. 🧠 基于精选上下文生成答案
4. 💾 自动保存答案到 `outputs/`

答案会保存为：`outputs/20250218_1432_问题摘要.md`

## 6️⃣ 检查知识库质量

```bash
python kb.py health --backend openai
```

检查项：
- 💔 断链（引用了不存在的页面）
- 🏚️ 孤立页面（没被引用的页面）
- 📝 缺少摘要
- 🔄 重复内容
- 📎 未引用 raw 素材
- ⏰ 过时页面
- ⚠️ 页面矛盾检测（LLM 失败时自动降级）

生成的报告：
- `wiki/HEALTH_REPORT.md` - 可读格式
- `wiki/HEALTH_REPORT.json` - 数据格式

## 7️⃣ 查看状态与自检

```bash
# 查看当前状态
python kb.py status

# 检查目录、配置和后端本地预检
python kb.py doctor
python kb.py doctor --backend openai
```

## 8️⃣ 查看生成的 Wiki

打开你喜欢的 Markdown 编辑器查看 `wiki/` 目录：

- **VS Code**：直接打开文件夹
- **Obsidian**：创建 Vault 指向该目录
- **GitHub**：推送到 GitHub，在网页上查看

所有页面使用 `[[链接]]` 格式链接，完全兼容 Obsidian！

## 📚 完整命令列表

```bash
# 初始化
python kb.py init [路径]

# 构建
python kb.py build --backend openai --clean --dry-run

# 增量更新
python kb.py update --backend openai --dry-run

# 提问
python kb.py ask "你的问题"

# 搜索
python kb.py search "关键词"

# 健康检查
python kb.py health --backend openai --fix

# 归档输出回流 wiki
python kb.py archive

# 如需更智能的页面选择，可启用 LLM
python kb.py archive --backend openai

# 查看状态
python kb.py status

# 自检
python kb.py doctor --backend openai

# 列出和恢复备份
python kb.py restore --list
python kb.py restore 20260415_120000 --yes

# 获取帮助
python kb.py --help
python kb.py [命令] --help
```

补充：
- `update` 只处理新增或修改的 raw 文件。
- 如果 raw 文件被删除或重命名，`update` 会拒绝继续，并提示改用 `python kb.py build --clean`。

## 🎯 常见场景

### 📖 构建学习笔记库

```bash
python kb.py init ~/study_notes --name "学习笔记"
# 把各个课程的笔记放入 raw/
python kb.py build --backend openai
# 查看自动组织的知识网络
python kb.py search "Python"
```

### 📰 建立文章存档

```bash
python kb.py init ~/articles --name "文章库"
# 将 Markdown / 纯文本文章放入 raw/
python kb.py build --backend openai
python kb.py ask "总结这个月的主要文章"
```

### 🔬 研究资料管理

```bash
python kb.py init ~/research --name "研究库"
# 放入论文、数据、笔记
python kb.py build --backend anthropic
python kb.py health --fix  # 检查并修复问题
```

## 🐛 遇到问题？

### "缺少 API Key"

```
❌ 缺少 OPENAI_API_KEY 环境变量
```

→ 设置环境变量：`export OPENAI_API_KEY="sk-..."`

### "找不到 raw/ 目录中的文件"

→ 确保文件是 `.md` 或 `.txt` 格式

### "想确认配置是不是正确"

→ 运行 `python kb.py doctor`

### "build 速度很慢"

→ 这是正常的，长时间的 API 调用。可以使用 `--clean` 标志进行完全重建。

### "build 开始前要求我选 1/2/3"

→ 说明当前 `wiki/` 中已经有页面。
→ 正常补充素材时选 `2`，降级为 `update`。
→ 想完全重做 wiki 时选 `1`。

### "我只是想本地验证命令"

→ 使用 `--backend mock`，不依赖外部 API Key。

### "搜索结果为空"

→ 确保已运行过 `build` 命令，且 `wiki/` 目录中有 `.md` 文件

### "update 提示需要改用 build --clean"

→ 说明 `raw/` 中可能发生了删除或重命名。
→ 这种结构性变化不会由 `update` 自动处理。

## 💡 提示与技巧

1. **编辑素材后更新 Wiki**：运行 `python kb.py update` 进行增量更新（更便宜）

2. **与 Obsidian 集成**：
   - 在 Obsidian 中打开 `wiki/` 目录
   - 自动获得关系图和双向链接

3. **分享 Wiki**：
   - 推送到 GitHub
   - 导出为静态网站
   - 在 VS Code 中分享链接

4. **定期检查**：
   - 运行 `python kb.py health --fix` 保持 wiki 整洁
   - 查看 `HEALTH_REPORT.md` 了解潜在问题

5. **批量操作**：
   - 在 `config/KNOWLEDGE_BASE.md` 中调整关注方向
   - 使用正确的标记规范
   - 让 AI 自动维护一致性

## 📞 获取更多帮助

```bash
# 查看所有命令
python kb.py --help

# 查看具体命令的说明
python kb.py build --help
python kb.py ask --help
```

---

**准备好了吗？现在就开始：**

```bash
python kb.py init ~/my_knowledge
cd ~/my_knowledge
echo "# Python 入门" > raw/01_intro.md
python kb.py build --backend openai
python kb.py ask "如何开始学习 Python?"
```

祝你使用愉快！🚀
