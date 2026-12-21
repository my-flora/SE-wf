# 变更日志（CHANGELOG）

按交付批次记录每次增量（对应 `docs/CHECKLIST.md` 的可演示闭环）。
格式：`[日期] 提交 ｜ 能力 ｜ 验收方式`。日期为合入顺序，非严格日历日。

## 2026-12-20 · 交付产物点开就能跑：小程序在沙盒里真跑起来，不再是"交付物清单 0/0 服务"

- 现象：交付会话已经 `delivered`，点「打开交付应用」出来一张「沙盒预览运行中（交付物清单）· 0/0 个服务就绪」，看到的是一堆源文件，没有任何界面能点。用户的原话是"怎么改让产物可以直接运行，每次生成都可以直接运行"。
- 为什么后端起不来（是交付物的问题，不是环境的问题）：`server/pom.xml` 是单模块，只编 `server/src/main/java`（仅 `CanteenApplication` 与三个 config 类），业务源码散落在 `server/{menu,auth,cart,order,merchant,storage}/…`，pom 根本不含这些目录；且依赖 MySQL + Flyway + Redis，本机也没有 `mvn` 与这两个中间件。这条路上"真跑 Java"客观不可行，继续折腾只是换个方式失败。
- 改法：新增 `mini_preview.py`，把 `miniprogram/` 在浏览器里**离线真跑**——解释 WXML（`wx:if/elif/else` 兄弟链、`wx:for` 继承 item/index、`{{}}` 表达式、`block`）、`rpx` 按 750 基准换算、执行页面 JS（`Page/Component/App/getApp`、`wx.*` 全套模拟：`request/storage/toast/navigateTo/redirectTo/switchTab/reLaunch/navigateBack/getSystemInfoSync`），`this` 用 `Object.create(页面定义)` 建实例。沙盒 `deploy()` 的降级链变成：启动清单 → 小程序离线预览 → 交付物清单；`manifest_source` 记「小程序离线预览」。
- 页面实例的一个真 bug：以前只把 `data/setData` 挂到 `this`，`this.refreshMenu()` 这类页面方法取不到，`onLoad` 静默抛错、页面永远停在空态。改成以页面定义做原型后，`onLoad/onShow/自定义方法` 全部可用。
- 演示数据：交付物没有后端也没有种子数据，页面只能显示空态。预览顶栏加「演示数据」开关，勾上时**只读接口**（`/api/menu/today`、`/api/menu/dishes/{id}`）用交付物自带测试里的 `new Dish(...)` 样例回放（现抽到 6 条，扫描上限 24 条），写操作（下单/登录）仍打真实后端，按页面自己的失败分支走——不伪造接口结果。
- 顺手加了一条质量诊断：把 WXML 里出现的 `class` 与 WXSS 里的选择器做差集，列出"用了但没定义"的类。本次交付查出 **40 个**（`item-image / item-info / item-actions / cart-list / footer-bar …`）——因为 WXSS 写的是 `.cart-item-image`，WXML 写的是 `.item-image`，所以购物车卡片才会挤成一团。这条不修预览，只把根因指出来。
- 默认页与直链：没有 `app.json` 时页面按目录名排序会把购物车排第一，改为首页/菜单优先；`/app/#pages/menu/menu` 可直接定位某一页，方便把某一页的链接发给别人。
- 实测（重启后）：`POST /api/sandbox/deploy` 对 `0eda479e…` 返回 `status=running`、`manifest_source=小程序离线预览`、`/app/` 130 KB；无头 Edge 截图确认菜单页渲染出菜品列表（橙色「加购」、售罄灰按钮、底部购物车条）；再用 CDP 真点一遍：点「加购」→ toast「已加入购物车」、底栏「已选 1 件 ¥12.5」、`localStorage` 写入 `mp:canteen_local_cart` → 点「去购物车」→ 跳到购物车页并显示「宫保鸡丁 ¥12.5 / 小计 ¥12.5 / 移除 / 合计 ¥12.5」；页面无 JS 报错。
- 验收：`node --check` 通过（内联运行时 20 KB）；全量 1234 项通过、2 项跳过（含本轮之后重跑）。
- 建议提交 `feat(sandbox): 小程序交付物在沙盒里离线真跑，无后端时按页面自身分支并把样式对不上的 class 点出来`。

## 2026-12-19 · 需求规格 V2.5 · 原话到需求的闭环

- 待确认原话成为审批门禁。spec_coverage.py 将原话、专家答案（A-01…）、用户决策（D-01…）统一编号并标出处；requirements_workflow.py 新增 `_coverage_gap`，在选定方案写版本之前检查，仍有未归类原话时直接拒绝并列出前三条，不重置阶段，处理完可立即再审批。
- 切句预览前置。spec_coverage.preview 与 /api/spec/split 不改正文、不落盘，返回每句的来源编号、分类、是否算需求；首页「先看看会拆成哪些需求」在生成规格前展示，切错可改原话重看。
- 批量裁决。新增 /api/spec/coverage/batch 与 spec_coverage.update_many，逐条复用单条校验，任一条非法整批拒绝，一次上限 200 条；追溯表增加勾选、全选当前结果与「批量处理所选」。
- 分类与匹配修正。sources 识别「验收：」「目标：」「背景：」等章节前缀，_match_key 去前缀后匹配，解决「功能：浏览菜单」无法关联到正文「浏览菜单」；仅多行输入的首行才可能是项目名，单行整段按原文处理。
- 改动影响面。spec_edit.impact 由需求差异反查任务的 source_refs 与验收标准，保存规格后提示本次改了几个任务、几个验收标准需要重做；/api/spec/revise 与编辑接口均返回 impact。
- 冲突检测与非功能需求出处。spec_quality 新增 QC-20，同模块内允许与禁止、需登录与免登录、自动与手动等相反口径成对报出，规则数 19→20；traceability 对无出处的非功能需求给出警告码 trace.nonfunctional_no_source，按设计不阻断交付，只在报告里可见。
- 界面口径修正。项目列表接口 `_list_projects` 的字段白名单补上 external_suite / external_suite_source，以前列表项不带这两个字段，挂完卷子刷新页面顶部又显示「未挂」；`renderProjectSuiteBar` 改为先按服务端 current 再刷一次，挂载成功直接用返回值重绘，避免异步清单把「已挂上」提示冲掉。卷子清单加「收起」按钮，首页两个入口（列选项、切句预览）改为有边界的按钮样式，选中态由点击决定（`.on` 加加深色，两颗互斥，再点同一颗收起）。`/api/external-suites` 增加 active 字段（未完成会话实际用的卷子），项目配置与本次运行不一致时顶部条标黄说明「这次跑完再换才生效」。
- 验收：新增 tests/test_requirement_upstream.py 17 项（切句、出处回指、批量、匹配、审批门禁、冲突、影响面）；全量 1181 项通过、2 项跳过；app.py、spec_*.py、requirements_workflow.py 编译通过，spec-panel.js 与 index.html 内联脚本通过 node 语法检查。
- 建议提交 `feat(spec): 原话到需求全链路可追溯，待确认拦审批、切句预览、批量裁决与改动影响面`。

## 2026-12-20 · 外部卷子可卸下

- 以前只能「换一份卷子」，没有「不挂卷子」的出口。现在卷子清单底部多了「不挂卷子（卸下当前卷子）」，只在当前已挂时出现。
- 只清项目字段不够：编排开始时 `_auto_external_suite` 会按规格指纹从 `benchmarks/external/index.json` 把卷子自动挂回来，人以为卸下了、下次一跑又挂上。因此 `attach_suite.unregister` 同时撤掉索引登记，后端在 `suite_source` 为空时走卸载分支，返回 `detached / had_suite / unregister`，不再落到旧的「空 source 等于什么都不做」。
- 文案区分：未挂时的说明从「判分只看卷子」改为「判分只剩自审，AI 说通过就是通过」，把卸下的后果说白。
- 验收：临时端口实测 dc 项目（挂 ordering-contract）→ 调用卸下接口返回 `detached=True / unregister=removed` → 项目字段与索引条目同步清空，再查 `current` 为空；测试后现场已还原。全量 1211 项通过、2 项跳过；index.html 内联脚本通过 node 语法检查。
- 建议提交 `feat(suite): 支持卸下项目外部卷子并同步撤销指纹登记`。

## 2026-12-20 · 「原始需求核对」入口找不到

- 三处叫法各说各话：界面按钮是「需求关联」，面板标题是「原始需求核对」，而拦截审批的报错让人去「原始需求追溯」里处理——三个名字指同一个地方，用户按提示找不到，图上就是这一条。
- 统一为「原始需求核对」：弹窗第二排按钮、面板标题、帮助弹窗标题一并改齐；`spec-panel.js` 里那行动态赋值也换掉，否则首屏是新的、检测一次又变回旧名。
- 入口会自己喊人：核查结果里仍有待处理原话时，按钮变琥珀底并带条数（`data-alert="true"`），鼠标悬停写明「还有 N 句原话没落到任何需求上，处理完才能审批」。
- 报错直达：后端拦截文案改为可照做的路径——「请点规格下方的『章节与质量检查』，在『原始需求核对』里逐条处理」；前端 `driveWorkflow` 捕获到这类错误时，在提示后面追加「去核对这几句」按钮，点一下直接打开核对视图（`openSpecPanel(..., view="trace")`），不必再自己翻弹窗。
- 验收：tests/test_spec_quality 与 tests/test_requirement_upstream 共 54 项通过；全量 1211 项通过、2 项跳过；spec-panel.js 与 index.html 内联脚本通过 node 语法检查。修的过程中被 `PanelNavigationTest` 抓到一次真实回归：用 `dataset`/`title` 赋值会抛错，被 `check()` 的 catch 吞掉、导致章节导航不再绑定；改用 `setAttribute` 后恢复。
- 建议提交 `feat(spec): 统一原始需求核对入口，待处理时高亮并从审批报错直达`。

## 2026-12-20 · 核对完仍被判「没落到需求上」

- 根因是命名空间错位。覆盖记录的键是 `source_id = digest(scope + 原文)`，面板写入时 scope 是 `session:<会话号>`；而审批门禁 `_coverage_gap` 重建覆盖表时没传 scope，算出来的是另一套 id，一条也命不中。表现就是：用户把 10 句全人工关联、进度 100%，点方案仍被同一句拦下，而且每点一次都重来一遍，看起来像"回退到重选方案"。
- 修法：`_coverage_gap` 从 `state["coverage_scope"]` 取 scope 传给 `build()`；`_workflow_session` 注入了 records 的地方同时注入 scope，并在 `finally` 里一起弹出（仍然不写回会话状态，保持只读接口不落盘）。
- 提示不再赖着不走。核对面板关窗时，若本次真的写过记录，清掉页面上那句旧的「还有 N 句…」——它只是文本，不会自己消失，留着等于告诉用户"没生效"。全核完时摘要行追加「✓ 原始需求已全部核对完，关掉本窗口回到会话继续审批即可」。
- 拦截文案补一句"重新点一次你刚才选的那个方案就行，讨论和方案不会重跑"，把"会不会重跑一遍"讲明；代码层面 `choose_proposal` 在写版本之前抛错，阶段不重置，方案与讨论记录都还在。
- 验收：新增 `test_records_only_count_under_the_same_scope`（不带 scope 仍拦、带同一 scope 放行）；全量 1212 项通过、2 项跳过；spec-panel.js 与 app.py、requirements_workflow.py 语法检查通过。
- 建议提交 `fix(spec): 修复覆盖记录 scope 错位导致审批判定失效，并清理过期拦截提示`。

## 2026-12-20 · 「查看已有执行」只认浏览器里存的会话号

- 「记录丢了」是错觉。会话一直完整躺在 `projects/_workflow` 里，但「查看已有执行 / 继续已有需求会话」只读 `localStorage` 里存的那个会话号：这个号一旦不在（清了缓存、换机器、上一轮 404 后被清理），界面就直接答「当前任务没有已保存的执行」，连一次查询都不发。等于把人挡在自己数据外面。
- 新增 `GET /api/workflow-sessions?project_id=&kind=&limit=`：按项目与类型列出可恢复的会话，返回状态、轮次、更新时间、是否已交付；已删除项目名下的会话不列（列出来也打不开），读不出来的记录跳过不影响整份列表。实测校园食堂：delivery → `a541aeff`（执行任务 · 第 6 轮）；requirements → `a18aa2b9`（已通过）、`a845f7eb`（澄清中）。
- 前端抽出 `resumeWorkflowFromServer(kind, container)`，两颗按钮都改走它：有本地号码就直接恢复；没有就向后端要一份列表，按行显示「状态 · 第 N 轮 · 更新时间 · 会话短号」加一颗「继续这个」，选中后写回 localStorage 再进入会话。列表为空时才说"还没有执行记录"。
- 这同时补上上一轮的短板：404 后清掉本地编号是对的，但清了没有找回来的路，等于把"记录丢了"做实。
- 验收：tests/test_session_missing.py 增到 9 项（按项目/类型过滤、隐藏已删项目的会话、按更新时间倒序、坏记录跳过）；全量 1223 项通过、2 项跳过；app.py 编译通过，spec-panel.js 与 index.html 内联脚本通过 node 语法检查。
- 建议提交 `feat(session): 新增按项目列会话接口，「查看已有执行」改为从服务端找回`。

## 2026-12-20 · 「工作流会话不存在」不说为什么

- 这句 404 以前是同一条文案，覆盖两种完全不同的成因：会话所属项目已被删除（记录归档到 `projects/_deleted`），以及会话记录本身不见了（目录被清理、换机器没带过来）。用户看到的只有一句"不存在"，点继续、刷新、再点，都撞同一面墙。
- 后端 `_session_missing_payload` 分开报：项目被删 → 「这个会话所属的项目已被删除，所以打不开了。项目列表里也已经没有它；要继续做，就在当前项目里重新开始一次。」；记录丢失 → 「这个会话的对话记录已经不在了（被清理过，或换机器时没带过来）…」。两处 GET/POST 会话接口、交付包下载、沙盒预览统一改用它；返回体带 `reason` 与 `recoverable`，不再只有一个 error 字符串。
- 前端 `api()` 把非 2xx 的响应体挂到 `Error.payload` 上，`driveWorkflow` 捕获到 `recoverable` 时就地清掉 localStorage 里那个失效的会话编号，并在提示后加一颗「重新开始一次」按钮，不再让红字孤零零挂着。
- 追查中发现两个更误导人的误判，一并修掉：
  - `_read_json_file` 原先一次读失败就返回 None，调用方据此报「会话不存在」。而 Windows 上会话正在跑时 `os.replace` 顶掉 `state.json`，读取方会短暂读不到——用户看到的是"对话记录被清理了"，实际上文件完好、进度一点没丢。现在读失败重试 4 次（每次 40ms），仍失败才继续判定；且文件明明存在却读不出来时单独报 `session_busy`：「这个会话的记录现在读不出来，通常是它正在被另一个操作写盘……进度没有丢」。
  - `_workflow_session` 新建路径里 `_read_project` 抛的「任务不存在」也被当成会话问题吞了。现在按异常内容区分 `project_missing`（会话引用的项目找不到）与 `invalid_id`（编号格式不对），不再一律说成记录丢了。
- 加了一行排查用的日志：`/api/workflow-session` 返回 4xx 时写 `logs/session-errors.log`，含时间、方法、路径、body 里的会话号、code、reason、error。以前这类问题只有一句红字，事后完全无法复盘是哪个编号、哪条路径；现在看文件即可。写日志失败不影响响应。
- 实测（重启后）：已删项目名下的会话 → 404 `reason=project_deleted`；随机不存在的编号 → 404 `reason=session_missing`；state.json 写入非法内容 → 404 `reason=session_busy`；正在跑的校园食堂交付会话 → 200。
- 验收：新增 tests/test_session_missing.py 五项（项目被删、记录丢失、记录不可读按"正忙"报、项目读取失败、编号不合法不抛错）；全量 1219 项通过、2 项跳过；app.py 编译通过，spec-panel.js 与 index.html 内联脚本通过 node 语法检查。
- 建议提交 `fix(session): 会话打不开时区分四种成因，读盘失败先重试再判定，并记录 4xx 排查日志`。

## 2026-12-20 · 「打开交付应用」同样报会话记录不存在，纯后端交付永远打不开

