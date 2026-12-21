# 评测适配器（S3 / S4）

把外部题库翻译成流程二能吃的形状：**题库出题、适配器搭台、退出码判分**。

流程二（`delivery_workflow.py`）一行都没改。这是这部分能站住的前提：如果为了接题库去改
流程二，量到的就不是我们的流程了。

## 四个文件

| 文件 | 干什么 | 谁在用 |
|---|---|---|
| `arena.py` | 共用零件：搭台（`copy_tree`）、判一次（`judge` → 流程二的 `_run_external_suite`）、数用例（`outcome`）、记一行（`append_record`）、临时工作区（`workspace`/`release`） | 下面三个都用 |
| `nl2repo.py` | NL2Repo-Bench：`start.md` → `spec_text`，`tests/` → `exam/`；`--check` 验"参考实现过、空工作区挂" | S3 |
| `e2edev.py` | E2EDev：需求 → `spec_text`，`.feature` + step → `features/`；`--check` 验"原项目过、清空页面挂" | S4 |
| `driver.py` | chromedriver 解析：读本机 Chrome 版本 → 复用现成驱动 / 缓存 / 按版本下载 → 塞进 `PATH` | `e2edev.py` |

## 跑之前要有什么

题库数据（`benchmarks/external/`）**随仓库一起走**，约 0.43 MB / 59 个文件，不用另外下载。
缺的只有执行器：

```powershell
py -3 -m pip install --user -r benchmarks/requirements.txt   # pytest / behave / selenium
```

S3 只需要 `pytest`；S4 需要 `behave` + `selenium` + 与本机 Chrome **主版本一致**的 chromedriver。
缺哪样，适配器会直接打印「缺依赖：…」并以退出码 2 结束，**不会**再走一遍判定然后误报「卷子不成立」。

### chromedriver 不用自己装（`driver.py`）

同一个仓库在不同人机器上跑，Chrome 版本一定不一样（我这边 158，别人可能是 15x/14x）。
`benchmarks/adapters/driver.py` 负责把这件事抹平，顺序是：

1. `CHROMEDRIVER_DIR` 或 `PATH` 上已有驱动，且主版本与本机 Chrome 一致 → 直接用；
2. 缓存目录里已经下过匹配的版本 → 直接用，不再联网；
3. 都不匹配 → 从 npmmirror 的 `chrome-for-testing` 镜像（覆盖 113+，老的走
   `binary/chromedriver`，覆盖到 114）下对应版本的 zip，解到缓存，再把目录塞进 `PATH`；
4. 还是不行 → 打印「驱动：拿不到 —— 为什么」，退出码 2。

所以**别人 clone 下来只要能联网一次**，驱动这一关就自动过了；离线机器把驱动放进
`CHROMEDRIVER_DIR` 就行。可调的两个环境变量：

| 变量 | 作用 |
|---|---|
| `SE_DRIVER_CACHE` | 换缓存目录，默认 Windows 是 `%LOCALAPPDATA%\se-benchmark-drivers`，其他系统 `~/.cache/se-benchmark-drivers` |
| `SE_DRIVER_OFFLINE=1` | 禁止自动下载。版本对不上就直接判 2 并说明缺什么，不会偷偷联网 |

`SE_OFFLINE=true` 由适配器自己写进 `features/environment.py`，不用手动设——不设会挂在
`Given the page is loaded` 直到超时（Selenium Manager 联网查驱动版本，被代理挂死）。
现在是「Manager 关掉 + 我们自己按版本取驱动」，两件事互不冲突。

## 和本地成品模式（local-web）不能混着用

`main` 之后多了一条"本地 Web 成品"通道（`local_product/`，`release_profile` + 五类检查
`setup/build/unit/smoke/browser`）。外部卷子在**所有路径上都会跑**，但跑分时**不要开本地成品模式**：

| 冲突 | 现象 | 做法 |
|---|---|---|
| `index.html` 是 Jinja 模板 | 本地成品脚手架 `app/templates/index.html` 首行是 `{% extends "base.html" %}`；E2EDev 卷子用 `file://` 打开 `index.html` 断言静态结构 → **必然 0/6**，还以为是模型写坏了 | 跑分用原型模式 |
| 卷子目录落在 `tests/` | 与「测试不可变」基线重叠，两层写保护 → 模型一条测试都写不了（F-1 死锁）。`delivery_workflow.EXTERNAL_RESERVED` 已直接拒绝 | 目标目录用 `exam/`、`features/` |
| 两套"可交付"判定 | 本地成品要求五类检查全过、签收前不许写用户目录；卷子只看退出码 | 跑分看卷子，验收看五类检查，别互相替 |
| `unit` 检查顺带跑卷子 | 脚手架 `unit` 是 `python -m pytest -q`，在工作区根跑，会把搬进来的 `exam/test_*.py` 一起收集；题没做出来时 `unit` 永远红 | 同上，别同开 |

配置传的口子（`project.json`）：`external_suite` 是工作区内**目标目录**，`external_suite_source`
是卷子来源（仓库相对或绝对），建会话时搬进来、目标已存在不覆盖。卷子只读、拒写、**不适用授权放开**。

## 命令

```powershell
# S3：正反两面自检（0 额度）
py -3 benchmarks/adapters/nl2repo.py --task benchmarks/external/nl2repo/schema --check

# S4：一条需求全部场景（0 额度，开浏览器，约 3 分钟）
py -3 benchmarks/adapters/e2edev.py --project benchmarks/external/e2edev/E2ESD_Bench_07 --requirement 1 --check

# 记一行到记分表（19 列口径见 docs/评测接入清单.md §3）
py -3 benchmarks/adapters/nl2repo.py --task ... --check --record benchmarks/records/score.csv
```

## 退出码

| 码 | `nl2repo.py` | `e2edev.py` |
|---|---|---|
| 0 | 卷子有判别力、题在本地可解 | 原项目全过、清空页面全挂 |
| 1 | 不成立（参考实现没过 / 空工作区被放行） | 不成立（原项目没过 / 清空页面照样过） |
| 2 | 缺 pytest | 缺 chromedriver / behave / selenium |
| 3 | **无法判定**（宿主已装同名包，判负这一面证明不了） | —— |

## `--check` 不能证明什么

它证明的是"卷子有判别力、题在本地可解"，**不证明"我们的流程能做题"**。
后者要真跑模型，属于 S5，会烧额度，两个适配器对非 `--check` 的调用都直接
`parser.error` 拦住，得单独点头。

## 两个实例的现状

| 实例 | 结果 | 说明 |
|---|---|---|
| NL2Repo `schema` | ✅ 参考实现 118/118，空工作区收集 0 条（挂） | 有效实例，可作 S5 的题 |
| NL2Repo `six` | ⚠️ 在本机 user-site 环境里 **无法判定**（退出码 3）；在只装 pytest 的干净 venv 里 ✅ 198/198 对 0 条 | 本机 user-site 装着 `six`（behave 的依赖），空工作区也能 import，198 条全过——**假过**。换 venv/容器即恢复有效 |
| E2EDev `E2ESD_Bench_07` 需求 1 | ✅ 原始实现 6/6，清空页面 0/6 | 该需求 6 个场景都只验界面结构，抽掉 `script.js` 仍然 6/6——所以负控用"清空页面"，不用"抽脚本" |
