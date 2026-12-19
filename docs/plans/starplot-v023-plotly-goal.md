# Starplot 0.23.1 交互后端交付计划与 Goal

以官方 v0.23.1（b7c0adf47d4606f5016e9e116103cfdb9cb6f910）为唯一产品基线。用户用绘图类导入或别名和 export_html 导出完成转换，保留原生 SVG/PNG、投影、样式、查询和所有绘图能力。复用 0.21 分支从 c442894 到 3ed49800259e2b59bb0f6380fcbe59eab0b6aac8 的实现、测试、性能门及原始约束。以本文件替代旧 Goal 的版本、工作区和恢复步骤。旧版历史证据只作诊断。

## 范围与恢复

仅在 /Users/skylook/.codex/worktrees/starplot-upstream-v023-sync/starplot 的 codex/v023-interactive-plotly 开发。保持 0.21、main、其他工作区、Skytools 和官方仓库不变。只读使用 Skytools 源码与数据。允许本地 Lore 提交。禁止 merge、push、部署、修改全局环境或增加产品依赖。遵循 AGENTS.md，禁跑 hash checks。用 git status、git log 和本文台账恢复。保留历史证据和用户文件。

## 顺序与验收

1. [x] 冻结 0.21，确认标签并建立独立 worktree。保留原生分支和旧交接文件。
2. [ ] A 基础移植。移入交互模块、Web 资源、测试与基准，逐处解决 Canvas、星名、settings 及新版样式和大小语义。验证原生导入不加载 Plotly，五类交互不需要 Matplotlib/Cartopy，保持原生公开 API。标准 Figure 的显式拒绝与 HTML 能力单列。
3. [ ] A 示例。按标签动态枚举 examples 下的原始脚本，包括辅助脚本、多输出和图片资源。当前 25 个绘图、1 个 runner。原件与标签逐个比对，逐对检查 AST 及转换 diff，记录 factory 参数及相对资源定位。新版 image 必须支持星图中的真实图像覆盖层及其透明度、顺序、裁剪和坐标变换，禁止把数据图层换成静态背景。保留已下架两个旧例的兼容回归，单列自定义 ISS 元数据用例。
4. [ ] B 先分别验证新增图片、Star Chart Basic 缩放及 resize、ISS 与日食、M45、地平线遮挡及原始 mag<12 银河星图。真实 Chromium 操作对照独立原生 SVG，同字体、同输入。检查 hover/click 及适用的框选和套索选择在导航前后的业务 ID、坐标、元数据和被遮挡对象。保持全目录可达性、有界缓存和离线交付。独立验证 inline、external+directory 和本机 HTTP remote。不得以工具栏隐藏或零事件推断通过。
5. [ ] B 功能稳定后统一生成全部示例，逐例审核初始、缩放、平移、重置、真实非均匀 resize 完整截图及关键局部。覆盖不同 DPR、裁剪、线条、标注、符号、图例、渐变、透明度和前后顺序。初始位置误差 ≤1 CSS px，变换后 ≤2 CSS px，marker 尺寸误差 ≤max(1 px,5%)。逐项解释抗锯齿偏差。机器状态、独立视觉结论与性能结论分开记录。
6. [ ] C 先核对历史三项测量契约缺失及两项 Figure 无法同场景比较的问题。保留原门、原始失败和 BLOCKED。另建独立命名的同机同负载比较，不能改写原裁定。真实 Skytools 只读全图要求核对位置、边界、文字、身份、首用、重复生成、离线和浏览器交互。五类及 Skytools 脚本已接入真实浏览器采样；局部对照不等于正式验收。
7. [ ] C 正式基准独占机器负载，固定源码、数据、环境、字体、种子和视口，串行独立进程至少五次。合成 10k/100k/974153、真实 BIG_SKY 974565、五类复杂实例及真实 Skytools。分别报告导入、记录、编译、导出、RSS、冷暖首屏、首次及后续交互、pan/zoom，Arrow、manifest、HTML、vendor、总量和缓存。保留全部原始重复、median、p95 和指纹。沿用 benchmarks/interactive_scene_pipeline.py 全部严格门，包括 5 秒 p95、合成 Arrow ≤30 MiB、外置 HTML ≤1 MiB。匹配旧版的主要指标退化 ≤20%，首屏或载荷至少一项改善 ≥10%。不得换分母、删样本、降低星数、样式或身份。无法满足原约束时列出证据与具体解除条件，请用户裁决。
8. [ ] D 最终候选固定后执行完整 Python、显式浏览器和真实源用例、Node、固定 Ruff、原生回归、wheel/sdist、干净环境五类导入编译及导出、严格文档构建。独立代码与架构主审覆盖整个分支，独立视觉审查覆盖全部示例，修复阻塞后按影响范围复核。交付 SHA、工作树、迁移说明、能力与限制、截图及事件索引、性能账本和独立裁定。A–D 全部有最终源码对应的有效证据后才完成。