- 现象：长路径修完之后，点「打开交付应用」仍然弹「这个会话的对话记录已经不在了」，内部提示还是指 `…\0eda479e…\workspace\server\merchant\`。同一条错的解释第二次出现，人只会认为"根本没修"。
- 根因一：沙盒复制副本走 `shutil.copyfile(普通路径)`。`tracked_files` 已经能列出那条 261 字符的产物，复制却报"系统找不到指定的文件"，异常冒到 `/api/sandbox/deploy` 的 `except FileNotFoundError`，被当成会话号问题。修法：`_copy_workspace` 两侧都走 `local_workspace.io_path`；该路由改为先读 `state.json`——记录在就返回 409 `reason=sandbox_internal`（「沙盒启动失败：复制交付物时有个文件读不到（具体路径）。会话进度没有丢，刷新后可以再点一次」），记录真的不在才走 404。
- 根因二：`_session_missing_payload` 末尾缺一条防线。记录读得到、项目也没删，却仍然落到 `session_missing`。新增分支：只要能读到记录就返回 `internal_error`（「这一轮没跑完（内部异常），会话进度没有丢」），与 `project_deleted` 一样按真实成因说。
- 根因三（这次打不开的真正原因）：交付物是 Java 后端 + 微信小程序页面，既没有 `index.html` 也没有 `workflow-serve.json`，沙盒推导启动清单只能报「既没有可启动的 HTTP 服务」。也就是说这类交付**到交付这一步必然打不开**。现在退一步：推导失败时生成一张交付物清单页（`_file-browser/index.html`，内联文件树 + 文本内容，单文件 ≤96 KB、总量 ≤3 MB），沙盒照常起网关，`manifest_source` 记为「交付物清单」，并在提醒里写明"要让页面真正跑起来，得在工作区加一份启动清单"。
- 前端同步两处：交付卡片状态行把沙盒 `warnings` 第一条显示出来（否则会以为应用本身长这样）；`driveWorkflow` 的 catch 原先见到 `recoverable` 就清掉 localStorage 里的会话号，新的 `internal_error` / `sandbox_internal` 也带这个标记，会把好好的会话真的踢掉——改为只对 `session_missing` / `project_deleted` / `invalid_id` 清号。
- 顺带把其余还会撞 260 字符的拷贝一次性收口：`product_checks._copy`（跑验收命令前的暂存副本）、外部卷子搬进工作区（不再 `copytree`，逐文件走长路径）、换绑工作区搬产物、本地成品脚手架复制模板。
- 实测（重启后）：`POST /api/sandbox/deploy` 对 `0eda479e…` 返回 `status=running`、`manifest_source=交付物清单`、`apps=[files]`；`/files/` 页面 482 KB，能搜到 `MerchantMenuController.java` 与 `menu.wxml`。
- 验收：`tests/test_local_workspace.py` 增 `LongPathTest`（真造 ≥260 字符路径，验证读、写、替换、摘要、登记表全通）；`tests/test_sandbox_deploy.py` 增「无入口交付退化为文件清单」；`tests/test_session_missing.py` 的 `test_internal_message_is_never_treated_as_session_id` 改为断言 `internal_error` 且不含"已经不在了"；全量 1234 项通过、2 项跳过；前端内联脚本通过 node 语法检查。
- 建议提交 `fix(sandbox): 复制交付物走长路径，打不开时按真实成因报错，无入口交付降级为文件清单`。

## 2026-12-20 · 刷新后点继续必挂：Windows 长路径把整轮合并卡死

- 现象：交付会话每轮在合并阶段崩溃，接口层报「对话记录已经不在了」或「会话编号不是有效的编号」，刷新、重试、再点继续全部复现，而会话本身完好。日志里的异常指向 `…\workspace\server\merchant\menu\src\main\java\com\campus\canteen\merchant\menu\.MerchantMenuController.java.tmp`。
- 根因不在会话，是 Windows 单条路径 260 字符上限：会话工作区前缀叠上 Maven 标准包路径后，目标文件已经 261 字符，`\\.文件名.tmp` 临时名更长。`mkdir` 正常（父目录 233 字符），紧接着 `open` 就报 Errno 2 / WinError 3——"系统找不到指定的路径"，看上去像文件不存在，其实一步都没执行。同一个文件每轮都撞，人只能反复点继续。实测复现：261 字符路径 `write_text` 失败、加 `\\?\` 前缀后读写与 `os.replace` 全部通过。
- 修法：`local_workspace` 新增 `io_path`（超 240 字符自动加 Windows 长路径前缀）与配套的 `read_text / write_text / replace / is_file`，`tracked_files`、`snapshot`、`digest`、`publish`、交付侧的合并写入、审查读源码、单测复制、人工接管校验统一改走它；`_merge` 的临时名从 `.文件名.tmp` 换成短名 `.wfc-xxxxxxxx.tmp`，写不进去时直接覆盖目标，不再让整轮合并挂在临时名上。
- 顺带修掉两个把这个错误放大的地方：
  - `_context` 与 `_advance` 里三处硬取 `issue["task_ids"]`，一条不带该字段的会话级提示进来整个执行线程就 `KeyError`；改成按缺省空列表处理。
  - 接口层以前把内部 `FileNotFoundError` 一律当"会话不存在"。现在只要 `state.json` 还在，就降级成「这一轮没跑完：工作区里有个登记过的文件读不到（具体路径）」，写进会话级 `notices` 并在页面提示，会话照常可继续；只有会话真没了才报 404。同时把 4xx 与 500 的完整调用栈落到 `logs/workflow-crash.log`，不必再靠猜。
- 实测：校园食堂交付会话连续三次"继续"由 revision 32→35、batch 3→4，此前一直写不进去的 `MerchantMenuController.java` 落盘 5742 字节，页面无红字；261 字符路径读写、替换、摘要全部通过。
- 验收：`tests/test_session_missing.py` 增至 13 项（内部缺件降级为可继续、会话真没了仍报 404、提示不进任务问题列表），`tests/test_delivery_interaction.py` 增 1 项（无 `task_ids` 的提示不打崩执行线程）；全量 1232 项通过、2 项跳过；app.py、delivery_workflow.py、local_workspace.py 语法检查通过，前端内联脚本通过 node 语法检查。
- 建议提交 `fix(workspace): 支持 Windows 长路径，修复合并阶段反复崩溃与被误报成会话丢失`。

## 2026-12-20 · 执行 Agent 反复读取同一处内容

- 现象：交付阶段 T-01 连续几轮报「连续重复读取相同内容，未继续实现或提交，已结束本次调用」，任务被一次次拆成 T-01-S1…S7 仍然过不去。
- 直接原因是熔断太早：`_read_streak` 一到 `MAX_REPEATED_READS`（3）就抛 `ToolCallLimit`，模型往往只是"想再确认一遍再动手"，整个任务白跑一轮，额度也白花。现在改成两段式：第一次撞线不判死，把这一次的读取结果换成「本次读取已跳过：…请立刻 write 或 finish」，结果变了、重复计数自然归零，等于强制它换个动作；纠正过一轮还原地打转，才终止调用省额度。
- 根因是任务本身没料可读：T-01 只允许写 `docs/api-contract.md`、`docs/data-model.md`，却被排在所有编码任务之前，且 T-02 起全部依赖它。源码还没写，文档任务去读源码当然读不到，只能反复读规格。因此对"契约里全是文档路径"的任务（`doc_only`）单独加了提示：事实都在设计规格里，源码此时可能尚未实现，不要再读源码目录或重复读同一段规格，直接按规格 write；跳过读取的文案也换成文档版，明确"同一处再读不会出现新内容，请立刻写出文档"。
- 建议：这类"文档补缺口"任务不要挡住第一条编码任务，或直接由编排阶段把文档任务排在对应编码任务之后；否则提示词只是让模型别再空转，任务本身仍然无代码事实可依。
- 验收：新增 `DocOnlyReadLoopTest` 两项（文档任务拿到文档版提示、代码任务仍是通用提示）；`test_tool_limit_records_attempt_and_schedules_independent_subtasks` 的读取次数期望改为两轮阈值再多 2 次（8 次）；全量 1214 项通过、2 项跳过。
- 建议提交 `fix(delivery): 重复读取先跳过再熔断，并对纯文档任务给出专属引导`。

## 2026-12-18 · 需求规格 V2.4 · 需求追溯与人工确认

- 第一阶段补齐待确认事项的操作入口。新增 spec_coverage.py 和 tests/test_spec_coverage.py，将 spec_risk.py 的原话匹配移到独立模块。web/spec-panel.js 新增帮助、立即核对、搜索、多选关联、待补充、范围说明和分类纠正。共享 app.py 扩展规格接口，run_tests.py 仅注册新测试。
- 第一阶段验收：6 项关联测试通过。Edge 临时页面验证标题排除、多选、空选和排除原因校验、重新检测、待补充跳转、特殊字符展示和未保存正文保护。
- 建议提交 `feat(spec): 新增需求关联管理与人工核对功能，优化原始需求分类及操作引导`。
- 第二阶段在 app.py、spec_coverage.py、spec_quality.py 和 web/spec-panel.js 实现独立关联存档、版本冲突校验、撤销、变更复核和部分失效提示。QC-16 至 QC-19 按主要状态计数，不影响审批。会话与项目分别保存，临时文档仅保留在当前页面。
- 第二阶段验收：tests/test_spec_coverage.py 共 11 项通过。Edge 独立会话验证刷新后保留多选、描述修改显示新旧内容、部分编号消失、正文恢复与撤销。测试未修改真实会话。
- 建议提交 `feat(spec): 支持需求关联持久化、关联失效检测与变更复核`。
- 第三阶段在 spec_coverage.py、app.py 和 web/spec-panel.js 增加本地候选推荐、约束差异提醒和关联进度。spec_report.py 新增第六部分需求追溯矩阵，统一预览、Markdown、Word 和打印数据，调整六列概览宽度。tests/test_spec_quality.py 和 tests/test_spec_coverage.py 验证 19 项规则、8 个部分、状态统计与导出内容。
- 第三阶段验收：全量 1154 项通过，含 15 项新增追溯测试。Node 语法和 Git 差异检查通过。Edge 验证推荐不默认勾选、4 小时与 8 小时差异提示、390 像素预览、两种文件下载及打印视图。隔离临时项目并发提交时仅一次写入成功，重启本地服务后关联仍有效。未调用模型，无新增运行依赖。
- 建议提交 `feat(spec): 新增需求候选推荐、关联进度可视化及需求追溯矩阵`。

## 2026-12-18 · 需求规格 V2.3 · 需求完整性与变更风险

- 第一阶段解决整节删除后仅总数发生变化的问题。在 spec_risk.py、spec_quality.py 实现 QC-11 至 QC-14，按保存基准识别模块、核心及一般需求删除，缺乏可靠编号时提示复核。app.py 只扩展质量接口，沿用历史读取的本机访问限制。风险不进入审批阻断项。
- 第一阶段验收：tests/test_spec_quality.py 新增 6 项专项测试通过，Edge 调用本地接口删除 3.1 得到 1 项模块风险和 1 项编号警告。
- 建议提交 `feat(spec): 增强需求完整性检查，支持子章节异常与功能模块缺失检测`。
- 第二阶段在 web/spec-panel.js 区分主动复检和自动检查，按问题身份比较新增、解决项，可直接查看基准与当前正文的差异。spec_report.py 增加第五张概览卡片及第六部分风险分析，综合结论移至第七部分。无基准时显示未执行。
- 第二阶段验收：质量模块 32 项通过。Edge 临时页面验证删除 3.1 后需求 7→5、模块 2→1，重复检查不累积，恢复原文解决两项，保存后重新打开仍能查到删除记录。预览、Markdown 和 Word 下载、打印视图均通过。
- 建议提交 `feat(spec): 新增需求变更风险分析与重新检测反馈，升级正式质量报告`。
- 第三阶段在上述质量接口、规则、报告及面板中增加 QC-15、QC-16。检查验收标准引用的显式编号，按会话或项目已有原话核对需求。仅作文本关联，未匹配项交由人工确认。沿用原有解析及审批逻辑，未修改上游流程。
- 第三阶段验收：Edge 隔离样例验证会话和项目来源分离、无效编号定位到第八章、历史基准忽略文末换行差异。tests/test_spec_quality.py 覆盖本轮新增规则、风险合并、旧版兼容、检测差异及多格式内容一致性。
- 建议提交 `feat(spec): 增强验收标准引用一致性与上游需求关联检查`。
- 最终验收：质量模块 37 项通过，全量离线回归 1139 项通过、0 失败。初次运行缺少 pytest，测试入口将外部测试文件误计为零项，改用含 pytest 的临时 Python 3.12 环境重跑，确认该文件 59 项全部执行。无新增运行依赖。Edge 验证单章删除后重编号仍有风险，390 像素宽预览无横向溢出。Node 语法检查与 Git 差异检查通过。

## 2026-12-18 · 需求规格 V2.2 · 可视化版本对比

- 原始差异文本混入未修改的上下文，编号摘要也无法说明普通正文和空行的变化。现在可直接查看历史版本到当前正文的变化，未保存修改会单独标明。
- 新增 spec_compare.py，按唯一显式编号匹配需求，重复编号和无编号内容按文本对齐。分章统计需求、正文、格式变化，标出移动位置，保留段落分隔、代码缩进和 Markdown 硬换行。超长段落采用整段高亮。
- 共享接口 app.py 仅扩展 /api/spec/compare，保留 changes、diff。web/spec-panel.js 的版本记录窗口新增统计卡片、筛选、章节折叠、差异高亮和窄屏上下对比。仅有格式变化时直接显示详情。
- tests/test_spec_quality.py 新增 9 项测试。离线全量回归 976 项通过，Node 语法检查通过。Edge 临时页面验证未保存正文、增删改筛选、章节折叠、版本切换与延迟响应、恢复为新版本，以及 1366 和 390 像素宽度布局。删除第八章标题后的空行仅报告 1 处格式变化。
- 建议提交 `feat(spec): 升级可视化版本对比，支持变更统计、章节分类、精准差异高亮与格式变化识别`。

## 2026-12-18 · 需求规格 V2.1.1 · 修复全文显示

- 修复点击「全文」只剩标题、底部仍显示章节名的问题。原逻辑将没有章节名的行当成切片起点，随后读取空对象导致异常。现在先合并当前编辑，再显示完整正文并回到顶部。
- 修改 web/spec-panel.js，增加全文和当前章节的选中状态，重新检测后保持高亮。修改 tests/test_spec_quality.py，增加真实前端事件处理器的切换回归测试。
- 验收：967 项测试全部通过。独立 Edge 测试会话中，从第一、第五、第九章连续两次点击全文，全文与原稿一致。第五章未保存的修改在切换后保留，检查、保存、版本对比与恢复、Markdown 和 Word 下载及打印预览通过。
- 建议提交 `fix(spec): 修复全文模式内容截断及章节切换状态异常`。

## 2026-12-18 · 需求规格 V2.1 · 质量检查报告

- 解决零问题时只导出标题和统计行的问题。报告始终展示质量概览、九章状态、需求统计、十条规则、问题详情与综合结论。旧会话标明未执行的检查，审批判定保持不变。
- 章节编辑与质量报告分开显示。点击问题定位原文，编辑后重新检测。预览、Markdown、Word、打印与另存 PDF 共用一份带时间和正文版本标识的检查结果。
- 新增 spec_report.py。修改 spec_quality.py、spec_document.py、web/spec-panel.js、tests/test_spec_quality.py。共享 app.py 仅扩展 /api/spec/quality，按需返回报告导出内容。
- 验收：原有 959 项加 7 项报告测试，966 项全部通过。Edge 验证零问题、阻断、仅建议、点击定位、重新检查和移动端宽度。校对下载的 Markdown、Word 与打印页的版本标识，36 条零问题样例生成 3 页 PDF。Word 已检查 XML 并用 python-docx 重读，未用桌面 Word 逐页检查。
- 建议提交 `feat(spec): 升级需求规格质量检查报告，支持统计分析、规则明细、在线预览与多格式导出`。

## 2026-12-18（第十四条）· 运行环境口径收紧：明确要求 Python 3.10+，3.8/3.9 不再声称支持

- **起因**：Python 3.9 下跑全量是 7 failures + 10 errors，其中一批是 `TypeError: write_text() got an unexpected keyword argument 'newline'`（`Path.write_text(newline=)` 是 3.10 才加的参数，出现在 `local_product/scaffolds/local-web` 的 `scaffold.py` 与 `app.py` 的会话写入里）。代码里一直有「本机服务解释器是 3.8」的兼容注释，等于默许在 3.8/3.9 上跑，但实际跑不完交付。结论：**不修 3.8/3.9 兼容，改为不支持**——门槛写清楚，比半支持更诚实。
- **启动即拒**：`app.py` 启动横幅低于 3.10 时打印「本产品需要 Python 3.10 或更高版本，当前是 3.x」并 `SystemExit(2)`，不再沿用原来那句「部分功能可能异常」继续起服务。实测 Python 3.9.13：横幅正常打印、退出码 2、端口不监听。
- **口径统一**：`README.md` 快速开始第一条改为「运行环境：Python 3.10 或更高版本。3.8/3.9 不受支持」；`docs/交接文档.md` 的启动说明与故障表同步（原「用 3.8 会缺 is_relative_to」改为「3.8/3.9 不在支持范围，启动会 exit 2」，并给 `py -0p` 查本机版本）；`start.bat` / `start-demo.bat` 的注释由「plain python 可能落到 3.8 缺 is_relative_to」改为「需要 3.10+，3.8/3.9 不支持（缺 write_text(newline=)）」。
- **保留手写的 `within()`**：`local_workspace.within()` 仍用 `relative_to` 而不用 `Path.is_relative_to`，但注释不再声称「因为服务跑在 3.8」，改为「门槛已是 3.10+，手写更稳、异常边界更清楚」，并指向 `tests/test_local_workspace.py` 里的历史踩坑记录。实现不动，避免牵动已冻结的测试。
- **不动的东西**：`tests/` 一个文件没改（测试不可变）；`local_product/scaffolds/local-web` 本来就在 `launcher.py` / `start.bat` / `README.md` 里硬检 3.10+，与本次口径一致，无需改。
- **验收**：`python -m py_compile app.py local_workspace.py` 通过；全量 `python -X utf8 -m unittest discover -s tests`（`SE_WORKFLOW_OFFLINE=1`）**1111 条 / 0 失败 / 80.7s**；Python 3.9.13 启动实测拒绝并 exit 2。
- **未做（等 PR 之后）**：browser 检查（Playwright Chromium 314MB 首次下载未完成）、清单命令 browser 无通过记录、R-011「微信公众号服务通知推送」无实现——三条都不影响 CI 与本次 PR。

## 2026-12-18（第十三条）· CI 只在 runner 上红的那几条：8.3 短名把同一个目录判成两个

- **起因**：`hw2-orchestration` 推上去后 GitHub Actions（`windows-latest` × Python 3.10/3.13）稳定红 4 条（`test_project_rebind` 3 条 + `test_workflow_sessions.test_delete_project_archives_platform_data_and_preserves_workspace`），本地同一份代码全绿。本地复现办法：用目录联接造 `temp_link → real_temp`，再把 `TEMP/TMP/HOME/USERPROFILE` 指过去，等价于 runner 的 `C:\Users\RUNNER~1\AppData\Local\Temp`。复现后 traceback 显示两边只差 `temp_link` 与 `real_temp`。
- **根因**：`local_workspace.directory()` 返回 `Path(...).resolve()` 之后的**真实**路径，`/api/projects`、`/api/project/workspace`（首绑与换绑）都把它原样写进 `project.json`；而测试断言的是**用户传进来的那个字符串**。runner 的临时目录是 8.3 短名，`resolve()` 会展开成 `runneradmin`，于是存档路径、请求路径、断言路径三个字符串互不相等 → 必红。同一根因的另一半：换绑接口判「目录没变」用的是 `os.path.abspath()`（不展开短名/联接），只改写法也会被判成换绑。
- **修法**：新增 `_display_path()`——**用户给的哪个写法就存哪个写法**，前提是它 `resolve()` 之后确实是同一个目录（否则回落真实路径）。三处写入点（`/api/projects` 建项、换绑、首绑）统一走它；`_register_workspace()` 的值对校验仍用 resolve 后的目录，返回值保留原写法；「目录没变」的判断改成两边都 `resolve()` 再 `normcase()` 比。产品语义上这也更对：界面上显示的就是用户当初选的那个路径，不会莫名其妙变成长名。
- **验收**：模拟 CI 环境（junction + 临时 TEMP/HOME）`python -X utf8 -m unittest discover -s tests` → **1111 条 / 0 失败 / 63.7s**（修前同环境 4 条失败）；本机正常环境 **1111 条 / 0 失败 / 62.5s**。本轮代码只动 `app.py`（+29 −5），不动任何测试文件——问题在产品，改测试等于放松验收。
- **前两轮同源修复（已提交）**：`394289f` workflow 装 `pytest/behave/selenium` 并把失败用例清单回放到日志尾部（原先只有「缺依赖」提示，看不出哪条红）；`e672c29` `_bound_root()` 先 `resolve()` 再比，否则兜底校验自己就把合法目录判成「工作区路径已指向其他目录」。

## 2026-12-18（第十二条）· 合并 main 后的整改：挂卷子真搬目录、状态不再说两套、68 条缺陷逐条补证据

- **起因**：`git merge main` 后用真实会话核对，发现四处「界面说一套、磁盘是另一套」。① `POST /api/project/external-suite` 只把 `external_suite` 字符串写进 project/session，**从不调 `stage_external_suite()`**——会话里写着 `ordering-contract`，工作区里只有旧的 `exam/`，审查按「卷子不存在」判失败，而界面显示「已挂载」。② `_external_suite_status()` 只要有 target 就报 `attached`，不校验目录是否真在。③ 挂卷按钮绕过 `_check_external_suite()`（拒 `tests/`、拒 local-web）两条硬校验，要等审查轮才炸。④ 规格第 8 章已改结构化验收表，但 `start()` 的 SPEC-AC 仍读被 `render_line()` 拍平的 `spec["acceptance"]`，「验证方式/优先级」两列丢失。
- **挂卷接口改成真搬**：`app.py` 里先 `validate_external_suite()`（无效直接 400 且不写 project），再 `stage_external_suite(..., replace=True)` 落盘，旧目录名与新名不同则 `shutil.rmtree` 并回传 `removed_previous`；`external_baseline` 置空、`external_notes` 保留末 10 条；成功之后才 `_save_project()`。`stage_external_suite()` 新增 `replace` 参数（默认 False，不破坏开会话时的既有语义）。
- **状态不再掩盖不一致**：`_external_suite_status()` 新增 `workspace` 入参，「有名字、没目录」报 `attached_missing`；前端该状态标红并把按钮文案改成「重新挂一次」。
- **结构化验收真正进执行链路**：`start()` 优先从 `spec["acceptance_items"]` 派生 SPEC-AC，`id` 仍为 `SPEC-AC{n}` 保兼容，新增 `method / priority / spec_item_id / precondition / expected`；无结构化条目时回落老 bullets（旧存档不被新规则判死）。
- **course 档强制检查类型显式化**：新增 `DEFAULT_COURSE_CHECKS = ("unit", "smoke", "browser")`，`gate_profile == "course"` 且未显式声明时默认生效；原口径只活在 `product_checks.validate_manifest` 的隐含默认里，说不清「到底强制了哪几类」。
- **缺陷台账逐条补证据（不改写历史）**：`defect_ledger.build()` 新增 `resolutions` 参数与 `apply_resolutions()`，把逐条核销结论叠在投影之上而不是伪造一轮审查记录。三条护栏：只关 `open` 条目；核销之后又出现（`reopened_at` 更晚）或最后出现轮次晚于核销轮次的一律不认；`verified` 只能来自真实复跑，其余一律 `unverified` 并写明「为什么算关」。会话侧落 `state["defect_resolutions"]`。
- **68 条的核销结果**：**65 条 verified / 3 条未关**。6 条前端 `.js` 的 ES module 假警告 → 重跑当前 `syntax_error()`（落临时文件、`.mjs`/`.cjs` 双检）全部通过；43 条「测试引用未匹配到唯一通过的方法」→ AST 先确认方法确实存在，再用 `unittest -v` 的逐条记录证明其通过（101 条用例全绿）；11 条「需求缺通过的行为测试」→ 逐条绑定到具体用例（R-001…R-010）。未关的 3 条：browser 检查（首次运行需下载 Chromium 314MB，未完成）、清单命令 browser 无通过记录、R-011「微信公众号服务通知推送」（**既没有用例也没有实现**，不编证据）。
- **顺带修掉的 5 个产品缺陷**（点餐程序工作区）：① 种子从不建店家账号，登录接口对首次手机号一律建成 `customer`，店家端后台所有写操作都会 403 → `seeds/seed_data.py` 增 `seed_merchant()` 并在 `verify_seed()` 里校验 `role=merchant`；② `ensure_today_slots()` 只补今天，顾客查明天的可约时段永远是空 → 改 `ensure_slots_until(目标日期)`，查哪天补到哪天（幂等）；③ 订单超时关闭后支付统一返回 409，契约要 422 → 记住「本次被超时关掉」的订单 id，单独返回 422；④ 验证码锁定分支只写「次数过多」，与契约「账号已锁定」不符 → 改文案；⑤ `tests/`、`server/` 不是包，`python -m unittest discover -s tests` 永远报 `Start directory is not importable` → 各补 `__init__.py`，命令改 `-s tests -t tests` 并新增 `unit-server`（`workflow-checks.json`）。
- **观测层容错**：`_session_view()` 对非法会话号（单测假会话、损坏记录）不再因 `_session_path()` 抛 `ValueError` 整页崩，降级为「没有工作区」。
- **数据修复**：需求会话 `e9579964…` 的 `workspace_path` 从 `D:\Desktop\计科2401` 改为 `D:\Desktop\点餐程序2`（与执行会话、`project.json` 对齐，改前已备份）。工作区补 `README.md`（安装/种子/启动/四类检查/账号表/目录结构），对应缺陷「缺少项目启动说明」。
- **卷子清单不再只说文件数**：`attach_suite.count_cases()` 数 `def test_` 与 `Scenario:`，`cases` 改报条数、另给 `files`；前端文案「N 条用例（M 个文件）」；覆盖率标题改「需求可执行覆盖率」，与「验收条件可执行占比」区分开。
- **验收**：新增 `tests/test_suite_mount_wiring.py` 16 条（真搬目录、换卷子清旧目录、`tests` 目标拒绝且 project 不被写、local-web 拒绝、`attached_missing/attached/none` 三态、`replace` 语义、SPEC-AC 带 method/priority、course 默认三类、用例条数），已并入 `run_tests.py` 流程层；全量 `run_tests.py`（`SE_WORKFLOW_OFFLINE=1`）**1102 条 / 失败 0 / 76.06s**（合并基线 1086）。
- **合并 main 带进来的 6 个提交**（`bdd21b6`…`85dcc58`，+401 行）：一键执行支持带失败证据的定向返工；施工图验收映射派生 DESIGN-AC 并禁止 Worker 自定义验收标准；业务验收绑定真实证据；交付链路接入施工图约束；语法检查器不可用时按跳过处理（不算语法错）；观测层 V1.5 与施工图结论注入写码链路。冲突两处已人工合并：`delivery_workflow.start()` 形参合并为 `external_suite, release_profile, required_check_kinds, design`（少任一个即 NameError）；`quality_checks.syntax_error()` 的 `.js` 分支保留本分支的 `_node_error()`、未装 node 时取 main 的「跳过」语义。

## 2026-12-18（第十一条）· 规格第 8 章改结构化验收表，挂卷子改成「列出来点一下」（未提交）

- **起因（用户原话）**：「卷子 5 条只覆盖 3 类验收条件，金额那条只验了规则可读，没验满减先减、打包费后加的实际结果」+「人不会写卷子，三步操作太麻烦」。选了方案 A（治本）：把验收标准从「一句自然语言」改成「编号 / 前置条件 / 动作 / 期望结果 / 验证方式 / 优先级」六列表格，让每条验收自带可判定结果；同时把挂卷子从手打路径改成列清单点选。
- **新增 `acceptance_items.py`**：`parse(markdown)` → `{mode: table|bullets|none, items[], problems[], columns[]}`；`problems()` 只对表格模式报错（编号/动作/期望为空、仍是「（待填写）」占位、编号重复），老格式（`- [P1] …` 自然语言）不报错——旧存档不能被新规则判死。
- **`doc_templates.py` 四处**：① 生成提示词第 8 章改表格并写明「列不可删、期望结果必须是外部可观察的状态/字段值/金额/消息」；② 空白模板第 8 章给表格骨架（占位行 `AC-1 | （待填写）…`）；③ 顶部填写说明加一条；④ `requirements_structure()` 对第 8 章加特判：**只有表头没有数据行也算空章**（否则「覆盖 0 条」照样过结构检查）。
- **向下接通**：`contracts.DesignSpec` 新增 `acceptance_items` 字段（`to_dict` 一并输出）；`spec_parser.parse_spec()` 在流式解析之后用结构化结果覆盖——流式解析会把表格按竖线切成碎片（一份 5 条验收能变 20 条假条目）；`requirements_workflow._review_issues()` 并入 `acceptance_items.problems()` 并去重。
- **挂卷子按钮（`app.py` + `web/index.html`）**：新增 `GET /api/external-suites?project_id=`，返回 `discover_suites()` 的清单与项目当前已挂项；前端点「给这个项目挂一份卷子 / 换一份卷子」后，在按钮下方直接列出「路径 + 名称 + 类型 + 用例文件数 + 挂这个」，点一下即挂（不再 `prompt()` 手打路径）。卷子行同时从「轮次详情」挪到卡片顶部固定位置：详情按 phase 分支渲染，等待态根本看不到，这就是「挂卷子的按钮在哪」的直接原因。
- **实测**：`GET /api/external-suites` 真调用返回 7 份卷子（nl2repo/schema、nl2repo/six、toys×4、suites/ordering-contract），`current={source: benchmarks/suites/ordering-contract/tests, target: ordering-contract}`；`POST /api/project/external-suite` 重挂实测 `ok=true, session_applied=6f3b90ff…, fingerprint=6601199d9142`。表格解析实测：2 行表格 → 2 条条目（字段齐全）；只有表头 → 结构检查判「验收标准」空；占位行 → 报「动作/期望结果为空」；编号重复 → 报重复；老格式 3 条 → 不报格式问题。
- **测试**：新增 `tests/test_acceptance_items.py` 10 条（表格解析、表头判空、占位拦截、重复编号、渲染成一行、`parse_spec` 覆盖碎片、老格式兼容、评审门禁双向、空白模板是表格），已加进 `run_tests.py` 流程层。全量 `run_tests.py`（`SE_WORKFLOW_OFFLINE=1`）**1073 条 / 失败 0 / 91.27s**（上轮 1063，本轮 +10）。

## 2026-12-18（第十条）· 卷子补齐到规格 5 条验收全覆盖，顺带抓出「退款模块整体没注册但系统报健康」（未提交）

- **起因（用户原话）**：「卷子既然是已经有的，为什么这次还有这么多条验收没进卷子」。先纠正上一轮措辞：「已有」说的是**形态**——卷子是一份现成目录，平台不会按规格生成（那是自己出卷自己考）；不是说仓库里躺着一份内容完备的点餐卷子。仓库现有 6 份卷子断言的是 todo / money / webpage / calc / schema / six 的行为，对点餐题一条都用不上。这 7 条是照规格第 8 章新写的，写到哪算哪，所以还剩 3 条没进去。
- **补齐**：新增 3 条，卷子共 **10 条**，覆盖规格第 8 章全部 5 条验收——
  1. 下单 + 支付 → 2. `test_paid_order_is_accepted_then_completed_with_pickup_code`（接单→备餐→完成，必须有取餐号且通知顾客）→ 3. `test_pickup_passes_with_pickup_code_and_phone_tail_only`（尾号+取餐号核验通过、错尾号不得通过）→ 4. `test_cancel_request_and_merchant_approve_marks_order_refunded`（顾客申请 + 店家确认 = 已退款且原路退回）→ 5. 金额 2 条（满减先减、打包费后加 + 边界）。
- **用到的契约**（都在沙箱工作区里核对过）：`POST /api/v1/orders/<id>/pay`、`server.payment.gateway.build_notify_payload()`（该函数注释即写明「沙箱联调 / 自动化验收使用」）+ `POST /api/v1/payments/wechat/notify`；`POST /api/v1/admin/orders/<id>/{accept,complete}`、`GET /api/v1/admin/orders/<id>/verify-pickup?phone_tail=&pickup_code=`；`POST /api/v1/orders/<id>/cancel`、`POST /api/v1/admin/orders/<id>/confirm-cancel`。
- **店家身份**：规格只写了「店家在后台点接单」，没定义店家怎么登录；卷子用项目自带的 `create_access_token(uid, phone, "merchant")` 签一个店家 token，并在代码注释里注明「若补了公开店家登录入口，应改走该入口」。
- **首跑结果：9 passed / 1 failed**，失败是 `/api/v1/orders/<id>/cancel` 返回 **404 资源不存在**。
- **根因（实现缺陷，不是卷子问题）**：`server/refund/__init__.py` 从 `server.refund.service` 导入 `reject_cancel`，但 service 里**没有这个函数** → `server.refund` 包 import 失败 → `create_app()` 的 `register_blueprints()` 在 `except ImportError: continue` 处**静默跳过**整个退款蓝图 → 顾客申请取消、店家确认取消、退款回调**全部 404**，而 `/health` 仍返回 `healthy`。也就是说这条业务在交付里根本不存在，之前所有绿灯都没有覆盖到它。
- **修法**：① `server/refund/service.py` 补 `reject_cancel(order_id, ...)`（转调 `confirm_cancel(action='reject')`）并挂到 `RefundService`；② `server/app.py::register_blueprints()` 不再吞异常，失败写入 `app.config['BLUEPRINT_FAILURES']`，`/health` 新增 `data.blueprints.{registered,failed}`，有失败时 `status` 记为 `degraded`（HTTP 仍 200，避免打断既有探活口径）。
- **验收**：卷子在沙箱工作区实跑 **10 passed in 1.72s**；`/health` 显示 `registered=[auth, menu, timeslot, order, payment, fulfillment, refund, promotion]`、`failed=[]`、`status=healthy`。
- **判负实测（防走过场）**：把 `refund/service.py` 的 `amount = _round2(row['total_amount'])` 变异成 `amount = 0.0`，复制工作区到 `D:\Temp\ws-mutant2` 跑同一份卷子 → **1 failed / 9 passed**，失败信息为「店家确认取消应成功，实际 400（退款金额必须大于 0）」。临时副本已删除。
- **边界说明**：金额边界用例若在菜单里搜不到「门槛 − 打包费 ~ 门槛」区间的菜品组合会 `skip`，不会假绿；接单/取餐/退款三条依赖完整状态机，因此会连带验证支付回调。
- **补「新任务没有现成卷子」的自助路径**：新增 `benchmarks/suites/_template/`（`README.md` + `tests/test_acceptance.py`）。模板只给骨架不给判定——每个用例都是 `pytest.fail("未填写…")`，不填断言不可能通过，因此不构成「平台自己出卷」。`discover_suites()` 跳过任意以 `_` 开头的路径段，模板不会被当成可挂卷子列出（实测 `count=7`，`template listed? False`）；模板在工作区实跑 **3 failed**（不是 error、更不是通过）。

## 2026-12-18（第九条）· 外部卷子「为什么一直没挂上」修根因并给出一键挂载，`serves` 不再按顿号切，模型切到 DeepSeek（未提交）

- **症状（用户原话）**：「这个项目为什么根本没有配外部卷子，我希望的是每个项目都自动配上外部卷子，不然卷子的意义何在」。
- **根因**：自动挂载靠「规格指纹 → 题库索引」查表，而 `attach_suite.spec_text_of()` 只认 `project.json` 里的 `entry/workflow.spec_text` 和项目目录下的 `spec*.md`。但这个平台把规格正文存在**需求会话**里（`projects/_workflow/<sid>/state.json` 的 `state.draft`），`project.json` 里根本没有。于是指纹恒为 `""` → `attach()` 返回 `unmatched / no_spec`。**自动挂载这道能力从来没被触发过**，不是「题库里没有对应卷子」，而是连指纹都算不出来。
- **修法**：① `spec_text_of()` 增加回落 `_workflow_spec_text(project_dir)`：按目录名当 project_id 扫 `projects/_workflow/*/state.json`，取 `kind == requirements` 且 `project_id` 匹配的那条的 `state.draft`。② `app.py` 新增 `_external_suite_status()`，把「没卷子」拆成 `attached / none / no_spec / unregistered / broken / registered` 六态 + 一句可操作 hint，挂进会话视图；前端没覆盖记录时显示这句话（不再只剩「未知」）。③ 新增 `POST /api/project/external-suite`：指定独立测试目录即可挂载，可选 `register` 登记指纹、带 `session_id` 时顺手把正在跑的编排会话接上。④ 前端在卷子状态旁给「给这个项目挂一份卷子」按钮。
- **设计取舍（写进答复里对用户说明过）**：卷子必须独立于实现者——由平台按规格自动生成卷子＝自己出卷自己考，会把「覆盖判定」变成走过场。所以做的是「人挂一次 → 指纹登记 → 同规格永久自动」。
- **实配（dc / 点餐程序）**：新增独立卷子 `benchmarks/suites/ordering-contract/tests/test_public_contract.py`，**7 条黑盒契约**：健康检查、菜单定价输入、取餐时段、未登录下单必须拒绝、错误验证码不得登录成功、**下单金额「满减先减、打包费后加」且档位按小计选**、**边界：小计差一个打包费到门槛时不得因打包费多减**（自动在菜单里搜索落在「门槛 − 打包费 ~ 门槛」区间的菜品组合，本仓搜到 16+8+5=29 对门槛 30）。工作区沙箱实跑 **7 passed**；指纹 `6601199d9142` 已登记进 `benchmarks/external/index.json`，项目 `external_suite_source/target` 与执行会话 `state.external_suite=exam` 均已挂上。
- **卷子判负实测（防走过场）**：把 `promotion/service.py` 的档位判定改成 `match_discount(subtotal + packing_fee, ...)`（即「打包费先加后减」），复制到 `D:\Temp\ws-mutant` 跑同一份卷子，结果 **1 failed / 6 passed**，失败信息精确到「小计 29.00 未达门槛 30.00，却产生了满减 —— 打包费被算进了门槛」。说明这份卷子不是全过就完事。
- **`serves` 顿号切分**：`design_spec._parse_modules()` 除少数几个字段外一律按 `[、,，;；/]` 切分，于是「承接需求：下单、支付与退款」被切成两条，而需求模块名本身带顿号。新增 `_serves_hits()`（整串归一相等 → 需求名子串命中 → 双向包含兜底），`serves` 字段保留整串不切，`audit()` 判据 1/2 改用它。`tests/test_design_spec.py` +4 条 `ServesSplitTest`，34 passed。
- **模型切换**：`.env` 由阿里云百炼 qwen 换成 DeepSeek（`DEEPSEEK_BASE_URL=https://api.deepseek.com`，`deepseek-chat` ×3）；实测真实调用返回「可用」（`D:\Temp\model_check.txt`）。旧千问 key 已由用户删除，代码里不再引用。
- **验收**：相关子集 `tests/test_design_spec.py + test_flow2_external_suite.py + test_local_workspace.py + test_project_rebind.py + test_web_export.py + test_workflow_sessions.py + test_delivery_interaction.py` → **215 passed / 13 subtests**；全量见下条记录。

## 2026-12-18（第八条）· 没配卷子不再判「覆盖不足」，`.js` 不再全被判语法错，卡片标题分清「待你处理」与「质量提示」（未提交）

- **症状**：dc 的点餐链跑到「执行任务·第 5 轮」时，卡片写着「需要你处理的 36 条」，下方还有一行「外部卷子覆盖 **未知** / 5 条验收条件：覆盖不足，卷子不给"无据意见"降级，**仍按阻断处理**」，返工已经 4 轮，点继续也只是接着空转；用户找不到可以写意见的窗口。
- **根因一（阻断）**：`_local_review()` 里 `external = _run_external_suite(...) if state["external_suite"] else None`，但紧接着**无条件** `evidence.append({"kind": "external_coverage", **_coverage_verdict(external, state)})`。没配卷子时 `_coverage_verdict(None, state)` 走「卷子没跑」分支返回 `ok=False, collected=-1`，于是 `soften_ok = external_ok and coverage["ok"]` 恒为 False —— 「无据意见」永不降级，审查意见永远不会被卷子否决，返工一路空转到批次上限。课程作业/原型这类**本来就不配卷子**的项目，全都被这一条判死。
- **根因二（噪音）**：`_shell("syntax", ...)` 用 `node --check -` 检查 `.js`。stdin 没有扩展名，Node 一律按 CommonJS 解析，带 `import/export` 的前端模块全被判 `Unexpected token 'export'`，还附一条 `Warning: Failed to load the ES module: [stdin]`。`quality_checks.syntax_error()` 是另一份同样的实现，两处一起错。
- **根因三（文案骗人）**：卡片副文案硬写「处理入口在本卡片下方」，但 `status=execute` 阶段下方只有「继续执行」按钮，输入框（`escalatePanel`）只在 `phase==="decision"` 才渲染。硬按着这句话去找，只能得出「界面坏了」。
- **修法**：① 只有真跑过卷子才追加 `external_coverage`；没配就记 `{ok: True, enabled: False}`，不参与降级判定，也不在证据包里留「覆盖不足」。② `.js` 改成落临时文件、按 `.mjs` 与 `.cjs` 各检一次，任一种能过即通过，并把 ES module 环境警告从报错文本里滤掉；`quality_checks` 与 `delivery_workflow._shell` 同步改。③ 卡片按实际条目种类分标题：含 `decision/issue` 才叫「需要你处理的 N 条」，纯 `warning/unverified` 叫「质量提示 N 条」；`execute` 阶段的说明改成「系统会带着这些继续推进，处理入口在下方按钮」。
- **验收**：`tests/test_flow2_external_suite.py` +2 条（没配卷子不产生覆盖记录、配了卷子仍判覆盖）；`test_quality_checks.py` + `test_flow2_external_suite.py` 61 passed / 1 skipped。真实会话 `6f3b90ff…` 用沙箱工作区复算 `_local_review`：`external_coverage` 由 1 条变 0 条，问题数 53 → 50，node 假语法错清零。

## 2026-12-18（第七条）· 放行 `.github/` 目录段，CI 配置不再被判「路径无效」（工作区，未提交）

- **症状**：dc 的点餐链在 T-17（部署与 CI）连挂 3 轮，事件流里只有一句 `工作区文件路径无效`。同一任务的拆分任务 T-17-S1（Dockerfile / deploy / nginx）和 T-17-S2（deploy/.env.example）都成功，唯独本体写不进 `.github/workflows/ci.yml`。
- **根因**：`local_workspace.file_path()` 把「以点开头的路径段」一律当隐藏路径拒绝，白名单 `PUBLIC_DOTFILES` 只列了点文件，没有 `.github` 这个**目录**。而 T-17 的契约 deliverable 就写着 `.github/workflows/ci.yml`，`files_allowed` 也写着 `.github/workflows/**` —— 契约要求与路径白名单直接冲突，且报错文案不含具体路径，看不出是被安全策略挡的。
- **修法**：新增 `PUBLIC_DOT_DIRS = {".github"}` 与 `_is_public_dotpart(part, is_last)`：目录段查 `PUBLIC_DOT_DIRS`，文件段仍查 `PUBLIC_DOTFILES`。同时 `tracked_files()` 放行 `.github` 目录 —— 否则 write 能过但 snapshot / publish 扫不到，等于写了一个平台看不见的文件。
- **风险边界**：`.git`、`.env`、`.ssh`、`.github/.env` 仍全部拒绝（有用例钉住）；`.github` 下只应按规范放 workflow，不放密钥。
- **顺带**：`file_path()` 的报错改为带上具体路径（`工作区文件路径无效：.github/workflows/ci.yml`）。此前只有一句「工作区文件路径无效」，执行失败记录里 `path` 还是空的，人和模型都看不出是哪个文件被挡，只能反复重试同一件事 —— T-17 连挂 3 轮就是这么来的。
- **验收**：`tests/test_local_workspace.py` 13 条 + 4 subtests 通过（新增「.github workflow 路径放行」「tracked_files 扫到 .github 且不扫 .git」，原「拒绝 .github/workflows/ci.yml」用例按新行为改写）；实测 `fnmatch(".github/workflows/ci.yml", ".github/workflows/**") == True`，临时目录跑通 `snapshot → publish` 写回 `.github/workflows/ci.yml`。

## 2026-12-18（第六条）· 换绑带走产物 + 没有施工图时直接把人带到设计页（工作区，未提交）

- **换绑迁移产物**：`_carry_artifacts(old_root, new_root, names)` —— 换绑时把 `baseline` 登记过的已交付文件 + 规格落盘（`docs/design-spec.md`）搬到新工作区。只搬登记过的：平台自己的存档（`projects/<id>/files`）不往用户目录塞；目标存在同名文件且内容不同**不覆盖**，作为 `conflicts` 返回给前端，由人自己看。`baseline` 按搬迁后实际存在的文件重建哈希（不重建的话，之后每次交付都会误判「文件被外部改过」）。前端在换绑后用 `logEvent` 说明搬了几个、跳过几个，有冲突则弹窗。
- **「通过施工图评审后送入编排」不再原地写一行字**：`web/index.html` 的 `handoff` 分支改为——先实时问一次 `/api/design-spec`（`designStates` 只有进过设计页才被填，空缓存会把已通过的施工图误判成「没有」）；通过则直接送入编排；没有/未通过/已过期则 `switchTab("design")` + `refreshDesignPane()` 把人带到设计页，并写明当前状态。`designHandoff()` 同步改成同样的行为，不再只弹一句「不能送入编排」。事件处理器相应改为 `async`。
- **验收**：`tests/test_project_rebind.py` 7 条（新增「搬走产物并重建 baseline」「目标冲突不覆盖」，原「不搬旧产物」改为「不搬平台存档」），全量 **1055 条 / 0 失败**。
- **现场处理**：dc 项目已由用户换绑到 `D:\Desktop\点餐程序2`；把 `D:\Desktop\计科2401\docs\design-spec.md` 移到 `D:\Desktop\点餐程序2\docs\design-spec.md` 并登记进 `baseline`（旧 `docs` 空目录已删）。

## 2026-12-18（第五条）· 工作区可换绑（工作区，未提交）

- **问题**：后端 `POST /api/project/workspace` 里一句 `if project.get("workspace_path"): raise ValueError("任务已经绑定工作区")`，前端又把它藏起来（`$("#bindWorkspaceBtn").hidden = !state.project || Boolean(state.project.workspace_path)`）。结果「绑到杂项目录」「目录超过 100 MB 上限」「换机器路径不存在」这三种真实情况，界面上一条路都没有，只能手改 `project.json`。
- **修复**：①后端允许换绑——只改指向，**不把旧产物搬进新目录**（那是用户的文件夹），同时清空 `baseline`（旧目录的哈希对新目录无意义，留着会让之后每次交付都误判「文件被外部改过」），并记 `workspace_previous` / `workspace_rebound_at`；同路径重复提交返回 `unchanged` 不写盘。②前端按钮不再隐藏，文案随状态在「绑定当前任务 / 换绑工作区」之间切换；点第一次把当前目录填进输入框等人改成新目录，点第二次弹确认后提交。
- **验收**：`tests/test_project_rebind.py` 5 条（首次绑定不变 / 换绑清 baseline / 同路径 no-op / 换绑不搬旧产物 / 与别的任务目录重叠仍拒），已注册进 `run_tests.py` 流程层；全量 **1053 条 / 0 失败**。
- **现场处理（用户目录，可逆）**：`D:\Desktop\计科2401` 原来 187 文件 / 143.76 MB，超过快照上限 100 MB 导致「开始新的执行」被拒。把 4 个 C++ 作业工程（`1.4`、`10.11练习`、`11.13`、`12.14`）移到 `D:\Desktop\计科2401_C++作业\`；之前临时挪走的 7 个大件（rar/mp4/pptx/zip×2/两个实验 docx）已原样移回。现为 24 文件 / 121.60 MB —— 仍超限，由用户自行换绑到更小的项目目录。

## 2026-12-18（第四条）· 施工图评审修一条误判：支撑模块不再被当成范围膨胀（工作区，未提交）

- **问题**：点餐程序施工图被自己的门禁判「有阻断项·不可施工」，阻断理由「这些模块不在需求规格里，属于范围膨胀：顾客登录与短信通知（支撑能力）」。可这张图里该模块已写明「承接需求：取餐时段与取餐凭证、下单、支付与退款……源自需求 3.3 登录与短信条目，非新增业务模块」——写实的图反而被挡。
- **根因**（`design_spec.audit` 判据 2）：`extra` 用 `_matches(设计模块名, 需求模块名)` 判「它承接了某个需求」，比的是**模块名**。支撑模块（登录/短信/通知这类横切能力）名字天然不等于任何需求模块名，永远匹配不上；原代码还把 `serves_all`（全模块汇总）塞进这个判断，等于要求「顾客登录与短信通知」这几个字出现在某个需求模块名里。
- **修复**：改为按模块逐个判——名字对得上 → 不算膨胀；名字对不上、但该模块「承接需求」的**每一条**都指向真实存在的需求模块 → 认定为支撑模块，不算膨胀；承接为空、或承接了需求规格里没有的东西 → 仍然阻断。`want_modules` 为空时行为不变（不判膨胀）。
- **验证（实测对照，不靠自述）**：同一份需求正文 + 同一份施工图，旧判据算出 `extra=['顾客登录与短信通知（支撑能力）']`，新判据 `blocking=[]`；反面用例（`serves=["会员体系"]`，需求里没有）仍被 `scope_creep` 拦住。`tests/test_design_spec.py` 新增 2 条用例（支撑模块豁免 / 假支撑仍拦）。
- **回归**：`py -3 run_tests.py` **1048 条 / 0 失败 / 65.5s**（`SE_WORKFLOW_OFFLINE=1`）。
- **现场处理**：`projects/_workflow/e957996457d94b96ab44e1564dc05886/design.json` 用修复后的判据重算 `audit`——`markdown` 一字未改、`requirements_digest` 未变、`phase` 仍留 `draft`（评审通过由人点，不代点）。服务重启后 `GET /api/design-spec` 返回 `audit.ok=true` / `blocking=[]` / `stale=null`。

## 2026-12-18（第三条）· 合并 main：评测线与队友新功能合流（工作区，合并中）

- **5 处冲突全部按"两边都要"解决**，不删任何一方的功能与测试：
  - `CHANGELOG.md`：两边条目全保留（本分支的 12-18 两条评测条目 + main 的流程助手 / 等你处理 / 模板统一 / 规格编辑 / 沙盒部署等条目），只删冲突标记。
  - `run_tests.py`：流程层注册表取并集——保留 `test_flow2_external_suite`、`test_benchmark_adapters`，加入 main 的 `test_workflow_revision`、`test_chat_offline`。
  - `tests/test_local_product_flow.py`：保留本分支的 `requirements_workflow.advance` 打桩写法（文件顶部同时 `import requirements_workflow`，与 `app.requirements_workflow` 指向同一模块，等价）。
  - `tests/test_workflow_sessions.py`：①40 条 check 的用例采 main 的赋值语句版本（`check_{i} = {i}`），本分支的注释说明随之删除；②文件末尾 `SoftDeliveryViewTest`（soft_issues / 覆盖展示）与 `WaitingInputHtmlTest`（等待态输入区前端契约）两个类**都保留**。
  - `web/index.html`：保留本分支的"带提示交付"橙盒与"卷子覆盖"一行，阻断问题配色采 main 统一后的 `#525252`。
- **验收**：`py -3 run_tests.py` **1043 条 / 0 失败 / 73.8s**（`SE_WORKFLOW_OFFLINE=1`）。条数比两边各自都大（本分支 838、main 846），说明合并后两套测试都跑起来了，没有互相顶掉。

## 2026-12-18（第二条）· 缺证据能定位到条件 + 覆盖兜底 + 前端展示提示 + 卷子自动挂载（工作区，未提交）

- **① 缺证据提示带条件 ID**：`_local_review()` 里 `if not checks:` 的文案由"缺少可运行的逐项验收证据"改成 `缺少可运行的逐项验收证据：T1-AC1「保存账目到 JSON 文件」`。上一轮 `money` 卡了 25 批就是因为这句不说是哪条，返工通道只能盲补；现在一次补齐。
- **② 覆盖兜底（新）**：`EXTERNAL_COVERAGE_MIN_RATIO = 0.6` + `_coverage_verdict(external, state)` + `_evidence_allows_veto(evidence)`。分母取**规格的验收条件数**（`state["spec"]["acceptance"]`），不用 `criteria`——后者把规格级与任务级同一条件登记两遍，直接除会系统性低估覆盖。三处降级判断（`needs_unittest` / `literal` / `unit_test`）从 `external_ok` 改为 `soften_ok = external_ok and coverage.ok`；`_review()` 与 `advance()` 的否决权口径统一走 `_evidence_allows_veto`。没有覆盖记录的老会话按旧行为放行（不因升级把在跑的会话判死）。
- **③ 前端展示**：`app.py::_session_view()` 输出 `soft_issue_count` / `soft_issues[:10]` / `external_coverage`（从 history 反向找 `kind=external_coverage`）；`web/index.html` 新增橙底"带 N 条提示交付"盒子与"外部卷子覆盖 X / Y 条（Z%，下限 60%）"一行，覆盖不足时明说"卷子不给无据意见降级，仍按阻断处理"。
- **④ 卷子自动挂载（回答"每道题得有人配卷子怎么自动化"）**：新增 `benchmarks/adapters/attach_suite.py`——**规格指纹 → 卷子**的登记表 `benchmarks/external/index.json`。人认一次（`--register`，把已配好的 `external_suite_source` 登记到规格 sha12 下），之后任何同规格项目在 `app.py` 建会话时自动挂上（`_auto_external_suite`），查不到就老实返回空、不猜。已预登记 4 个玩具题（calc/money/todo/webpage）。
- **验收（821 → 838 条，全绿）**：`py -3 run_tests.py` **838 条 / 0 失败 / 51.3s**（`SE_WORKFLOW_OFFLINE=1`）。新增 `ExternalCoverageGuardTest` 6 条 + **`test_real_pytest_run_reports_thin_coverage` 1 条（真跑本地 pytest，不烧额度）**、`AcceptanceRegistrationLabelTest` 1 条、`SoftDeliveryViewTest` 2 条、`AttachSuiteTest` 7 条（指纹归一/未登记不猜/登记后命中/人工配置不覆盖/卷子失效报 broken/无卷子不登记/题库可发现）。
- **实测（各 1 次，`score.csv` 记作 `s5f-money-1` / `s5f-todo-1`）**：

  | 题 | 结果 | 批数 / 墙钟 | 卷子 | `done` | 说明 |
  |---|---|---|---|---|---|
  | money | **`delivered_pass`** | 14 批 / 368.0s | 5/5 | 6/6 | **全程 0 条 issue**，是干净交付不是降级放过（上一轮 `s5e` 同题 25 批 / 712.5s 仍未交付） |
  | todo | **`delivered_pass`** | 16 批 / 451.7s | 6/6 | 8/8 | 覆盖兜底未误伤（规格 4 条 / 卷子 6 条，ratio 1.5） |

- **代价写在明处**：自动挂载只解决"卷子在哪"，不解决"卷子好不好"。卷子本身的质量仍靠入职双检（参考实现必过 + 笨实现必挂，玩具题已有 `reference/` 与 `naive/` 两套装置）；从规格自动**生成**卷子未做——那等于把"自己出题"换层皮，需要异构模型与 sha 锁才能防自证。覆盖兜底已用**真跑 pytest 的薄卷子**验过（2 条用例 / 4 条验收条件 → ratio 0.5 → 拒绝降级），不再只是构造数据。

## 2026-12-18 · 卷子过了以后"只有能跑的复现能否决它" + todo 首次交付（工作区，未提交）

- **现象（`todo` 一直不交付的真正机制，两层）**：①`_review()` 里 `hard = [i for i in issues if i.get("reason") not in SOFT_ISSUE_REASONS]`——**模型意见的 `reason` 常是空的，于是"第 104 行这种写法有问题"这类位置指向一律算硬**，直接 `return issues` 进返工，连模型审查的后半段都进不去；②`advance()` 里 `if not issues: → delivered`——**只要还有任何一条非空 issue（包括纯提示）就永远交不出去**，这才是前两轮"降级生效、东西还是交不了"的根因。
- **改法（一条规则贯穿三处）**：
  ① 新增 `_EXECUTABLE_REPRO` / `_repro_executable(text)`：正则识别命令、解释器、测试编号（`py|python|pytest|unittest|behave|npm|npx|node|cmd|powershell|pwsh|bash|sh|curl`、`::`、`test_` 前缀）。
  ② 新增 `_is_hard_issue(issue, external_ok)`：`reason` 在 `SOFT_ISSUE_REASONS` → 永不硬；**卷子没过 → 除提示外全算硬（行为一字不改）**；**卷子已通过 → 只有"能跑起来的复现"才算硬**，只给位置指向的降为提示；没有 `repro` 字段的客观检查失败（语法/单测/命令）照旧算硬。
  ③ `_review()` 的 `hard` / `hard_keys` 都改用它（删掉原来重复赋值那行）；`advance()` 的交付判定从 `if not issues` 改为按同一套口径分 `blocking` / `soft`，**只剩提示级时真的交付**，并把提示写进 `state["soft_issues"]` 留痕（新事件 `review.soft_kept` / `review.soft_delivered`）。
  ④ **不让降级变成"什么都不用管了"**：`_UNDELIVERABLE_REASONS = {acceptance_registration, review_required}`——验收矩阵没登记全、这一轮压根没做独立审查，属于"证据链没闭合"，不进返工但也不许交付。离线模式那条"需要独立审查"的 issue 因此补了 `reason=review_required`，避免"只剩提示就交付"把它直接放过。
- **验收（812 → 821 条，全绿）**：`py -3 run_tests.py` **821 条 / 0 失败 / 53.43s**（`SE_WORKFLOW_OFFLINE=1`）。新增 `tests/test_flow2_external_suite.py::GroundedOpinionGateTest` 9 条：复现识别（8 种命令/4 种位置指向）、位置指向在卷子通过时不硬而在卷子没过时仍硬、可执行复现照旧硬、无 repro 的客观失败仍硬、提示原因两向都不硬、**提示级能真正交付且 `soft_issues` 有留痕**、可执行复现仍驱动返工、卷子没过保持旧行为、证据链未闭合永不交付（`acceptance_registration` / `review_required`）。
- **实测（各 1 次，`score.csv` 记作 `s5e-money-1` / `s5e-todo-1`）**：

  | 题 | 结果 | 批数 / 墙钟 | 卷子 | `done` | 说明 |
  |---|---|---|---|---|---|
  | todo | **`delivered_pass`（首次交付）** | 16 批 / 309.6s | 6/6 | 7/7 | 第 11–15 批仍报"缺少可运行的逐项验收证据"，由验收修复通道消化后第 16 批交付；全程只 1 次人工答复（授权跑测试） |
  | money | `undelivered_pass` | 25 批（上限）/ 712.5s | 5/5 | **10/10 全做完** | 唯一残留 issue 是"缺少可运行的逐项验收证据"，第 23–25 批在推进分片审查时被批次上限截断——**是预算不够，不是判据冲突**（对比 `s5c`：`done` 只到 6 且反复掉） |

  - **能证明的**：①"卷子过 + 只有位置指向意见"这一格，真的交付得出去（todo 首次 `delivered_pass`）；②交付时提示被留痕，不是被删掉；③`money` 从"任务做不完"变成"任务全做完、只卡验收登记"。
  - **没证明的/代价**：卷子只覆盖 5–6 条时，被降级的意见里可能含真 bug——规则接受这个代价并留痕，但"卷子覆盖不足"的防护没加固；`money` 的验收登记为何在 10 个任务做完后仍报缺失，尚未定位到具体 criterion。

## 2026-12-17 · 自写单测也不许否决外部卷子 + calc/todo 复测 + MemoryError 实测（工作区，未提交）

- **现象（`money` 那次没交付的真正卡点）**：外部卷子 5/5 已通过，流程仍不交付。最后三条 issues 里一条是模型自己写的 `test_below_half_unit_truncates`（期待"截断"），而规格与卷子都要求 HALF_UP 舍入——**自写测试写错了题，却把自己的卷子判成红的**，属于 `unit_test` 类硬阻断（`_local_review` 里 `if needs_unittest ... issues.append`，无 reason → blocking）。
- **改法**：与字面检查同一条原则落到 `unit_test`——**外部卷子真跑通过时**，自写单测未通过降为 `reason=self_test_conflict`（提示级，`_review` 的硬筛放过），失败用例名仍留在 issue 里供人工复核；**卷子没过时一字不变**，这时自写单测红是有效判据。两处都改：`needs_unittest` 的整体结论、以及 criterion 层 `method=unit_test` 的单条检查。
- **代价写在明处**：卷子只覆盖 5–6 条时，"卷子没覆盖到的真 bug 会被放过"。所以提示文案保留用例名与行号，复盘能回查，且只在卷子通过时才降级。
- **验收（810 → 812 条，全绿）**：`py -3 run_tests.py` **812 条 / 0 失败 / 39.92s**。新增 2 条：`LiteralCheckSofteningTest.test_self_test_conflict_softened_when_suite_passes`（卷子过 → 提示级、severity=warning）、`test_self_test_still_blocks_when_suite_fails`（卷子没过 → 仍是硬阻断）。
- **复测（各 1 次，`score.csv` 记作 `s5d-calc-1` / `s5d-todo-1`）**：

  | 题 | 结果 | 批数 / 墙钟 | 卷子 | 说明 |
  |---|---|---|---|---|
  | calc | **`delivered_pass`** | 16 批 / 175.6s | 5/5 | 交付通过，比修复前 13 批 / 230s 还快一点 |
  | todo | `undelivered_pass` | 20 批 / 725.7s | 6/6 | **20 批是为控额度设的上限，不是缺陷**：`done` 每批 +1（5→6→7）在正常推进 |

  - `todo` 这一轮的字面检查已按预期降级（issues 里显示"（提示,不阻断）字面检查未命中"），没有再把它们当阻断。
  - `todo` 仍不交付的原因是模型审查又提了一条"AC5 空清单没验证"（带 `repro`、按规则被采信）。**没改**：这条有复现依据，按 D6 该留；要动它对"卷子覆盖不足"的防护太重，留作下一迭代判断。
- **`todo-1` 的 MemoryError 修复，实测（`D:\Temp\probe_todo_memory.py`，零联网零额度）**：
  ① 单文件 40MB → `ValueError: 文件过大……big.bin（40.0 MB > 单文件上限 32 MB）`（原来这里是 `MemoryError` 直接崩）；
  ② 总量 9×30MB=270MB → `ValueError: 工作区总量过大……累计已超过 256 MB`（单文件都没超，总量兜住）；
  ③ 模拟 `MemoryError` 穿透 → `run_worker_command` 返回 `ok=False / 内存不足：拷贝或执行工作区副本时耗尽内存，已中止本次命令`，不再穿到编排层；
  ④ 1MB 正常文件照旧拷得过去（防炸没把功能改死）。

## 2026-12-17 · 判据再收一步：字面匹配不许否决真跑结论，返工不许清已完成任务（工作区，未提交）

- **现象（承接上一条没修的那格）**：`money` 修完容错后仍 `undelivered_pass`，两个卡点：①审查用 `contains` 要求源码里**原样出现** `Decimal(amount.strip())`、`text = round_money(raw_amount, ndigits)` 这种片段，模型写的是带 docstring 的等价实现 → 判负；外部卷子 5/5 却已经全过。②返工第 25 批 `repair→execute` 把 `done` 从 9 打回 3：编排器只凭印象把 `task_ids` 列得很宽，一次返工把已完成任务全清掉，等于一处小错整个项目重跑。
- **改法（两处，都带"不能把判据一起废掉"的边界）**：
  ① **字面匹配降级，但只在卷子真跑通过时**（`delivery_workflow.py`）：新增 `LITERAL_CHECK_METHODS = {contains, python_symbol, json_key}`；`_local_review()` 里算 `external_ok`，命中字面检查失败且卷子已通过时，`criterion["verified"]` 保持为真、证据仍记 `ok=False` 留痕，issue 挂 `reason=acceptance_literal_mismatch`（提示级）。**卷子没过时行为一字不变**——那时它仍是有效判据，不能一起废。
  ② **返工只重置"证据指着"的任务**（`delivery_workflow.py::_apply_repair`）：`direct = issue_tasks | updates 里的 task_id`，编排器只列任务名、既无失败依据又无改写指导的 `choices` 不纳入重跑（记 `repair.extra_choices` 留痕）；`done` 只按 `reset = direct | splits` 清，**不再按整张影响面清**；工具超限场景仍保留"不得指定无关任务"的硬拒。
  ③ **配套**：`SOFT_ISSUE_REASONS = {acceptance_registration, acceptance_literal_mismatch}`，`_review()` 的两处客观硬筛都放过它，否则"提示"在硬筛那关又变回阻断；`flow2.py` 加 `--run-prefix`，重跑换前缀防撞号。
- **验收（806 → 810 条，全绿）**：`py -3 run_tests.py` **810 条 / 0 失败 / 74.15s**（`SE_WORKFLOW_OFFLINE=1`）。新增 4 条：`tests/test_flow2_external_suite.py::LiteralCheckSofteningTest` 3 条（卷子过时只提示且 `verified` 仍真、卷子没过时仍阻断且 `verified` 假、提示级原因永不进阻断清单）、`tests/test_workflow_sessions.py::test_repair_resets_only_tasks_named_by_evidence` 1 条（编排器乱点已完成任务，`done` 仍保留）。
- **重跑验证（`money` 一次，`score.csv` 记作 `s5c-money-1`）**：

  | | 修容错后第 2 次 | 判据降级后（本次） |
  |---|---|---|
  | 结果 | `undelivered_pass` | `undelivered_pass` |
  | 批数 / 墙钟 | 25（上限）/ 1059.8s | 25（上限）/ 952.9s |
  | 卷子 | 5/5 | 5/5 |
  | `done` 波动 | 9 → 3（崩塌） | 6 → 5 → 6（只掉 1） |
  | 卡点 | 字面片段 `contains` | **模型自写单测与规格冲突**（`test_below_half_unit_truncates` 失败，卷子却全过） |

  - **能证明的**：①返工不再清已完成任务（`done` 从"掉 2/3"变成"掉 1 又补回"）；②字面匹配不再成为阻塞项（issues 里已经看不到 `not found in` 这类）。
  - **不能证明的**：还没跑到 `delivered`。卡点换成**模型自己写的单测与规格矛盾**（它期待截断、规格要 HALF_UP），而外部卷子 5/5 通过——这与上面同一原则（真跑优先于自写判据），但属于 `unit_test` 类检查，本轮**没动**，留作下一迭代。
- **两个判断**：①降级必须带条件。无条件下调 `contains` 等于把"逐项验收"整层拆掉，与"验证体系才是壁垒"正相反。②"提示"必须同时从返工入口放过。只改分级不改硬筛，提示会在 `_review` 前置分支被当阻断，等于没改（本轮就是这么漏了一次、被 `test_repair_corrects_wrong_target…` 抓出来）。

## 2026-12-17 · 补 S5 暴露的三处容错：JSON 坏包先本地修、网络别硬刚、拷贝别爆内存（工作区，未提交）

- **现象（都是 S5 六个格子里真撞出来的，不是假想）**：
  ① `money` 第 1 次在 `execute` 连撞三批 `JSON 解析失败：Expecting ',' delimiter: line 1 column 431`，一直耗到 25 批上限——模型回包少一个逗号，流程只会原样再问一遍，每次重发都是一整轮 token。
  ② `money` 第 2 次一次 `SSL: UNEXPECTED_EOF_WHILE_READING` 被重试成 **25439.6s（7 小时）**，钱和时间一起烧。
  ③ `todo` 第 1 次 `MemoryError` 直接崩在 `product_checks.py` L109 `_copy` 的 `shutil.copyfile`，整个流程 crash。
- **改法（三处，都只改容错，不动业务判定）**：
  ① **JSON 先本地修，修不好才问一次**（`llm.py`）：新增 `_repair_truncated()`，按 `JSONDecodeError` 说的"缺什么"在报错位置**插一个字符**（`,` / `:` / `null`），再不行就补引号补右括号、或截到第一个括号配平位置。**只插入不删除**——早先试过"回退到上一个逗号"，`{"action","path","content"}` 会被修成 `{"action"}`，path 直接丢了，那种"修好了"比报错还害人（这条已写成测试守住）。修不好返回 `_NO_REPAIR`，才走"定向重发"：回贴内容从整段 1500 字符降到**出错位置附近 160 字符**。
  ② **网络错误短退避 + 预算内快速失败**（`llm.py`）：新增 `LLMTransient`，SSL EOF / 连接重置 / 响应读半截都归到这一类；单次调用内部**最多补 1 次**（退避 0.5s/1.5s），超过 `timeout×2` 的预算立刻抛 `LLMTimeout`，不把"网络抖一下"拖成小时级空转。
  ③ **拷贝带上限，失败给可读原因**（`product_checks.py`）：`MAX_STAGE_FILE_BYTES = 32MB` / `MAX_STAGE_TOTAL_BYTES = 256MB`，超限抛 `ValueError`（带文件名和实际大小），`run_worker_command` 另加 `except MemoryError` 兜底，返回"内存不足……已中止本次命令"，流程记一条失败而不是 crash。
- **两个判断**：①**"修好了"必须语义保真**：能解析不等于修对。少了 path 的动作会让 Worker 写错文件，比直接失败更难查，所以宁可判"修不了"去重问。②**省 token 不是省请求次数，是别让同一个坏包反复整段重发**：本地修复零成本，定向重发只贴错误附近，两条合起来才是真省。
- **验收（801 → 806 条，全绿）**：
  - `py -3 run_tests.py` **806 条 / 0 失败 / 56.07s**（`SE_WORKFLOW_OFFLINE=1`，零联网零额度）。新增测试 9 条：`tests/test_executor.py::TestJsonSalvage` 7 条（截断补引号/尾部逗号/少逗号保真/尾部垃圾/修不好就判死/片段不超 400 字符）、`tests/test_local_product_flow.py` 2 条（超大文件被拒且给可读原因、`MemoryError` 变失败不 crash）。
  - 取证脚本（`D:\Temp\probe_tolerance.py`，零联网零额度）实测四条：①433 字符的坏包（删掉分隔逗号，报 `Expecting ',' delimiter: column 40`）→ 修复后 `path=money.py`、`content` 仍 380 字符，**字段一个没丢**；②字符串中间被截断 → 补引号救回；③模拟 SSL EOF → **共 2 次请求、0.50s 抛 `LLMTimeout`**（对比原来 7 小时）；④完全无 JSON 的文本 → 不瞎修，直接返回 `_NO_REPAIR`。
  - `benchmarks/records/score.csv` 清掉两条本机 `self-check` 行（它们不是跑分数据，混在里面会把"自检"读成"成绩"），现只剩 6 行 `flow2` 实测。
- **重跑验证（同日，只重跑 `money` 两次，`score.csv` 记作 `s5b-money-1/2`；历史 `s5-*` 行不改写）**：

  | | 修前第 1 次 | 修后第 1 次 | 修前第 2 次 | 修后第 2 次 |
  |---|---|---|---|---|
  | 结果 | `undelivered_pass` | **`delivered_pass`** | `undelivered_pass` | `undelivered_pass` |
  | 批数 | 25（上限） | **10** | 5 | 25（上限） |
  | 墙钟 | 1328.0s | **203.4s** | **25439.6s** | **1059.8s** |
  | 卷子 | 5/5 | 5/5 | 5/5 | 5/5 |

  - **修好的两处**：①7 小时长挂消失（25439.6s → 1059.8s，全程再没有"调用失败"）；②JSON 坏包那次从"跑满 25 批交不出"变成"10 批交付"。
  - **没修好的一处，但换了性质**：第 2 次仍 `undelivered_pass`，卡点变成**审查按字面片段找代码**（`'Decimal(amount.strip())' not found in …`，模型写的是带长 docstring 的等价实现），且第 25 批 `repair→execute` 把 `done` 从 9 打回 3（返工倒退）。这是**审查判据 + 返工收敛**的问题，不是容错问题，本轮不修，已写进 `docs/评测报告-分层.md` §6.1。
- **没做的**：`money` 那两次没交付的历史数据**保持原样**（`gate_result` 仍是 `undelivered_pass`、`todo-1` 仍是 `crash`）——那是当时的事实，不能因为代码改好了就回头改写跑分记录。

## 2026-12-17 · 判据立起来了：真跑 3 题×2 次 + 分层报告 + 题库锁 sha（工作区，未提交）

- **现象（三条，都是真问题，不是"分数不好看"）**：
  ① 真跑第一轮 `calc`，外部卷子 **5/5 全过**，流程却连续 40 批 / 1802s 交付不了，自己报"返工在原地来回"。查下来内部审查用"读代码猜规格"的印象（除法没留 6 位小数、整数不该带小数点、除数为零未处理，全部指"第 1 行"、无 `repro`）否决了卷子的实测结论——**这就是"验证体系形同虚设"的活标本：判据在场，但优先级排错了**。
  ② 六个格子跑完，**卷子通过 5/6，真正交付只有 3/6**。差的两格不是题不会做：`money` 两次都让卷子 5/5 过了，流程自己没交付——一次卡在模型回包 JSON 坏掉（`Expecting ',' delimiter`，第 23–25 批同一条错，耗到 25 批上限），一次被一次 SSL 断连重试成 **25439.6s（7 小时）**长挂。`todo` 第一次直接 `MemoryError` 崩在 `product_checks.py` L109 `_copy` 的 `shutil.copyfile`。
  ③ 两份 `PROVENANCE.md` 都只写了"来源仓库 + 抓取日期"，**没锁 commit**——上游一改，我们的分数就失去可比性，而这件事从外面完全看不出来。
- **改法**：
  ① **判定优先级**：`delivery_workflow` 新增纯函数 `_keep_ungrounded(approved, external_ok)`；`_review()` 里算 `external_ok = any(entry.get("kind") == "external" and entry.get("ok") for entry in checkpoint["evidence"])`，把原来 `if dropped and reviewed.get("approved") is not True:` 换成 `if dropped and _keep_ungrounded(reviewed.get("approved"), external_ok)`。**卷子没过时行为一字不变**（不静默放行），卷子过了时无据意见只进 `review.dropped` 留痕、不再驱动返工。
  ② **跑分通道**：新增 `benchmarks/adapters/flow2.py`——题面原文当 `spec_text` → `pipeline.run` → 卷子摆进 `exam/` → 循环 `advance` 到 `delivered` → 用同一条 `_run_external_suite` 判分。流程二不因跑分改一行（除上面那条按原则修的）。固定一句 `AUTO_ANSWER` 当操作员，每次 `waiting` 如实计入 `human_interventions`。
  ③ **锁 sha**：NL2Repo `781a1da1…`（2026-05-13）、E2EDev `d280dd14…`（2025-10-16）；两份 `PROVENANCE.md` 补"锁定 commit + 把 raw 地址里 `main` 换成 sha 的复核方式 + 内容指纹"；新增 `benchmarks/external/verify_manifest.py` 与 `MANIFEST.sha256`（37 个文件）。
  ④ **成文**：`docs/adr/ADR-008-外部真值源与分层评测.md`（Accepted）、`docs/评测报告-分层.md`（§6 六格实测表已填）、`docs/交接文档.md` 口径 794→797。
- **两个判断**：①**判据优先于印象**：外部卷子是真跑出来的、可复现、我们不能改；模型读代码的"感觉"既不可复现也无 `repro`。两者冲突时必须信前者，否则等于把判据当装饰——这条比修任何 bug 都重要。②**"没交付"和"没做对"必须分开报**：混成一个"成功率 50%"，会把"流程收敛逻辑有问题"误读成"模型能力不行"，然后去换模型，方向全错。
- **验收（全部实测，可复跑）**：
  - 全量：`py -3 run_tests.py` **797 条 / 0 失败 / 59.16s**（冷跑 76.22s；`SE_WORKFLOW_OFFLINE=1`，零联网零额度）；`test_flow2_external_suite` 32 → 35 条（`UngroundedFindingPriorityTest` 3 条）。
  - 修法有效性（同题对照，不是只跑单测）：同一道 `calc` 修前 **40 批 / 1802s 交付不了** → 修后 **24 批 / 673s 到 delivered、卷子 5/5**。
  - 真跑六格（`benchmarks/records/score.csv`，`benchmark=flow2`）：`calc` 15 批/230s、13 批/203s 均 `delivered_pass` 5/5；`money` 25 批/1328s、5 批/25439.6s 均 `undelivered_pass`（卷子 5/5）；`todo` 一次 `crash`、一次 12 批/272s `delivered_pass` 6/6。**合计卷子通过 5/6、真正交付 3/6**。原始记录 `D:\Temp\s5\s5-final.json`。
  - 指纹锁取证：给 `requirements.json` 末尾加一个空格 → 报"被改动：…requirements.json"+ 多出 `.bak`、退出码 1；还原后 **37 个文件全部一致**、退出码 0。
- **没做的（写清楚，不留"以为做了"）**：`money` 的 JSON 重试、SSL 长挂、`todo` 的 `MemoryError` 三条**没修**——它们属于"判对了之后怎么收敛"，不是"判据准不准"，已写进 ADR-008 §8 遗留第 6 条。手工把卷子拷进本地成品工作区不被拦（`unit` 会吸卷子）按此前决定**不补**。

## 2026-12 · 全量转全绿：把 2 条"看起来像我弄坏的"红查到底并修掉

- **现象**：合并 `main` 后全量 794 条里有 2 条红。前者报 `HTTP 401: Your api key: ****-key is invalid`，看着像"我的 key 过期了"；后者抛 `StopIteration`，看着像"流程被合并弄崩了"。两条都极易被误归因——一条让人去换 key，一条让人去翻产品代码。
- **定性（都拿实证，不靠猜）**：①401 那条是 `tests/test_local_product_flow.py:132` 把 `_LLM_CFG` 换成 `api_key="test-key"`，然后 `advance()` 拿这把假钥匙真的发了一次请求——报错里 `****-key` 的尾巴就是 `test-key` 的尾巴，而 `.env` 里真 key 的尾巴是 `dvxA`，说明真 key 从头到尾没被用上；实测真 key 打 `GET /models` 返回 **HTTP 200**，模型 `qwen4-max` 在可用列表里（共 197 个模型）。②`StopIteration` 那条提交了 40 条 `contains` 检查，但写入的文件只有一行注释，40 条全挂 → 触发返工 → 预置的 2 个动作用完就取空。三组对照实测：旧写法第 3 次调用即 `StopIteration`；只把内容补成含 `check_1..check_39`、动作仍是 2 个 → 2 次调用就 `done=['T-01'] checks=39 issues=0`。所以根因是"考卷全挂引返工"，不是"流程要跑 3 轮"。
- **改法**：①`test_local_requirements_start_keeps_workspace_empty` 给 `requirements_workflow.advance` 打桩（`patch.object(requirements_workflow, "advance", return_value=None)`）——它验的是"启动需求会话时用户目录仍为空 + profile 正确"，跟网络无关；②`test_bulk_finish_registers_more_than_24_checks` 让写入内容真正满足那 40 条检查，动作序列保持 2 个不变（不靠多垫一个 `finish` 蒙过去）。
- **两个判断**：①**测试不该依赖真 key**：靠 key 才能绿的测试，换台机器就红，红的原因还伪装成"环境坏了"。要模型就打桩。②**不要用"多给几个动作"糊住 `StopIteration`**：那会把"检查全挂"这个真问题藏起来，测试从此永远绿、也永远测不到东西。
- **验收**：两条各自单跑 OK；`py -3 run_tests.py` **794 条 / 0 失败 / 52.92s（墙钟 52.93s），全部通过**——项目第一次全绿，且是在 `SE_WORKFLOW_OFFLINE=1` 下零联网零额度跑出来的。

## 2026-12 · 合并 main 之后的收口：本地成品模式进场，卷子通道要避开它

- **现象**：拉 `main` 合进来之后多了"本地 Web 成品"这条交付通道（`local_product/`、`release_profile`、五类检查 `setup/build/unit/smoke/browser`、本地模式锁 `course` 档、签收门）。它跟本轮的题库跑分**形态冲突**：本地成品脚手架的 `app/templates/index.html` 首行是 `{% extends "base.html" %}`（Jinja 模板，不是静态页），而 E2EDev 卷子用 `file://` 打开 `index.html` 断言静态结构——两边一起开必然 0/6 假失败，看起来像"模型把页面写坏了"。另有一个找死锁的口子：`external_suite` 若被配成 `tests`，就跟「测试不可变」基线重叠，两层写保护叠起来模型一条测试都写不了，正是 F-1 那类"契约拒写无收敛路径"。文档也还在说 `732 条 / PermissionError`，本机实测是 794 条、2 条红且原因完全不同。
- **改法（第二版：全部收进代码，不靠文档约定）**：只在 `stage_external_suite` 拦是掩耳盗铃——题库适配器和脚本都是直接调 `start()`，绕开 stage 照样能把卷子放进 `tests/`、或跟本地成品叠在一起。所以新增 `delivery_workflow._check_external_suite(suite, release_key)`，在 `start()` 里对三条入口（参数、`SE_WORKFLOW_EXTERNAL_SUITE`、`project.json` 转发）统一校验，命中直接 `ValueError`，`app.py` 已有 `except ValueError → 400 + 原文` 的通道，界面上看到的就是这句中文原因。①卷子首段是 `tests` → 拒；②`release_profile.key == "local-web"` 且挂了卷子 → 拒（两条冲突：Jinja 模板让 `file://` 断言假失败、`unit` 会把卷子一起收集）。文档同步：`docs/交接文档.md` §4.3、`benchmarks/adapters/README.md` 冲突表、`docs/评测基线.txt` 常量段。
- **改法**：①`delivery_workflow.EXTERNAL_RESERVED = ("tests",)`，`stage_external_suite()` 拒收把卷子搬进 `tests/` 的配置，错误文案直接给替代名字（`exam/`、`features/`）；②`docs/交接文档.md` 新增 §4.3「题库跑分与本地成品模式：不能一起开」，并把 732 条 / `PermissionError` 的口径换成本机实测；③`benchmarks/adapters/README.md` 加同一条约束表与配置传的口子说明；④`docs/评测基线.txt` 增量段补齐合并后新增的关键常量（`MAX_HUMAN_REPAIR_EXTENSIONS=4`、`GATE_PROFILES`、`required_checks` 五项、本地模式锁 `course`、`EXTERNAL_RESERVED`）。
- **两个判断**：①**不为了跑分去关掉本地成品**：本地成品那五类检查本身就是"可交付可验证"的一条真通道，削掉它等于把刚立起来的验证体系又拆了；要隔离的是**跑分场景**，不是功能。②**命名冲突要在入口拦**：`tests/` 这个撞车靠文档提醒不够——配置是别人填的，填错的表现是"模型一直写不出测试"这种极难归因的死锁，所以放进代码里挡。
- **验收**：`py -3 -X utf8 -m unittest tests.test_flow2_external_suite` **32 条全绿**（`ExternalStageTest` 2 条：目标叫 `tests` 被拒、反斜杠/大小写变体全被拒，原「目标名默认取来源目录名」改用 `cases/` 做来源；`ExternalEntryTest` 7 条：`tests`、`tests/nl2repo`、反斜杠与大小写变体、环境变量三条路各自被拒，local-web 同开被拒，原型+卷子、本地成品+无卷子两个放行面）；`py -3 run_tests.py` **794 条 / 2 条红 / 44.55s**，红的两条仍是 `main` 自带。另跑取证脚本确认拦截是真生效、不是纸上约束：①工作区放 `tests/test_ok.py`（过）+ `exam/test_exam.py`（挂），`pytest -q` 输出 `1 failed, 1 passed`、退出码 1 → `unit` 确实会把卷子一起收；②三条入口打印的就是上面那两句中文原因；③`index.html` 首行 `{% extends "base.html" %}`、无 `<title>`/`<body>` → `file://` 打开得不到页面结构。

## 2026-12 · 外部卷子能靠配置挂上了：开会话自动把题库搬进工作区

- **现象**：外部卷子通了，但只有 `start()` 的 Python 参数和进程环境变量两个入口，网页那条链路一个都不走。更要命的是 `external_suite` 是**工作区相对路径**，而题库躺在仓库里（`benchmarks/external/...`）——就算手工把名字填上，审查也只会得到「外部卷子目录为空或不存在」然后判失败，看起来像"题做不出来"。另有一个自伤：跑一次 pytest 就在卷子里写 `__pycache__`，下次审查的基线比对把它读成"动了卷子"，自己把自己判成篡改。
- **改法**：①`delivery_workflow.stage_external_suite(root, source, target)`：把源目录搬进工作区，目标必须落在工作区内（`..` 越界直接拒）、已存在不覆盖、缓存目录不搬；②`app.py` 建会话时读 `project.json` 的 `external_suite`（目标目录）与 `external_suite_source`（来源），先搬再传进 `start()`；只给来源时用来源目录名当目标；③`_exec_external()` 给子进程加 `PYTHONDONTWRITEBYTECODE=1`；④`_external_files()` 跳过 `EXTERNAL_IGNORE`（`__pycache__` / `.pytest_cache` / `.behave` / `.git` / `.mypy_cache`），「新增文件算动卷」的硬规则只对真卷子成立。
- **两个判断**：①**搬而不是引用**：卷子必须落在被审查的那个工作区里，判分看的才是"这个工作区里的实现"；跨目录去读仓库，等于让卷子和产物的相对位置脱钩。②**缓存不算卷子**：不排除的话，功能一上线就会自己报篡改，而这条 issue 是 blocking——宁可放宽缓存目录，也不能让"跑过一次"变成"动了考卷"。
- **验收**：`py -3 -X utf8 -m unittest tests.test_flow2_external_suite` **23 条全绿**（新增 `ExternalStageTest` 6 条 + 缓存不计篡改 1 条）；端到端脚本：把 `benchmarks/toys/calc/tests` 配成源、目标 `exam` → 工作区出现 `exam/test_calc.py`；参考实现审查「外部卷子通过（收集 5 条）」、第二次审查不误报篡改；同一个工作区换 `naive/calc.py` → 出现 1 条 `external_suite_failed`。

## 2026-12 · 驱动版本不再靠人手对齐：谁跑就按谁的 Chrome 现取一份

- **现象**：README 写着「chromedriver 必须和本机 Chrome 主版本一致，用 `CHROMEDRIVER_DIR` 指目录」。这句话对写它的人成立，对 clone 的人不成立——Chrome 是自动更新的，我这边 158，别人可能是 15x/14x，driver 一旦对不上，`webdriver.Chrome()` 直接报 `This version of ChromeDriver only supports Chrome version N`，而报错发生在**搭台阶段**，很容易被读成"卷子不成立"。原来 `prepare_driver()` 只做一件事：把 `CHROMEDRIVER_DIR` 塞进 `PATH`，版本对不对完全不看。
- **改法**：新增 `benchmarks/adapters/driver.py`，`ensure_driver()` 四步：①`CHROMEDRIVER_DIR`/`PATH` 上有驱动且主版本对得上 → 直接用；②缓存里有匹配版本 → 直接用（不联网）；③都匹配不上 → 从 npmmirror `chrome-for-testing` 镜像（覆盖 113+，更老的走 `binary/chromedriver`，覆盖到 114）下对应版本的 11 MB zip，解到缓存并前置 `PATH`；④仍不行 → `(None, 为什么)`，`e2edev.check()` 打印原因并返回 2。缓存默认 `%LOCALAPPDATA%\se-benchmark-drivers\<版本>`，`SE_DRIVER_CACHE` 可换；`SE_DRIVER_OFFLINE=1` 禁止下载。`prepare_driver()` 相应改成返回 `(路径, 说明)`，并把"缺 behave/selenium"的检查提到驱动之前——缺执行器就没必要去下 11 MB。
- **两个判断**：①**Selenium Manager 不能直接放回来**：它本身也联网，在这台机器上被代理挂死 90 秒（S4 第一版就死在这）；我们要的是"关掉它 + 自己按版本取"，而不是二选一。②**下载要按主版本挑、不按精确版本挑**：Chrome 更新到 `.108`，镜像上只有 `.107` 的 driver，主版本一致就能用；要求精确版本等于把可用性赌在"镜像刚好有那一版"上。
- **验收**：清空 `SE_DRIVER_CACHE`、不设 `CHROMEDRIVER_DIR` 跑 S4 → 打印「驱动：刚从镜像下载的 chromedriver 158.0.8127.107（对应 Chrome 158.0.8127.108）」并跑出 **原始实现 1/1、清空页面 0/1**，退出码 0；再跑一次 → 「现成的 chromedriver … 主版本一致」，不再下载；`SE_DRIVER_OFFLINE=1` + 空缓存 → 「驱动：拿不到 —— 版本对不上且禁止下载…」，退出码 **2**；`tests/test_benchmark_adapters.py` 24 → **30 条**（替换 1 条旧断言，新增 `DriverTest` 6 条：版本解析、主版本挑选、匹配复用、离线拒绝、错版本触发下载）；`py -3 run_tests.py` **722 条全绿 / 0 失败 / 54.35s**。

## 2026-12 · 缺执行器就说缺执行器：别把「没装 behave」报成「卷子不行」

- **现象**：把仓库内容搬到只装了 `pytest` 的干净 venv 里跑 S4，六条场景全部"拦住"，最后打印"结论：不成立——原项目没过，或清空页面后照样过"。**这句话是假的**：真实原因只有一条——`No module named behave`。看的人会立刻去怀疑卷子、去翻题面，而实际只需要装个包。同类的还有缺 `pytest` 时的 S3：会静默退回 `unittest` 发现，收集不到用例，同样表现为"参考实现没过"。
- **改法**：`arena.missing_modules()` 用 `importlib.util.find_spec` 查执行器是否在；`nl2repo.check()` 查 `pytest`、`e2edev.check()` 查 `behave`/`selenium`，缺就直接打印「缺依赖：… / 先装：… / 结论：**跑不起来**——缺的是执行器，不是卷子没判别力」并返回 **2**（与"判定失败"的 1 分开）。同时补 `benchmarks/requirements.txt`（pytest / behave / selenium），README 的退出码表把 2 的含义补齐。
- **两个判断**：①**前提不满足不能和结论否定共用一个退出码**——一个是环境问题、一个是题目问题，混在一起，后面做 S5 批量跑分时就分不清"这道题模型没做出来"和"这台机器没装东西"；②**先查再跑**，不用"跑完看输出里有没有 No module named"兜底：那种兜底要先把浏览器拉起来、白等一轮超时，而且输出格式一改就失效。
- **验收**：干净 venv（只装 pytest）里跑 S4 → 输出「缺依赖：behave、selenium」、退出码 **2**；同一个 venv 里跑 S3 两个实例 → `schema` 118/118 对 0 条、`six` **198/198 对 0 条**（证明 `six` 之前的"无法判定"纯粹是本机 user-site 污染，干净环境里它也是有效实例）；`tests/test_benchmark_adapters.py` 20 → **24 条**（新增 4 条钉住"缺件短路"），`py -3 run_tests.py` **716 条全绿**。

## 2026-12 · 接上两个真题库：一个真实例能判负，另一个当场判出「假过」

- **现象**：S1 修好了通道、S2 造了四个玩具，但玩具题是我们自己出的，卷子松紧全凭自己判断。要证明"外部卷子真能判出好坏"，得接一个别人出的题：NL2Repo-Bench（S3）和 E2EDev（S4）。接的过程里连撞四个真坑，每一个都会让"通过"变成假话：
  1. **环境自带答案**：`six` 实例的"空工作区"跑出 198 条全过——因为 `behave` 的依赖里就装着 `six`，宿主 user-site 里有一份，空工作区也能 `import`。判负这一面直接失效。
  2. **探测本身也被环境骗**：先写的守卫在本地 shell 里探 `import six` 报 `ModuleNotFoundError`，得出"干净"的假结论。真相是豆包工作模式的 shell 带着 `PYTHONNOUSERSITE=1`，而流程二的子进程走 `command_environment()` 白名单、不继承它——同一台机器，两套 `sys.path`。
  3. **浏览器起不来**：S4 第一个场景挂在 `Given the page is loaded` 整整 90 秒。不是页面慢，是 Selenium 4 的 Manager 起浏览器前要联网查驱动版本，这台机器出网要过代理，查询吊死。
  4. **收尾把判定一起带崩**：Windows 上 `driver.quit()` 返回时 Chrome 还没退干净，`index.html` 的句柄还挂着，`TemporaryDirectory` 删除抛 `WinError 32`——一场已经跑完的判定，死在收尾。
- **改法**：①`benchmarks/adapters/` 三个文件：`arena.py`（共用零件：搭台 / 判一次 / 数用例 / 记一行 / 带重试删的临时工作区）、`nl2repo.py`（`start.md`→`spec_text`，`tests/`→`exam/`）、`e2edev.py`（需求→`spec_text`，`.feature`+step→`features/`，一个场景判一次）；②守卫 `contamination()` 用**与通道同一套环境**探"空工作区能不能 import 到目标包"，能就判 `无法判定`（退出码 3），不硬给结论；③`features/environment.py` 里 `os.environ.setdefault("SE_OFFLINE","true")`，并把 `chromedriver` 目录经 `CHROMEDRIVER_DIR` 塞进 PATH；④`arena.release()` 删不掉就等 40×0.25 秒再删，删不干净也不让判定崩；⑤负控改成"把 `index.html` 掏空"，因为实测该需求 6 个场景**抽掉 `script.js` 仍然全过**（它们只验界面结构），拿它判负会得出假结论；⑥`benchmarks/records/score.csv` 按 19 列口径建表，两次自检各记一行；⑦新增 `tests/test_benchmark_adapters.py` 20 条，已注册进 `run_tests.py` 流程层。
- **四个判断**：①**判不出来就说判不出来**——`six` 保留在仓库里当实证，比删掉它更有用：它证明"本地没有干净沙箱"这件事，也逼出退出码 3 这个语义；②**参考实现必须带题面要求的附属文件**：`schema` 的卷子会 `open('LICENSE-MIT')`，题面目录树里也列了它，不放进 `reference/` 就会误判成"卷子坏了"（实测 2 failed）；③**卷子只读、搭台可改**：`file_path`/`file://` 里写的是作者机器的 `/Users/lingyao/...`，只在落地副本里重写，卷子原文一字不动；④**一个场景判一次**：同一句 `Given` 在 6 份 step 里各定义一次，behave 同时加载会 `AmbiguousStep`，官方脚本也是"一次一场景、整份重写 steps"。
- **验收**：`nl2repo.py --task benchmarks/external/nl2repo/schema --check` → **参考实现 118/118、空工作区收集 0 条**，退出码 0；`six` → 退出码 **3 并打印污染来源** `…\Roaming\Python\Python313\site-packages\six.py`；`e2edev.py --project benchmarks/external/e2edev/E2ESD_Bench_07 --requirement 1 --check` → **原始实现 6/6、清空页面 0/6**，结论"卷子有判别力"，退出码 0；`benchmarks/records/score.csv` 两行（`self-check`）；`py -3 -m unittest tests.test_benchmark_adapters` 20 条全绿；`py -3 run_tests.py` **712 条全绿 / 0 失败 / 53.30s**（692 + 20）。两个适配器对非 `--check` 的调用一律 `parser.error`：真跑属于 S5，会烧额度。

## 2026-12 · 玩具题库补 Web 形态：卷子开始「起服务、发请求」，不再只会看退出码

- **现象**：S2 的三个玩具（calc / money / todo）全是 CLI，卷子清一色是「跑一条命令 → 看退出码」。而 E2EDev 的 46 个项目全是 Web，流程里 `web_product=True` 那条分支（`product_checks.KINDS` 要求必须有 `browser` 检查）从来没被任何卷子踩过。等于说：通道对 Web 项目有没有判别力，是空白——真接 E2EDev 时第一波失败分不清是"模型写得差"还是"这条路径本身没通"。
- **改法**：新增第 4 个玩具 `benchmarks/toys/webpage`（`spec.md` + `tests/test_webpage.py` + `reference/app.py` + `naive/app.py`），仍走同一条 `_run_external_suite`，没有另造判分。卷子九条用例：`free_port()` 取空闲端口 → `python app.py <端口>` 起进程 → 轮询到端口通 → 断言页面 `Content-Type` 与标题文字、`/api/items` 的 JSON 字段类型、种子三条、`POST` 返回体、`POST` 后接口可见、`POST` 后页面可见、id 不重复、400、404；`tearDownClass` 里 `terminate` + `wait` 收尾。
- **三个判断**：①**naive 必须错在"看起来对"的地方**——它在 `POST` 里 `items = list(ITEMS)` 拿副本再 `append`，路由、201、id、title 全对，只是写丢了；这正是 Web 项目最典型的一种翻车（每条链路单独看都对，串起来数据没落地），也是"点一下没反应"的可判分化；②**卷子必须绕开代理**：`build_opener(ProxyHandler({}))`，否则机器上有 `http_proxy` 时连 `127.0.0.1` 也被代理走，失败原因会变成"连不上"，把人引到错误方向；③**起不来要给日志而不是给一句超时**，服务 stdout/stderr 落到工作区 `server.log`，超时断言里带尾巴，否则下次又是靠猜。
- **验收**：`py -3 benchmarks/toys/run_toys.py` 输出**四行表全绿**（calc / money / todo / webpage 均为"参考实现通过、笨实现拦住"），退出码 0；单独看 `webpage`：参考实现 9 条全过（0.96s）、naive 收集 9 条挂 2 条（`test_05_post_visible_in_api`、`test_06_post_visible_in_page`，报错原文是"POST 返回成功，但接口列表里没有这条"），说明判负命中的是设计里那条，不是起不来；`py -3 run_tests.py` 仍 **692 条全绿**（卷子不进 `tests/`，由 `run_toys.py` 驱动，单测条数不变）。

## 2026-12 · 外部卷子通道：把判分依据从「答题人手里」搬到「只读目录」

- **现象**：`add_product_verification()`（L127）把「写 workflow-checks.json」派给 qa 角色的执行 Agent——写代码的人同时出卷子。更隐蔽的是 `_local_review()`（L1073-1076）有一条降级：底层 `test_result` 通过时，check 失败会被归成 `acceptance_registration`（登记问题，不是代码问题），于是**卷子写得松就能"合规地通过"**。而当时没有任何通道能把「别人的卷子」塞进来按退出码判分。
- **改法**：①`start()` 增加 `external_suite`（或环境变量 `SE_WORKFLOW_EXTERNAL_SUITE`），state 记 `external_suite / external_baseline / external_blocks`；②新增 `_external_baseline()`：首次冻结 sha256，之后**新增、修改、删除都算动卷**；③`_in_external_suite()` 让写入该目录一律被拒，且**不适用「授权放开」**——放开等于让被考的人改考卷；④`_local_review()` 整卷跑一次，结论只挂退出码；⑤`metrics.BLOCKING_REASONS` 加 `external_suite_failed / external_tampered`。
- **四个判断**：①**空卷子必须判负**——退出码 0 但一条用例都没收集到时按失败处理，否则"把卷子删空"就是最省力的过关方式；②降级不能用 `unittest discover`：它只递归带 `__init__.py` 的包目录，而卷子是只读的，不能为了让发现器高兴往别人题库里塞文件，改为 `-c` 脚本递归加载；③`_tests_baseline` 只比对已有文件、允许执行期新增，这个宽松**不能**照抄到外部卷子（注释里写清了差别）；④玩具题库每个都必须带 `naive` 实现，没有"必挂"的对照组，就证明不了卷子会判负。
- **验收**：`py -3 run_tests.py` **692 条全绿**（676 + `test_flow2_external_suite` 16 条）；`py -3 benchmarks/toys/run_toys.py` 输出三行表「calc/money/todo 参考实现全过、笨实现全拦」，退出码 0；故意把 `money` 的 decimal 换成 `round()` 后整卷被判 `external_suite_failed` 且为 blocking。基线快照写在 `docs/评测基线.txt`。

## 2026-12-18 · 需求规格 V2 第一轮 · 质量检查和定位

- 统一模板与解析器的占位语判断，审批拦截重复编号，重复内容、模糊需求和模糊验收只提示。新增只读报告、九章状态、行定位和 Markdown 报告下载。
- 新增 spec_quality.py、web/spec-panel.js、tests/test_spec_quality.py。修改 doc_templates.py、spec_parser.py、requirements_workflow.py、run_tests.py。共享 app.py 和 web/index.html 只接入规格资源、检查接口和按钮。
- 验收：改前 950 项通过。第一轮质量、模板、解析和编辑共 97 项通过。Edge 样例 9/9、7 条需求，点击第五章定位到接口需求。
- 建议提交 `feat(spec): 统一需求质量检查并提供可定位的质量报告`。

## 2026-12-18 · 需求规格 V2 第二轮 · 章节编辑与稳定编号

- 章节编辑保留相邻正文，缺章可补入，未保存退出提醒。结构化编辑、会话和离线新增沿用历史最大编号，删除最高号后在 Markdown 注释中保存编号上限。解析时保留范围说明。
- 修改 spec_edit.py、spec_parser.py、requirements_workflow.py、chat_offline.py、web/spec-panel.js 和 tests/test_spec_quality.py。共享 contracts.py 追加可选字段 section_notes 和 req_high_water，app.py、web/index.html 接入章节修订与会话保存。
- 验收：118 项通过，覆盖删除最高编号并重新解析后新增。Edge 单独编辑接口章，新增 R-008，保留相邻章节。
- 建议提交 `feat(spec): 支持章节编辑并保留历史最大需求编号`。

## 2026-12-18 · 需求规格 V2 第三轮 · 版本恢复与文档导出

- 按项目或需求会话记录不同正文的快照，可查看、与当前正文对比、恢复为新版本。会话恢复沿用修订号校验、审批、工作区写回与施工图过期流程。无项目的临时输入只在本页保存历史。
- Markdown 保留原文和范围说明，旧列表导出补编号。新增标准库 Word 导出和浏览器打印排版，包含封面、目录和页码。导出前确认检查结果，未批准或未保存时标记草稿。合并同一空章占位提示，审批错误显示位置。
- 新增 spec_document.py。修改 spec_edit.py、spec_parser.py、spec_quality.py、requirements_workflow.py、web/spec-panel.js、tests/test_spec_quality.py。共享 app.py 负责快照持久化、查询、比较、恢复和 Word 接口，web/index.html 接入导出及已批准规格保存。
- 验收：使用可用的 Python 3.12.16 运行 run_tests.py，959 项全部通过（基线 950 项）。Edge 在独立会话验证章节修改、R-008 差异、恢复后保留三个版本、报告与 Markdown、Word 下载、打印页目录和九章。Word 样例经 python-docx 重读和 XML 检查，未在桌面 Word 中逐页核对，未实际打印。原 .venv 未改。
- 建议提交 `feat(spec): 增加文档历史对比恢复及 Word 和打印导出`。

## 2026-12 · 右侧对话升级为「流程助手」：不配模型也能定位并改规格，确认后自动重排下游

- **现象**：用户说明对项目的期待——右边必须有一个对话，用户能提问、能提修改意见；WF 要自动定位、自动修改，整个流程动态可改。页面右侧其实已有「需求对话」窄栏，但它只认需求规格，没配模型时基本报「请配置在线模型后使用对话修订」；即使配了模型，写明的 `R-xxx` 也要等模型慢吞吞地理解，且确认后只更新规格、把施工图标旧，不会自动重排任务。
- **改法**：①新增 `chat_offline.py` 作为确定性的本地大脑：写明 `R-003` / 章节号 / 明确动作（改成、删除、新增、改优先级、替换某节正文）时，直接定位到 Markdown 的那一行/那一节生成草案，保留编号、优先级与原话标注，并用 `requirements_workflow.apply_spec_edit` 再过一遍规格门禁；看不懂就给可复制的指令示例，绝不猜着改。事实性提问（有多少需求、某条需求、模块、验收、约束、任务、追溯缺口、施工图状态、「等你处理」）也直接从当前资料回答。②`app.py` 的 `draft-spec-edit` 改为**本地优先**：带修改动词的句子不再被当成查询、也不再先等模型；本地能定位的秒出预览，看不懂的才交给模型；新增 `POST /api/spec/parse` 把确认后的 Markdown 重新解析成结构化规格。③右侧窄栏从「需求对话」改名为「流程助手」，加一个默认勾选的「确认后自动重排任务、刷新待办」开关；确认修改后重新解析规格、清掉被删需求的任务引用、自动 `rePlan()` 走原有追溯门禁与新版本计划，并刷新「等你处理」清单。原有「先预览差异与影响范围 → 点确认才落盘」的链路不变。右侧对话引擎 `workflow_revision.py` 与其 3 条测试原是工作区里尚未提交的改动，本轮升级直接依赖它，因此一并纳入提交并注册进流程层。
- **三个判断**：①**写明的指令不该等模型**——用户已经说了 `R-003`，再去问模型「这是哪条」既慢又容易理解偏，本地按编号定位更准；②**问答只说已有的事实**——查不到就说明白，不编造答案，方案取舍类问题仍可交给模型；③**确认后一次做完**——改规格不重排任务，用户还得手动点一次「重新分解」，动态流程就断在最后一步；自动重排仍走原来的追溯门禁，拦下时照旧给出断链清单。
- **验收**：新增 `tests/test_chat_offline.py` 18 条（定位保留原话/优先级、改正文/改优先级/删除/新增/接口章归位/章节替换、看不懂不猜、门禁拒收伪造原话、各类问答、右侧栏与自动下游前端契约），注册进流程层；全量 `py -3 -X utf8 run_tests.py` **846 条全部通过**。服务重启（pid 43568）后无头 Edge 实测：打开「AI学伴」项目 → 右侧显示「流程助手 提问 · 改规格 · 自动重排」且自动开关勾选 → 问「有哪些需求」秒回「38 条需求…」→ 说「把 R-001 改成…」出现定位与差异预览 → 点确认后状态显示「已保存『需求规格』…已自动重排任务并刷新待办」，零控制台报错。

## 2026-12 · 新增项目级「等你处理」清单：要你答的、批的、签的、卡住的集中在一处；批准时记下按哪版规矩批的

- **现象**：需要用户处理的事散在三个地方——需求会话的澄清/方案选择/裁决、交付会话的 waiting/paused/待签收、施工图过期或待批准、任务表里的 pending 原因。用户得逐个会话点开找，很容易漏；另外批准只记了「approved」，以后模板或门禁升级，说不清旧规格当时是按哪版放的。
- **改法**：①新增 `attention.py`，只读汇总 `PROJECTS/_workflow/*/state.json` 与同目录 `design.json`，按项目号筛会话，输出 `{type, type_label, group, title, detail, session_id, session_kind, updated_at}`；覆盖澄清问题、审查退回、方案选择、讨论裁决、写回失败、交付卡住、暂停、待签收、任务待确认，以及施工图过期/待批准/有阻断项；按「卡住流程 > 等你确认 > 可稍后」分组、同档按更新时间倒序；不写文件、不动 `revision`、不推进流程，已批准/已签收会话不出现。②`app.py` 加 `GET /api/attention?id=<项目号>`，返回 `{ok, count, items}`，并把该接口纳入仅本机可访问。③`web/index.html` 在「运行与复盘」页会话列表上方加「等你处理 · N 项」卡片，N 为 0 时显示「都处理完了」；点「去处理」自动切页、选中对应会话并展开详情；页签上同步显示待办数。④`doc_templates.py` 加 `TEMPLATE_VERSIONS` / `GATE_VERSION` / `rules_stamp()`；需求批准（`_finish_review`、`apply_spec_edit` 后重新批准）与设计批准时写入 `approved_rules`，需求会话卡和施工图卡显示「批准依据：需求规格模板 v1 · 门禁清单 v1」，仅留痕、不参与判定。
- **三个判断**：①**只读聚合，不动状态机**——把散落状态收成一页比新增一套「待办工作流」便宜得多，处理完刷新即消失，也不会和现有 `revision` 冲突；②**先看卡住流程的**——「等你回答/请选择」放最前，「可稍后处理」沉底，避免把健康状态和用户真正要救的火混排；③**规则版本只做记录**——不拿版本号去重新判定旧规格，否则「规则升级」会翻旧账；只回答「当时按哪版批的」。
- **验收**：新增 `tests/test_attention.py` 14 条（十类条目、已批准/已签收静默、项目隔离、分组排序、前端入口与批准依据文案），注册进流程层；全量 `py -3 -X utf8 run_tests.py` **825 条全部通过**。重启服务（pid 31336）后 `/api/attention?id=677d…` 返回 `count=9/items=9`，非法项目号 400；无头 Edge 实测打开 AI学伴项目 → 运行与复盘页出现 9 项、页签角标 9、点第一条跳到会话 `92ede8…` 并展开详情，零控制台报错。

## 2026-12 · 讨论产出的需求规格不再带空章：模板 9 章逐章落到主持人字段，空章/空小节成硬门禁并自动补全重试

- **现象**：多体讨论结束、选完方案后拿到的需求规格虽然有 9 章标题，但引言 1.1/1.2/1.3、2.2/2.3、4 非功能需求、5 接口需求、6 数据需求、7.1 约束、7.2 其他、9.1 待确认问题全是「（待补充）」，用户直言「这样讨论出的需求规格还是不完整的呀」。根因有三处：①单条主流程规格由 `idea_to_spec.DRAFT_SYSTEM` 一次调用产出，提示词只要求 `goal/modules/constraints/acceptance/questions/users/platforms`，从未要求 `purpose/scope/terms/scenarios/assumptions/non_functional/interface/data/other`；②`_to_markdown` 也只收了 6 个参数，其余章节硬编码「（待补充）」、「questions」与「需求来源与原话」也没有渲染；③`_review_issues(require_template=True)` 只查「缺章」不查「空章」，`requirements_structure` 的 `empty` 字段算出来却没人用，导致不完整规格一路走到 approved。
- **改法**：①`DRAFT_SYSTEM` 补全与模板 9 章一一对应的字段（purpose/scope/terms/users/scenarios/assumptions/non_functional/interface/data/constraints/other/acceptance/questions），硬性要求每一章有实质内容、禁止「（待补充）」，讨论未覆盖的按工程基线补齐并标注「默认约定，待确认」同时写进 questions，确实不涉及的写「本期不涉及：理由」；`REQUIREMENTS_PROMPT` 同步加上禁止占位语的要求。②`idea_to_spec._to_markdown` 扩展为接收全部字段并逐章渲染（4/5/6/7.2 渲染成带编号的需求行，1.3/2.3 列表，2.2 目标用户+典型场景，9.1 待确认问题，9.2 按需求原话自动生成），支持 `section_notes` 给空章写不涉及说明；`draft_from_idea_llm` 抽出 `_parse_moderator` 字段解析，增加确定性空章检查 `_template_gaps`，有空白章节时带 `completeness_feedback` 做一次补全重试（保留更完整的一版，重试失败不丢首版）；`draft_from_idea` 与 `requirements_workflow._draft` 的离线分支用 `doc_templates.offline_doc_sections`（只陈述已有输入 + 显式「待确认」）与 `KIND_NOTE_TEXTS`（本期不涉及说明）补齐所有章节；离线字段解析支持「目的/范围/术语/用户/场景/假设/接口/数据/其他/问题」前缀。③`spec_parser` 新增 `NONE_SCOPE_LINE_RE`：「本期不涉及/本期无…」是范围声明，保留在章节正文里算「有内容」，但不解析成需求条目；`doc_templates.requirements_structure` 增加 `empty_subs`（章内存在 `###` 子标题时逐个检查子章节是否只剩占位语），`_review_issues` 把 `empty` 与 `empty_subs` 都列为硬问题（老会话没有 `template_required` 照旧放行）；`_draft` 模型分支同样加一次补全重试；澄清提示词提醒主持人可先问模板里更关键的范围/非功能/接口缺口。④`spec_edit.render_markdown` 支持 `section_notes`，空章渲染显式不涉及说明而不是留空白；`tests/test_doc_templates.py` 新增 6 条覆盖（全字段渲染与 9.2 原话、范围声明不算需求、空章节门禁与老会话放行、两处提示词禁止占位语、离线草稿无空章、`render_markdown` 说明补空章），并把 `test_single_flow.GOOD_SPEC`、`test_workflow_sessions.SPEC` 两个仍带「（待补充）」的测试夹具改为完整规格。
- **三个判断**：①**完整性要同时管「生成」和「门禁」**——只改提示词是请求不是保证，只加门禁则模型把空章退回后再问用户会白耗一轮；所以先在主持人字段层面对齐模板，再在门禁层用确定性判据兜底；②**「本期不涉及」不等于空章**——不可解析的说明既让读者看到边界，又让完整性检查算它有内容，但绝不能被解析成一条没有任务承接的需求，因此用独立的正则区分「占位语」与「范围声明」；③**离线路径不能被门禁卡死**——离线本来就只有用户的「目标/功能/验收」，默认陈述必须只复述已有输入并标注待确认，不能替用户编功能。
- **验收**：全量 `py -3 -X utf8 run_tests.py` 811 条全部通过。离线实跑工作流（无模型）：`_workflow_session` 一路到 `approved`，草稿 `# 需求规格说明书 · 食堂点餐` 的 `requirements_structure` 为 `missing=[]、empty=[]、empty_subs=[]`、全文 `（待补充）` 出现 0 次。重启服务（pid 23264，http://127.0.0.1:8000）后 `/api/ping` 正常。

