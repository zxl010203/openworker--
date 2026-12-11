# OpenWorker 中转站增强版——下一开发方向路线图 > 版本基准：v0.3.4-p3 · 更新日期：2026-12-11 > 每项给出：动机 → 方案 → 验收标准。优先级 P0 > P1 > P2 > P3。

## v0.3.5 增量（2026-12-11 规划）

### P0 多渠道与密钥管理（原 P2 升级，本版头号优先级）
> **状态：已实现并经真实中转站端到端验证 ✅（2026-12-11）。** 验证环境：12api 真实中转站（new.12ai.org，61 个模型），渠道1=无效密钥、渠道2=真实密钥，headless 引擎跑通完整对话（4491 in / 88 out 真实计费），`served_by: channel 2` 落进 model_calls 审计与规范消息，GUI 🔀 标记链路打通。**真实测试抓出并修复两个 bug**：① 仅声明 key 的备用渠道会丢 base_url（落到厂商默认端点）→ 改为「渠道条目只覆盖声明的字段」；② 流式调用的 turn 在最后一个 chunk 才出现，served_by 打标丢失 → 改为流中任意携带 turn 的 chunk 补标。另据真实场景将「无可用渠道/模型不存在」（404 类渠道侧缺货）加入可切换错误名单。
- **动机**：一个中转站账号往往不够；主渠道 429/402 时整轮对话失败，手动换 Key 太笨重。渠道治理是本项目区别于通用桌面 Agent 的核心能力线，本版必须闭环。
- **方案**（A 档快方案，保持对上游可 rebase）：
  1. provider profile 支持多组 `base_url + key` 组合（同一 profile 内有序列表）；
  2. 在 provider 调用层包一层 fallback：按错误类型决定是否切换——402 余额不足 / 429 限流 → 自动切换下一个渠道；400 类参数错误 → 不切换，直接返回；
  3. 运行记录标注 `served_by` 切换轨迹（哪个渠道、第几次尝试、失败原因）；
  4. 升级触发条件（还债记账）：渠道数 > 5 或需要渠道级用量统计时，重构为独立渠道管理模块（B 档）。
- **验收**：主渠道 429 时自动落到备用渠道完成同一轮对话；400 不触发切换；运行记录可见完整切换轨迹；tests 覆盖 402/429/400 三类分流。

### P1 每模型能力人工覆盖（遗留收尾）
> **状态：已完成 ✅（2026-12-11 核验）。** 后端 `capabilities_for` 已实现四级合并（用户保存 > 视觉探测 > 矩阵 > 启发式），GUI PickModelDialog 已带 vision/tools/pdf 三个开关（auto/on/off，标注自动判定值）；`tests/test_capabilities.py` TestUserOverrides 覆盖矩阵/启发式/探测三级压制与 bare/prefixed 键互查，43 条全过。
- **动机**：启发式永远追不上中转站的千奇百怪的模型名；用户需要手动兜底。
- **方案**：
  1. `model_config.py` 的 KEYS 增加 `vision` / `tools` / `pdf` 三个 BOOL 键；
  2. `capabilities_for` 改为「用户保存 > 探测/矩阵 > 启发式」三级合并（合并序沿用 v0.3.4 既有链路，用户保存置于最高）；
  3. GUI 模型设置对话框加三个开关，标注「自动判定为 X」。
- **验收**：为任意怪名模型手动开 vision 后发图，模型收到真实图片；关闭后收到占位符；单测覆盖三级合并优先级。

### P2 附件能力补全（延续 v0.3.4-p3 压缩包链路）
> **状态：已实现（2026-12-11）。** ① xlsx 表格：服务端 stdlib 解析（sharedStrings + 多工作表，前 200 行/60 列/5 表、单元格 120 字截断），原文件落 `.uploads/` 供 Agent 复读，reviewer/title 折叠为 `[table]`；CSV 此前已按文本直传。② 文件夹拖拽：`webkitGetAsEntry` 递归收集，500 文件/256MB/单文件 64MB 三重上限（与 zip 口径一致），模型看到相对路径（`src/main.py`）。③ 剪贴板图片粘贴核验为已有能力。测试 `tests/test_table_attachments.py` 11 条全过。
- **动机**：zip 已支持，但日常高频件仍有缺口：整个文件夹要逐个选、Excel/CSV 模型读不了、截图要存盘再拖。
- **方案**：
  1. **文件夹拖拽**：Composer 支持直接拖入文件夹，前端递归收集文件（沿用 zip 既有上限与防御口径：总量 256MB / 单文件 64MB / 条目 500），超限给出中文提示；
  2. **表格附件**：`.xlsx` / `.csv` 服务端转文本表格清单（与 zip 同思路：二进制不上线，转结构化文本注入），保留原始文件在工作区供 Agent 用文件工具细读；
  3. **剪贴板图片粘贴**：输入框 Ctrl+V 直接出图片附件 Chip，复用既有图片附件链路与视觉判定。
