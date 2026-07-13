# Claude Code PTY Server

一个轻量、异步、高性能的 **PTY Server 中间件**：用伪终端（PTY）完全接管
`claude`（或任意 CLI）进程，并通过 WebSocket 对外提供实时、双向、低延迟的
文本流接口。任何前端（Web 终端、IDE 插件、自动化看板）都能像在本地操作命令行
一样，跨网络无缝控制远程的 CLI 进程。

> 本实现严格遵循 `SDD/` 下的三份文档（`PROPOSAL.md` / `DESIGN.md` / `TASKS.md`）：
> 三层架构（Process / Session / Transport）、TDD 流程、以及 WebSocket 协议约定。

## 架构

```
Transport Layer          FastAPI WebSocket  (/ws/sessions/{session_id})
        |  JSON / Text Stream
Session Layer            SessionManager  (内存注册表，多会话隔离)
        |  方法调用
Process Layer            ClaudeProcess  (跨平台 PTY 后端封装)
```

- **Process 层** `src/pty_process.py`：`ClaudeProcess` 封装单个 PTY 子进程，
  提供 `start` / `write` / `async read_generator` / `close`，与 Web 框架完全解耦。
- **Session 层** `src/session_manager.py`：单例内存注册表
  `session_id -> ClaudeProcess`，负责多会话生命周期与孤儿进程清理；会话冲突时
  采用 SDD §5.3 的「直接接管/重用」策略。
- **Transport 层** `src/main.py`：暴露 WebSocket 路由，处理连接建立/断开、stdout
  后台转发、进程早退与异常的错误 JSON 下发。

## 启动

### 1. 环境要求

