# 竞品 UI 与动画调研 — OpenWorker 界面演进路线参考

> 调研日期：2026-12-11。信息来源：Cherry Studio / ChatBox / LobeChat / Jan（源码级）、Claude Desktop（社区逆向报告）、LM Studio / Warp / Raycast（官方博客/公开资料）。可信度分级已标注。

## 一、竞品全景对照

| 客户端 | 外壳框架 | 前端栈 | 布局模式 | 消息渲染 | 动画实现 |
|---|---|---|---|---|---|
| Cherry Studio | Electron | React 18 + Vite，自研组件库 | Classic 三栏 / Modern 单栏双模，多标签+独立窗口 | react-markdown + remark/rehype 链，Shiki 高亮，HTML Artifact 卡片 | CSS 过渡为主，流式=token 增量直出 |
| ChatBox | Electron | React + Tailwind + MUI | 侧栏抽屉（persistent/temporary 同组件树）+ 单聊天区 | react-markdown + 流式增量渲染 | CSS + MUI 内置过渡 |
| LM Studio | Electron（闭源） | TS/React | 图标竖栏五区 + 聊天 + 右侧参数面板，Split View | 闭源 | 未公开 |
| LobeChat | Next.js + Electron 壳 | React 19 + antd + @lobehub/ui | 三栏 + 右侧 Artifact 预览引擎 | react-markdown 全家桶 + Prism | **framer-motion**（入场 variants + layout 动画）+ 自研 useTypewriter + CSS blink 光标 |
| Jan | **Tauri**（从 Electron 迁来） | React 19 + TanStack Router + Tailwind + Radix | ChatGPT 式侧栏 + 中央聊天 + 右侧参数面板 | **Streamdown**（@janhq 分叉）+ Shiki | **framer-motion** + Streamdown 内置 caret |
| Claude Desktop | Electron（逆向：v5 为 Electron 45 + React/Vite） | React + 自研 CDS 设计系统 | 侧栏 + 对话 + 右侧 Artifacts（Code/Preview 双切），2.0 加独立多窗口 | Markdown + LaTeX，Artifacts iframe 渲染 | 1.x **framer-motion** → 2.0 **全面改纯 CSS 合成器动画**（47 项 @keyframes + View Transitions） |
| Warp AI | Rust 自研 warpui + GPU（wgpu/Metal/DX12/Vulkan） | 无 DOM，自绘管线 | 终端 Block 单元 + Agent 模态切换 | 自绘字形批量绘制 | 自研即时模式渲染管线 |
| Raycast AI | 原生壳（Swift AppKit / C# WPF）+ 系统 WebView + Node + Rust 核心 | React + TS 按窗口拆 entry | 窗口级多入口（Launcher/AI Chat/Notes 各自独立） | React 组件渲染 Markdown | React 前端内完成；原生材质走系统 API |

**框架格局**：Electron 主流（Cherry/ChatBox/LobeChat/Claude）→ Tauri（Jan）→ 反 Web 自绘（Warp/Raycast）。**没有一家用 GPUI**；Warp 用自研 GPU 管线是十几年终端性能积累的产物，不可复制。

## 二、功能界面的行业收敛规律

1. **布局收敛为两类**：「侧栏会话 + 单聊天区（+ 右侧参数面板）」与「三栏 + Artifact 预览面板」。OpenWorker 的三栏（侧栏 + 对话 + RightRail）属于主流形态，不需要改。
2. **多任务同屏是 2025-2026 趋势**：Cherry 多标签+独立窗口、LM Studio Split View、Claude 2.0 独立多窗口。OpenWorker 的多会话/Team 视图已覆盖同方向。
3. **流式 Markdown 渲染栈高度趋同**：react-markdown（或 Streamdown drop-in 替代）+ remark-gfm/math + rehype-katex + **Shiki 高亮**（Prism→Shiki 是行业迁移方向）。
4. **Streamdown（Vercel）成为流式渲染关键基础设施**：处理未闭合 Markdown 块（粗体/围栏写到一半不抖动）、内置 streaming caret、v2.2 新增 `animated` 逐词动画、`@streamdown/code`（Shiki）/math/mermaid/cjk 插件化按需引入；Jan 用其分叉版上线。
5. **Artifact 面板三档实现**：Cherry 的 HTML 代码块卡片 < Lobe 的通用 Artifact 引擎 < Claude 的 Code/Preview 双切 iframe。OpenWorker 的 RightRail 工件预览已有雏形，可向 Code/Preview 双切演进。