## 2026-12 · 需求规格说明书与产品设计规格书统一模板：生成、兜底、渲染、评审、下载同源

- **现象**：工作流产出的需求规格只有 6 个口头约定的章节名，没有共同模板；设计规格（施工图）固定 5 节，缺引言、范围、术语、产品概述、需求背景、界面原型、版本历史等正式章节；评审不检查「少没少章节」；界面展示与导出的结构各写各的。同一份规格换个出口就换个长相。用户给定两套目录：需求规格 9 章（引言 / 总体描述 / 功能需求 / 非功能需求 / 接口需求 / 数据需求 / 其他需求 / 验收标准 / 附录）；设计规格《产品设计规格书》头部「版本号 / 负责人 / 日期」+ 10 章（产品概述 / 需求背景 / 功能规格 / 非功能需求 / 界面原型与交互说明 / 技术实现方案 / 验收标准 / 数据模型（可选）/ 版本历史 / 附录）。
- **改法**：新增 `doc_templates.py` 作为模板唯一来源：`REQ_CHAPTERS`、`DESIGN_CHAPTERS`、`DESIGN_REQUIRED`（数据模型可选不计必填）、`strip_numbering`、`heading_chapters`、`requirements_structure` / `design_structure`（缺章、空章、是否新模板）、`REQUIREMENTS_PROMPT` / `DESIGN_PROMPT`、`requirements_blank` / `design_blank` / `blank_template`（界面下载用）。五处接入同一份定义：①生成提示词（`requirements_workflow._draft` 改用 `REQUIREMENTS_PROMPT`；`design_spec.DESIGN_SYSTEM` 扩为十节字段，增加 `overview`、`background`、`runtime.arch`、`modules[].features`、`ui`、`appendix`）；②离线兜底（`requirements_workflow._draft` 无模型分支、`idea_to_spec._to_markdown` 均输出新模板，空章写「（待补充）」；`idea_to_spec._fallback` 从用户写过的「目标：/功能：/验收：」这类带前缀行抽取目标、功能、验收、非功能与约束，不再只剩空模板）；③Markdown 渲染（`spec_edit.render_markdown` 重写为 9 章，`design_spec.render` 重写为《产品设计规格书》十节并解析/回读头部 `meta` 与 `history`；`DesignSpec.doc_sections` 保存说明性章节原文）；④评审门禁（`requirements_workflow._review_issues(require_template=...)` 追加缺章清单，`template_required` 标记随工作流草稿写入、老会话无此标记照旧放行；`design_spec.review` 追加 `template` 检查结果与 `template_missing` 警告）；⑤界面（`/api/doc-template` 下载空白模板、`/api/design-spec` 传 `meta/history`；前端补齐接口/数据/其他三种需求类型的标签与下拉；`buildSpecMarkdown` 按 9 章导出，施工图导出名「产品设计规格书.md」，规格面板与施工图块各加「下载空白模板」按钮）。解析器 `spec_parser` 新增 `interface/data/other` 需求类型与说明性章节（`purpose/scope/terms/users/assumptions/...`，只存原文不出需求），模块标题去编号，占位语行跳过（不再把「（待补充）」解析成假需求或写进任务描述），附录里的三级标题不再被改判成模块；`pm_agent` 为接口/数据/其他需求各出承接任务，避免追溯门禁误报漏做；`contracts.REQ_KINDS` 同步扩展。
- **三个判断**：①**模板只能有一份定义**——提示词、兜底、渲染、评审、下载各写一份，迟早互相打架（改了一处，另一处还按旧章节验收），所以全部读 `doc_templates`；②**占位语不是需求**——空白模板与离线草稿需要留白，但留白被解析成需求会让覆盖率、追溯、任务全部建立在假条目上，因此解析层统一跳过占位行，评审层用「缺章」而不是「空章」做硬门禁，空章交给审查员与待确认问题提示；③**老会话不能一编辑就被卡死**——新模板门禁只对带 `template_required` 的新工作流草稿生效，历史已批准的旧格式规格照旧可编辑、可导出。
- **验收**：新增 `tests/test_doc_templates.py` 19 条（两套目录常量、空白模板章节齐全与文件名、缺章/老格式判定、设计可选章不计必填、需求新类型与章节归位、模块去编号、占位语跳过、附录子标题不改判、人工编辑渲染 roundtrip、评审门禁新旧会话区分、离线草稿与 `_ensure_acceptance` 编号章节、`idea_to_spec` 兜底与选项/答复落位、设计规格十节与 `meta/history` 回读、`template_missing` 警告、骨架生成、接口/数据/其他需求出任务覆盖），注册进解析层；更新 `test_web_export.py`、`test_spec_edit.py`、`test_workflow_sessions.py`、`test_single_flow.py` 中依赖旧章节名的样例与断言；全量 805 条通过。重启服务（pid 46696）后接口冒烟：`GET /api/doc-template?kind=requirements|design` 返回完整空白模板与文件名（design 带 `product/owner/date`），非法 kind 返回 400；离线实跑工作流产出 `# 需求规格说明书 · 食堂点餐`（9 章无缺章）并生成 `# 产品设计规格书 · 食堂点餐`（十节、`meta={V1.0.0, 未填写, 2026-12-15}`、评审无 `template_missing`）。