- **验收**：拖入一个文件夹，会话清单正确列出全部文件且超限可见拒绝；xlsx 落为可读表格且原文件在工作区可被读取；粘贴截图直接出附件；tests 覆盖表格转换与文件夹收集边界。

### Next 版本候选（2026-12-11 核验：三条均已是上游存量，无需重做）
- ~~MCP 工具接入~~：**已存在**——`coworker/mcp/`（官方 SDK client、stdio+http/sse、OAuth 2.1、工具审批接入、全局+工作区分层配置），GUI 连接器页管理。
- ~~会话/项目记忆~~：**已存在**——`coworker/memory/`（SQLite 存储、作用域分级、记忆工具）。
- ~~定时/后台任务~~：**已存在**——`coworker/automation/`（scheduler + store + 工具）。
- **已补的真实缺口（2026-12-11）**：failover `served_by` 切换轨迹 GUI 可见化——assistant 气泡下方显示「🔀 经备用渠道接管（channel 2 …）」，实时事件与会话重载两条链路均接入（App.tsx / itemsFromMessages.ts / Transcript.tsx）。
- 剩余候选：工件 diff 视图（Agent 改文件后在右栏直接看红绿变更）——未启动。

### 不做清单（功能层面明确排除）
- **多智能体编排/团队**：Eigent / Orkas / AionUi 已占位；工程量大、单人维护吃不消，单体 Agent 可靠性优先。重启条件：多渠道与记忆闭环上线且出现真实多 Agent 需求。
- **电脑操控（截屏+鼠标键盘）**：UI-TARS Desktop 占位，且不可逆操作风险高。
- **自建账号/托管模型体系**：保持「自带 Key」纯客户端定位，不碰计费。

---

## 以下为已完成事项归档（v0.3.4-fix ~ v0.3.4-p3）

## P0 视觉能力识别（已完成 ✅）
- **动机**：中转站裸名模型被保守判定为非视觉，图片被替换为占位符。
- **方案**：capabilities.py 补 claude/gemini 裸名与 compat 视觉变体启发式。
- **验收**：`tests/test_capabilities.py` 20 条全过；中转站发图模型可见。

## P1 思考模式增强（已完成 ✅ 2026-12-10）
- **动机**：`model_config.thinking` 只对 Ollama 生效，对 OpenAI 兼容推理模型（DeepSeek-R1 类）无映射；Anthropic `thinking_budget` GUI 不可见。
- **落地**：OpenAI 兼容档 `thinking=false` 时对云端推理模型发送 `reasoning_effort: none`（复用 400 回退；本地后端保持既有通道）；`thinking=true` 按用户 `reasoning_effort` 走；Anthropic 档 `thinking_budget` 提升为表单可见字段，解析加固。
- **验收**：test_model_config.py、test_providers.py、test_anthropic_provider.py 全过；GUI tsc + ProviderSetup 测试通过。

## P2 中转站体验包（已完成 ✅ 2026-12-10）
- **落地**：渠道 `/v1/models` 拉取（TTL 缓存 + 并发去重 + 失败保留旧列表）+「刷新渠道模型列表」按钮；一次性视觉探测（1×1 px 测试图，判定持久化，合并序用户覆盖 > 探测 > 矩阵 > 启发式）；渠道错误分类翻译（402/429/404/401 → 中文可操作提示直出）。
- **验收**：test_relay_models.py、test_vision_probe.py、test_model_errors.py 全过；GUI tsc + i18n 键位对齐 + PickModelDialog 测试通过。

## P2 压缩包附件（已完成 ✅ 2026-12-10）
- **落地**：GUI 拖/选 `.zip`（≤30 MiB）→ 服务端解压进会话工作区 `.uploads/<时间戳-名>/`，轮次只携带文件清单，Agent 用文件工具读取；防御：500 条目 / 256MB / 64MB 双保险、路径穿越跳过、CRC 损坏成员跳过；一切拒绝以可见 note 落进转写；reviewer / 标题视图折叠为中性标记。
- **验收**：test_archive_attachments.py 8 条全过；GUI 全量 516 条测试通过。

## P3 界面中文化（i18n）——保留，排期压后
- **动机**：目标用户群为中文用户。
- **方案**：surfaces/gui 抽取文案为 i18n 资源文件，先覆盖 Settings 与错误提示；模型侧配置项描述随包内置中文。
- **验收**：语言切换后所有一级界面无英文残留；e2e 测试通过。

## 维护原则
1. 所有改动保持对上游 v0.3.4+ 的可 rebase 性：只动 `capabilities.py` / `model_config.py` / GUI 设置页等低耦合点，不改协议层。
2. 每个修复必须带回归单测；视觉类修复同时附人工验证截图。
3. 升级上游版本时按此清单逐项确认兼容性。
