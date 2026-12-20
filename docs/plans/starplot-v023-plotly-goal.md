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
- 74c176f 的 Skytools 合包诊断：5 个冷上下文、5 个温导航、5 组离线手势，各自在一个 Chromium 进程中串行；冷/温 p95 为 3.33/3.35 s，30/30 源身份及全部离线检查通过。原始收据为同级 skytools-browser-packed-74c176f-r5/report.json。仍需固定最终源码后完成独立进程的正式对照。
- 官方 mag<12 银河样例的真实范围为 2,081,146 颗星，和 C 的旧 974k 匹配基准是两个不同的负载。复用已生成约 1.6 GB 的物证，历史候选首次绘制 8.14 s，无页面错误或外部请求；原生 SVG 和交互初始同视口截图中暗星带明显更暗。浏览器剖析显示密集路径生成约 2.14 s、规划约 1.00 s 的采样自身时间。相同原生样式的 256 点像素反例：0.225 px 半径、0.36 px 描边的原生 circle 在 DPR1 的亮度是现有弧路径约 1.81 倍；Canvas 2D、三次曲线和等面积矩形环仍有偏差。把原生小 SVG 的实际像素绘入 Canvas 的概念验证在四种半径、两个 DPR 上逐像素一致，尚未验证动态组件、性能、导航、遮罩、叠放或身份。脚本、两张截图和收据位于 .artifacts/v023/mag12-browser-smoke/。下一步先评估原生小圆栅格化的有界动态绘制方案（保留全量数据及拾取，维持叠放），或证明等效的其他实现；在这个单例达到标准之前不启动全示例验收。
- 银河图定向实验：.artifacts/v023/mag12-browser-smoke/phase-atlas-probe.json 显示原生圆像素模板在 DPR1/2、四种半径及重叠场景可保持总亮度，但不能证明整图保真。复用真实 2,081,146 行、12 种样式：逐行 drawImage 耗时约 19.9 s，排除；直接合成模板像素并把模板打成单表，模板生成约 0.83 s、首帧像素合成与传输约 1.34 s（不含产品绘制、裁剪和合成），整图 RGB 平均绝对差从 12.94 降至 5.80，仍有约 21.4% 的像素最大通道差 >10。软件 Canvas 只有速度改善、亮度差几乎不变，排除。新生产改动仅启用支持的浏览器直接解码 inline Arrow，保留老路径；相同银河 HTML ABBA 对照（仅替换这个分支）9.038/9.128 s 对 8.553/8.560 s，首对截图 SHA 相同。正式性能门不变。下一步将初始星区按密度分层，单独核对透明叠画、模板量化和源坐标；确定误差来源后再决定是否值得引入新绘制面。原型不入库、不作验收。
- 银河图数据与像素诊断补充：按原生 SVG 的 circle 顺序逐行解码原 inline Arrow，2,081,146 行一致。x/y 最大绝对误差分别为 0.00014304/0.00007152 px，二维中心误差最大 0.00015989 px，半径和透明度最大误差分别为 2.29e-7 px 和 2.39e-8。原始截图任何 ±1–4 整数像素平移都增加误差；原型整图有符号平均亮度差为 +0.087/255，平均绝对差仍为 5.80。用独立原生 SVG 的实测 CTM 替换原型的屏幕变换，平均绝对差为 6.10，像素差 >10 比例为 22.39%，没有改善（.artifacts/v023/mag12-browser-smoke/catalog-atlas-probe-cpu-aligned-16.json）。据此排除目录行错序、编码精度及全图坐标偏移作为主要原因。下一轮应集中验证大量亚像素标记在浏览器抗锯齿与透明叠画中的差异，复用已有截图和数据；避免再调整整体亮度或偏移。
- 原生 SVG marker 路线已实测并排除：256 个亚像素相位、四种半径（0.225、0.35、0.6、1.25 CSS px）、DPR 1/2，使用路径 marker-start/mid/end 引用原生圆，与逐个 circle 像素完全一致。真实银河图复用既有目录和画面，2,081,146 行分成 251 条路径、12 类标记，构建 1.96 秒，但首次截图实际绘制 64.62 秒，平均绝对 RGB 差 5.744、有符号差 +0.021（.artifacts/v023/mag12-browser-smoke/catalog-marker-probe.png）。不能因画质改善而接受数量级性能退化。转向有界原生圆像素模板合成：模板在 native leaf 解码后、Plotly 首帧前预备；现有 dense leaf 内同步合成，利用现有 SVG 裁剪、组透明度、层顺序与拾取。仅在明确支持的实色圆及资源预算内启用，保持原路径回退；先验证真实 DPR、遮挡、导航与 source ID，再测真实星表，禁止把诊断画布当成产品实现。
- A 独立阶段审查（5e4387c）：与 b7c0adf 的原始 examples/runner/JPEG 无差异，25 对示例全部通过 AST 转换检查；原生公开方法没有删除，11 个签名变更均属新增可选参数。`test_source_svg_reference.py test_legacy_examples.py test_map_factory.py test_native_dependencies.py test_canvas_bridge.py test_native_image.py` 共 141 通过；`test_plots.py test_catalog_star_identity.py` 共 28 通过，均使用 PYTHONPATH=src。另在禁止 Matplotlib/Cartopy/Plotly/Kaleido 导入的独立进程中实际执行 map_orion、star_chart_basic、horizon_double_cluster、optic_m45、galaxy 的交互绘图脚本主体，五类均成功编译及导出 HTML。A 的本地阶段证据充分，等待最终产品源码及逐例 B/D 回归，未将其标记为整体通过。
- 有界 circle atlas 已接入 native renderer：至少 100k 可见行、一张图最多一批、64 样式、32 MiB 模板和行索引、48M 像素画布限额、DPR 1/2，其他情况继续原矢量路径。真实 Chromium 重叠、组透明度、平移、缩放及非均匀 figure resize 的 100,002 行用例 DPR1/2 通过；低 alpha 1000 次合成与浏览器原生 SVG 的 8 位舍入差 ≤1。Node 全套 287 通过，Ruff clean。独立代码审核已核对行顺序、裁剪与身份保持，外部 CSS 缩放已加保守回退，Plotly 图片序列化限制已记录。真实 mag12 单样本复用保存的 HTML 数据，只替换适配器（SHA256 86e2e6678b6b4e6df80c9d9f53ddc9deccb8b1d030b2c3706e31273f65ec7ca7）：首屏 3737.7 ms（历史旧候选 8142 ms），2081146 行、12 样式、模板及索引 4,954,490 B、4802×2402 像素画布；真实拖动 1003 ms、wheel 1091 ms，均保持 atlas。首屏平均绝对 RGB 差 10.88（旧路径 12.94），有符号差 +0.075；缩略图暗星带亮度明显接近原生，仍有亚像素空间差异。`.artifacts/v023/mag12-browser-smoke/atlas-integration-probe.py`、`atlas-integration.json`、初始及操作截图为聚焦证据，不是正式性能或 B 裁定。待关闭：实际 DPR2 帧内存、clip-edge 和后续遮挡、真实源身份/选择、导航延迟的正式门及全部示例独立视觉比较；随后固定候选执行 C、D。不要重做已排除的 SVG marker 路线。
- 798b9a4 的聚焦回归 `test_paint_order_parity.py -k 'catalog_atlas or dense_subpixel_stroke or dense_overstroke'` 15/15 通过；同适配器的官方 mag12 DPR2 试验完成，首屏 4295.8 ms，真实拖动 1402 ms、滚轮 1461 ms（均保持 atlas），9604×4804 device px、模板及索引 10,477,946 B。包含截图和导航阶段的整个 Playwright/Chromium 子进程 RSS 求和最大抽样值 2,211,266,560 B（378 次抽样，含共享内存可能重复计数，不是正式峰值或 renderer 独占值），JS heap 在首屏 515,576,426 B；这表明 Retina 内存仍需评估/优化，不能以首屏通过 5s 认定 C 已过。收据 `atlas-integration-dpr2.json` 及三张对应截图已落盘。下一步不要重复首屏单样本，优先补齐真实源拾取/选择、clip-edge/遮挡、不合规渲染形态回退，评估 DPR2 内存与导航，再进行全部示例及正式基准。