## 2026-12 · 需求规格可人工编辑：改哪条只动哪条，追溯新增「你亲手修改」档，施工图随之作废

- **现象**：流水线产出的一切都是只读的。需求规格生成后只要有一条不符合预期（措辞不准、漏了一条、多了一条），用户没有任何地方能改——只能回去改输入重跑整条流水线，讨论记录、任务分解、计划版本全丢；回到需求会话里也只能看不能动。用户原话：「现在这个项目每一块都是死的」。
- **改法**：新增 `spec_edit.py`（纯函数）：`apply_edits(spec, edits, manual_req_ids)` 接收 `product / goal / requirements（带 req_id 为改，不带为增）/ removed / constraints / acceptance`，校验空正文、正文夹带「｜原话：」、非法 kind/priority、不存在的 req_id，返回新规格、新 Markdown、`manual` 名单与 `changes{added,changed,removed}`。`render_markdown` 把编号写进正文（`- [P1] R-002 正文｜原话：…`），`spec_parser` 新增 `REQ_ID_RE` 识别显式编号并按最大编号续号——删中间一条不再顶掉后面的编号。追溯 `traceability.build` 增加 `manual_source` 与 `manual` 档（「你亲手修改」），优先于 sourced/documented/approved，但仍过 uncovered / no_criteria 检查；`pipeline.run / reorchestrate` 透传。`/api/spec/edit` 只算规格、**不重跑流水线**，前端保存后清掉被删需求的 `source_refs`，已有任务时再走原有 `/api/reorchestrate`（同一套追溯门禁 + 新版本计划 + diff）。三个入口都接通：①入口二规格表「✎ 编辑需求」逐行编辑/删除/新增；②入口一想法草稿加 Markdown 编辑器（`/api/confirm-spec-draft` 带 `base_markdown`，后续勾选合并不会冲掉手工修改）；③需求会话卡片内「✎ 编辑规格」走 `action: "edit-spec"` → `requirements_workflow.apply_spec_edit`。已批准会话的编辑必须过审查（`_review_issues`：有验收条件、无阻断项、可解析出需求），不过就整次不保存并把原因说清；通过则更新 `draft`、`spec_version`、`user_edited`、`user_edits`，已发布到工作区的同步重写 `docs/design-spec.md`（磁盘文件被外部改过则报 `publish_error`、不覆盖）。需求正文变了以后 `design.json` 置 `stale=True`（带 `stale_reason`），`_design_approve` 拒批，施工图卡片显示「已过期 · 需重新生成」并禁用评审通过。
- **三个判断**：①**编辑不重跑整条流水线**——只更新规格本身、保留已有任务与计划，让「改一条措辞」的代价从「整链重来」降到「一次重排」；②**编号必须稳定**——编号写进 Markdown 并被解析器认回来，否则删一条会让后面所有需求错位，任务的 `source_refs` 会指到别的需求上，追溯就假了；③**来源判定要认人**——亲手改过的条目记「你亲手修改」，没改的仍按原话/文档逐字核验，新增需求也仍须有任务承接（门禁不放水，断链时在规格页横幅给出「按当前规格重新分解任务」）。
- **验收**：新增 `tests/test_spec_edit.py` 33 条（编辑/删除/新增/编号与 roundtrip/各类校验错误/追溯 manual 与统计/流水线透传/接口/会话编辑的审查拒绝与工作区写回及外部改动冲突/施工图 stale 与拒批/前端契约），注册进流程层；全量测试通过。重启服务（pid 4560）后接口冒烟：`/api/run` 起两条需求 → `/api/spec/edit` 改 R-001 并新增 R-003 → `manual=[R-001,R-003]`、正文含稳定编号；`/api/reorchestrate` 的追溯 `rows` 中 R-001/R-003 出处为 `manual`、`stats.manual=2`，R-003 无任务承接被门禁拦下（1 处断链，如实报「R-003…没有任何任务承接」）；改不存在的 R-999 返回 400；删除 R-002 生效；`/api/confirm-spec-draft` 接受手工正文。

