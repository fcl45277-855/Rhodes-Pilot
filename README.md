# Rhodes Pilot｜从清日常到闯黑流树海，一句话调度 MAA

> “基建换班，公招两次，去好友家收信用。刷三次 1-7，再领邮件和任务奖励。别购物，别吃药。”

把 Rhodes Pilot 接到支持 MCP 的 Agent，就可以这样安排《明日方舟》日常。Agent 把要求拆成一份 MAA 队列，先列出要做的事，再按授权执行。跑「沉沦者的黑流树海」时，Agent 会结合攻略、地图连线、行动力和零件选路。第一层可回放已授权的匹配打法，第二层起战斗交给你。

[安装与排错](使用说明.md) · [MAA 任务指南](docs/maa.md) · [Agent 操作手册](AGENTS.md) · [六章黑流攻略](knowledge/integrated/README.md) · [English](README.en.md)

## 先看 Agent 会做什么

在项目根目录用 Python 3.11+ 运行这条命令，可生成上面那句话对应的任务单。无需安装 MAA，也不会启动游戏。

```powershell
python -X utf8 rhodes.py daily --parts startup base recruit friends mail awards --recruit-times 2 --stage 1-7 --count 3 --plan
```

| 想做什么 | Agent 可用的工具 |
| --- | --- |
| 连接 MuMu，确认 MAA 能用 | `connect_maa` 检查 MaaCore、ADB、资源和识别环境 |
| 清日常、刷指定关 | `maa_daily` 自选 9 类事项，可附加限次数代理。默认不刷图、不吃药、不碎石 |
| 找到本机支持的任务，按顺序执行 | `maa_catalog` 查节点，`maa_queue` 编排任务，`maa_operation` 查进度、执行作业和核验结果 |
| 开一把黑流，随时查看选择理由 | `blackflow` 启动探索，`game_actions` 读取候选和攻略，`audit_run` 复盘 |

实机需要 Windows、MuMu、中文游戏客户端和本机 MAA。先看[接入示例](docs/maa.md)，确认资源消耗再开始。

## 先试一把，不用开模拟器

下载后把整个项目解压到可写目录，在有 `rhodes.py` 的文件夹里打开终端。使用 Python 3.11 或更高版本，内置的 SQLite 需要支持 FTS5。双击 `3-library.cmd`，或运行下面的命令打开本机攻略室。

```powershell
python -X utf8 rhodes.py library
```

也可以直接在终端问。比如这把选的是文明开化分队，准备打一结局。

```powershell
python -X utf8 rhodes.py ask "一层离店必须留 20 锭吗？" --squad 文明开化分队 --ending I --floor 1
```

[金乌的攻略](knowledge/sources/BV1xhHu6bEy3_金乌_文明开化运营教学.md)建议带至少 20 锭进二层，给结局道具和黄店留钱。那段讲的是二、四结局连打。

为什么打一结局也会省这笔钱？[文明开化的运营笔记](knowledge/文明开化_分阶段运营_金乌为主.md)按不取钱的玩法做了调整，[助手的商店规则](blackflow/pilot_live/bfpilot/policy_shop.py)在一层买东西时就会检查这个分队的预留额。22 锭买完只剩 10 锭，过不了这条线。换个分队，预留的钱也可能变。

`ask` 会列出本地资料和出处。加 `--prompt` 可以把问题、局面和原文交给正在用的 Agent，请它结合这把的情况回答。想按原词查笔记也可以用 `python -X utf8 rhodes.py consult 生逝 估价`。

![攻略室按分队和资源回答，并列出攻略原文与脚本出处](docs/assets/home.png)

### 看一条实际算出来的路线

```powershell
python -X utf8 rhodes.py plan --file examples/map1.txt --squad 文明开化分队 --operator 塔露拉:2
```

这张四层地图有 8 点行动力。带着精二塔露拉，规划器选了下面这条路。

> 不期而遇 → 未知的诡秘 → 狭路相逢 → 未知的诡秘 → 出层

走完用掉 5 点，剩下 3 点可以在险路尽头换希望。加 `--json` 能看到坐标、每步消耗、备选路线和评分依据。分数用来比较路线，不能预知问号里的掉落。

