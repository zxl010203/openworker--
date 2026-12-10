<div align="center">

# WorxRelay

**基于开源项目 WorxRelay 二次开发的独立发行版** · 中文名可称「中继工坊」
针对国内 OpenAI 兼容中转（new-api / one-api 系）做了关键修复与体验增强

![version](https://img.shields.io/badge/version-0.3.4--relay.1-blue)
![upstream](https://img.shields.io/badge/upstream-v0.3.4-7aa2f7)
![license](https://img.shields.io/badge/license-MIT-green)
![python](https://img.shields.io/badge/python-3.10%2B-3776ab)
![platform](https://img.shields.io/badge/platform-Windows%20x64-lightgrey)

[功能亮点](#-功能亮点) · [已修复的 Bug](#-已修复的-bug) · [安装](#-安装) · [中转站配置](#-中转站配置) · [按模型配置](#-按模型配置) · [从源码构建](#-从源码构建) · [路线图](docs/ROADMAP.md)

</div>

---

## 📖 项目简介

[WorxRelay](https://github.com/andrewyng/openworker) 是一款优秀的开源 AI 桌面助手（MIT 协议），
本分支在其 v0.3.4 基础上，修复了**通过 OpenAI 兼容中转站使用时的实际痛点**：

- 图片发出去模型却说"看不到"——其实是程序没把图发出去（见下文 Bug #1）
- 中转站模型能力无法被识别，被保守降级

> WorxRelay 基于开源项目 [OpenWorker](https://github.com/andrewyng/openworker)（MIT）二次开发，上游版权归原项目所有，本发行版的增量修改同样以 MIT 开源。欢迎 PR。

## ✨ 功能亮点

| 能力 | 说明 |
|------|------|
| 🔌 中转站即插即用 | Provider 档位自定义 `base_url`，指向任意 OpenAI 兼容中转（new-api / one-api / one-hub） |
| 🖼 视觉模型识别修复 | 中转站上的 claude / gemini / qwen-vl / glm-4v 等模型正确保留图片 |
| 🧠 按模型精细配置 | 每个模型独立保存思考模式、推理力度、温度、top_p、最长回复、压缩阈值 |
| 🔄 参数自动回退 | 中转站不支持的参数（`reasoning_effort` / `max_tokens` / `stream_options`）自动修复重试 |
| 🛠 全链路可自建 | 源码构建文档齐全，改完即可自行打包安装 |

## 🐛 已修复的 Bug

### Bug #1：图片被替换为占位符（致命，已修复）

**现象**： attaching 图片后，模型回复"我读取不到图片"，无论换什么模型都一样。

**根因**： `coworker/providers/capabilities.py` 的模型能力启发式表缺少
`claude` / `gemini` 裸名前缀，中转站下发的裸名模型全部落入"保守默认"（`vision=False`）；
引擎随后把图片内容块**替换成文本占位符** `[image attachment — not viewable by this model]`
再发送——模型收到的根本不是图片。

**修复**：

- `claude` / `gemini` 裸名 → 视觉 + 工具 + PDF + 流式全开
- 兼容厂商的视觉变体（`-vl` / `vision` / `-4v` / `-4.5v`）→ 视觉开启
- 新增 20 条单元测试（`tests/test_capabilities.py`）覆盖回归

## 📦 安装

1. 下载 `WorxRelay_0.3.4_x64-setup.exe`（Releases 或自行构建）
2. 安装时 SmartScreen 会警告（未签名），点"更多信息 → 仍要运行"
3. 打开应用 → **Settings → Models & Keys** 添加你的中转站

## 🔌 中转站配置

以 new-api 架构中转为例：

1. **Settings → Models & Keys** → 选择 **DeepSeek**（或其他 OpenAI 兼容厂商档位）
2. 把 **Base URL** 改为你的中转地址，例如 `https://your-relay.example.com/v1`
3. 填入中转站的 API Key（`sk-` 开头）
4. 模型列表会自动从 `/v1/models` 拉取

> 原理：官方版对设了自定义 `base_url` 的档位自动走 **Chat Completions** 协议，
> 这正是所有中转站实现的接口。参数不兼容时（如老版中转不认识 `stream_options`）
> 会自动修复重试，无需手动处理。

## ⚙️ 按模型配置

每个模型可以单独保存以下设置（设置对话框或直接编辑状态目录下的
`model_config.json`）：

```json
{
  "claude-sonnet-4-5": {
    "temperature": 0.7,
    "max_output_tokens": 16000,
    "compaction_threshold_pct": 0.8,
    "default": true
  },
  "deepseek-reasoner": {
    "reasoning_effort": "high"
  }
}
```

| 配置项 | 类型 | 说明 |
|--------|------|------|
| `thinking` | bool | 思考模式开关（本地 Ollama `think`） |
| `reasoning_effort` | str | 推理力度 low / medium / high / xhigh / max |
| `temperature` / `top_p` | float | 采样参数 |
| `max_output_tokens` | int | 单次回复上限 |
| `context_size` | int | 本地模型上下文窗口 |
| `compaction_threshold_pct` | float | 自动压缩阈值（0.10–0.95） |
| `default` | bool | 设为默认模型 |

## 🛠 从源码构建

Windows 构建前置：Python 3.10+、Node 20+、Rust（MSVC target）、LLVM（`whisper-rs-sys` 需要 `libclang.dll`）。

```bash
git clone https://github.com/andrewyng/openworker
cd openworker
git checkout v0.3.4   # 或本分支

# 1) Python venv + 依赖
py -m venv .venv
./.venv/Scripts/pip install -e ".[bedrock]" pyinstaller tzdata typer

# 2) 前端依赖
cd surfaces/gui && npm install && cd ../..

# 3) 打包（PyInstaller sidecar + Tauri NSIS/MSI）
#    PowerShell 中执行，若 whisper-rs-sys 报找不到 libclang：
#    $env:LIBCLANG_PATH = "C:\Program Files\LLVM\bin"
cd packaging; ./build_windows.ps1
```

产物：`surfaces/gui/src-tauri/target/release/bundle/{nsis,msi}/`

## 🗺 路线图

见 [docs/ROADMAP.md](docs/ROADMAP.md)——下一阶段的开发方向与验收标准。

## 📄 许可证

本项目遵循 [MIT License](LICENSE)。WorxRelay 基于开源项目 OpenWorker（[andrewyng/openworker](https://github.com/andrewyng/openworker)，MIT）
二次开发，感谢上游作者与 aisuite 社区的全部工作；本发行版的所有增量修改同样以 MIT 开源。
