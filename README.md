# Claude

本地运行的 AI Agent 系统，采用**双进程架构**：`claude-core` 是常驻守护进程，负责会话、Agent 循环、工具执行与 LLM 调用；`claude-tui`（主前端）和 `claude`（调试用 CLI）作为客户端，通过 TCP loopback 上的 JSON-RPC 2.0 NDJSON 与之通信。

```
              claude-core（守护进程，127.0.0.1:7437）
   Session ─ AgentLoop ─ Tools / Subagents / MCP ─ Anthropic API
                         ↑  JSON-RPC 2.0 · NDJSON  ↓
         claude-tui（主前端）            claude（CLI，调试/脚本）
```

## 当前进度

项目按阶段推进，`main` 当前对应 **S7**。各阶段的完整实现保留在 `stage/s0` … `stage/s7` 分支。

| 阶段 | 内容 |
|------|------|
| S0 | 项目骨架、pydantic 协议契约、`WIRE_PROTOCOL.md` 自动生成 |
| S1 | 单进程 Agent 循环：goal → LLM → 工具 → `events.jsonl` 落盘 |
| S2 | 双进程架构：守护进程 + 客户端，TCP NDJSON 通信；系统级 trace 时间线 |
| S3 | 任务系统内化（`task_*` 工具）、8 个内置工具、终端滚屏式 TUI |
| S4 | Session 模型与多轮对话：`thread.jsonl` 回放、`notes.md` 会话笔记、TUI 输入框 |
| S5 | 工具执行安全：权限审批、失败分类与重试、持久化策略 |
| S6 | 分层记忆（Global / Project / Session）、上下文压缩（`/compact`）、流式中断重试 |
| S7 | Subagents、Skills、MCP 接入、Multi-agent 编排、TUI 斜杠补全 |

## 功能概览

- **多轮会话**：每个 session 存于 `~/.claude/sessions/<sid>/`（`meta.json` / `thread.jsonl` / `notes.md` / `runs/`），新一轮 run 会完整回放历史消息。
- **内置工具**：`bash`、`read_file`、`write_file`、`list_dir`、`note_save`、`task_create` / `task_update` / `task_list` / `task_get`，以及 S7 新增的 `spawn_agent` / `agent_result`。
- **权限审批**：敏感工具调用会在 TUI 弹出审批框，可选 Allow / Always allow / Deny / Always deny（快捷键 `y` `a` `n` `d` 或 `1`–`4`）；"Always" 类决策写入 `~/.claude/policy.toml`。
- **分层记忆**：系统提示自动注入 `~/.claude/context.md`（全局）、`.claude/context.md`（项目）与当前 session 的 `notes.md`。
- **上下文压缩**：超长 `tool_result` 自动截断；在 TUI 输入 `/compact` 可让 LLM 把历史压缩成摘要并写回 `thread.jsonl`。
- **Skills**：带 front-matter 的 Markdown 提示词模板，在输入框以 `/<skill> 参数` 调用。内置 `init`（生成 `.claude/context.md`）、`review`（代码审查）、`summarize`（会话摘要）、`orchestrate`（planner → executor → reviewer 多 agent 流程）。自定义 skill 放在 `.claude/skills/` 或 `~/.claude/skills/`。
- **Subagents**：`spawn_agent` 在隔离的事件总线上启动子 Agent，支持后台运行，事件透传给父会话，TUI 以树形缩进展示。内置角色 `planner` / `executor` / `reviewer`，可在 `.claude/agents/` 或 `~/.claude/agents/` 中用 TOML 定义新角色。
- **MCP**：在配置中声明 MCP server（stdio 或 TCP），其工具以 `{server}__{tool}` 的名称注册进工具表。
- **可观测性**：每次 run 的事件写入 `events.jsonl`；全局 trace 写入 `~/.claude/traces/daemon.jsonl`，可用 `claude trace` 查看。

## 环境要求