## 运行与复用

- 使用本地 .venv，仓库命令始终 PYTHONPATH=src。首次准备 0.23.1 数据运行 PYTHONPATH=src .venv/bin/python data/scripts/db.py。隔离安装测试必须去掉源码覆盖。
- 聚焦运行 PYTHONPATH=src .venv/bin/python -m pytest tests/test_interactive/ tests/test_visual_parity/ -q，最终运行 PYTHONPATH=src .venv/bin/python -m pytest tests/ -q。显式开启浏览器及 Skytools 测试，记录跳过项。执行 node --test web/tests/*.mjs、.venv/bin/ruff check src/ tests/ benchmarks/ tools/、准备官方示例、教程和参考资源后 PYTHONPATH=src .venv/bin/zensical build --strict。
- 正式产物放在本 worktree 的 .artifacts/v023/ 下，按源码指纹和用例分目录，不覆盖旧失败。索引记录源码、资源、输入、环境和命令。仅文档变化无需重跑渲染，复用时验证内容指纹，公共绘制路径变动须覆盖全部受影响示例。正式基准禁止并发测试。
- 单例失败先复现并修复，单例通过后再推进。禁止靠循环运行消除人工审核状态。连续两轮没有关闭缺陷、改善指标或完成必要验收时，重审方法并换用有证据支持的方案。只有影响验收的工具缺口才扩展工具。统一维护本文，避免另建重复报告。

## 当前台账

- 起点已核对，0.21 保存在 3ed4980，官方 0.23.1 在 b7c0adf。旧分支 9 个文件已提交，用户交接文件未纳入。旧证据不计入新版本验收。
- 基础移植检查点：25 个官方示例均有交互副本，保留原件与 runner。单独保留两个旧例及可选 ISS 轨迹身份回归。新增图片分层、Shift 框选、Alt 套索、map factory 和完整星表 HIP 分量身份；标准 Figure 限制见 interactive.md。
- 局部检查：图片与手势测试 14 通过；双星跨目录及单分量过滤回归通过；旧例、示例结构与 map factory 33 通过、1 个显式开关跳过。Node 283 通过。待做：真实示例浏览器选择与视觉、性能、安装与最终主审。
- 4f38f49 的仙女座单例暴露 Inter 700 回退及圆形视场外探针问题；0cc2958 修复后，.artifacts/v023/overlay-selection 中 DPR1 八状态 80 次身份匹配、无外部请求。该次写盘缺失 selection_contract，保留为诊断，不得当作最终证据。后续直接序列化判定原记录；正式矩阵须重读 JSON 验证。
- 0cc2958 的 wheel/sdist 包含脚本、字体和翻译表。干净环境用 -I 加载 wheel，在五类真实记录上完成编译和 inline 导出，未加载 Matplotlib/Cartopy。文档严格构建需要先生成示例、教程和参考图片，初次源码构建报告 64 项问题。最终候选仍需重新验证。
- 初次完整 Python 回归（4f38f49 启动，后续修复已提交）2667 通过、22 跳过、1 失败，原始 JUnit 为 .artifacts/v023/regression-4f38f49.xml。唯一失败是静态图像检测误匹配运行时新增 PNG 解码字符串，改为检验实际 URI 和 image 层后聚焦通过。Star Chart Basic 的 DPR2 滚轮截图未复现历史白块，DPR1 resize 圆环厚度存在差异。经典和统一绘制面的独立 SVG 像素测试均复现纸面描边错误，修复后 2/2 通过。全套 Node 283 通过。仍需最终源码的正式复验。
- Skytools 真实全图（5,071 星、2,466 线、114 标注）：源坐标独立重算相对 Float32 往返，维持严格事件坐标比对与 0.05 CSS px 量化预算；早期及后续手势均逐项验证源行和可空元数据。原外置单样本冷/温 7.72/4.87 s，资源 2,633 条，早期 hover 赶在预热完成之后而未通过。inline 控制为 3.29/3.28 s，6/6 源身份通过。静态外置可选小层合包为 2.88/2.78 s，12 条资源，6/6 通过，无外部请求；HTML、manifest、独立每层 Arrow 字节与分发形态分别核算，不把请求数量减少等同于原始体积减少。收据在 worktree 同级 skytools-browser-{f32-diagnostic,inline-control,packed-diagnostic}/report.json。默认外置仍按层交付；单样本仅作定位，不能替代正式 C 对比。
- 聚焦 Python 广测曾在源码更新期间启动，2231 通过、22 跳过、4 失败，不计为最后源码的回归。独立固定源码复测 123 通过，包括 4 个失败用例；真实 DSO 图形本地供应 vendor，消除第三方 CDN 造成的假失败。Node 284 通过。下一步：固化 Skytools 多样本，复用已生成的 mag<12 源物证做浏览器诊断，再决定是否需要修复；不把历史物证或人工待审结果记为验收。