## 2026-12 · 交付会话沙盒部署：按启动清单拉起真实进程，同源网关预览，卡片上「▶ 打开交付应用」

- **现象**：已交付的会话只能「下载已审查的交付文件」（zip）。交付物往往不是单页，而是多服务 + 静态前端：真实交付（`83ea7295…`）是 7 个标准库 HTTP 服务 + 2 个静态页面，页面用相对路径 `/api/...` 调后端、还需按路径反代到不同服务。让用户解压、看 README、起进程、自己配反代，等于把审查通过的成果又退回手工验证。
- **改法**：新增 `sandbox_deploy.py`：①优先读工作区 `workflow-serve.json` 启动清单（services: id/argv/routes/port_env/env；apps: id/root/title），没有就按源码推导（带 `__main__` 的 HTTPServer 模块、`re.compile` 正则/注释/文档里的 `/api` 路由、含 `index.html` 的目录）；②工作区复制到临时副本，给每个服务分配空闲端口、注入 `HOST/PORT` 拉起真实子进程并等端口就绪（沿用 `product_checks` 可执行白名单，python 补 `-X utf8` 避免 `-E` 让中文错误乱码）；③在 127.0.0.1 随机端口起同源网关：`/<app>/` 静态页面、`/api/...` 按最长字面匹配转发给对应服务，静态与 API 同源，前端相对路径 fetch 不用改；④部分服务启动失败不阻塞整体预览，如实标 `degraded` 与失败日志，全部失败才报错；停止时回收进程、网关与临时副本。`app.py` 增加 `/api/sandbox/deploy|stop|status`（只认本机请求、只对 `delivered` 交付会话）；交付卡片在下载/签收旁新增「▶ 打开交付应用」与状态行（就绪数、未就绪列表、停止预览）。
- **验收**：新增 `tests/test_sandbox_deploy.py` 21 条（清单校验、源码推导、路由优先级、部署后静态/代理/越界拒绝、复用与停止回收、部分/全部失败、接口校验、前端契约），注册进流程层；全量测试通过。真实会话 `83ea7295…` 经 `/api/sandbox/deploy` 启动约 5–9 秒：6/7 服务就绪，`notes` 因交付物自身 `backend/notes/__init__.py` 导入 `NoteError` 失败被如实标为未就绪（对应接口 502 带日志明细）；`qa` 页、`/api/courses/c1/materials`、`POST /api/courses/c1/qa/ask` 经网关正常。无头 Edge 验证卡片按钮、弹窗地址、状态行与「停止预览」全流程且零异常。

## 2026-12 · 验收检查登记：同置测试可登记、ID 歧义自动纠正或列出选项、被拒提交回灌为反例

- **现象**：T-02-S2 连续十余轮提交同一条被拒错误 `checks[0].expected 须填写与 path 对应的完整 unittest ID`，最终停在「验收参数在调用额度内未能纠正」。任务契约限定只能写 `backend/materials/**`，模型把测试写在 `backend/materials/test_upload_api.py`（测试真实存在且可跑），但 `_test_module` 只认 `tests/` 下的文件，模块前缀恒为 `None`，这条报错无论模型写什么都不可能满足。
- **根因**：①测试发现与 `unit_test` 校验都绑死 `tests/` 目录，与任务契约（后端任务只许写业务目录、`tests/**` 归测试任务）冲突；②被拒时只给一句泛化报错，不列可选 ID，还把模型提交的原始参数从 transcript 里丢掉了，重试时模型看不到上轮写了什么。
- **改法**：`_test_module` 同时识别 `tests/` 与业务目录内 `test_*.py`（后者 ID 前缀为全路径点分名，如 `backend.materials.test_upload_api`）；`_run_unit_tests` 增加对同置测试文件的 importlib 发现；测试基线、本地审查与验收候选同步覆盖同置测试。`_worker_checks` 读到暂存源码时对 `unit_test` / `project_command` 做确定性校验：完整 ID 唯一后缀匹配自动补全，否则报错列出可选 ID；`id` 引用未知条件时列出本任务可选 ID。被拒原始提交以 `rejected_checks` 写入 transcript，下一轮上下文注入 `previous_rejected_checks` 与 `valid_check_targets`。
- **验收**：新增 `tests/test_acceptance_registration.py` 11 条并注册进流程层；用真实卡住会话（`c6f268b8…`）草稿实测，7 条检查里的 3 条计划条件全部规范化登记成功，同置测试 14 条里 13 条通过（余 1 条是草稿测试自身 mock 报错）；全量 731 条通过。

## 2026-12 · 等待态卡死修复：验收参数重试时也要给答复框，并且答复不能丢

- **现象**：交付到第 3 轮停在「验收参数在调用额度内未能纠正。可以重试当前批次。」，卡片上只有一个「重试当前批次」按钮，**没有答复输入框**，点按钮只是一次次重跑同一批任务、撞同一个错（`checks[0].expected 须填写与 path 对应的完整 unittest ID`），看着就是卡死。
- **根因**：两点叠加。①前端 `workflowMarkup` 把输入框的渲染条件写成 `waiting && !retryStage`，而 `can_retry_acceptance` 属于 `canRetryWorkflowStage`，`retryStage` 为真时整段输入框被跳过；②后端 `_advance` 的 `can_retry_acceptance` 分支只把 `status` 改回 `execute` 就返回，收到用户答复也不记录、不写进 `user_answer`、不处理授权的写入路径——即使前端给了输入框也会被丢掉。
- **改法**：前端条件改为 `waiting && (!retryStage || s.can_retry_acceptance)`；后端在该分支里若带了答复或授权路径，记入 `user_decisions`、并入 `contract_grants`，并把答复写进 `state["answer"]`（执行上下文 `_context` 以 `user_answer` 注入 Worker）。不填答复时行为与原来一致（直接重试）。
- **验收**：新增 4 条测试（带说明+授权路径的记录与状态转移、空答复保持原行为、前端渲染契约 2 条）；重启服务（pid 9816）后无头 Edge 渲染该真实会话：`hasAnswer=true`、`hasGrant=true`、按钮「重试当前批次」；全量 720 条通过。

## 2026-12 · 需求文档、设计文档、追溯矩阵可以直接导出 Markdown

- **现象**：页面上能导出的只有计划产出的 WBS、Mermaid 流程图、复盘报告和讨论记录。**需求规格**只在面板里以表格渲染，**设计规格（施工图）**只在「查看施工图」的 `<pre>` 里显示，两者都没有下载按钮，只能手工选中复制；`/api/export` 后端其实一直在算 `traceability_md`，前端没给入口，等于白算。
- **改法**：①「需求规格」面板顶部加「导出需求规格（Markdown）」，前端 `buildSpecMarkdown` 结构化输出：产品与目标 → 结构化需求表（编号/类型/模块/需求/优先级/原话/出处/行号）→ 规格级验收条件 → 待确认问题 → 附原始输入全文；出处列直接读追溯报告的 `source`，与页面标签同口径（你的原话 / 出自文档 L行号 / 已批准规格 / 引文不实 / 无出处）；②施工图块的操作行加「导出施工图（Markdown）」，下载服务端存的 `markdown` 原文；③导出下拉菜单加「追溯矩阵」，走 `/api/export` 的 `traceability_md`。下载统一走 `downloadTextFile`。
- **三个判断**：①Markdown 内容**不能**过 `esc()`——`&`、`<` 会被转成 HTML 实体，导出的是源码不是网页；表格单元格单独做 `mdCell`，把竖线转义、换行压平，否则一条需求里的 `|` 会把整张表撑歪；②需求文档同时给「结构化规格表」和「原始输入全文」——前者给评审看结构化条目，后者保证来源可复查，缺了原文就无从核对需求是否被改写；③需求导出不依赖任务是否已生成（按钮在分解之前就能用），所以生成逻辑放前端、直接读 `state.spec`，不拉 `/api/export`（那个接口没任务会 400）。
- **验收**：新增 `tests/test_web_export.py` 16 条（入口位置、绑定、章节、来源标签、不误转义、竖线转义、设计/追溯映射），已注册进 `执行层`；无头 Edge + CDP 实测三个下载：`需求规格_点餐小程序.md`（含结构化表、`\|` 转义、原话/出处、原文附录）、`设计规格-施工图.md`、`traceability.md`，页面零异常。

## 2026-12 · 追溯来源再补一档「已批准规格」：工作流起草、用户确认的规格不再被判引文造假

- **现象**：走「想法→讨论→需求规格」并评审通过施工图后点「送入编排」，界面在任务分解停很久，随后仍报 28 条「引文不实」把计划拦死。实测任务分解（DeepSeek）耗时 17–33 秒，没有进度回显，看着像卡死；更关键的是被拦——该路规格是工作流 AI 起草、用户确认的批准稿，`｜原话：…` 是模型按需求措辞补的；`requirements_id` 路径刻意不传 `document_source`，于是 28 条全无出处。
- **改法**：`traceability.build` 增加 `approved_source` 参数与 `approved` 档（标签「已批准规格」），仅当规格被工作流批准且引文逐字出现在批准稿里才通过；`app.py` 的 `/api/run`、`/api/run/continue`、`/api/reorchestrate` 在带 `requirements_id` 时传 `approved_source=[批准稿]`；前端重排也带上 `project_id/requirements_id`；需求表打标「已批准规格」，汇总分列「你的原话 / 出自文档 / 已批准规格」。
- **三个判断**：①不并进 `sourced` 也不并进 `documented`——它证明「这份规格你确认过」，不是「你说过」；②只要出现 `approved` 且没有 `sourced`/`documented`，必出一条 `trace.source_approved` 提醒「不是逐字亲口原话」，不阻断；③文档里/批准稿里都没有的引文仍判 `invented` 阻断。
- **验收**：真实项目回放 28 条全部 `approved`、`ok=True`、`blocked=False`；重启服务后端到端 `/api/run`（带 `requirements_id`）17.1s 返回 `ok=True`、19 任务、10 批次、`approved=28`。新增 `ApprovedSpecSourceTest` 6 条；全量 700 条通过。

## 2026-12 · 追溯来源核验补一档「出自文档」：规格模式不再把用户自己的文档判成引文造假

- **现象**：走「我已有设计规格」时，用户给的是一份文档而不是口语原话；需求里带的 `｜原话：…` 是照文档抄的措辞。门禁只拿 `_user_words`（用户亲口说的）去核对，结果 28 条需求 28 条判「引文不实」，计划直接被拦死——用户自己提供的文档，被系统说成「用户从没这样说过」。
- **改法**：`traceability.build` 增加 `document_source` 参数与 `documented` 档（带 `doc_line` 行号）；命中判据与原话同一套（去标点后逐字连续），文档里没有的句子照样拦。`app._user_documents` 只收用户自己提供/指定的规格（`spec_origin` 为 `user`/`workspace`/`example`，老存档按 `mode=spec` 且规格 ≠ 讨论草稿推断），AI 起草、用户点确认的草稿（`draft`）不收——草稿里的原话标记是模型按提示词补的，把草稿当出处等于让门禁替模型给自己签合格证。前端规格输入区新增 `specOrigin` 跟踪并随 entry 落盘，需求表按 `sourced` / `documented` / `invented` 分别打标。
- **三个判断**：①`documented` 不并进 `sourced`，汇总分开计数（`source_ratio` 仍只算亲口原话）——「这份文档里写着，第 N 行」和「用户亲口说过」不是一回事；②同一句既在文档又说过，按更强的 `sourced` 记，不降级；③只有文档没有亲口原话时给一条提示（不阻断），说明只验到了「文档里写着」。不传 `document_source` 的调用方行为完全不变。
- **验收**：真实项目回放（`37a4db7c…` 的 28 条需求）：改前 `ok=False, blocked=True, invented=28`；改后 `ok=True, blocked=False, documented=28`，前三条分别命中文档第 9/10/11 行；文档里也没有的句子仍判 `invented` 并说明「在你说过的话和你提供的文档里都找不到」。`tests/test_traceability.py` 新增 `DocumentSourceTest`（9 条）+ `SpecDocumentOriginTest`（7 条）；全量 691 条通过。
> 维护约定：任何功能、缺陷修复、契约调整、验收变化或用户可见行为变化，都必须在顶部新增一条，写清现象、改法、判断和验收；只改代码不记账视为未完成。跨批次的完整基线、提交索引和最终提交清单见 `docs/最终提交记录.md`。

## 2026-12-16 · 生成产品的 `start.bat` 双击无法启动：批处理换行规范化

- **现象**：测试目录中的 `start.bat` 双击不能启动，但手动执行 `py -3 launcher.py` 能启动。目标目录与会话工作区里的 `start.bat` 都是 LF-only（0 个 CRLF、29 个裸 LF），而仓库根目录的 `start.bat` 是 CRLF。
- **根因**：批处理脚手架文件以 LF 保存，`scaffold.materialize()` 直接 `copyfile`，发布 ZIP、会话工作区和写回目录都延续了裸 LF。该批处理含多行 `if (...)` 块，Windows `cmd.exe` 对裸 LF 批处理解析不可靠，双击会在进入 `launcher.py` 前退出；手动直接调 Python 绕过了批处理，所以能启动。
- **改法**：
  - `local_product/scaffold.py` 增加 `.bat`/`.cmd` 输出规范化：物化时统一写成 CRLF、UTF-8 无 BOM，不改脚本内容；
  - 新增 `.gitattributes` 固定 `*.bat`/`*.cmd` 为 CRLF，防止后续提交和检出再次丢失；
  - 在 `tests/test_local_product.py` 的脚手架和发布包用例中断言 `start.bat` 以 `@echo off\\r\\n` 开头且没有裸 LF；
  - 修复当前测试样例：把会话工作区和目标目录 `start.bat` 转成 CRLF，重建发布 ZIP，并更新会话 `protected_files` 的哈希。不改启动逻辑、端口、依赖安装和数据路径。
- **判断**：这不是 Python 环境或依赖问题，也不是 Windows 批处理关联问题；根因是生成器没有为 Windows 产物固定换行。不能要求用户每次手动转行或手动敲命令来规避。
- **验收**：用修正后的脚手架物化后执行 `start.bat`，已能进入启动器并正常输出首次启动流程；目标目录 `start.bat` 与工作区哈希一致（CRLF 29 处、裸 LF 0），发布 ZIP 内同样为 CRLF。正式回归测试增加断言但登记总数仍为 732；当前 DSH 沙箱下这些临时目录用例仍会在清理阶段报权限错误，不能声称 732 条全绿。

## 2026-12-16 · 写回被 `.gitignore` 误判：允许受控点文件写回

- **现象**：最终交付已通过 review、页面也记录了签收，但状态停在 `publish`，报“工作区文件已变更：`.gitignore`”。绑定的目标目录 `测试` 实际是空的，`.gitignore` 并没有被用户改动。
- **根因**：`local_workspace.file_path()` 把所有以 `.` 开头的路径段都当成非法路径；而本地成品脚手架的 `platform_files` 明确包含 `.gitignore`。写回时 `publish()` 在解析目标 `.gitignore` 时捕获到 `ValueError`，把它当作“文件名冲突”上报，于是产生了与实际目录无关的“工作区文件已变更”提示。发布包另一条路径 `local_product.release.ALLOWED_DOTFILES` 早已允许 `.gitignore` 和 `.env.example`，两处白名单没有对齐。
- **改法**：
  - `local_workspace.file_path()` 增加受控白名单 `ALLOWED_DOTFILES = {".gitignore", ".env.example"}`，只对这两个点文件放行；`.env`、`.git/`、`.github/` 等点文件/点目录继续拒绝；
  - 在 `tests/test_local_workspace.py` 新增两条回归：受控点文件可通过、其他点文件仍被拒绝；
  - 保留原有路径穿越和符号链接检查。