规划器会看地图连线、已走过的节点和手里的零件。没有可出战的六星时，它会尽量绕开战斗。遇到「先行一步」，还会考虑派谁出去能精二、剩下的人能不能打下一场。只读一张地图时，它看不全背包和队伍。实机规划可以用 `--saved` 补上同一局的存档，或[自己填入阵容和零件](使用说明.md#规划和录制)。

![用一张四层地图比较路线](docs/assets/map.png)

## 从当前画面打开黑流树海

完成[首次配置](使用说明.md#首次配置)后，可以直接告诉 Agent “看看我在哪一页，帮我打开黑流树海，先别开局”。也可以自己运行下面两条命令。

```powershell
python -B -X utf8 rhodes.py ui
python -B -X utf8 rhodes.py navigate
```

第一条只读画面。第二条从当前页面前往主题主页。终端有时停在「常态事务」，底栏只剩图标。助手会用本机 MAA 模板找到「长期探索」，再读「集成战略」卡片。到主题列表后，它会等卡片停稳，核对标题和下方的「进入主题」。

遇到正在进行的战斗、登录验证或可能丢失进度的确认框，助手会等你处理。新活动页可能暂时认不出名称，Agent 仍能看到读出的文字和导航控件。[查看导航说明和适用范围](使用说明.md#从当前画面进入集成战略)

## 把这一局交给模型

实机开局时，`--llm agent` 把选择交给当前对话，`--llm rules` 使用内置规则。续局沿用这局保存的模式。宿主 Agent 没有答复时，助手会等待或暂停。

例如，商店里有足够的钱买两件商品，Agent 也可以先看卖货页、刷新或直接离开。招募页会一起列出能招募或进阶的干员、存券和翻页。选中后还可以改选。助手在每次点击前重读画面，核对目标和花费。画面变了、读不清价格，或者模型没有给出有效编号时，它会停下来。分队、结局、银行权限和战斗交接沿用你为这局设定的条件。

比如二层只剩一点行动力，老妈妈的融雪既能飞到诡秘，也能飞到险路尽头。两条路都加 2 希望。值得比较的是多探一个未知节点、打追猎和保留下层行动力各有什么代价。宿主 Agent 会收到 `exit_comparison` 和对应攻略，候选里不带脚本评分。看日志时，`authority.choice_type` 为 `compare` 表示有多个可执行选项，`verify_only` 表示只能核对当前操作或暂停。

在「路线推演」里填好干员、零件和藏品，点「比较每条路」看每个选择差在哪。再点「复制本局给 Agent」。模型会拿到地图和连线、当前资源、物品效果、路线候选和带出处的攻略。想看看完整输入，直接运行下面的命令。

```powershell
python -X utf8 rhodes.py context --file examples/map1.txt --squad 文明开化分队 --operator 塔露拉:2
```

同一张地图，带了生逝以后，绕路多打一次到底划不划算？[这份实测记录](docs/decisions.md)列出了两条路线的现金、估价和行动力差别。

一局探索沿用一个模型会话。手打完战斗或重启助手后，继续这局还能接上之前的选择。每次走之前，脚本会复查画面，条件变了就停。

用 `python -B -X utf8 rhodes.py audit` 核对会话是否连续，查清模型选了什么、哪些操作被拦住、哪些已有后续画面或资源变化作证。[查看完整 Agent 架构和代码入口](docs/decisions.md#在项目里找每一步)

桌面版初次启动用内置规则。想指定模型，选「连续会话 API」或「本地模型」，填端口，点「刷新列表」选模型，也可以直接填模型 ID。前者需要本机服务支持续接响应，后者由助手保留最近六轮摘要。用 Codex 或 Claude Code 时，在客户端选好模型，留在同一个对话里。命令行和 MCP 开局默认用这种方式。[查看接入方法和局面字段](docs/decisions.md)

## 让 Agent 操作 MuMu

实机版面向 Windows 和中文游戏界面。准备带 Tk 的 64 位 Python、开启 ADB 的 MuMu 和已登录的《明日方舟》。日常和作业需要 [maa-cli](https://github.com/MaaAssistantArknights/maa-cli) 与 MaaCore。首次安装需要联网，默认使用官服。

双击 `1-setup.cmd` 检查环境，也可以让 Agent 按[安装说明](使用说明.md)操作。用 Codex 或 Claude Code 打开解压后的整个文件夹，告诉它你要做什么。

```text
读取本项目 AGENTS.md，通过 Rhodes Pilot 执行。先离线验收，再配置并检查 MuMu，
识别我当前所在的页面，不要打断其他正在运行的任务。
我的任务是【完成今天的基建、公招、信用购物和领奖，不要消耗理智】。
先说明将要做什么，执行后按游戏证据逐项报告，无法核实的单独列出。
```

只想听听它的建议，也可以这样说。

> 「看看我现在的黑流地图。文明开化，一结局，结合已招干员和零件规划这一层。先解释路线，不要移动。」

能运行本地命令的 Agent 可以直接读 `AGENTS.md`。想用 MCP 工具，运行 `python -X utf8 setup_local.py --mcp` 生成配置并测试。由你正在使用的 Agent 理解自然语言，项目不需要额外的模型密钥、个人技能目录或旧对话。

在黑流里，模型用 `game_actions` 看当前能做什么，用 `call_game_action` 操作。比如看完商店下排可以滑回去买上排商品。选购、核对价格和确认分轮进行。[查看工具清单和实机核对方法](使用说明.md#通过-mcp-调用)。

习惯用鼠标操作的话，双击 `2-start.cmd` 打开黑流助手。先做只读检测，确认实例和画面，再开始或接管探索。

## 哪些事可以交给助手

| 任务 | 助手能做什么 | 需要留意 |
| --- | --- | --- |
| 日常和刷图 | 基建换班、公招、访友、信用购物、领奖，按指定次数刷关 | 日常预设不耗理智，但会用无人机、招聘许可和信用。刷图要求关卡可代理，不自动吃药或碎石 |
| 首通、活动和剿灭 | 定位关卡，检查、运行或取消作业，跟进战况并核对结算 | 需要适配关卡和阵容的作业。新活动可能要另外适配 |
| 干员养成 | [扫描和查询干员](docs/onboarding.md)，操作模组页、加工站等 | 先核对职业、库存和本次消耗 |
| 黑流树海 | 从主页导航到肉鸽，按分队和结局选路线、招募、事件、藏品和零件，处理商店和银行 | 各分队的规则详略不同，探索中可以暂停或接管 |
| 战斗回放 | 按关卡版本、实际用到的干员、精英化、技能和箱位匹配打法 | 一层默认开启回放，录制默认关闭。没有匹配打法或看不清时交给玩家 |
| 新的页面操作 | 用 JSON 写明每步操作前后应该看到什么 | 遇到陌生页面就停下。结果没看清的动作，恢复后也不会自动再点一次 |

## 想改策略，从这里开始

攻略问答采用检索增强生成（RAG）。[本地检索器](guide/search.py)能认出「鹿开」指的是机械师开局。它用 SQLite FTS5 和 BM25 找出相关段落，再结合分队、楼层和结局排序。Agent 拿到参考资料后，再根据你提供的局面解释建议。

项目收录了 6 章手册和 456 篇来源笔记。[视频目录](docs/video-library.md)区分有专篇的 359 个视频和只在其他资料里提到的 22 个视频，部分笔记只覆盖了片段。运行时有 17 个分队可选，另有 53 份追加策略。

- [文明开化](knowledge/文明开化_分阶段运营_金乌为主.md) · [抓位表](knowledge/黑流树海_抓位总表.md) · [宏观路线](knowledge/宏观路线规划_全攻略汇总.md) · [来源笔记](knowledge/sources)
- [决策引擎](blackflow/pilot_live/bfpilot/engine.py) · [路线搜索](blackflow/pilot_live/bfpilot/route.py) · [节点定价](blackflow/pilot_live/bfpilot/policy_nodes.py) · [追加策略](blackflow/pilot_live/policy_overlays)
- [Agent 工具与任务分派](agent_server.py) · [统一 CLI](rhodes.py) · [可恢复工作流](harness.py) · [MAA 执行器](maa_agent/runner.py)
- [识别服务](recognition/scripts/arkd.py) · [场景配置](recognition/data/scenes.json) · [桌面会话](blackflow/desktop_app/session.py)

```mermaid
flowchart LR
    U[自然语言任务] --> A[本地 Agent]
    A -->|CLI 或 MCP| H[任务执行框架]
    H --> M[MAA 日常与关卡作业]
    H --> B[黑流决策与路线搜索]
    H --> W[自定义步骤与断点]
    K[攻略库 / 分队规则 / 战斗方案] --> B
    B --> P[局面与候选路线]
    P --> A
    A -->|选择编号和依据| V[复查画面与动作]
    V --> R[页面识别与操作]
    B -->|内置规则| R
    W --> R
    M --> D[MuMu ADB]
    R --> D
    D --> O[画面与结算证据]
    O --> A
```

首次测试请在当前 Python 环境运行 `python -m pip install -r requirements.txt` 安装识别依赖。用 `python -X utf8 check.py` 跑离线测试。Windows 下加 `--ui` 可以连桌面窗口一起测，测试时窗口保持隐藏。

## 发布与隐私

助手通过本机 ADB 截图、识别画面和操作游戏。使用前请自行评估账号风险，遵守游戏与平台规则。本项目由社区开发，与游戏官方无隶属关系。

运行后，本机会留下截图、日志、账号扫描结果和探索存档。分享项目时请[用 Git 导出](使用说明.md#开发与发布)，别把 `.runtime/` 等私人目录一起打包。把资料发给外部 Agent 前也请检查里面有没有个人信息。

代码采用 [AGPL-3.0-only](LICENSE)。项目改编自 [Maa-Agent](https://github.com/TURLEing/Maa-Agent)，使用 MAA、MaaFramework 和本地 arknights-fast 识别模块。游戏衍生数据、模板及社区资料的权利归原权利人所有。公开再分发前请核对[第三方声明](THIRD_PARTY_NOTICES.md)。