- Python **≥ 3.11**
- 包管理使用 **[uv](https://github.com/astral-sh/uv)**（也可用 `pip`，见下文）
- 被控 CLI 需在运行服务器所在机器上 **已安装且可 PATH 找到**（默认 `python`；生产可指向 `claude`）

### 2. 安装依赖

```bash
# uv 会自动创建 .venv 并锁定环境
uv sync

# 若不使用 uv，可用 pip（需 Python ≥ 3.11）
# pip install fastapi uvicorn websockets
# pip install 'pexpect; platform_system != "Windows"' 'pywinpty; platform_system == "Windows"'
```

### 3. 启动服务器

默认监听 `127.0.0.1:8000`，被控进程为 `python -i`（演示用 REPL）：

```bash
# 演示模式：python -i 作为被控进程
uv run python run.py

# 生产模式：指向真实 claude CLI
CLAUDE_PTY_COMMAND=claude uv run python run.py

# 指定任意命令与参数
CLAUDE_PTY_COMMAND=bash CLAUDE_PTY_ARGS="-i" uv run python run.py

# 修改监听地址 / 端口
HOST=0.0.0.0 PORT=9000 uv run python run.py
```

**可用环境变量一览**：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `CLAUDE_PTY_COMMAND` | `python` | 被控 CLI 可执行文件名/路径 |
| `CLAUDE_PTY_ARGS` | `-i` | 传给被控 CLI 的参数（空格分隔） |
| `CLAUDE_PTY_BACKEND` | 自动 | 强制 PTY 后端：`pexpect` / `winpty` / `async`（见「工程取舍」） |
| `HOST` | `127.0.0.1` | 监听地址 |
| `PORT` | `8000` | 监听端口 |

启动成功后，控制台会输出 uvicorn 监听日志：

```
INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
```

### 4. 验证服务已就绪

服务器提供两个 HTTP 端点用于健康检查与会话查看：

```bash
# 健康检查（返回 ok 与当前活跃会话数）
curl http://127.0.0.1:8000/health
# => {"status":"ok","active_sessions":0}

# 列出当前所有会话
curl http://127.0.0.1:8000/sessions
# => {"sessions":[]}
```

## 使用流程

整个交互通过 **WebSocket** 完成：客户端连上 `/ws/sessions/{session_id}`，
发送的文本原样透传到被控进程的 **stdin**，服务端把进程 **stdout** 实时原样下发。

```
客户端 (WebSocket 文本)
   │  发送 "print(1+2*3)\n"
   ▼
Transport (FastAPI /ws/sessions/<id>)
   │  create_session → 启动被控进程
   ▼
SessionManager ──► ClaudeProcess (PTY 进程)
   │                   │ stdout 实时回传
   ▼◀──────────────────┘
客户端收到 ">>> 7"
```

### 典型使用步骤

1. **建立连接**：客户端连到 `ws://<host>:<port>/ws/sessions/<session_id>`。
   连接即触发被控进程启动；`session_id` 由客户端自由指定（如 `my-term-1`）。
2. **收发文本**：向服务端发送原始字符串（记得带换行 `\n` 触发执行），
   服务端把子进程输出分块推回。
3. **多会话隔离**：用不同的 `session_id` 同时打开多个会话，彼此互不影响。
4. **断开/复用**：客户端断开 WebSocket 会优雅终止对应被控进程；
   若对同一 `session_id` 重连，SDD §5.3 策略下会**直接接管/重用**已有进程。

### Python 客户端示例

把下面脚本保存为 `client_demo.py`，先启动服务器，再 `uv run python client_demo.py`：

```python
import asyncio
from websockets.sync.client import connect as ws_connect

def main():
    session_id = "demo-1"
    with ws_connect(f"ws://127.0.0.1:8000/ws/sessions/{session_id}", timeout=5) as ws:
        # 发送命令（python -i 下执行 1+2*3）
        ws.send("print(1 + 2 * 3)\n")
        # 收集一段时间的输出
        for _ in range(20):
            try:
                msg = ws.recv(timeout=1.0)
                print("RECV>", repr(msg))
                if "7" in msg:
                    break
            except Exception:
                break
        # 退出被控 REPL
        try:
            ws.send("exit()\n")
        except Exception:
            pass

if __name__ == "__main__":
    main()
```

> 浏览器端可用任意 WebSocket 库（或 `wscat`、`websocat` 等命令行工具）连同一地址；
> 文本协议与上面 Python 示例完全一致。

### 命令行快速验证（websocat）

```bash
# 安装：uv tool install websocat
websocat ws://127.0.0.1:8000/ws/sessions/cli-1
# 连上后直接键入命令（如 python -i 下输入 print("hi")）
```

### 错误处理

- 若被控命令不存在或启动失败，服务端会下发一条 JSON 错误并关闭连接：
  `{"type": "error", "message": "Session initialization failed: ..."}`
- 进程正常退出，服务端下发系统消息：
  `{"type": "system", "message": "Process exited"}`

### 运行测试

```bash
# 全部 6 个测试（pytest + pytest-asyncio）
uv run pytest -v
```

## Web GUI

服务器内置一个零构建的 Web 控制台（类 opencode / agent GUI 风格），
启动后直接访问 **http://127.0.0.1:8000/** 即可使用，无需任何额外前端服务。

```
┌─────────────────┬───────────────────────────────────────┐
│ 项目 / 会话侧栏   │  聊天与历史面板                          │
│  ▸ 默认项目       │  ┌─────────────────────────────────┐   │
│    ● 实验-1  [🗑] │  │ CLI: >>> 7                       │   │
│    ● 实验-2  [🗑] │  │ 你: print(1+2*3)                │   │
│  + 新建会话       │  │ CLI: >>> ...                     │   │
│  + 项目           │  └─────────────────────────────────┘   │
│  ● 在线 · 0 会话   │  [ 输入命令…            ]  [ 发送 ]    │
└─────────────────┴───────────────────────────────────────┘
```

### 布局与功能

- **左侧 Sidebar（项目 + 会话管理）**
  - 项目分组：用「+ 项目」新建项目，会话归属到项目下。
  - 会话列表：每个会话左侧有状态点（绿=连接中 / 红=已断开 / 灰=空闲）。
  - 「+ 新建会话」：弹窗选择所属项目、填写名称，创建后自动连接并启动 CLI。
  - 悬停会话出现 🗑 可删除（同时关闭其 WebSocket，服务端回收 PTY 进程）。
  - 底部状态点显示**服务器在线/离线**与当前活跃会话数（轮询 `/health`）。
- **右侧聊天面板**
  - 顶部：当前会话名称 + `session_id` + 「重连 / 清空」按钮。
  - 历史区：用户消息（右侧蓝泡）、CLI 输出（左侧等宽泡，实时流式追加）、
    系统/错误提示（居中虚线框）。输出中的 ANSI 转义码会被自动剥离。
  - 输入栏：`Enter` 发送、`Shift+Enter` 换行；发送的文本会自动补 `\n`
    触发 CLI 执行，子进程 stdout 以流式气泡回显。

### 数据流

Web GUI 与命令行客户端走的是**同一条 WebSocket 协议**：连上
`/ws/sessions/{session_id}` 即让服务端启动被控 CLI，前端把输入框文本透传到
子进程 stdin，并把 stdout 分块渲染为聊天气泡。被控命令由**服务端**
`CLAUDE_PTY_COMMAND` 决定（GUI 不负责指定命令）。

### 持久化说明

- 项目、会话清单与**聊天历史**保存在浏览器 **localStorage**，刷新页面不丢失；
  重连后会话会按保存的 `session_id` 重新连接（CLI 进程会被重新拉起）。
- 聊天历史仅存于本地浏览器，不会上传到服务器。

## 协议（`DESIGN.md` §4）

- **地址**：`WS://<host>:<port>/ws/sessions/{session_id}`
- **Client → Server**：原始字符串（如 `ls\n`），透传至子进程 stdin。
- **Server → Client**：子进程 stdout 的原始文本块。
- **异常下发**：`{"type": "error", "message": "..."}`

## 相对 SDD 的工程取舍

1. **跨平台 PTY 后端**。`pexpect` 仅支持 POSIX（依赖 `pty` 模块，Windows 不存在）。
   为保证在 Windows 上也能真实运行，本实现做了后端抽象与自动选择：
   - POSIX → `pexpect`（忠实 SDD 指定的引擎，真 PTY）
   - Windows → `winpty`（ConPTY；`pywinpty` 以 `winpty` 模块名导入）
   - 兜底 → `asyncio` 子进程（无原生 TTY 库时仍可运行）
   对外接口（`ClaudeProcess`）保持一致，业务逻辑零改动。
2. **补充 `httpx`**：`fastapi.testclient.TestClient` 依赖 `httpx`，SDD 未列出，已加入开发依赖。
3. **API 测试改用确定性 echo 服务**：`python -i` 的 GNU readline 在合成 PTY 下
   输入执行不稳定；测试改用 `python -c` 读一行回显，覆盖与真实 `claude` CLI
   完全相同的 stdin/stdout 流路径，且对 `receive_text` 加了超时保护以防挂起。

## 测试覆盖

- `tests/test_pty_process.py`：进程生命周期与流式收发（SDD Task 2）。
- `tests/test_session_manager.py`：会话 CRUD 与会话接管（SDD Task 3）。
- `tests/test_api.py`：WebSocket 端到端回声 + 命令启动失败的错误 JSON（SDD Task 4）。