- **判断**：这不是用户文件被改写，而是写回层与发布包层白名单不一致的拦截；不能通过让用户删除 `.gitignore` 或放宽全部点文件来绕过。允许名单必须与发布包一致，并且只放行成品脚手架确实拥有的安全文件。
- **验收**：`tests/test_local_workspace.py` 9 条通过（新增 2 条），`run_tests.py --list` 登记 732 条。完整 732 条在当前 DSH/Windows 沙箱仍受临时目录权限限制。写回本身需重启平台服务后在交付页点“重试写回”验证；已签收状态不需要重新签收。

## 2026-12-16 · 最终产品浏览器收尾：HTMX 局部替换后的重新处理

- **现象**：最终审查重跑后 unit、smoke、acceptance 均通过，只有 browser 在删除后等待 `data-testid="expense-fragment"` 超时；删除请求本身成功并出现了撤销按钮，但页面外层容器消失。
- **判断**：这不是删除接口或数据库问题，而是 HTMX 局部替换后的页面初始化/时机问题。删除表单在 `hx-swap="innerHTML"` 后应继续由 HTMX 接管；若新插入片段没有被重新处理，浏览器会退回原生提交，从而离开带外层容器的页面。
- **改法**：
  - `app/static/app.js` 在 `htmx:afterSwap` 和 `htmx:afterSettle` 中先绑定金额表单，再显式调用 `htmx.process(target)`，确保新插入片段里的 `hx-*` 行为被重新初始化；
  - `scripts/browser_check.py` 在页面加载后确认外层容器和 `window.htmx` 已就绪，在月份切换后等待网络空闲，再执行后续删除和撤销步骤；
  - 保留删除后必须仍存在外层容器 `expense-fragment` 的检查，避免为了通过测试而放松 HTMX 局部刷新的要求；
  - 清除当前失败审查并重新排到 `review`。
- **验收**：生成产品 59 条测试不变；静态检查确认 app.js 增加了两处 `htmx.process`，浏览器脚本增加了 HTMX 就绪与网络等待。最终结论待重启后的 review 真实执行；当前没有伪造通过。

## 2026-12-16 · 最终产品前端接线补全与验收脚本自测修正

- **现象**：修掉片段模板路径后，最终审查再次真跑：unit 因新增的 `tests/test_routes.py` 断言了不存在的 `data-testid="expense-fragment"` 而失败；smoke 把表单回填的“非法金额”备注误判成已写入列表；browser 在提交非法金额后等不到 `data-testid="amount-error"`。`T-10` 已生成 `app/static/app.js` 和 `expense_form.html`，但 `base.html` 没加载 `app.js`，`_fragment.html` 也仍用内联表单，导致前端校验完全没有接线。
- **改法**：
  - `base.html` 加载本地 `app.js`；
  - `_fragment.html` 改用 `partials/expense_form.html`，带入 `novalidate`、`amount-error` 提示区和前端校验所需的标记；
  - `tests/test_routes.py` 改为断言片段实际包含的 `month-bar`、`expense-form-section`，并断言首页/fragment 包含 `app.js` 和 `amount-error`；
  - smoke 的非法金额检查从“全文包含备注文字”改为“`expense-row` 数量没有增加”，避免表单回填造成误报；
  - 清除失败审查并重新排到 review。
- **判断**：T-10 的允许范围只有 `app.js` 和 `expense_form*.html`，T-08 已完成且未使用这些文件；跨任务的前端接线没有归属，这是任务分解/任务归属的缺口，不是需求错误。最终审查必须真实执行 smoke/browser，不能以 T-14 自报结果替代。验收脚本自身的断言也要有回归，不能用过宽的字符串匹配制造假失败。
- **验收**：生成产品的路由测试已覆盖 GET 片段、POST 分类、POST 支出并加入资产/错误区断言；生成产品仍为 59 条 pytest 用例；smoke 反向用例改为行数守恒。最终通过结论待重启后的 review 真实执行，当前没有伪造通过。

## 2026-12-16 · 最终产品真实验收暴露的修复：HTMX 片段路径与路由回归

- **现象**：19 / 19 个任务完成后，最终审查真实执行产品命令，smoke 在 `POST /expenses` 上返回 500，browser 在新增“宠物”分类后等待元素超时，acceptance 在关闭服务后清理测试数据目录时报 Windows 文件占用；T-14 自己写的 `tests/19-...md` 和 `workflow-checks.json results` 却声称五项全部通过。系统把失败归到 T-14，于是返工反复改 `workflow-checks.json` 并在第 10 轮被判定原地振荡。
- **根因**：
  - 生成产品 `app/main.py` 的 `_render_fragment` 使用 `name="_fragment.html"`，而模板真实路径是 `app/templates/partials/_fragment.html`。首页通过 `index.html` 的 `include` 渲染正常，但所有返回片段的 `POST /expenses`、`POST /categories`、`GET /expenses/fragment` 都会因模板找不到而 500；
  - 58 条单元测试只覆盖业务函数和 GET 首页，没有覆盖 HTTP POST 和片段渲染，因此没有拦住；
  - 三个验收脚本在 Windows 关闭服务后立即清理临时数据目录，SQLite 句柄尚未释放会报 `PermissionError`；
  - T-14 的自报结果不是最终审查证据。最终审查实际执行才是权威，但它的失败被错误归到 T-14 的任务归属，自动修复没有回到 T-07/路由和模板接入。
- **改法**：
  - 修正当前生成产品的片段模板路径为 `partials/_fragment.html`；
  - 新增生成产品的 `tests/test_routes.py`，覆盖片段 GET、POST 分类、POST 支出三个曾经 500 的路径；这是新增测试文件，不改已冻结的测试基线；
  - 三个验收脚本的 `TemporaryDirectory` 改用 `ignore_cleanup_errors=True`，避免 Windows 句柄延迟释放把已完成的检查判成失败；
  - 清除本次失败审查的冻结状态并重新安排 `review`，保留 19 个已完成任务和既有产物。
- **判断**：这类失败必须修产品实现，不能在验收清单里反复切换 `kind` 绕过；T-14 自报“通过”不能替代真跑，最终验收应以实际命令输出为准。路由属于 T-07/模板接入职责，自动返工把产品检查失败一律挂到 T-14 会造成振荡。
- **验收**：当前生成产品新增 1 个路由回归文件（58 → 59 条 pytest 用例），静态检查确认片段路径、POST 渲染和脚本清理参数已修正。最终结论待重启服务后的 review 实际执行；未在本环境伪造“已通过”。

## 2026-12-16 · 最终验收证据链修正：类属性符号、静态检查登记与清单类型

- **现象**：19 / 19 个任务完成后，最终验收仍被 3 个条件拦住：`T-01-AC2/3` 的 `python_symbol` 写了 `Expense.amount_cents` / `Expense.category_id`，`T-03-S1-AC1` 写了 `Category.is_deleted`，但 `python_symbol` 只识别顶层类名/函数名，类属性一律查不到；`T-07-AC4` 在 `app/config.py` 登记了一个不存在的 `127.0.0.1` 片段；T-14 给 `workflow-checks.json` 追加了产品检查器不认识的 `kind: "acceptance"`。自动验收修复找不到替代证据后暂停。
- **改法**：
  - `python_symbol` 同时支持顶层符号与 `Class.attribute/method`，`_verify_check` 与 worker 登记校验共用同一口径；
  - worker 登记静态检查时立刻验证 `python_symbol` 是否真实存在、`contains` 片段是否确实包含、`json_key` 是否包含该顶层键，不再把必败引用留到最终审核；
  - `workflow-checks.json` 写入时按产品检查规范校验（仍是 setup/build/unit/smoke/browser，必须有必需类型）；未支持的 `acceptance` 类型会被写入阶段拒绝；
  - 当前会话的验收元数据做了一次人工修正：删除 `T-07-AC4` 中不存在的 config 片段引用，把 T-14 追加的命令类型改为 `smoke`，清理已冻结的 acceptance repair 并安排重新审查。
- **判断**：这些不是业务需求错误，是验收证据登记和最终审核脱节。最终门禁拦得对，但校验应该前移到登记阶段；当前项目代码和 19 个任务已完成，应修正元数据后重跑，而不是重开交付。
- **验收**：新增 3 条回归（类属性符号可登记、缺失符号/片段登记即拒绝、非法清单类型被拒）。测试登记总数 730，最近相关回归 77 项通过；当前会话的 T-14 元数据已重新校验，`workflow-checks.json` 解析为合法的 setup/setup/build/unit/smoke/browser/smoke 命令，状态已回到 `review` 等待下一轮审查。

## 2026-12-16 · 最终验收任务收尾：人工上限到 4，T-14 不再反复读全项目

- **现象**：已推进到 16 / 17，只剩 T-14「完整产品验收」。该任务的 worker 连续读取同一批内容 10 次，没有写入或提交，触发重复读取保护并以 `tool_limit` 结束；T-14 没有草稿和验收登记。此时返工轮次为 9，人工续期 3 / 3 已用完，本地模式又不能带已知问题交付。
- **改法**：每会话人工续期上限从 3 提到 4；产品验收任务的 worker 提示明确：脚手架和前置业务任务已经完成，不要重新读取整个项目复验全部源码，优先核对 `workflow-checks.json`、`README.md`、`scripts/smoke.py`、`scripts/browser_check.py`，已有五类命令时直接登记 `project_command` 并提交；无需改代码时至少更新 README 的验收记录再 `finish`，不要反复 `read_many`。
- **判断**：T-14 是最后一关的验收登记，不是第二次实现。最终审查仍会真实执行五类产品检查，所以不需要 worker 重读所有业务源码；但需要把“读循环”作为明确禁止项写进提示，不能只靠模型自觉。
- **验收**：新增最终验收提示回归（必须出现“不要重新读取整个项目”和项目命令文件提示）；测试登记总数 727，最近相关回归 74 项通过。修复后需重启服务，再在当前等待卡片中追加最后 1 次人工续期继续 T-14。

## 2026-12-16 · 人工续期上限提高到 3：保留 T-09 前的 14 个已完成任务

- **现象**：T-09 的契约漏了接入分类管理片段所需的 `app/templates/partials/_fragment.html`。worker 已正确识别并请求授权，但当前会话 2 次人工续期都已用于前面的契约问题；返工轮次到 8 后进入上限，本地成品又不能带已知问题交付，再往下只能重开交付并丢掉已完成的 14 个任务。
- **改法**：把每会话的人工续期上限从 2 提到 3；自动返工 6 轮硬上限不变，普通答复仍不重置上限，只有明确填写新的授权路径并在答复中确认才能追加。界面提示同步改为“每会话最多 3 次”。
- **判断**：这是对真实工作流中连续任务契约边界的必要容错，不等于放开自动返工。人工续期仍要求显式写入路径，所以不会出现无人值守的无限循环；重开交付会丢掉 14 个已完成任务，代价明显更高。
- **验收**：现有返工续期与授权测试继续通过；修复后需重启服务，再在当前 T-09 等待卡片中授权 `app/templates/partials/_fragment.html` 并追加一轮，保留全部已完成任务。

## 2026-12-16 · worker 自己新增的验收条件必须能继续被引用

- **现象**：T-04 的实现 worker 在前一轮成功登记了一个新的执行器验收条件 `T-04-EXEC-0acc44a14b`，工具返回了条件 ID；下一轮它用这个 ID 继续给该条件挂第二条检查，却被判“`checks[5].id` 必须引用本任务或规格已有的验收条件”。之后 42 次动作反复在同一个 ID 上失败，触发 `invalid_acceptance_check`。
- **根因**：`_worker_checks` 只从 `state["criteria"]` 里查已有条件，而 worker 新登记的条件还在这轮任务的草稿 `checks`/`added` 里、尚未并入 `state["criteria"]`。模型使用自己上一轮拿到的 ID 是正确行为，是校验器看不见这份草稿。
- **改法**：校验 worker 提交的检查时，传入该 worker 已登记的检查；把其中新条件的 `criterion` 合入本次条件查找表。同一批里新生成的条件也会立即加入当前查找表。这样新增条件在下一轮或同批后续检查中都能被正确引用。
- **判断**：这不是模型乱造 ID，也不是任务契约问题；不能让 worker 在下一次轮次忘掉自己刚拿到的条件 ID。状态仍在等待“重试当前批次”，不需要再消耗人工追加轮次。
- **验收**：新增 worker 草稿条件回引回归：先新增条件，再在下一轮用该 ID 挂第二条检查，两次都能登记成功。测试登记总数 726，最近相关回归 73 项通过。修复后需重启服务并点“重试当前批次”。

## 2026-12-16 · 本地成品实现任务不代写测试：写入范围指引与误判文案修正

- **现象**：T-03 已完成，进度 7/17。接着 T-04「支出记录增删与撤销接口」的 worker 在实现 `app/expenses.py` 时，连续尝试新增 `tests/test_expenses.py`；但 T-04 的契约只允许写 `app/expenses.py`，测试由 T-11「后端单元与接口测试」负责。两次写入被拒后触发 `scope_dead_end`，随后又到第 7 轮上限。
- **改法**：worker 提示增加“先看写入范围”的约束：如果本任务的允许范围不包含 `tests/`（或测试路径被 forbidden），明确告诉它测试文件由测试任务负责、不要新建或修改 `tests/` 下的文件，行为验证使用允许范围内的检查或已有项目命令；允许测试的任务仍能正常写测试，不受一刀切限制。`scope_dead_end` 的提示也改为如实描述“连续尝试写允许范围外的文件”，不再声称“任务目标与允许文件互斥”。
- **判断**：T-04 的契约没有冲突，缺的是任务分工边界。T-11 才是测试任务；把测试授权给 T-04 会让同一批用例出现两个归属，还会无谓消耗本会话最后一次人工追加机会。不应修改需求或把测试混入实现任务。
- **验收**：新增 3 条回归（无测试范围的实现任务收到禁写提示、允许测试范围的任务不被误限、`scope_dead_end` 文案不再误称契约互斥）。测试登记总数 725，最近相关回归 72 项通过。修复后需重启服务，再在等待卡片中用最后一次人工追加继续当前 T-04。

## 2026-12-16 · 本地成品测试证据口径修正：pytest 不再冒充 unittest

- **现象**：T-03 生成了 pytest 风格的 `tests/test_categories.py`（顶层测试函数 + fixture），随后反复尝试把这些函数登记为 `unit_test` 验收证据。`unit_test` 只接受 unittest 的 `test_file.Class.method` 形式，pytest 顶层函数无法通过；模型在工具额度内连续 42 次被同一校验拒绝，最终以 `invalid_acceptance_check` 阻断，交付停在 6/17。
- **改法**：本地成品模式的 worker 提示改为明确口径：脚手架测试使用 pytest，行为验收用 `project_command`，`path` 填 `workflow-checks.json`、`expected` 填 `unit`（或相应命令 ID）；不要把 pytest 顶层函数登记为 `unit_test`，只有写成 `unittest.TestCase` 类时才用 `unit_test`。检查校验器遇到本地模式下的非法 `unit_test` 时，也在错误信息中提示改用项目命令。
- **判断**：不把本地成品测试强行改成 unittest，也不放弃 pytest；产品级 `unit` 命令本来就会执行 pytest 套件，因此逐项证据应引用项目命令，而不是伪造 unittest 方法 ID。需求和设计规格不需要修改，也不要求重跑需求讨论。
- **验收**：新增两条回归：本地 worker 提示必须出现 `project_command` / `workflow-checks.json` 且不得要求用 `unit_test` 登记 pytest；非法 pytest `unit_test` 的错误必须指向 `project_command`。测试登记总数 722，最近相关回归 64 项通过。修复后需重启服务并点击“重试当前批次”。

## 2026-12-16 · 本地 Web 成品模式：从空工作区到可下载发布包

- **现象**：原有“演示原型”能产出可运行的代码和演示工程，但最终交付物仍是一份会话和一批文件，不是用户能双击启动、独立安装依赖、带数据持久化和验收证据的本机产品。用户需要的是“本机 Web 成品”，不是演示片段。
- **改法**：新增独立的本地成品交付模式，不复用原型的“一键生成”路径：
  - 交付配置固定为 Python 3.10+、FastAPI、Jinja2、HTMX（本地文件）、SQLite、SQLAlchemy、Alembic；需求、设计、任务和最终文件必须走完整流程，不能直接粘贴规格跳过门禁。新建本地任务必须绑定空目录；签收前不向该目录写文件。
  - `local_product/` 提供固定交付配置、可物化脚手架、启动器、依赖清单、迁移、测试和验收清单；脚手架包含 `start.bat`、`launcher.py`、本地 HTMX、SQLAlchemy 模型与 Alembic 初始迁移，以及 setup / build / unit / smoke / browser 五类检查。
  - 需求阶段快照固定交付配置，设计阶段不能用模板骨架替代模型生成；交付阶段在会话工作区物化脚手架、保护启动器和依赖清单、强制最终完整产品验收，且本地成品不能使用“带已知问题交付”替代完成验收。
  - 签收后生成发布 ZIP；下载前先解压到干净目录执行启动器自检，失败返回 409，不把未自检的文件当作发布包；ZIP 排除 `.venv`、数据库、日志、密钥、运行数据和缓存。
  - 前端增加交付目标选择、本地成品提示、受控的发布包下载入口；原有原型、讨论、方案、评价、复盘和模板路径保持默认不变。
- **四个判断**：①“本地成品”与“演示原型”是两种交付契约，不能用同一套写回和打包语义硬混；②用户目录的“空”是前置条件，不是可选的清理动作，所以签收前只在会话工作区操作；③“能启动”不能只靠文字结论，必须由平台检查清单里的五类命令给出证据；④发布包下载前做干净目录自检，宁可多花一次启动时间，也不把损坏的包交出去。
- **边界**：首期只验收 Windows 10/11 本地启动；首次安装依赖需要联网，运行时不访问外部网络；SQLAlchemy metadata 在首次启动时建表，Alembic 初始迁移随包提供，后续迁移仍需按版本显式维护；不承诺生产级运维、备份或合规。
- **验收**：手工构建并检查发布 ZIP；本地服务接口快速验证通过；本地成品配置、交付门禁、命令清单、发布包与防护测试新增为独立测试层。测试注册总数 720；当前环境对临时目录写入受限，完整端到端模型生成、依赖安装和真实浏览器验收未在本机跑完，记录中如实标明，不把“测试注册”说成“全部跑绿”。

## 2026-12-16 · 本地成品兼容性校验修正：否定需求不再被当成外部服务需求

- **现象**：本地成品门禁连续误拦两条合规需求：R-018 写“不引用 CDN”，R-022 写“不请求 CDN、外部 API、短信、支付、地图或云端同步服务”。门禁只做了关键词命中，导致设计要求被误判为“用户要求使用 CDN / 云端同步”，甚至阻止设计规格生成。
- **改法**：把禁止词判断从“出现关键词”改为“判断这次出现是否被明确否定”。补充中文否定动词（不引用、不依赖、不请求等）和较长列举范围，同时以句号/分号/逗号及“但、不过、然而、却”等转折词截断否定作用域；“不允许未登录用户访问”这类真正的鉴权门禁仍保留，不被当成否定句放过。命中结果按需求原文展示，不再把命中的词放在最前面造成误读。
- **判断**：这类“误报”与真正的需求越界必须区分；宁可保留少量保守判断，也不能把“允许登录、允许外部服务”放过。验证过“不引用 CDN / 不请求列举项”放行，也验证过“支持用户登录 / 不允许未登录访问 / 请求 CDN”仍拦截。
- **验收**：兼容性测试补充否定句、列举行、鉴权反例与正向外部服务需求；正式需求、设计规格和交付阶段共用同一判定。

## 2026-12-16 · 追溯门禁的“用户原话”语料补齐

- **现象**：用户在需求会话澄清中实际回答了“固定预设一组常用分类，并允许用户自行新增和删除分类”“不需要确认，但删除后提供撤销入口”“金额以元为单位，支持两位小数，输入时自动校验必须为正数”等。追溯门禁却报这些是“用户从没这样说过（引文不实）”，因为门禁只读取了项目初始想法，没有读取需求会话里的澄清答复；本地成品模式注入的启动约束也被同类误判。
- **改法**：原话语料在初始想法、补充、选项和决策理由之外，纳入该项目所有需求会话的 `answers` 与人工决定里的答复；本地成品模式固定的交付约束作为用户选择该模式时已确认的平台来源参与核对。会话文件损坏或缺失时跳过单个会话，不影响其他语料。
- **判断**：追溯的目标是防止 AI 凭空发明需求、再给自己“原话”，不是拒绝用户后来亲手写过的澄清；需求规格文本本身仍然不能直接并入语料，否则门禁会退化成 AI 自证。
- **验收**：用当前真实项目核对，原 10 条引文问题降为 0；新增测试覆盖会话答复和本地成品约束。该问题属于语料来源缺失，不是用户需求写错。

## 2026-12-16 · 任务契约补齐、人工授权与返工轮次续期

- **现象**：规划出的 T-03 写了“补充分类管理可验证测试”，却只允许写一个业务文件；返工拆出的模型/迁移子任务也被同样的窄范围卡住。Agent 为完成任务反复被契约拒写，返工 6 轮上限被耗尽，人工在答复里写路径也不再有效，当前会话直接卡死。
- **改法**：
  - 新增任务范围一致性补全：从任务的交付物和验收条件里提取明确点名的文件，在任务规划、交付起点、旧会话推进和返工拆分子任务时自动补入允许范围；空范围仍代表不约束，`files_forbidden` 始终优先，被禁止的路径不得补入。
  - 保留返工硬上限，但允许用户凭明确授权路径申请人工续期，每会话最多 2 次；普通答复仍不能重置上限。达到上限后页面提示填写路径，按钮改为“提交授权并追加一轮”。
  - 授权输入只接受路径或受控 glob，不再把“允许修改”“和”这类虚词记成授权；自然语言答复仍须带“允许/批准”等授权语义才会提取路径。
  - 本地成品模式不再提示带已知问题交付，并明确必须修复契约和完成全部验收。
- **判断**：人工续期不能变成无限续期；只有实际改变写入契约的授权才值得再消耗一轮。自动补全只补任务自己承诺交付的文件，不顺带扩大无关权限。
- **验收**：新增范围补全、返工续期和授权解析回归；相关 62 项测试通过。旧会话在下次推进时也能获得范围修正，不必重新分解任务。

## 2026-12-16 · 质量提示文案：把警告从“需要你决策”里分出来

- **现象**：交付卡片把“可执行验收占比 0%”这种质量告警也放在“需要你决策的 N 条”标题下；该数字当时确实为 0（最终完整产品验收尚未执行，当前登记的都是符号/文本检查），但用户会误以为自己必须做一个决定。
- **改法**：标题改为“需要你处理或关注的 N 条”。0% 警告本身仍保留，因为它是真实的当前验收质量信号；最终产品检查由交付阶段补齐后再重新计算。
- **验收**：前端脚本语法检查通过，静态脚本校验保持通过。

## 2026-12 · 「我已有设计规格」可以直接导入本地文件，不用再粘一遍

- **现象**：两条入口里，「先说产品想法」是空文本框从零聊；「我已有设计规格」只有一个粘贴框。规格实际早就写在某个 `design.md` 里，用户得先打开文件、全选、复制、切回来、粘贴——粘漏一段，后面分解出来的任务就少一块，而且没人会回头核对。
- **改法**：规格面板加「从本地文件导入」（`.spec-import` 一行，与原有的「读取工作区设计规格」并排），走前端 `FileReader` 读取、直接灌进文本框，**不要求先绑定工作区**——绑定是「产出写回磁盘」的前提，不是「读入一份规格」的前提，拿绑定去卡导入等于把两件事绑成一件。支持点击选择和把文件拖到面板任意位置。
- **四个判断**：①只收文本格式（`.md/.markdown/.txt/.rst/.adoc/.json/.yaml/.yml`），非文本直接说清「请先另存为 .md」，不猜二进制；②看到 `U+FFFD` 就按 GBK 再读一次——记事本「另存为 ANSI」的中文规格按 UTF-8 读会整片变问号，而这不是"文件里本来有这符号"，是编码不对；③去掉 BOM，否则首行 `# 产品：…` 认不出来，`parse_spec` 直接判格式有误；④导入是**覆盖**，文本框已有内容必须先确认，同时把 `approvedRequirements` 置空——换了规格却留着"已批准"的旧标记，新规格会被当成已评审放行。
- **验收**：`Page.setFileInputFiles` 走 CDP 实测（真文件、非构造的 File 对象）：切模式后按钮可见 → 导入 109 字与源文件逐字一致（`exactMatch: true`）→ 提示变绿「已导入「demo-design.md」· 109 字」；`.pdf` 被拒且原文本未被清空；`dragenter` 高亮、`dragleave` 复原、`drop` 走完整导入；「清空」把提示复位；页面无异常。

## 2026-12 · 缺陷台账：把「整轮核销」拆成「逐条记账 + 逐条证据」

- **现象**：返工范围收窄过（只带一层下游），但结案粒度还在整轮——`state["issues"]` 每轮清空重算，结案条件 = 本轮零问题。于是"5 条里修好 3 条"报不出来，"修 A 弄坏 B"看不出来（停滞检测只认"两轮完全一样"，振荡是"一直在变"），已通过的证据还会因整文件重写全部作废。
- **改法**：新增 `defect_ledger.py`（纯函数投影，零控制流）+ 审查分支一处接线。身份沿用 `_issue_fingerprint` 同口径（两边各写一份，靠测试比对防漂移）；状态只有 `open/closed` 加 `reopened_count`，不造虚假中间态；**每条`closed`必须标结案强度**——有该条对应的通过证据（优先按 `criterion` 匹配，退化按 path）记 `verified`，只是"这轮没再报出"记 `unverified`，汇总分开计数。
- **三个判断**：①关了不等于修好，弱结案必须显式标注，否则台账比不记更误导；②振荡要单独识别（关了又在 3 轮内重开 / 同一文件一轮里一关一开），命中就 `waiting` 交人，因为停滞检测对"一直在变却不收敛"完全失明；③刻意不叫"逐条核销"——定向 patch 与单条复验是前提，而返工现在仍是整文件写入，粒度到了、闭环没到。
- **验收**：`tests/test_defect_ledger.py` 38 条（身份跨轮稳定 / 口径与 `delivery_workflow._issue_fingerprint` 逐字一致 / 关闭与重开 / 有证据 vs 仅未再报 / 混合缺陷分流 / 聚簇 / 三种振荡形状 / 缺键不崩 / JSON 可序列化），其中 6 条走真实 `advance()` 审查分支验证接线与"振荡转人工"；全量 449 条通过。

## 2026-12 · 缺陷台账离线回放：不用 API key 也能看清"逐条"和"整包"的差别

- **现象**：台账做完却验证不了。`SE_WORKFLOW_OFFLINE=1` 走规则兜底，审查永远报 0 问题（`runs/` 里 56 轮历史 `issues` 全空），台账是空表；真跑完整编码流程要等、要烧额度。于是「逐条记账到底比整包核销多出什么」只能靠嘴说。
- **改法**：`scripts/replay_defects.py` —— 用真实 `delivery_workflow.advance()` 与真实台账代码跑构造场景，只替换 `_review`（本轮报什么）与 `_workspace_digest`（磁盘摘要）两处外部输入。两个场景：`converge`（4 条混合缺陷逐轮关掉，含一条「仅本轮未再报出」的弱结案，最后交付）、`oscillate`（同文件一关一开，转人工）。输出逐轮演进 + 最终台账，并自带断言，结论对不上退出码非 0。
- **两个判断**：①回放器只能验证「给定这些缺陷，台账与控制流怎么表现」，不能验证「模型审不审得出来」——后者只能真跑，脚本头部与文档都写明了这条边界；②跑出来的第一个事实是返工额度默认只有 3 轮（`repair_until`），多缺陷项目基本撑不到收敛就被交回人工，`converge` 场景因此显式放宽到 6 轮并在输出里标出——这不是为了让它好看，是因为不说清就等于默认台账能治这个病。
- **验收**：`py -3 scripts/replay_defects.py` 与 `--scene oscillate` 自检通过（收敛：4 条全关、有证据 3 / 弱结案 1、`oscillating=False`、`delivered`；振荡：`churn=1`、`oscillating=True`、`waiting` 并给出裁决提示）；`tests/test_replay_defects.py` 11 条钉住两个场景与场景表口径，已加入 `run_tests.py` 执行层。

## 2026-12 · 交付卡片加缺陷台账表：把「逐条」搬到界面上

- **现象**：台账算出来了、接口也带出来了，但界面上只有"当前轮问题列表"和"逐轮折叠清单"，前者只看这一轮、后者每轮各一张，用户仍然答不出「这 4 条现在各是什么状态、哪条其实没验过」。跟没做台账时看到的信息量一样。
- **改法**：`web/index.html` 加 `defectLedgerMarkup`，插在交付卡片"当前问题"之前。七列：# / 状态 / 严重度 / 位置 / 问题 / 轮次（开轮→关轮，重开另注）/ 结案依据。摘要行是一句话结论（共 N 条 · 未关 X · 已关 Y（其中 Z 条仅有「本轮未再报出」，无证据））。无数据返回空串，老会话不会冒出一个空表框。
- **两个判断**：①**弱结案必须单独成一个视觉档**（橙色「仅未再报出」+ 表下提示），并进"已关"就是把这轮没人提它当成验过了，比不显示更糟；②churn 单独给提示语（"改这处的同时把那处改坏了……该换实现思路或放宽该条"），因为这是唯一能解释"为什么停下交人"的信息，藏进折叠等于让人对着停工干瞪眼。
- **验收**：CDP 注入真实回放台账（`scripts/replay_defects.py` 算出的数据，非手编）渲染真实 `workflowMarkup`：2 张卡 / 7 行 / 2 表 / 无横向溢出（表格 904px ≤ 卡片 906px）/ 弱结案标 1 处 / 未关 2 处 / 两条提示齐全 / 页面零异常；接口侧临时给真实会话补台账后请求 `/api/workflow-session`，确认 `defect_ledger` 透传且 `spec_text`/`review_checkpoint` 等仍被正确排除，测完已还原 `state.json`。`tests/test_web_ledger.py` 8 条钉住静态契约（helper、调用点、插入位置、空态、七列口径），全量 468 条通过。

## 2026-12 · 测试补全 + 交接文档：把「绿着但没跑」的 208 条接回来

- **现象**：`run_tests.py` 的 `LAYERS` 只注册了 19 个模块 468 条，而 `tests/` 下有 36 个文件 676 条。`test_flow2_*` 五个、`test_delivery_interaction`、`test_single_flow`、`test_experts` 等 15 个模块从来没进过默认跑。后果是：报"468 全绿"时，交付流程守卫、上下文预算、证据契约这四类最该盯的用例一条都没跑。
- **改法**：按流水线阶段归层补齐 15 个模块，`--list` 合计从 468 变 676，与实际文件数对齐。新增 `docs/交接文档.md`（启动与坑、代码地图、数据在哪、三种验证层级、未提交改动清单、已知边界、排障表、下一步依赖顺序、协作约定）。
- **一个判断**：交接文档不写"跑 468 条就行"，而是把"注册表漏了就不跑"写成一条长期纪律——以后新增测试文件必须归层，否则同样是绿着但没跑。这也是把它修掉而不是在文档里注明的理由。
- **验收**：`py -3 run_tests.py` 676 条全绿（29s）；逐模块独立跑（36 个文件、同一进程内加载）同样 676 条全绿，两个口径一致。

