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

## P2 中转站体验包（已完成 ✅ 2026-12-10）

- **动机**：中转站渠道质量参差，需要更聪明的默认行为。
- **落地**：
  1. 模型列表：`providers/relay_models.py` 拉取渠道自身 `/v1/models`
     （TTL 5 分钟内存缓存 + 并发去重 + 失败保留旧列表），后台预热并入
     `_suggested_models`，新路由 `/v1/providers/{name}/relay-models?fresh=`，
     GUI 模型选择第二步加"刷新渠道模型列表"按钮；
  2. 一次性视觉探测：`providers/vision_probe.py`——图片被占位符替换时后台发
     1×1 px 测试图，200 → vision=True，报错点名图片 → vision=False，瞬态错误
     不记录且 15 分钟退避；判定持久化 `vision_probe_cache.json`，合并序
     用户覆盖 > 探测判定 > 矩阵 > 启发式；
  3. 渠道错误分类：`errors.py` 增 new-api 错误体翻译表，402 余额 / 429 限流 /
     404 无可用渠道 / 401 令牌失效 → 中文可操作提示直出（raw 保留）。
- **验收**：tests/test_relay_models.py、test_vision_probe.py、
  test_model_errors.py 全过；引擎/附件/自动标题回归通过；GUI tsc + i18n 键位
  对齐 + PickModelDialog 测试通过。

## P2 压缩包附件（已完成 ✅ 2026-12-10）

- **动机**：用户常需要把整个项目文件夹交给 agent；逐个发文件太笨重，zip 又不能上模型线。
- **落地**：
  1. GUI 拖/选 `.zip`（≤30 MiB）→ 服务端解压进会话工作区 `.uploads/<时间戳-名>/`，
     轮次只携带文件清单，agent 用自己的文件工具读取；
  2. 防御：500 条目 / 总量 256MB / 单文件 64MB（zip 头声明值 + 实际写出字节双保险）；
     路径穿越与盘符条目跳过；CRC 损坏成员跳过不炸轮次；
  3. 一切拒绝（无工作区 / 坏 zip / 超限 / 解码失败）都以可见 note 落进转写，绝不静默丢；
  4. GUI 把 `.zip` 的 data URL 前缀规范化为 `application/zip`（Windows 浏览器常标
     空 mime 或 x-zip-compressed）；reviewer / 标题视图把清单折叠为中性标记。
- **验收**：tests/test_archive_attachments.py 8 条全过；attachments/autotitle 回归通过；
  GUI tsc + 全量 516 条测试通过。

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
