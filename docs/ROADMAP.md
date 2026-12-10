# OpenWorker 中转站增强版——下一开发方向路线图

> 版本基准：v0.3.4-fix · 更新日期：2026-12-10
> 每项给出：动机 → 方案 → 验收标准。优先级 P0 > P1 > P2 > P3。

## P0 视觉能力识别（已完成 ✅）

- **动机**：中转站裸名模型被保守判定为非视觉，图片被替换为占位符。
- **方案**：capabilities.py 补 claude/gemini 裸名与 compat 视觉变体启发式。
- **验收**：`tests/test_capabilities.py` 20 条全过；中转站发图模型可见。
- **状态**：已实现并回归通过。

## P1 每模型能力人工覆盖

- **动机**：启发式永远追不上中转站的千奇百怪的模型名；用户需要手动兜底。
- **方案**：
  1. `model_config.py` 的 KEYS 增加 `vision` / `tools` / `pdf` 三个 BOOL 键；
  2. `capabilities_for` 改为"用户保存 > 矩阵 > 启发式"三级合并；
  3. GUI 模型设置对话框加三个开关，标注"自动判定为 X"。
- **验收**：为任意怪名模型手动开 vision 后发图，模型收到真实图片；
  关闭后收到占位符；单测覆盖三级合并优先级。

## P1 思考模式增强（已完成 ✅ 2026-12-10）

- **动机**：`model_config.thinking` 目前只对 Ollama 生成 `extra_body.think`，
  对 OpenAI 兼容推理模型（DeepSeek-R1 类）无映射；Anthropic 的
  `thinking_budget` 只是隐藏 profile 项，GUI 不可见。
- **落地**：
  1. OpenAI 兼容档位：`thinking=false` 时对云端推理模型发送
     `reasoning_effort: none`（复用既有 400 回退；本地 ollama/llama.cpp/vllm
     保持 `think`/`enable_thinking` 通道不发 effort）；`thinking=true` 时按
     用户 `reasoning_effort` 走；
  2. Anthropic 档位：`thinking_budget` 提升为设置表单可见字段
     （0 = 关，空 = 默认开），`_build_anthropic` 解析加固（负数/非法值回退默认）。
- **验收**：tests/test_model_config.py、test_providers.py（none 落线 + 拒绝回退
  + 不拉黑真实档位）、test_anthropic_provider.py 全过；GUI tsc +
  ProviderSetup 测试通过。

## P2 中转站体验包

- **动机**：中转站渠道质量参差，需要更聪明的默认行为。
- **方案**：
  1. 模型列表定时刷新（/v1/models 缓存 + 手动刷新按钮）；
  2. 一次性视觉探测：首次选中未知模型时后台发 1×1 px 测试图，
     按 200/400 写回能力缓存；
  3. 渠道错误分类：429/402/404 中文提示直出（new-api 错误体翻译表）。
- **验收**：未知模型 30 秒内自动完成能力判定；中转站报错时用户看到
  中文可操作提示而非裸 SDK 异常。

## P2 多渠道与密钥管理

- **动机**：一个中转站账号往往不够；需要多渠道轮换。
- **方案**：provider profile 支持多 base_url+key 组合，失败自动切换
  （按错误类型决定是否切换：402/429 切换，400 不切换）。
- **验收**：主渠道 429 时自动落到备用渠道完成同一轮对话，运行记录
  标注 `served_by` 切换轨迹。

## P3 界面中文化（i18n）

- **动机**：目标用户群为中文用户。
- **方案**：surfaces/gui 抽取文案为 i18n 资源文件，先覆盖 Settings 与
  错误提示；模型侧配置项描述随包内置中文。
- **验收**：语言切换后所有一级界面无英文残留；e2e 测试通过。

## 维护原则

1. 所有改动保持对上游 v0.3.4+ 的可 rebase 性：只动 `capabilities.py` /
   `model_config.py` / GUI 设置页等低耦合点，不改协议层。
2. 每个修复必须带回归单测；视觉类修复同时附人工验证截图。
3. 升级上游版本时按此清单逐项确认兼容性。
