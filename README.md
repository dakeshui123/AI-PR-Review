# AI PR Review CLI

一个 AI 驱动的 GitHub Pull Request 代码评审工具。输入 GitHub PR URL，系统自动获取代码变更，调用 AI 模型进行智能分析，生成结构化 Review 报告。支持 PR 变更总结、风险代码识别、Review 建议生成、安全/性能审查模式、JSON 输出等。

## 快速开始

1. Python 3.10+。
2. 在项目根目录创建 `.env`：

```env
DEEPSEEK_API_KEY=sk-你的密钥
DEEPSEEK_MODEL=deepseek-v4-flash
# 可选：自定义 OpenAI 兼容 API 端点
# DEEPSEEK_BASE_URL=https://api.deepseek.com
# 可选：提高 GitHub API 限额
GITHUB_TOKEN=ghp_你的GitHubToken
```

也可以复制 `.env.example` 后修改。

3. 运行：

```bash
# 基础用法
python ai_pr_review.py https://github.com/owner/repo/pull/123

# 或作为模块运行
python -m ai_pr_review https://github.com/owner/repo/pull/123
```

默认在终端输出精简 Review，并在 `reports/` 目录下生成报告。

## CLI 参数

```bash
python ai_pr_review.py <github-pr-url> [OPTIONS]
```

| 参数 | 说明 | 默认值 |
|------|------|--------|
| `pr_url` | 必填，GitHub PR URL | - |
| `--output` | 报告输出路径 | `reports/{owner}-{repo}-pr-{number}.md` |
| `--max-files` | 进入 AI 上下文的变更文件数量上限 | `20` |
| `--max-patch-chars` | 每个文件 patch 的最大字符数 | `8000` |
| `--language` | 报告语言 `zh` 或 `en` | `zh` |
| `--mode` | 审查模式：`general` / `security` / `performance` | `general` |
| `--format` | 输出格式：`markdown` / `json` | `markdown` |
| `--quiet` | 静默模式，仅输出到文件（适合 CI） | `false` |

### 审查模式说明

- **general**：通用代码审查，覆盖逻辑缺陷、回归风险、边界条件、可维护性
- **security**：安全审查，重点关注注入漏洞、认证绕过、敏感数据泄露、不安全加密等
- **performance**：性能审查，重点关注 N+1 查询、内存泄漏、阻塞 I/O、算法复杂度退化等

### 使用示例

```bash
# 安全审查，JSON 输出（适合接入 CI 流水线）
python ai_pr_review.py https://github.com/owner/repo/pull/123 --mode security --format json

# 性能审查，英文报告
python ai_pr_review.py https://github.com/owner/repo/pull/123 --mode performance --language en

# 大 PR 分析，增加上下文容量
python ai_pr_review.py https://github.com/owner/repo/pull/123 --max-files 50 --max-patch-chars 12000

# CI 集成（静默模式 + JSON 输出）
python ai_pr_review.py https://github.com/owner/repo/pull/123 --format json --quiet
```

## 报告内容

### Markdown 报告

- **PR 基本信息**：标题、作者、分支、变更文件数、增删行、模型名
- **变更文件列表**：每个文件的增删行、变更数、语言标签
- **AI Review**：
  - PR 变更总结（2-4句话概述）
  - 总体风险等级（低/中/高/严重 + 理由）
  - 高风险代码（文件行号、风险类型、问题描述、修复建议）
  - 文件级 Review 建议（逐个文件分析）
  - 测试建议（具体缺失的测试场景）
  - 误报与漏报控制说明（低置信度发现、diff 无法体现的信息）
- **AI 分析边界**：说明文件截断、patch 截断等限制

### JSON 报告

结构化输出，适合 CI/CD 流水线解析：

```json
{
  "tool": "ai-pr-review",
  "version": "2.0.0",
  "generated_at": "2026-05-30T08:00:00Z",
  "pr": {
    "owner": "owner",
    "repo": "repo",
    "number": 123,
    "title": "...",
    "url": "...",
    "author": "..."
  },
  "stats": {
    "changed_files": 15,
    "additions": 200,
    "deletions": 50
  },
  "model": "deepseek-v4-flash",
  "files": [
    {
      "filename": "src/core.py",
      "status": "modified",
      "additions": 30,
      "deletions": 10,
      "changes": 40,
      "language": "Python",
      "is_test": false,
      "is_config": false
    }
  ],
  "analysis_boundary": ["Prioritized 20 of 25 changed files..."],
  "review": "## PR 变更总结\n..."
}
```

## 项目结构