## 2026-12 · 澄清提问改成选择题（末项「其他（自己写）」）

- **现象**：澄清阶段只有一个空文本框，用户对着「这个APP的目标用户是谁」自己组织语言；写出来的散文对下游没用（`_fields` 认「目标：」这类前缀），缺口等于没填，下一问还得再问一遍。
- **改法**：问题带 `question_options` 一起下发（离线路径按 `classify_idea` 的行业模板给候选，模型路径让主持人返回 `options`/`multi` 并清洗），前端渲染成可点选的胶囊 + 固定末项「其他（自己写）」展开输入框；勾选结果拼进隐藏答复框，走同一条推进链路。
- **四个判断**：①候选只是建议，不勾等于没说过；②必须有"自己写"的出口，候选再全也有不合适的时候；③**只有勾出来的答复才按章节归类**（整句都在候选里才补「目标/功能/验收：」前缀），手写的一句不补——在「目标用户是谁」下面写"排队太久了"，当成目标写进规格就是替他编需求；④答完清空候选，否则下一问沿用上一问的选项，用户点错了还能"通过"。
- **验收**：`tests/test_clarify_choices.py` 19 条；headless 实测交互（单选互斥 / 点「其他」展开并聚焦 / 手写实时同步 / 再点候选收起并清空 / 提交后落库 `field=目标` 且换下一问）；老会话加载时自动回填候选并落盘（revision +1，实测 `目标` + 4 个候选）；全量 619 条通过。

## 2026-12 · 修掉「建任务弹 `'WindowsPath' object has no attribute 'is_relative_to'`」

- **现象**：新建任务时填好工作区路径点确定，页面弹「服务端异常：'WindowsPath' object has no attribute 'is_relative_to'」。
- **原因**：`Path.is_relative_to` 是 Python 3.9 才加的方法，而运行时服务是 `...\Python38\python.exe` 起的（机器上装了多个 Python，`python app.py` 落到哪个取决于 PATH）。两处调用点：`app._register_workspace`（平台目录内 / 与其他任务重叠的判定）、`local_workspace.file_path`（越界校验）。
- **改法**：新增 `local_workspace.within(path, root)`，用 3.6 起就有的 `relative_to` 表达同一语义，三处调用统一换掉。刻意不用 `startswith` 近似——`/a/bc` 会被当成 `/a/b` 的子目录，两个无关任务被判「工作区重叠」。启动横幅改为打印实际解释器与版本，低于 3.10 补一行提示，避免下次再让用户面对一句英文属性名反查原因。
- **验收**：`tests/test_local_workspace.py` 7 条（同目录 / 子目录 / 父目录 / 同前缀兄弟目录 / 盘符大小写 / `../` 越界）；接口烟测四条分支（平台目录内、与已有任务重叠、合法新建、清理），均已清理临时任务与目录；全量 463 条通过。另用 `Python38` 起一份 8124 实例验证原报错已消失、拒绝提示为中文。

## 2026-12 · 两个页面都能补待定点，并把「插一句」这句话的去向说清

- **问题一**：待定点的答复入口只做在规格页（写项目 `entry` 的账本），工作流页的账本在会话 `state` 里——同一个点在一个页面能补、另一个页面只能看着，而两边状态字面上完全一样。
- **改法**：会话侧补 `requirements_workflow.answer_deferred_point` + `POST /api/workflow-point-answer`；校验顺序、状态迁移、写「约束」章节、刷新视图四件事与项目侧一致；返回整份会话视图供前端直接重渲染。只有还在账本里的点给按钮（`history` 里归档的点已被清出账本，给了按钮只会 404）。二次答复照旧拒绝。
- **问题二**：「想对专家说一句再议一轮」其实已经能用——`decision` 阶段选「放宽预算再吵一轮」会把输入框的话记进 `answers`，而 `_context()` 是下一轮提示词的来源。缺的是文案：输入框只叫「分歧记录 / 裁决依据」，用户不知道选「再吵一轮」时它是插话。
- **改法**：标签与占位文字写明这句话在「再吵一轮」时作为下一轮输入。新增测试直接查 `_context()` 的序列化结果里有没有这句话（只验 `answers` 存了不算数）。
- **踩坑**：`_session_lock` 拿编号前 8 位当十六进制取模，必须在 `_session_path` 之后调用，否则把 `invalid literal for int()` 抛给用户。
- **验收**：新增 8 条会话侧测试 + 1 条提示词透传测试，全量 456 通过；接口烟测（缺 id / 坏 id / 二次答复 / 正常补答复）四条分支均符合预期。

## 2026-12 · 一份流程只讲一遍：删掉页头三步条与侧栏「工作流路径」，并修掉两处会跳过用户的缺口

- **问题**：主流程合成 11 站之后，页头还挂着 `1 规格解析 / 2 任务分解 / 3 编排可视化`，侧栏还挂着「工作流路径 3 步」。两份讲的都是 11 站里的后段三站，而页签上本来就有一份。三份进度、两种口径，第一屏就自相矛盾。
- **改法**：两处一起删。页头只留一句完整链路概览，进度交给会话卡里的流程条（唯一跟着 `phase` 变的那一份）；页签保留条数徽标，信息没丢。顺带清掉 `#st1/#st2/#st3` 绑定、`updateCounts` 里的三行 toggle、`.steps`/`.step`/`.side-flow*` 全部 CSS（含 6 处媒体查询覆盖），`title` 改成完整链路。
- **顺带修的两个缺陷**：①**散文作答让后续缺口再没人问**——缺口检测只认 `目标：` 前缀，用户用散文答完，那一项仍判缺失，取 `missing[0]` 又被去重判据清空，直接跳进方案，功能与验收从此没人问；改为按顺序找第一条没问过的。②**口语量词「个」截断产品名**——`我想做个记账小工具` 只吃掉「做」，产品名变成「个记账小工具」，后续模块名全跟着错；量词补上单字 `个|款|套|项`。
- **旧测试被推翻**：`test_missing_acceptance_sends_back` 原断言"散文答一次就进 proposals"，那正是缺陷本身，改用 `prose_state` 把三个缺口逐个问完。
- **验收**：新增 2 条回归测试，全量 447 通过；截图 `.shot-spec.png`（页头与侧栏已无重复进度）。

## 2026-12 · 两条入口合成一条主流程：想法 → 追问 → 讨论/方案/评价 → 选方案 → 需求规格

- **问题**：想法框下并排放着「开始需求分析」和「多专家辩论生成」。一个会追问、出审查过的规格；一个不追问、出规格草稿加 2–3 个方案。两者产物互不相通，界面也没有说明，用户只能猜该点哪个。
- **改法**：只留一个「开始」。澄清 → 多体讨论/建设方案/多方评价（一次辩论）→ 停在「等你选方案」→ 选定后规格定稿 → 走设计规格与编排。
- **两处不肯妥协的地方**：空答复选方案会被拒（空白点一下就把方案定了，是最贵的默认值）；用户答过的验收条件必须搬进规格，否则审查会把同一件事换个问法再问一遍。
- **保留**：旧路径 `start(proposals=False)` 仍在，给无模型环境和既有测试兜底。
- **验收**：`tests/test_single_flow.py` 7 条；全量 445 通过；截图 `docs/screenshots/flow-proposals.png`。

---

## 2026-12 · 待定点给「补一句」：缺数据就去问人，不用重跑整场会

- **问题**：讨论里标成「待定（信息缺口）」的点，含义是"全员都说需要更多信息，问过一轮还是缺"——缺的那件事只有用户知道。可这种点在界面上只有一个黄色徽标，用户点不进去、也没法补，只能重跑整场讨论，而重跑未必能让它变成已了结。
- **改法**：待定卡片上多一个「补一句」，就地展开输入框；答完状态转「缺口已补」（新增 `answered`），答复按 `用户答复（D2 …）` 写进规格的「约束」，统计当场重算，卡片上显示答复原文。
- **四处判断**：①**只允许待定的点补**——已了结的点再补一句，会让人以为结论被改过；②**写进既有「约束」章节，不新开「用户补充说明」**——`spec_parser` 只认既有章节名，新章节等于写进一份没人读的附录，答复进了文档却进不了需求；③**`answered` 不并进 `agreed`**——用户补了信息不等于专家改了观点，并进去会让"全部了结"变成一句谎话；④**统计跟着重算**（`decision_ledger.refresh`）——状态改了而"待定 N 个"不变，界面会自相矛盾。
- **验收**：`apply_decision_answer` 从 request handler 抽成独立函数（否则只能靠起服务器来验），新增 7 条测试；全量 438 条通过。截图 `docs/screenshots/decision-answer.png`、`decision-answered.png`。

## 2026-12 · 想法细化：一句话先勾几组选项，再去开会

- **问题**：用户往往只写一句"我想做个食堂点餐小程序"。这套系统对"没说的部分"有三道处理（草稿不编功能、主持人追问、专家可投"需更多信息"），但**入口处少了一段**：`choice_questions` / `apply_choice_selections` / `/api/confirm-spec-draft` 早就写好了，前端只调 `/api/draft-spec`、拿到 `choice_questions` 之后一个字都没用，所以用户从来没见过这些选项。
- **改法**：新增轻接口 `/api/idea-choices`（纯规则、不调模型、立即返回）；想法框下方点一下列出四组可勾选项（使用者 / 功能 / 平台 / 范围），勾选结果按 `目标：…` `功能：…` `约束：…` 拼进想法文本，随讨论一起提交。
- **三处刻意的判断**：①**选项走独立接口，不挂在 `/api/draft-spec` 上**。后者要等讨论跑完（20–60 秒）才返回选项，用户就成了"先看一群人吵完，再回头补需求"，顺序是反的；②**拼成 `目标/功能/约束` 前缀**，因为 `requirements_workflow._fields()` 认的就是这几个前缀——勾了等于替澄清阶段答了题。实测：只写一句会追问「目标」，勾完只追问「验收」；③**想法一改就作废旧勾选**。把 A 想法的勾选安到 B 上，比不勾更糟，因为界面上看不出来。
- **两处细节**：「暂不确定」一律不进规格（它是给用户的出口，不是需求内容）；单选项也能再点一次取消——只能清空全部的话，选错的人会干脆不再碰它。
- **验收**：新增 7 条测试（key 契约、澄清效果、合并规则），全量 431 条通过。截图 `docs/screenshots/idea-choices.png`。

## 2026-12 · 交锋轮次改成卡片网格：一场会吵了几轮，一屏看得完

- **问题**：每轮交锋（以及互评）都是一条折叠行。轮次一多，页面上就是一列同名的「第 N 轮交锋」，看不出哪轮是空的、哪轮最凶；要看正文得逐条展开，展开两轮就把页面撑长了，结论反而被推到更下面。
- **改法**：轮次与互评摊成卡片网格（`repeat(auto-fit, minmax(226px, 1fr))`），卡上只放四样东西——轮次标题、条数徽标、决策点前三条（带"这轮在这个点上吵了几条"）、打开入口。整轮论据收进弹层，卡与弹层之间靠点击连接。
- **三处刻意的判断**：①**没开成的轮次也留一张卡**（虚线边 + 「未开」+ 原因）。只给真开了的轮次出卡，页面会显示成"本来就只该吵一轮"，而不是"另一轮被拦了"；②**卡上不放正文**。放一段摘要就会有人想看全，放全文就把网格撑成全页长条，卡片也就没必要存在了；③**正文用 `<template>` 挂在卡片自己身上**，不另建一张 JS 轮次表。档案页（工作流页）没有前端侧的轮次数据，只有拼好的 HTML；模板跟着卡片走，两个面板就能共用同一个打开函数，不用一处查表、一处取模板。
- **跳转没有退化**：决策点上的「N 轮 · M 条交锋 ›」和立场变化里的「因 D2-E2」原来是"展开那一行再滚过去"，现在改成"打开那一轮的弹层，并滚到那条论据上高亮"。归因凭据必须指得到原话，否则只剩一个空编号。
- **编号照旧连续**：网格不占折叠行的序号，它后面的「建设方案」等卡片编号不留空位。
- **无障碍与关闭**：卡片是 `div`（里面要放徽标和列表，`button` 装不下块级内容），所以补了 `role="button"` / `tabindex` / Enter 与空格、Esc 关闭、点遮罩关闭，打开时焦点落到关闭键。
- 验证：424 条测试全绿；截图 `docs/screenshots/round-cards.png`（网格）、`round-card-modal.png`（弹层）、`round-cards-workflow.png`（档案页同款）。

---

## 2026-12 · 工作流路径从空态大卡搬进侧栏，并变成可点击的入口

- **问题**：规格页那张「工作流路径」白卡铺满整个空闲区域，讲的三步在页头步骤条和页签上各有一份——同一件事写三遍，最占地方的那份还不可交互。
- **搬法**：挪到侧栏「任务」列表下方，压成 01 / 02 / 03 三行；三行都能点，切到对应页签，并跟着页签高亮。搬过去如果还是只能看，那只是把装饰挪了个位置。
- **瘦身**：去掉「结构化需求 / 可审核任务集 / 依赖图与执行批次」这类产出标签——258px 放不下，留着只会挤掉步骤名。
- **两个只有搬过才知道的布局坑**：①任务列表不自己滚，任务一多就把路径顶出可见区（改 `flex:1 1 auto; min-height:64px; overflow:auto`）；②路径块不写 `flex:none`，侧栏抢空间时它被压缩，副标题被切掉一半，看起来像字体问题，实际是 flex 把盒子缩了。
- **窄屏隐藏**：≤760px 侧栏已挤成一条，页签本身就是这个顺序。
- **顺带删干净**：`#specEmpty` 与整套 `.welcome*` 样式（约 60 行）及 JS 引用。
- **踩坑**：脚本按行删 CSS 时，`.welcome{` 的声明体跨多行，开括号那行被删、声明留在原地成了游离规则；浏览器容错忽略、画面无变化，`node --check` 与 424 条测试全绿，只有看 diff 才发现。删完补了花括号平衡核对（1058/1058）。测试 424 条仍全绿。

## 2026-12 · 专家库独立成全局名单，每位专家可配大模型

- **诉求**：侧栏「专家」只用来添加 / 编辑角色，并给角色配大模型；选参会角色的动作挪到「新建任务」时。
- **必须先改数据住在哪儿**：原来专家的定义挂在项目的 `entry.custom_roles` 上。可「先定请谁」发生在项目创建之前——名单只能挂在项目上，用户就得先建一个空任务、再回去补选人。这不是流程缺失，是数据放错了层。现在拆成 `data/experts.json`（全局库：有哪些人、叫什么、盯什么、用哪个模型）与 `entry.roles`（任务级：只记这次请了谁）。
- **模型按专家走**：`_model_map` 收集每位专家指定的模型，`_client_factory` 给配了模型的角色单独构造 client——挑刺那位走 `deepseek-reasoner`、其余走 `deepseek-chat`。**不回退默认**：静默换模型会让用户以为配的那个生效了，实际跑的是另一个，复盘时对不上账。
- **模型名只认清单**：拼错不会在界面上报错，它会让那位专家发言时收到 400、整场讨论降级成模板，而用户只动了一个下拉。所以非法值一律落到「跟随默认」，并且不写进库存——否则改 `.env` 时旧配置会永远压住新默认。
- **内置专家只能配模型**：职责是代码里的立场（那句话就是发言立场），改了不会进提示词，所以名称与职责在编辑器里直接灰掉并写明原因，而不是让人以为改成功了。
- **老存档不迁移也不丢**：`entry.custom_roles` 作为兜底参与解析（库里没有的 key 用旧定义补），保存 entry 时后端原样保留该字段——前端已不再提交它，整块覆盖会把这批人抹成「查无此人」，而讨论记录里他们的发言还在。
- **界面分工**：侧栏「专家」= 库规模 + 管理入口（`专家库 · 8 位内置 · 1 位自定义 ›`）；「本次会议」行放在需求输入上方，显示这次请了谁、谁配了推理模型，可随时调整。新建任务时先弹选人，取消则任务不创建。
- 实测（真实模型，3 位专家）：15 次调用每位各 4 次，`deepseek-reasoner` 只落在配了它的「技术挑刺」身上。测试 406 → 424 全绿。截图：`docs/screenshots/experts-library-sidebar.png`、`experts-manage.png`、`experts-model-picker.png`、`experts-new-task-pick.png`。

---

## 2026-12 · 界面术语统一：「新建任务」「专家」

- **诉求**：按参考产品的说法，把「新建项目」改成「新建任务」、把「角色」改成「专家」。
- **不做半截改名**：只改这两处会留下「新建任务 → 任务列表里叫项目」「专家弹层里喊参会角色」的混搭。所以界面语言统一：项目 → 任务（新建任务 / 任务名称 / 任务列表 / 删除任务 / 任务文件与对话 / 任务类型模板 / 当前任务…），参会角色 → 参会专家（先定请哪些专家 / 新增专家 / 专家名称 / 每位数家…）。代码标识符、API 路径、`entry.roles`、`roles.py` 一律不动——改的是说法，不是模型。
- **不动的「角色」**：任务分解表里的「角色」（后端/前端/测试的执行角色）、工作流配置的「单角色上限」、编排策略的「角色批量」全部保留。这里的角色是**由谁干活**，不是**请谁评审**，改成「专家」会直接指错对象。
- **改名字最容易踩的坑在解析器**：规格章节名从「项目目标」改成「任务目标」，而 `spec_parser.SECTION_KEYS["goal"]` 只认旧名——用户照新模板写的规格会整块读不出来，表现为「目标缺失、优先级没有依据」，而文档看上去完全正常。已把 `任务目标` 加进别名并**保留 `项目目标`**（历史规格必须继续可解析）；`_append_to_section` 同步支持候选标题，否则老规格会被追加出第二个目标章节。
- 新增回归用例 `test_goal_section_accepts_both_titles`（两套章节名都能解析）。测试 405 → 406 全绿。截图：`docs/screenshots/sidebar-tasks-experts.png`、`experts-picker.png`。

---

## 2026-12 · 角色可以自己加：名字 + 一句职责

- **问题**：上一步只解决了「谁来吵」，可选范围还是目录里那八个。可真实项目总缺一个人——食堂点餐缺「档口阿姨」，实验预约缺「实验室管理员」。只能勾不能加，等于告诉用户「你只能在现成的八个里挑一个近义词」；近义词一多，参会名单就变成「四个都沾点边、但没人在自己的位置上说话」。
- **做法**：弹层加「＋ 新增角色」，填名字和一句职责；自定义角色存 `entry.custom_roles`（定义池）与 `entry.roles`（选中项）分开存——删一个人不该顺手删掉他的定义。卡片带「改职责 / 删除」，虚线与内置卡区分（内置那八个的立场是代码，改不了，别让人以为能点进去编辑）。
- **职责不是备注，它就是立场**：`roles.stance_for(name, duty)` 把用户写的那句话拼成 stance，原样进入独立发言、逐点表态、交锋、重新表态四次提示词。所以职责**必填**：留空的话模型只知道「有个叫店长的人在场」，发言和默认角色没区别，界面上还看不出来，用户只会觉得「加了个角色，一点用都没有」；职责空着时也不编造，只按角色名兜底。
- **脏数据挡在入口**：与内置角色重名的一律丢弃（账本按名字认投票人，两个「测试工程师」会把票算错）；key 不合法也整条丢，不现场补——补出来的 key 每次读取都不同，`roles` 里那个永远对不上，那位角色会「凭空消失」且没有任何报错。前后端各拦一次。
- **顺序不许变**：内置按目录序、自定义按添加序排在后面；`specs(None)` 保持 `DEFAULT_ROLE_KEYS` 的次序，不按目录重排——老存档里「商业分析」一直在第一位，换个顺序，历史回放看起来就像换了个人先说话。
- 实测（真实模型，5 角色）：23 次独立调用，自定义角色「食堂档口阿姨」的发言是「学生几点下课、哪个时间段来取…出餐和排队没法安排」「菜不够时怎么补、剩菜怎么算钱」——职责里的词原样变成了它在会上追问的东西。测试 391 → 405 条全绿。截图：`docs/screenshots/roles-custom-grid.png`、`roles-custom-editor.png`、`roles-custom-card.png`、`roles-sidebar-custom.png`。

---

## 2026-12 · 参会角色由项目决定：开项目先选「谁来吵」

- **问题**：四个讨论角色写死在常量里，散落在讨论层十几处判断中。角色就是视角——同一套系统给「医院随访」和「校园二手交易」开会，该请的人本来不一样；更要紧的是，用户从头到尾没有过「这个项目由谁来看」的决定权。
- **做法**：新增 `roles.py` 角色目录（8 个，每个带立场提示词）；项目把选择存进 `entry.roles`（key 列表），经 `/api/roles` 出清单、经 `/api/draft-spec` 透传到独立发言 / 逐点表态 / 交锋 / 重新表态 / 互评五个阶段。侧栏顺序改为 **角色 → 项目**：选项目和选参会者同等重要。
- **「没有字段」不等于「字段为空」**：老存档没有 `roles` 字段 → 回退默认四角色、不拦；新建项目的 `roles: []` → `/api/draft-spec` 直接 400，把用户送回角色选择。混成一种，要么历史项目全部失效，要么新项目带着四个陌生人开会。
- **默认口径不动**：不改默认四角色（作业一的口径），新增角色是「可加」，不是「替换」。同时把 `requirements_workflow.MAX_VOTERS` 从 4 提到 6——项目能选 6 个角色之后，写死 4 会静默砍掉两票，而「少两票」和「这两票没意见」在账本上长得一模一样。
- **离线模板也得按角色开会**：目录里没有专门模板的角色，用「角色关注点 + 原文能力项」拼一条带依据的观点；并保证离线评价里至少有一条质疑（全票支持等于假共识，收敛环节会输出「一致认为」）。
- 实测（真实模型，2 个角色）：11 次独立调用（4 角色为 19 次），讨论记录发言者确为需求分析师与测试工程师。测试 371 → 391 条全绿。截图：`docs/screenshots/roles-picker.png`、`roles-sidebar.png`。

## 2026-12 · 向上追溯：每条功能需求都得指回一句用户原话，指不回去就不许编排

- **问题**：追溯链原来只有一个方向（需求 → 任务 → 验收 → 证据）。它证明得了「说到的都做到了」，证明不了「说的是他想要的」——AI 自己发明一条需求，再自己给它安排任务，每一格都填得满，覆盖率 100%，而用户从没提过。老师那句「做出了 AI 想要的东西，不是用户想要的」指的就是这个缺口，而且它不是态度问题，是结构问题。
- **做法**：`Requirement` 增加 `quote`（用户原话），规格里写成 `- [P0] 手机号登录｜原话：能用手机号登录就行`；解析器把它拆成独立字段（混进正文的话，正文和原话永远「看起来一样」，门禁永远过）。`traceability.build(..., user_source=...)` 用原话语料核对，新增两条阻断：`trace.no_source`（没有原话 = 模型加的）、`trace.invented_source`（原话在用户原话里找不到 = 引文造假）。没拿到语料只给 `trace.source_unknown` 提醒：那是「没法判断」，不是「判断为错」。
- **语料只取用户亲手输入或亲手勾选的内容**（想法原文、补充、勾过的选项、决策理由）。规格文本不进语料——那是 AI 起草、用户点了「已确认」的稿子。把它当用户原话，门禁就退化成「AI 给自己发合格证」，而这恰好是需要被拦住的那类情况。
- **核对只去标点与空白，不做同义改写**：「能用手机号登录」和「能用手机号登录。」算同一句；「刷脸进店」对「能用手机号登录就行」必须判不过。判据得能被一句话解释清楚，否则每次拦下都要吵一次。
- **只查功能需求**：非功能、约束、验收条件本来就是工程侧补的（做到什么程度），门禁管的是「做不做这个功能」。全查会把每条性能指标都判成「用户没说过」，噪音淹掉信号。
- **实测**：真实存档「点餐小程序」39 条需求里 35 条功能需求，**有原话 0 条**，门禁当场拦下 35 处，`ok=false / blocked=traceability / plan=null`；给其中一条补上 `｜原话：我想做一个点餐小程序` 后立刻放行、计划正常生成。0/35 这个数字本身就是证据——AI 想要的东西是可以数出来的。
- **前端**：规格页结构化需求表新增「你的原话」列（有则显示原话、无则「无出处」），卡头改成「功能需求 N 条，其中 M 条能指回你的原话」。被拦时置顶红条仍逐条点名，文案直接给出修复动作（补一句原话，或者删掉这条需求）。
- **代价**：门禁一开，老存档跑不动了。这是正确的代价——要么用户亲手为需求背书，要么承认这些需求不是他要的。绕过的唯一方式是编辑规格文本补原话，而不是点一个「全部采纳」按钮。
- 测试 **371 条全绿**（+11：7 条出处判据、4 条解析器原话字段）。

---

## 2026-12 · 交锋按轮拆成独立卡片：轮次是主轴，决策点只留入口

- **问题**：上一版把阶段做成了卡片，但交锋记录仍嵌在各自决策点的折叠里——而且折叠里又按轮分了块。结果是「一轮」这个概念只存在于某一个决策点的内部：想知道第 2 轮吵了什么，得把每个点逐个展开、再自己把同轮的拼起来。用户的原话是「每一轮分开展示，类似卡牌放置，然后点进去可以看到」。
- **结构**：`debate_rounds` 里每一轮各占一张卡，紧跟在决策点卡后面——先看「哪些点定了」，再看「没定的怎么吵的」。卡头 = `第 N 轮交锋` + `N 条论据` + `N 个决策点 · N 次改立场`；展开后按决策点分堆（分堆头 = 编号 + 标题 + 条数），每堆下面才是论据。两个面板共用 `roundCardStages()`：同一套轮次在两处长得不一样，比不分轮还乱。
- **正文只放一处**：决策点卡里删掉交锋正文，换成右侧的 `N 轮 · M 条交锋 ›` 按钮，点了展开对应轮次卡并滚过去。同一段论据在一个页面上出现两次，只是把「乱」换了个位置。
- **没开成的轮次也占一张卡**：`第 2 轮 未开` + 原因（「交锋次数用尽」「没有产出新论据」）。不标出来的话，「只吵了一轮」看着像「本来就只该一轮」——省略比说错更容易误导。
- **归因不能断**：立场变化原本写「因 D2-E2」，正文搬走之后这句话就只剩一个空编号。改成可点的 `D2-E2`，点了展开那一轮并把那条论据高亮 1.8 秒。编号是归因凭据，指不到原话就等于没有凭据。
- **数据前提没变**：轮次来自 `add_exchange(..., round_no=)` 落在每条记录上的 `round` 字段，前端不猜。`debate_rounds` 只用来补「哪些轮次存在、哪一轮没开」。
- 测试 **360 条全绿**（后端未改动，跑一遍确认无回归）。前端无 JS 测试框架，卡片化与跳转靠离线渲染核对：讨论面板用真实存档 `projects/0db2bc61…`（第 1 轮 4 条论据 / 第 2 轮未开），工作流面板用真实会话 + 合成交锋（存档里没有跑出过交锋的会话），跳转链路用「点一下再看 `details.open`」断言行内验证，结果为 `jump=opened`、`ref=opened`。
- 截图归档：`docs/screenshots/discussion-rounds.png`、`wf-panel-rounds.png` 重出。

---

## 2026-12 · 会话面板也改成卡片：讨论点与评审点分开，缺票和弃权分开写

- **问题**：需求工作流的会话面板还是一串裸 `<details><summary>`——默认三角标记、无编号、无状态徽章，内部是 `<p>` + `<ul>` 的密排文字。讨论点（D）和评审点（R）混在同一个列表里，只能靠标题前缀区分；退回意见和规格正文各占一个段落，长规格一展开就把整页顶开。
- **结构**：改成「概览条 + 若干卡片」。卡头 = 序号 + 标题 + 条数 + 折叠箭头；卡片分四类：`讨论决策点 · 逐点表决` / `评审判定点 · 规格能不能过` / `规格退回意见` / `需求规格（效果图）`。编号按实际渲染顺序连续，讨论点和评审点不再混在一张卡里。
- **决策点小卡**：`D1 用户目标与功能边界 [已了结] 4 条交锋` 一行给出身份与状态；下面一行票数芯片（谁 · 支持/保留/反对，按等级着色），未了结的再补一行「谁反对、为什么」或「缺票：谁」。交锋记录按轮分块，收进「展开 2 轮 · 4 条交锋」，展开后按钮变「收起」。
- **默认展开什么**：只展开「要你判断的」——还有未了结点的决策组、退回意见、通过后的规格。讨论组进入审查阶段后已归档，默认收起：否则用户得先滚过一整屏旧内容才看到当前要判的事。
- **缺票不能用全局 `s.voters` 算**（实测踩到）：那是**当前阶段**的投票人并集。拿它去看上一阶段归档的点，会把早就投过票的人误报成缺票。改成按同一阶段的点取 `roles` 并集。
- **顺手修一个真 bug**：未了结的摘要原来一律写「有人未表态，缺票不算通过」。可弃权的人明明表了态——照这句话去追问，问的是一个已经答过的人，而真正没投的那票反而没人管。`_point_summary(point, voters=)` 现在分成三种：有人反对（列理由）、缺票（列名字）、弃权（列名字）。这句摘要会原样进 `state["feedback"]`（退回意见），写错的代价是用户照着错的线索去补需求。新增 `PointSummaryTest` 两条盯住它。

---

## 2026-12 · 讨论面板改成卡片：一轮一张卡，过程默认收起