| 依赖 | 版本 |
|------|------|
| 操作系统 | macOS / Linux |
| Python | 3.12.x（由 uv 自动管理） |
| [uv](https://docs.astral.sh/uv/) | ≥ 0.4 |
| Anthropic API Key | 运行 Agent 时必需 |

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # 安装 uv（若尚未安装）
```

## 快速开始

```bash
git clone <repo> && cd Claude
uv sync
cp .env.example .env            # 填入 ANTHROPIC_API_KEY，其余按需修改

uv run claude core start        # 后台启动守护进程（或 uv run claude-core 前台运行）
uv run claude ping              # 验证连通，应返回 pong
uv run claude-tui               # 打开 TUI 开始对话
```

TUI 中：`Enter` 发送，`⌘` / `⇧` / `⌥` + `Enter` 换行，输入 `/` 弹出命令与 skill 补全（`↑` `↓` / `Tab` / `Enter` 选择，`Esc` 关闭），`Ctrl+Q` 退出。

## CLI 命令

CLI 主要用于脚本化测试和调试，日常交互请使用 TUI。

```bash
uv run claude ping                      # 连通性检查
uv run claude --version
uv run claude core start|stop|status    # 管理守护进程
uv run claude run --goal "..."          # 单次任务（one-shot session）
uv run claude chat                      # stdin 多轮对话
uv run claude trace [run_id] [--layer ipc|event|llm] [--raw] [-f]   # 查看 trace
```

## 配置

优先级从低到高：内置默认值 → `~/.claude/config.toml` → `.claude/config.toml`（项目本地）→ `.env` → 环境变量。设置 `CLAUDE_CONFIG` 时只读取该文件。TOML 中出现未知键会直接报错退出。

```toml
[core]
host = "127.0.0.1"
port = 7437

[llm]
default_model = "claude-sonnet-4-6"

[agent]
max_steps = 20

[permission]
timeout_s = 60            # 审批超时，0 表示不超时

[compaction]
auto_threshold = 0.0      # 自动压缩阈值（0 = 关闭，仅手动 /compact）

[[mcp.servers]]
name = "fs"
transport = "stdio"
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "."]
```

其余小节（`[logging]`、`[trace]`）及全部 `CLAUDE_*` 环境变量见 [RUNBOOK.md](./RUNBOOK.md) 和 `src/claude/core/config.py`。

## 开发

```bash
make lint               # ruff + mypy（strict）
make test               # 单元测试
make integration-test   # 集成测试（fixture 自动拉起守护进程）
make docs               # 修改 bus 模型后重新生成 WIRE_PROTOCOL.md
```

代码结构（`src/claude/`）：

| 目录 | 职责 |
|------|------|
| `core/bus/` | IPC 协议模型（命令、事件、JSON-RPC 信封），协议的唯一来源 |
| `core/transport/` | TCP 服务端 / 客户端、事件广播 |
| `core/session/`、`core/runner.py`、`core/loop.py` | 会话管理、run 编排、Agent 循环 |
| `core/llm/` | Anthropic provider（流式、重试） |
| `core/tools/`、`core/permissions/` | 工具注册与执行、权限审批 |
| `core/memory/`、`core/compact/` | 分层记忆加载、上下文截断与压缩 |
| `core/skills/`、`core/agents/`、`core/subagent/`、`core/mcp/` | Skills、Agent 角色、子 Agent、MCP |
| `core/trace/`、`core/events/` | trace 时间线、事件总线与落盘 |
| `tui/` | Textual TUI |
| `cli/` | CLI 子命令 |

贡献约定（注释风格等）见 [CLAUDE.md](./CLAUDE.md)。

## 文档

- **[RUNBOOK.md](./RUNBOOK.md)** — 运维参考：配置细节、日志、故障排查
- **[WIRE_PROTOCOL.md](./WIRE_PROTOCOL.md)** — IPC 协议定义（由代码生成，勿手动编辑）
- **[CLAUDE.md](./CLAUDE.md)** — 架构说明与代码规范