```
AI PR Review/
├── ai_pr_review/           # 核心包
│   ├── __init__.py         # 包入口，向后兼容导出
│   ├── cli.py              # CLI 解析、工作流编排、兼容 API
│   ├── models.py           # 数据模型（PullRequestRef, FileInfo, ReviewMode 等）
│   ├── config.py           # .env 加载与 AI 配置
│   ├── github_client.py    # GitHub REST API 客户端（含重试机制）
│   ├── ai_client.py        # AI API 客户端（OpenAI 兼容，含重试机制）
│   ├── reviewer.py         # 上下文构建、智能文件排序、Prompt 工程
│   ├── report.py           # 报告生成（Markdown + JSON）
│   └── errors.py           # 自定义异常体系
├── ai_pr_review.py          # 根入口脚本
├── tests/                   # 测试
├── reports/                 # 报告输出目录
├── .env.example
└── README.md
```

## 测试

```bash
python -m pytest tests/test_ai_pr_review.py -v
```

## 设计思路

### 模型选择

默认使用 DeepSeek 的 `deepseek-v4-flash`，在响应速度和成本之间取得平衡。代码通过 OpenAI 兼容的 `/chat/completions` 接口调用，可轻松切换到其他兼容模型服务：

- 修改 `DEEPSEEK_BASE_URL` 切换到任何 OpenAI 兼容 API
- 修改 `DEEPSEEK_MODEL` 选择不同的模型版本
- `AIClient` 类独立于具体提供商，支持完整的 OpenAI 兼容 API

模型配置全部集中在 `.env` 文件中，不同场景可选用不同模型。

### 上下文获取方式

工具通过 GitHub REST API 获取 PR 信息：

1. **PR 元数据**：标题、描述、作者、base/head 分支
2. **变更文件列表**：支持分页获取全部变更文件
3. **Diff Patches**：每个文件的 unified diff

**智能文件优先级排序**（v2.0 新增）：

系统会根据以下规则对文件排序，确保最重要的变更优先进入 AI 上下文：
- 核心业务逻辑（`.py`, `.go`, `.java` 等）优先级最高
- 测试文件、配置文件、文档自动降低优先级
- 新增文件（潜在缺少测试）优先级高于修改文件
- 删除文件优先级较低
- 变更行数多的文件适当加权

单个 patch 超过 `--max-patch-chars` 会截断，并在报告中标注分析边界，帮助用户理解 AI 结论的置信范围。

### 误报与漏报控制

**Prompt 层面**：
- 明确要求模型优先发现可从 diff 推断的真实缺陷
- 要求标注每个问题的置信度，证据不足时明确说明不确定
- 固定输出结构，禁止泛泛而谈的建议
- 要求模型说清楚 "diff 无法体现的信息"（跨文件影响、运行时行为等）

**架构层面**：
- 文件优先级排序确保核心代码被完整分析
- 分析边界透明化：明确告知哪些文件/patch 未进入模型上下文
- 支持差异化审查模式（安全/性能），聚焦特定风险类型

**人为因素**：
- 报告末尾明确声明 "本工具为辅助分析，不是审批门禁"
- 重要发现需要结合完整代码库和测试验证

### 响应速度

- 默认使用 `deepseek-v4-flash`（快速模型）
- `--max-files` 和 `--max-patch-chars` 是主要速度控制阀
- `AIClient` 支持可配置的 max_tokens，平衡深度与速度
- 单次模型调用完成完整分析（MVP 策略）

### 可靠性

- **API 重试机制**：GitHub API 和 AI API 均支持指数退避重试
- **细化错误分类**：`ConfigError`、`GitHubError`、`AIProviderError`、`NetworkError`
- **友好的错误信息**：每个错误都包含可操作的提示

## 当前限制

- 仅支持公开 GitHub PR（`GITHUB_TOKEN` 用于提高 API 限额）
- 只读分析，不会向 PR 写评论
- 不拉取完整仓库，跨文件运行时行为需人工复核
- 大 PR 会因文件数量或 patch 长度被截断
- 单次模型调用限制了极度详细的分析深度

## 未来扩展方向

- **PR 评论集成**：直接向 GitHub PR 发布 Review Comments，定位到文件和行
- **多轮分析**：首轮快速扫描 + 二轮深入高风险文件，降低漏报
- **本地仓库上下文**：引入完整文件内容、依赖图、测试结果、静态分析（如 ESLint、Pyright）输出
- **增量 Review**：对比前次 Review 结果，只分析新增变更
- **团队规则配置**：支持自定义 Review 规则（如"禁止使用 any 类型"、"强制错误处理"）
- **Review 历史与趋势**：记录多次 Review 结果，追踪代码质量趋势
- **支持更多 Git 平台**：GitLab、Gitee 等
- **私有仓库支持**：通过 `GITHUB_TOKEN` 访问私有仓库
- **多模型支持**：Claude、GPT 等模型的即插即用切换