- **问题**：多体讨论面板是九个 `.disc-sec` 顺序堆下来的单列，所有内容同样权重、全部展开。真实存档（点餐小程序）一屏 3200px 还只是一部分：D2 下面的交锋记录把两轮论据首尾相接排成一整块灰底，看不出第 2 轮从哪开始；「互评 / 多方评价 / 第二轮回应」是三段结构完全相同的 `role → 目标 + 一长句` 行，挨在一起分不清是哪一轮。用户的原话是「每一轮讨论都放一起」。
- **数据前提**：论据本身没记轮次——`add_exchange` 只写 `seq`（`D1-E2`），轮次归属只能靠 `debate_rounds` 反推，而两条路径的结构还不一样（想法路径存论据列表，需求工作流存条数）。所以先补数据契约：`add_exchange(..., round_no=)` 把轮次写进记录（0 表示调用方没给，不是「第 0 轮」），`idea_to_spec` 与 `requirements_workflow._run_exchange` 两处调用都传。**轮次是事实，不该由前端猜。**
- **结构**：每个阶段一张 `<details class="dp-card">`，卡头 = 序号 + 标题 + 状态徽章 + 条数 + 折叠箭头；「待你决定」单独置顶（它是唯一卡住流程的东西，不该埋在第三屏之后），卡片头直接用问题原话，内层不再重复一遍标题。顶部加一条概览（角色 / 独立观点 / 决策点 / 已了结 / 待定 / 带分歧 / 已裁决 / 未了结 / 交锋轮 / 论据 / 待你决定），先给数字再给细节。
- **按轮分组**：决策点内的交锋记录按 `round` 分块，每块一个「第 N 轮 · 3 条」标签；论据条目改成两行——首行 `编号 + 谁 → 谁 + 类型`，次行才是内容。旧数据没有 `round` 时不显示轮次标签（单组），不假装分过轮。
- **默认展开什么**（关键取舍）：只展开「要你判断的」——待你决定、决策点、建设方案、收敛结论、你的取舍、未决问题；过程类（独立发言 / 互评 / 多方评价 / 第二轮回应）默认收起，只留条数。理由是它们篇幅最长而结论已体现在决策点和方案里，全摊开等于把字墙原样搬进卡片。已了结的决策点连「为什么没定」也收进「展开保留意见」——它已经定了，保留意见属于过程。
- **折叠状态跨重渲染保留**：改一次取舍会整体重绘，重绘前从 DOM 读回各卡 `open` 状态再套用，否则每次操作都被弹回默认值。
- **「为什么没定」改成一人一行**：原来用全角空格把三四个人的理由拼成一整段，连读时分不清谁说了什么。
- 测试 **358 条全绿**（353 + 5）：`round` 写入、缺省为 0、经 `build_ledger` 透传到报告、`_run_exchange` 落轮次、离线轮不编造论据。
- 截图归档：`docs/screenshots/discussion-cards.png`（默认态）、`discussion-rounds.png`（按轮分组展开）。用真实存档 `projects/0db2bc61…` 的数据灌进 `renderDiscussion` 后无头渲染核对；两轮分组那张是合成数据（真实存档只跑了一轮交锋），只为核对分组排版。

## 2026-12 · 追溯门禁：从「只报不拦」改成「按性质分级拦」

- **问题**：`traceability` 的口径是 fail-visible——报告里标红、事件流留痕，但计划照常冻结。可拦不住的那部分，报告再显眼也只是文档里的一行字：漏做的需求照旧没人认领，而所有统计都显示「已生成」。答辩时能说「我们有追溯矩阵」，却证明不了它拦住过任何东西。
- **分级而不是一律收紧**：`traceability.gate()` 只拦两类——`trace.uncovered`（需求没有任何任务承接＝漏做）、`trace.orphan_ref`（任务引用了规格里不存在的需求号＝出处不实）。判据是「它证明这份计划是错的吗」：这两类证明得了，让四级链从源头断开，后面的验收和证据再齐也只是在给不存在的东西作证。
- **`trace.no_criteria` 留在提醒一级**（关键取舍）：任务缺验收标准会先被 `normalize_task_status` 降级为待确认、不进计划；而 `validate_coverage_gate` 对同一件事给的就是警告。同一种缺陷两个严重级别、严的那个还负责拦流程，是最难向人解释的一种不一致。把「还没验完」也做成阻断，等于用假门禁挡住正常流程。
- **门禁接在两处**：`run()` 与人工重排 `reorchestrate()`。后者才是真正会删断覆盖的入口——`run()` 有规则补洞（`pm_agent` 会为 LLM 未覆盖的需求补规则任务），所以实测样例 16 条需求全部被覆盖；而「人工审核后重排」如果放行，等于把「删掉承接任务」变成一条合法的漏做通道。
- **追溯检查从编排之后提到之前**：等计划冻结完再报断链，等于先造一栋漏了一间房的楼再贴告示。
- **被拦时返回什么**（拦住不等于什么都不给）：`ok=false` + `blocked="traceability"` + 已拆好的 `spec` / `tasks` / `coverage` / 断链清单 + `plan=null`。前端规格页置顶红条列出「缺哪一条需求」，事件流记 `traceability_blocked`。重排被拦时**刻意不清空现役计划**——这次修订是被拒绝的，旧计划仍然有效。
- 测试 **353 条全绿**（343 + 10）：门禁判据 5 条（漏做拦、出处不实拦、缺验收不拦、验收提醒不拦、干净链通过）、`run` 接线 3 条、`reorchestrate` 接线 2 条。
- 真实 HTTP 实测（样例 A，23 条任务）：正常 run → `ok=true`、10 个批次、门禁未触发；删掉 R-015 唯一承接任务后重排 → `ok=false`、`blocked=traceability`、`plan=null`，报文点名「R-015「图片上传需服务端压缩，避免原图直传」没有任何任务承接」；不改任务直接重排 → `ok=true`、version 2。

## 2026-12 · 「再吵一轮」的语义收口与轮次上限死循环

- **问题**：三选一里的第二个选项叫「追加一轮讨论」，但它可以做两件事——**A** 同一批决策点、同一份议程，只是把轮次和交锋预算放宽；**B** 让主持人带着本轮记录重新拆决策点，账本重编号。两者对账本的影响完全不同，名字却一样。用户点之前不知道自己在选什么。
- **定案**：只保留 **A**，并改名为「放宽预算再吵一轮」，选项说明里写清它只治「话没说完被预算掐断」、治不了「点本身拆错了」。理由是讨论阶段的价值在把分歧显性化，不是靠重开议程把分歧磨没；而 B 会让 D1..Dn 重编号，之前所有人的五级表态、人工决定、归档历史、审查引用全部要对号重排，而可追溯性目前还只是软门禁，再叠一层重排只会更虚。
- **修掉一个死循环**（比语义更重要）：`_max_rounds` 封顶在 4，但「再吵一轮」在到顶后仍然可以选——游标走到第 5 轮、`round_plan` 立刻以「轮次用尽」停下、`_rounds_used` 只数带 `exchanges` 的轮次所以永远停在 4，于是同一个提问无限重复，账本一步不动。表现是「按钮一直问你，你一直点，什么都不发生」。
- **三层一起收口**：`discussion.escalation_options()` 在轮次到 `MAX_DEBATE_ROUNDS_CAP` 或调用方没有轮次游标时不再返回该项；`escalation()` 返回 `continue_available` 并给出「当前 x/y 轮，选它放宽到 z 轮」的说明；`apply_escalation(..., max_rounds=)` 在到顶时直接返回 `ok=False`——**只靠前端不渲染按钮等于没修**，直接调接口一样能进来。`start()` 的起始轮次也一并夹到同一个上限，免得「说好最多 4 轮」和实际能跑 5 轮对不上。
- **想法草稿那条路径不再给这个选项**：它一次跑完、没有轮次游标可放宽，之前点它只会收到「需要重新发起一次讨论」——一个点了必然失败的按钮。改为 `allow_continue=False`，导出的 Markdown 也只列真正可选的几种（`render_markdown(..., options=)`），免得文档说三种、界面给两个。
- **改名不能丢旧词**：`ESCALATION_LABEL_ALIASES` 把「追加一轮讨论」映射回 `continue_debate`。认不出来的话，用户照旧记录写下的词会被当成自由文本、悄悄落成默认的「整合」——把「我还想吵」记成「同意带分歧往下走」，比明确拒绝他更糟。到顶的拒绝交给 `apply_escalation` 说清楚。
- 测试 **343 条全绿**（335 + 8）：到顶后选项消失、剩余预算写进 `note`、无游标时不提供、直接调用被拒且不动状态、Markdown 只列可选、旧标签仍解析为 continue。

## 2026-12 · 主线工作流换成决策点账本

- **问题**：`requirements_workflow` 的讨论是「整篇规格行不行」——主持人点名、每人说一段、总结一个 `agreed / open / changes`。表决粒度太粗，永远是平均意见；`open` 一出现就只能交人拍板。而项目里最强的讨论机制（五级表态、多轮交锋、三选一）挂在 `idea_to_spec` 这条辅助路径上，主线根本没 import 它。
- **改法**：`requirements_workflow` 改用 `discussion.py` 的账本。议程产出 D1…Dn（带候选项与 2–4 个角色），每人对每点五级表态，未了结的点开交锋再重新表态，结算由确定性代码算；收不住就停在 `decision` 等人工三选一。一步只推一格游标（一个角色表态 / 一轮交锋 / 一次收尾），保持可中断续跑。
- **讨论协议收进 `discussion.py`**：五级语义（`LEVEL_SPEC`）、三条提示词、四个输出校验（`stances` / `restances` / `exchanges` / `point_for_debate`）只留一份，`idea_to_spec` 改为委托。提示词要求「必须对每个点表态」，校验就得把认不出 level 的条目丢掉——两处分家迟早出现「提示词要求表态、代码把缺票当赞成」。
- **审查不开交锋**（关键取舍）：被审的文档是冻结的，吵赢了也改不了它，只会把「反对」吵成「支持」——那是让门禁被说服通过。审查有异议只有一个出口：退回改规格。实测这一条把审查从 2 轮交锋 + 4 次重新表态（约 10 次调用）压到一次表态（2–4 次调用）。
- **审查口径限定在需求层**：数据表、映射表、状态机、环境变量属于设计规格（施工图），不能因为「实现细节没写」退回。改前审查员拿施工图的标准审效果图，永远退不完。
- **写规格的上下文与讨论时分开**：讨论只给结论摘要；写规格额外带上交锋里谈定的具体口径（数据源、阈值、降级路径、状态流转）。改前规格停在「依据 ISBN 自动带出书名」，而缓存与降级方案在交锋里早就谈定了——「讨论 → 写规格 → 被退回」的死循环，是真实模型实测跑出来的。
- **同一澄清问题不重复问**：提示词里写了「不要重复提问」，但那是请求不是保证，加确定性判据（问题归一后比对已答清单）。
- **视图与账本同源**：`_sync_point` 从账本派生前端要的 `messages / outcome / summary / stance_rows`；摘要先按状态分叉——未了结的点写「谁反对、为什么」，不能写「采纳：判定通过」（那句摘要正是退回意见的输入，写成多数意见等于把分歧抹平）。
- **前端**：每个决策点显示状态徽标与逐点表态（投票人 · 五级 · 候选项 · 理由）；`decision` 阶段出现「请选择处理方式」面板（决策点票数 + 分歧记录框 + 三个按钮），点击拼成 `key：理由` 提交——纯文本答复一律按默认的「带着分歧整合」处理，不能记成裁决。施工图区块只在规格通过后出现（之前一直挂着「读取中」）。
- 测试 **335 条全绿**（321 + 14），`run_tests.py` 的讨论层加入 `test_requirements_ledger`。真实模型实测（校园二手教材平台）：6 个决策点 5 个了结、1 个带分歧整合；审查两次退回，规格从抽象要求变成 4600 字含阈值/窗口/状态流转的可验收文本，第 3 轮通过。截图 `docs/screenshots/req-ledger-{decision,review}.png`。

## 2026-12 · 设计规格（施工图）与第二道评审门

- **问题**：老师给的链是「想法 → 讨论 → 需求规格（效果图）→ 评审 → 设计规格（施工图）→ 编排器」。我们只有一份文件，两个名字都占着：`_approved_spec` 查完「审查通过且内容未改」，就把这份**需求文档**原样交给编排器。效果图直接当施工图用，PM Agent 只能自己猜模块边界、接口、数据结构——猜错就返工，而且返工原因在报告里看不见。
- **新增 `design_spec.py`**：生成侧先得到结构化 dict，再由 `render()` 渲染成固定格式的 Markdown；解析侧面对的是自己写出来的格式，而不是模型随手写的排版。五个必备部分：运行形态 / 模块划分（承接需求、职责、依赖、接口、数据）/ 数据模型 / 任务级验收映射 / 非功能实现。
- **可施工性评审（四条确定性判据，不看模型自称完备）**：
  - `req_no_module` 需求模块没人承接（漏做）、`scope_creep` 设计里冒出需求外的模块（多做）→ **阻断**；
  - `module_no_interface` 模块没有对外接口（任务拆不出边界）、`acceptance_missing` 没有验收映射（无法判定完成）→ **阻断**；
  - `stack_undecided` / `runtime_undecided` / `interface_draft` / `no_data_model` / `no_nfr` → **警告**。技术栈本来由编排与执行阶段收敛，把它们做成阻断等于用假门禁挡住正常流程。
  - 「接口只写了『待补』」按没有接口处理：剥掉待补/草案字样后什么都不剩，就是空壳；但「`GET /api/x`（草案）入参：待补」算有接口，只是待细化。
- **第二道门 `_approved_design`**：查三件事——有没有生成、`phase` 是否 `approved`、**需求规格内容指纹**是否一致。需求改一个字，旧施工图就是另一栋楼，必须重做。走作业1→作业2 衔接（带 `requirements_id`）时强制；直接贴规格的独立路径不受影响（那是用户自带施工图）。
- **施工图真的进任务分解**：`Pipeline.run(..., design=...)` → `PMAgent.decompose(spec, design=...)`，提示词里带模块接口、数据模型、验收映射，`meta["design_spec"]` 留痕。只加一道门却没人读那份文件，等于又造一份摆设。
- **接口**：`POST /api/design-spec`（生成，模型不可用自动退回骨架并回传 `fallback` 原因）、`POST /api/design-approve`（阻断未清直接 400）、`GET /api/design-spec?id=`（读状态）。
- **前端**：需求规格审查通过后出现「设计规格（施工图）」区块——状态徽标（有阻断项 / 待评审 / 评审通过）、阻断与提醒清单、承接覆盖率、「查看施工图」预览；阻断未清时「评审通过」按钮禁用；「送入编排」前再拦一次并给出具体原因。同时把原先把需求文档标成「设计规格」的地方改为「需求规格（效果图）」。
- **同批修掉一个静默丢需求的 bug**（`spec_parser._section_of`）：子串匹配太宽，「需求规格 · X」让整篇以 modules 开头、「## 产品」变成模块 M01；模块名含章节词（如「信用约束」含「约束」）时整块需求消失。改为精确匹配优先：一级标题只在精确命中时当章节，模块章节内更深标题一律按模块处理，模糊匹配退到最后。**这条比新门禁严重**——它让需求规格自己就漏模块，而所有统计都发现不了。
- 验收：`tests/test_design_spec.py` 28 条（解析回环、四类阻断、警告不阻断、模型输出校验、失败降级、门禁拒绝、指纹失效）；全量 **321 条**通过。真实模型实测（点餐小程序 4 模块需求规格）：生成 4 个设计模块、4 条验收映射、覆盖率 1.0、无阻断无警告，评审通过后落盘 `approved`。截图见 `docs/screenshots/design-spec-approved.png` / `-blocked.png`。

---

## 2026-12 · 吵完之后的人工三选一

- **问题**：多轮用尽仍有未了结的点时，流程只剩两条路——把 `open` 当 `agreed` 写进方案（假收敛），或者原地卡住（白跑）。两条都在隐瞒分歧：前者让账本「全部了结」，后者让用户面对一个没有出口的报告。
- **新增 `escalation()` / `apply_escalation()`**（`discussion.py`）：把「接下来怎么办」变成一次显式选择，而不是程序替人决定是否接受分歧。
  - 三个选项：`merge_with_dissent`（带着分歧整合，默认）/ `continue_debate`（追加一轮）/ `facilitator_rules`（授权主持人裁决）。
  - 落成两个**新状态** `dissent` / `ruled`，与 `agreed` 分开计数：它们能往下走，但都不是「达成一致」。并进 `agreed` 就等于在账本上抹掉异见。
  - **「整合」和「裁决」必须填分歧记录**，空着提交返回 `ok=False`。这不是表单校验，是这条流程唯一不能松的地方——一旦允许空着过，分歧会在导出环节彻底消失，而账本看起来一切正常。
  - `continue_debate` 不改任何状态，只回一个明确指令（追加轮次要重跑模型，不在这个接口里假装做到）。
- **`converged` 收紧**：从「无未了结」改为「无未了结**且**无带分歧放行」，另给 `clean` 表示全票一致。原口径下 `dissent` 会让账本自称收敛，正是这一轮要防的东西。
- **`refresh()` 统一统计路径**：人工改过状态后重算汇总，与初次汇总走同一个 `_summarize`。分开写迟早出现「表格写已了结、标题写未收敛」。同时把 `status_label` 跟着状态重算——踩过一次：状态改成 `dissent` 但文案还留着「未了结」，Markdown 里两句话当场打架。
- **`POST /api/escalate`**：账本状态本来就在前端，服务端只做纯函数变换（收回报表 → 改状态 → 重算 → 回新表与 Markdown），不引入第二份状态。
- **前端**：账本下方出现「待你决定」面板——未了结的点、必填的分歧记录框、三个按钮（默认项高亮）；选完即落盘并重渲染，面板随之消失。行内展示「带着分歧整合 · 用户：<分歧记录>」。修了两处样式串用：全局 `textarea{min-height:190px}` 把面板输入框撑到 250px，全局 `button.primary` 的白字压在浅黄按钮上导致文字看不清。
- 验收：`tests/test_discussion.py` 新增 13 条（空分歧被拒、`dissent` 不计入 `agreed`、`converged` 必须为 false、追加轮次不动状态、文案随状态重算等）；全量 **293 条**通过。真实模型实测（14 次调用）：2 点全部了结，`escalation.needed=false`；面板两态用真实返回结构渲染 + 无头浏览器截图核对，见 `docs/screenshots/dp-escalation-open.png`、`dp-escalation-done.png`。

---

## 2026-12 · 多轮交锋与立场归因

- **问题**：一轮表决能查出「谁反对」，但查不出「为什么反对、有没有被说服」。主持人下一轮只能自己编一段收敛理由，于是「收敛」又变回模型的一句形容词。
- **新增两阶段循环**（`idea_to_spec.py`）：主持人组织**交锋** → 四角色**重新表态**，每轮独立调用、状态留在账本里。
  - 交锋五类：`claim / challenge / respond / question / answer`，每条带 `D1-E2` 编号——编号是归因凭据，没有它「我是因为哪句话改的主意」只能写「综合考虑」。
  - 改立场必须填 `because`（引发改变的交锋编号）。空着就判「无依据改立场」，前端直接显示「（未指明依据）」。
- **停止条件写死四条**（`round_plan`）：无未了结的点 / 轮次用尽 / 都已问过 / 没有反对或信息缺口可吵。**三种停止原因分别报**——把「问够了」说成「没分歧」，会让人以为这点已经一致。
- **信息缺口的点也进第一轮交锋**：`answer` 正是填缺口的手段（A 问「校园有没有支付资质」，B 答「走线下现金结算，无需资质」）。问过仍是全员缺信息，才由 `settle` 转 `deferred`。这条踩过一次：最初把缺口点直接排除在交锋外，结果它们永远转不了待定，报告里一堆「未了结」看着像分歧。
- **流程描述改为按调用记录生成**（`_flow_text`）：写死字符串的话，跑没跑交锋都长一样，前端那条「流程」就成了装饰。
- **前端**：逐点展示交锋记录（编号 / 类型 / 谁对谁）与「立场变化：商业分析 需更多信息 → 有保留支持（因 D2-E2）」；统计行增加「交锋 N 轮 · 论据 M 条 · 立场变化 K 次」与未开轮次的原因。
- 验收：`tests/test_discussion.py` 56 条、`tests/test_idea_to_spec.py` 增加流程描述用例；全量 **280 条**通过。真实模型实测（19 次调用）：`D2 交换模式定位` 产出 4 条交锋，商业分析因 `D2-E2` 由「需更多信息」改为「有保留支持」，第 2 轮因交锋用尽未开并报「需人工裁决」。

---

## 2026-12 · 决策点账本（多体讨论从「收集意见」改成「结算分歧」）

- **问题**：原讨论是一轮独立发言 + 一轮互评，表态只有「支持/反驳/补充」，且表态的对象是**角色**而不是**议题**。结果是无论吵成什么样，最后都由主持人写一段「已达成共识」——分歧被记录，但不影响任何判定。互评只能说明「我不同意技术挑刺」，说不清「哪一条还没定」。
- **新增 `discussion.py`**（纯标准库、不调模型）：决策点账本 + 五级表态 + 确定性闭合。
  - **决策点化**：讨论对象从整篇文档改为 `D1…Dn`。整篇文档没法被表决——「这份规格行不行」永远有人既同意一部分又反对另一部分，最后只能输出平均意见。
  - **五级表态**：支持 / 有保留支持 / 弃权 / 需更多信息 / 反对。关键在第四级：**把「信息不足」从「有分歧」里拆出来**。分歧要吵，缺口要去问；混在一起算票，「四个人都不确定」会被判成「四个人不同意」。
  - **闭合由确定性代码算**（`point_agreed` / `settle`），不看模型怎么说自己收敛了：`no_objection`（无人反对且无人需信息）、`unanimous`（全员支持或有保留）、`facilitator_rules`（交锋用尽交裁决）。第一道门是**缺票不算通过**——少了它，没人反对（包括没人说话）点就自己一致了。
  - **缺口转待定**：交锋用尽仍全员「需更多信息」的点记 `deferred`，进方案的「待确认问题」，不再空转轮次。
  - **议题膨胀封顶**：只允许首轮补点，每轮最多 2 个，账本总数 12。
- **接入 `idea_to_spec.draft_from_idea_llm`**：新增「议程 ×1 + 逐点表决 ×4」两阶段，插在独立发言与互评之间（8 次调用 → 14 次）。账本摘要一并交给主持人：已了结的按结论写，待定的如实写分歧。表决环节失败**不阻断**主流程，只置 `ledger_error` 并照常走完——让流程因为多一步而更容易失败，是改造最容易犯的错。
- 验收：`tests/test_discussion.py` 34 条；全量 255 条通过。真实模型实测（校园二手教材，14 次调用）：`D1 冷启动范围` 支持 3 + 有保留 1 → 已了结；`D2 商业模式定位` 有保留 2 + **需更多信息 2** → 未了结。若按旧的二元表态，这两票「需更多信息」会被算成不反对，D2 就会假通过。
- **前端展示（同批补齐）**：讨论页新增「决策点表决」区块——每点显示编号、标题、状态徽章（已了结 / 待定 / 未了结）、五级表态分布 chip、未表态名单（缺票不算通过）、以及反对与存疑的具体理由；区块头给出「共 N 点 · 已了结 · 待定 · 未了结」与当前闭合规则说明。低点数（< 3）时把「可能有分歧被合并掩盖」的提示一并显示。账本生成失败只降级为一条红标「未生成账本」并附原因，不阻断讨论。讨论导出（Markdown）会把账本矩阵一起写入。

---

## 2026-12 · 需求追溯矩阵（需求 → 任务 → 验收 → 证据）

- **新增 `traceability.py`**：把四级链算成可判定报告。既有 `check_coverage` / `validate_coverage_gate` 只到「需求 ↔ 任务」，任务有没有验收标准、验收标准有没有通过证据是另一条链；`delivery_workflow` 生成的规格级验收（`SPEC-AC*`）`source_refs` 恒为 `[]`，查不到支撑需求。本模块补上这两跳。
- **判据（fail-visible，口径与覆盖门禁一致）**：需求无人承接 / 有任务但无验收标准 / 任务引用了不存在的需求编号 → 阻断；仅由待确认任务支撑 / 验收条件无通过证据 / 整体验收条件无人认领 / 认领任务无需求出处 → 提醒。
- **规格级验收反查**：`AC-n` 按 2-gram 关键词认领到任务，再由任务反查 `req_id`，补齐「整体验收 → 任务 → 需求」这一跳（原实现用整段中文比对，前后缀差异会漏判）。
- **接入**：`pipeline.run` 返回 `traceability` 并落盘 `artifacts/traceability.json`；`export_all` 增加 `traceability_md`；`GET /api/run?id=` 附带追溯报告与矩阵文档。
- 验收：`tests/test_traceability.py` 12 条；全量 221 条通过。实测案例 A（16 需求 / 39 任务 / 114 验收条件 / 3 整体验收）全链可反查；人为删掉一条需求的唯一承接任务后，准确报出 `trace.uncovered`、`trace.no_criteria`、`trace.orphan_ref`。

---

## 2026-11 · 真实执行（从规划落地到代码）

- **执行引擎 `executor.py`**：按编排批次逐任务调用模型生成代码文件，落盘 `projects/<id>/build/`；任务类型决定产出目录（frontend → `sections/*.html`、backend → `scripts/*.js`、test → `tests/*.md`、contract/其他 → `docs/*.md`），每任务写自己的文件，互不覆盖。web/小程序形态收尾用纯代码拼装 `index.html`（内联各任务片段 + 引入脚本），python 形态生成 `main.py` 统一调度 `src/` 模块；同时写 `manifest.json` 记录本次执行清单。
- **失败与续跑**：单任务失败自动重试一次（事件流留痕），仍失败标红并阻塞下游（复用演练的失败传导语义）；`done_task_ids` 续跑、`max_tasks` 单次上限（超出标记「延后」不算失败）。路径白名单校验拒绝越界写盘。
- **接口**：`POST /api/execute`（真实执行）、`GET /api/build-file`（托管产物，可直接浏览器预览生成的项目，越界 400）。
- **界面**：编排页 hero 加「⚙ 真实执行」；「运行与复盘」页新增产物面板——形态/模式/文件数/失败数/延后数 + 逐个文件「查看」、入口文件「▶ 打开应用」。
- **演示开关**：`SE_WORKFLOW_RULE_EXECUTE=1` 走确定性模板（离线秒出），`start-demo.bat` 已默认开启并更新说明文案（多体讨论后入口约 1 分钟）。
- 验收：`tests/test_executor.py` 19 条（形态检测、路径安全、离线执行、重试、失败传导、续跑、延后、组装）；实测 2 个前端任务 31 秒产出可交互表单页。



---

## 2026-11 · 多体讨论三阶段（逐角色独立调用）

- **真多体讨论**：第一轮从"一次调用让模型同时扮演四角色"重构为三阶段——R1a 四角色各自独立调用发言（互相不可见，各带角色立场提示）→ R1b 每角色看到他人观点后独立互评（支持/反驳/补充；禁自评、非法立场/目标一律丢弃；互评不足 2 条视为无真实交锋判失败）→ R2 主持人带完整辩论稿（views+critiques）生成规格与方案，评价必须引用互评内容。加上原有第三轮 rebuttals+共识收敛，共 4 轮、9 次独立模型调用，逐次计时入 trace。前端新增"第一轮互评"区块（含导出 Markdown），离线模板路径同构（互评由评价结论推导，`independent_calls=0` 不虚报调用量）。测试：`tests/test_idea_to_spec.py` 扩至 10 条。

## 2026-11 · 对齐批次（借鉴对齐组做法，收尾三项）

- **计划不可变版本快照**：首版计划冻结为 v1（带配置指纹），人工重排/动态重排自动生成 v2/v3 并携带 `supersedes`（指向被取代版本）；旧版本数据不被原地修改，事件流记 `plan.version`，前端 hero 显示版本徽标、差异列表标注"旧版本已冻结不可变"。测试：`tests/test_versioning.py`（5 条，含冻结与指纹漂移检出）。
- **换需求泛化回归**：① 同一引擎喂三份不同领域规格，任务文本互不混入独有领域词；② 改动一条需求（9 张图→3 张图），引用未改动需求的任务逐字不变、变化只落在受影响任务。测试：`tests/test_generalization.py`（6 条）。回答"你怎么证明换产品也能用"。
- `docs/CHANGELOG.md`（本文件）：增量交付清单补齐。

## 2026-11 · 可视化打磨批次

- `62bc127` 依赖图填满容器并居中（修掉"卡片堆左侧、右侧大片空白"）、间距收紧、右栏批次 chip 降噪（灰底+左色条）、图例紧凑单行。
- `7467bc1` 编排页降噪：覆盖告警改单行折叠条、hero 一行化 + 导出合并为下拉菜单、删计划态说明行、右栏三卡合一。
- `07067ca` 分组 DAG 卡片默认收起（只显头部统计），点头部展开任务明细。
- `6e11856` 工作流配置折叠为单行摘要条，点开才展开表单。
- `6817c2c` 编排页信息架构 v2：hero 概览 + 左图右列表双栏 + 折叠区 + 任务详情抽屉；修复批次号从 02 起的显示 bug。

## 2026-11 · 借鉴对齐组首批（导出 / 覆盖校验 / 文档纪律）

- `664e335` 计划导出（`export.py` + `/api/export`）：Markdown WBS（任务总览 + 按批次任务卡）与 Mermaid 流程图（批次 subgraph + 类型着色），前端一键下载。
- `664e335` 覆盖分级校验 `validate_coverage_gate`：需求未映射 → Error（fail-visible 置顶告警，不拦演示）；质量隐患 → Warning；事件流记 `anomaly`。新增 `docs/SPEC.md`（四层形式化规格）、`docs/DESIGN-ALIGNMENT.md`（设计↔实现映射）、`docs/CHECKLIST.md`（增量交付清单）。

## 2026-11 · 动态语义修正

- `f70085f` 失败传导为真实阻塞：`simulate` 对失败任务下游产出 `task.block` 而非 done；重排用真实完成集；图上红/琥珀/绿三态 + 运行态条；任务详情"影响面"与"模拟它未完成"；`diff_plans` 区分"已完成不再排期"与"转为阻塞"。

## 2026-11 · M3/M4 可视化升级

- `3ff1aca` / `49d2c5d` / `a0cf32a` 依赖图三种布局（S 型蛇形默认 / 纵向 / 横向）与分组卡片视图（按类型或批次折叠、组间聚合箭头 ×N）。
- `0385214` 依赖图去噪：传递约简、重心排序、非关键边淡化、悬停聚焦、连线全部/仅关键切换。
- `01d8ebd` M4 可定制模板：`templates/*.json` 四类项目模板 + `/api/templates`，模板打底 + 显式覆盖，`stages.converge=false` 真跳过二轮收敛，快照写 run.json。
- `aaade07` M3 三视图：Span 瀑布图、甘特双条（计划 vs 实际）、DAG 热力三模式。

## 2026-10/11 · 基线与讨论流（合并批次）

- `93ea7a6` 可观测框架 M1+M2：run/span/event 存储 + 复盘分析（`observability.py`、`metrics.py`、`events.jsonl`）。
- `68c715f` 动态编排：讨论收敛（二轮回应 + 共识）、评审任务闭环（code→test→review）、失败注入 + 自动重排。
- `701497e` 观测：trace id + 每次 LLM 调用时长指标随项目快照持久化。
- `7608cde`/`df65f0a`/`0dce5ff`/`6e84435` 想法入口全流程：多智能体讨论 → 方案 → 评价 → 确认，LLM 草稿 + 规则兜底离线演示模式。
- `2f917a0`/`2d38703`/`f9a4710`/`ec9f244` 契约冻结声明、端口收敛 SERVER_PORT=8000、DAG 细节修复。
- `2c2ad28` spec-parser 隔离未知章节并补齐需求出处（quote）。
- `23b0c87`/`783fca7` 目录结构调整、分工与文件对照表。
- `299218b`/`75f0b61` 依赖分析增强、PM 任务质量覆盖报告。
- `4b6842b` 初始基线：规格 → 分解 → 编排原型骨架。

---

> 约定：后续每次合入，在对应批次下追加一行（提交号 + 一句话能力 + 验收方式），保持与本文件同步。