## 三、动画实现的行业规律（最重要的一节）

### 3.1 三条铁律

1. **数据流与视觉流解耦**：网络 token 流只做累积（写 ref 缓冲），渲染层按帧提交——所有成熟实现（ChatGPT/Claude/v0）共用此架构。**逐 token setState 是绝大多数卡顿的根源**：100 tok/s = 每秒 100 次重渲染 + 100 次 Markdown AST 重解析，帧率跌到 20-24 FPS。
2. **rAF 按帧合批**：token 入 ref，`requestAnimationFrame` 下一帧统一 setState（frame 标志位防重复调度）；流结束必须强制 flush。Claude 桌面端参数可直接抄：**64ms 窗口合并普通流式正文 + 正文超 4096 字符停用逐字动画**。
3. **动画只用 CSS 合成器（transform/opacity）**：**Claude Desktop 2.0 把 Framer Motion 全面迁移回纯 CSS @keyframes**，官方逆向报告写明动机——「消除 100+ tokens/s 流式吐字时的主线程丢帧与发烫」。这是行业风向标：JS 动画库在流式场景正在被 CSS 合成器动画压过。

### 3.2 「打字机」的真相

几乎不是前端重放动画：**SSE token 增量 → 状态更新 → 增量渲染**，前端额外补的只是**闪烁光标**（CSS `@keyframes blink`，或 Streamdown 内置 caret）。Claude 的「手感稳」来自独立平滑渲染循环按阅读速度输出 + 首 token 前**渐变脉冲光带**（表示活着但不承诺假内容）+ 30 FPS 上限的平滑吐字。

### 3.3 结构承诺（设计层，比修语法更重要）

结构一旦可检测就**立即预留布局**，内容「流进」已确定的版面：第一个连字符落下就为列表预留空间；遇到 ``` 立即预留等宽面板；表格立刻定列数。Cursor 的 diff 流式输出是教科书案例——面板先占位、文件路径先落下、内容流入预分配行。

### 3.4 代码块流式高亮

- 行业首选 `@shikijs/stream`（Anthony Fu 官方）：只对最新一行重复分词，语法状态跨 chunk 延续；
- 低成本方案：**流式期间纯文本，块闭合后 Shiki 一次性上色**；
- 注意：复制内容不能跟着着色延迟。

### 3.5 虚拟列表（聊天场景）

TanStack Virtual 3.x 内置聊天契约：`anchorTo:'end'`（前置加载历史不跳动）、`followOnAppend:true`（仅用户在底部时跟随新输出）+ `scrollEndThreshold:80` + 稳定 `getItemKey`（绝不用 index）。**分层方案**：历史消息虚拟化，**正在流式的最后一条永远留在真实 DOM**。工程数据：>50 条消息即应启用；虚拟化后渲染成本与消息数解耦（O(1)）；历史回放跳过动画（否则固定多花 1.4-1.8s）。

### 3.6 Claude 动画参数表（Android 逆向，可量化参考）

| 动画 | 参数 | 行为 |
|---|---|---|
| Thinking Spark | 8 帧 @125ms 循环 | 射线旋转+呼吸，每帧 5.625° |
| Writing Spark | 8 帧 @125ms | 出字时描边扩张/收缩 |
| Ambient Shimmer | 15 帧 @125ms | 空闲时光线缓慢游走 |
| Thinking 折叠框 | 三态 | 流式中 "Thinking… ⌄" → 完成 "Thought for N s" → 展开 chevron 180° |

简单查询走 fast path（零动画延迟，30 FPS 平滑吐字）；复杂查询先 ThinkingBlock → spark → thinking_delta → 同拍切文本块。完成 = 「同拍交接」（artifact 面板从流式预览切为可交互）。

## 四、OpenWorker 现状对照（做对了什么 / 缺什么）

| 行业实践 | OpenWorker 现状 | 差距 |
|---|---|---|
| CSS 合成器动画（Claude 2.0 方向） | ✅ 动效层纯 CSS + reduced-motion 降级——**方向与 Claude 2.0 一致** | 无 |
| 数据流/视觉流解耦 | ❌ `assistant_delta` 逐条 setState，全 App 重渲 | **P0** |
| 流式 caret 光标 | ❌ 无（有 composer-thinking 呼吸） | P1 |
| 未闭合 Markdown 容错 | ❌ 无（流式中粗体/围栏会抖动） | P1 |
| 虚拟列表 | ❌ Transcript 全量渲染 | **P0**（长会话卡顿主因） |
| 逐条消息 memo | ❌ 无 | **P0**（廉价高收益） |
| 结构承诺 | ❌ 无 | P2 |
| 三栏布局 / Artifact 面板 | ✅ RightRail | 可向 Code/Preview 双切演进 |

## 五、怎么继续编写（落地路线，按收益/成本排序）

### P0 — 流式性能三连（周内可完成，直接解决「使用中卡顿」）
1. **rAF 合批**（约 30 行）：`App.tsx` 的 `assistant_delta`/`reasoning_delta` 处理器改为写 ref 缓冲 + rAF 一帧一提交；流结束（`assistant_message`/中断）强制 flush。**这是 Claude 2.0 迁移动机的同一刀**。
2. **逐条 memo + 稳定指纹**：Transcript 的 assistant/tool 气泡包 `React.memo`；流式更新只改最后一条的对象引用，其余消息引用不动。
3. **64ms 窗口兜底 + 超长降级**：抄 Claude 桌面参数——正文 >4096 字符停用入场动画，64ms 窗口合并。

### P1 — 流式体验对齐行业
4. **Streamdown 评估替换 `Markdown.tsx`**：一行替换 react-markdown（未闭合块容错 + caret + animated + CJK 插件正是我们需要的）。⚠️ 两个前置检查：License 标注 "Other"（商用前核实条款，Jan 用分叉版可参考）；样式依赖 Tailwind v4 + shadcn CSS 变量（需适配我们的 token 体系）。若条款/样式不合，先上 **20 行的 completeUnclosed 闭合补全**（围栏/反引号奇数计数补闭合符）——成本几乎为零，抖动立消。
5. **流式代码块降级**：流式期间纯文本，块闭合后一次性高亮（需先确认当前 Markdown.tsx 的高亮方案）。
6. **TanStack Virtual 虚拟化 Transcript**：`anchorTo:'end'` + `followOnAppend` + 稳定 key；分层方案——历史虚拟化、**流式中的最后一条留真实 DOM**。>50 条消息场景收益 O(1) 化。
7. **流式 caret**：未闭合块处理落地后，加 CSS blink 光标（已有 reduced-motion 降级体系）。

### P2 — 对齐 Claude 质感
8. **首 token 前渐变脉冲光带**（替代纯等待）；**Thinking 折叠三态**（ThinkingBlock 已有，补"完成态 → Thought for N s"耗时标注——usage 时间已有）；
9. **Artifact 面板 Code/Preview 双切**（RightRail 向 Claude 形态演进）；
10. **结构承诺**：列表/代码块/表格检测即预留布局。

### 明确不做
- **GPUI / Warp 式自绘管线**：竞品调研佐证上一轮结论——没有一家主流 AI 客户端用 GPUI；连 Claude 都在从 JS 动画退回 CSS，而不是往前端引入更重的运行时。Jan 与我们同栈（Tauri + React）运行良好，说明架构路线本身没问题，缺的只是 P0 三连。
- framer-motion 引入：Claude 1.x→2.0 的迁移是反例，我们的纯 CSS 动效层已是对的方向。

## 六、与启动卡顿任务的关系

被打断的启动测量（sidecar 冷启动到 health-ok）属于另一条优化线：瓶颈在 Python 引擎进程而非 UI 层（实测 sidecar 119MB 常驻 + 冷启动秒级）。启动线方案：webview 先渲染本地壳 + health 轮询并行化 + sidecar 常驻复用。与本文 P0 三连并行不冲突，建议先做本文 P0（用户可感知的「使用中卡顿」直接缓解），再做启动线。
