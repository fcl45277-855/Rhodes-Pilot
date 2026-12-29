# 黑流助手怎样把一局交给模型

先看一个实际的取舍。四层有 8 点行动力、7 锭和一件估价 13 的生逝。去不期之前，值得绕一格多打一场吗？

在 PowerShell 7 里运行下面的命令就能看到送给模型的资料。它只读样例，不连接 MuMu。

```powershell
python -X utf8 rhodes.py context --file examples/map1.txt --squad 文明开化分队 --ending I --operator 塔露拉:2 --operator 诺威尔 --relic 医者-新典训 --part '[{"name":"生逝","value":13}]'
```

| 样例中的两个选择 | 到出口还剩 | 生逝扣款 | 估价变化 |
| --- | --- | --- | --- |
| 直接去不期，沿途走两处诡秘和一次狭路 | 3 行动力 | 5 锭 | 13 → 28 |
| 先多打一场，再去不期 | 1 行动力 | 6 锭 | 13 → 31 |

表格只算移动，不计战斗和事件中途的收支。多打一次的代价包括来回两点行动力。还要看关卡、血量、护盾、精二主力、能否把余下的行动力换成更急需的希望。这份旧记录没读全屏外地图，首战名称也缺失。可以讨论取舍，照着走之前需要补扫。

## 一局只用一个模型做决定

比如上一层决定攒钱进店，你手打完一场战斗再回来，模型还需要知道当时为什么留钱、现在有几锭、店还去不去得了。助手会把这局选用的模型、会话编号和轮次随探索进度一起保存。手打、暂停、正常退出再打开，继续这局时都沿用原会话。开下一局才换会话，避免把上一局的干员和背包带过来。攻略库可以跨局使用。

每轮都重新读取局面。模型之前说过要买的藏品，只有画面确认到手后才算进背包。同一局的 `session.id` 保持不变，答复用的请求 `id` 每轮都会换，旧答复不能拿来点新页面。用 `python -X utf8 rhodes.py session` 或 `python -X utf8 rhodes.py review` 看 `model_session`，其中 `turns` 只计通过校验的答复。

```mermaid
flowchart TD
    Screen[MuMu 当前画面] --> Perception[识别地图和背包]
    Perception --> State[核对读数和上次动作]
    State --> Goal[本局目标和当前楼层清单]
    State --> Plan[搜索路线和页面候选]
    State --> RAG[按局面查攻略和图鉴]
    Plan --> Review[比较成本、风险和错过的机会]
    Goal --> Model[一个模型选择下一步]
    Review --> Model
    RAG --> Model
    Model --> Gate{画面、价格和权限是否仍然符合}
    Gate -->|通过| Execute[脚本发出动作]
    Execute --> Screen
    Gate -->|不符合| Hold[暂停并说明原因]
    Model -->|STOP| Hold
    State -->|战斗交接| Match{一层已开启回放且实录匹配}
    Match -->|是| Replay[按打法核实技能和箱位]
    Match -->|否| Player[交给玩家]
    Replay -->|无法核实| Player
    Replay -->|核对结算| Screen
    Player -->|只读等待战后结算| Screen
    Execute --> Audit[记录答复与执行结果]
    Hold --> Audit
    State --> Audit
```

### 让玩家打战斗，助手接着跑

用原会话继续单局时，看到 `HANDOVER` 就可以接手编队和战斗。助手只读画面，不点开始。战后留在结算或奖励页，助手会继续这局。想自己选奖励时，请先暂停助手。

宿主 Agent 需要保持在线，反复调用 `game_actions(wait_seconds=30)`。返回 `waiting: false` 仅表示这次没收到决策请求。用 `job_status` 核对原任务还在运行，遇到异常先确认当前画面和最后一步，不能重复发指令。已经绑定原对话、关闭录制、以手动战斗方式恢复单局时，等待玩家不受默认一小时时限影响。这个设置不会延长已发出的模型请求，也不会自动开下一局。

### 在项目里找每一步

| 想查什么 | 从哪里查起 |
| --- | --- |
| 如何启动或接管一局 | [命令行](../rhodes.py)、[MCP](../agent_server.py) 和 [桌面会话](../blackflow/desktop_app/session.py) 共用 [执行循环](../blackflow/pilot_live/bfpilot/engine.py)。同一时间只有一个控制进程可以操作设备。 |
| 画面里有哪些信息 | [画面解析](../blackflow/pilot_live/bfpilot/parse.py) 读节点、连线和资源，[地图快照](../blackflow/pilot_live/bfpilot/map_context.py) 标出没扫到的区域，[背包](../blackflow/pilot_live/bfpilot/inventory_context.py) 区分本次看到的物品和旧记录。 |
| 怎么选下一步 | [楼层目标](../blackflow/pilot_live/bfpilot/mission.py)、[路线候选](../blackflow/pilot_live/bfpilot/route.py)、[知识库检索](../guide/search.py) 和 [上一步实测结果](../blackflow/pilot_live/bfpilot/run_memory.py) 一起进入 [本轮请求](../blackflow/pilot_live/bfpilot/llm_decision.py)。 |
| 模型如何接着上次回答 | [会话存档](../guide/session_state.py) 绑定本局。[决策入口](../guide/decisions.py) 检查请求编号、候选和引用。[动作检查](../blackflow/pilot_live/bfpilot/safety.py) 在执行前再核对条件。 |
| 什么时候需要我打 | [战斗交接](../blackflow/pilot_live/bfpilot/battleflow.py) 检查楼层和开关。[回放匹配](../blackflow/pilot_live/bfpilot/autoreplay.py) 检查关卡版本、实际需要的干员、精英化、技能和开场布局。 |

### 核对这局是否始终由同一个对话决策

运行 `python -B -X utf8 rhodes.py audit` 或调用 MCP 的 `audit_run`。它只读本机记录，运行途中也能查。比如确认分队时模型选了 A1，按钮却在滑动中换了位置，助手可以取消这次操作。复核画面后重新提问会有新轮次，两条记录都会保留。

- `continuous` 检查会话编号、模式、模型设置、轮次和顺序。`issues` 列出不一致处。
- `same_host` 只核对已答复各轮的宿主对话标记。没有足够信息时为 `null`。它无法证明客户端背后始终使用同一模型。
- `rows` 逐轮列出候选、动作和结果。`blocked` 表示执行前被拦下。`sent` 表示命令已发出，`observed` 表示观察到了后续页面，`verified` 还核对了资源差额。`waiting`、`failed` 和 `unconfirmed` 分别列出等待、失败和待核实的轮次。发现待核实的动作，先读画面，再决定是否继续。

### 两个需要等画面确认的决定

**一层要留多少钱。** 比如文明开化走一结局，手上有 19 锭，一件「医者-新典训」卖 8 锭，能直接把在队的六星主力升到精二。模型可以留钱离店，也可以花 8 锭进阶，留 11 锭给下一层。这个选择只在攻略理财模式、一层至多一件藏品、还没在绿店花过钱时出现。买完至少留 10 锭是项目采用的预算，攻略里攒到 20 锭的目标仍会显示。选人页如果没读到预定干员，助手会停下。回到商店看到余额，才能核对这笔支出。

**褐果的技能还有一层充能。** 按下技能后，按钮可能很快又显示就绪。助手会连续查看技能条和充能变化。看不清就暂停，避免多按一次。只有玩家亲眼确认普通「急不可耐」对应实录第 5 步已放出，且战斗还停在原处，才可在原对话用 `python -B -X utf8 rhodes.py resume --confirmed-skill-step 5`。这条命令会操作模拟器。助手还要核对探索编号、暂停画面、开局箱位记录、干员位置、朝向和费用时钟。若普通「急不可耐」第 5 步只有一次点击回执，效果未核实，仍在原暂停点且玩家未接手，可以用 MCP 的 `resume_sent_charge` 或 `rhodes.py resume --skip-sent-charge`。助手会核对格位、朝向、血量和时钟，记录这次未核实的点击，按原时间表执行第 6 步，不补点。其他中断点或玩家已接手的战斗请继续手打。

### 为什么分工这样安排

哪两格相连、移动件够不够用、绕路后还剩几锭，这些都可以直接算。是否值得用最后一件移动零件换一次战斗，要同时考虑队伍、血量、结局和后面有没有店。模型在掌握这些条件后才选下一步。新战利品、居民移动、生命变化都会进入下一轮。

- [本层目标](../blackflow/pilot_live/bfpilot/mission.py)沿用分队攻略、结局道具清单和银行设置。已满足、未满足和还没读到的条件分列。
- [候选比较](../blackflow/pilot_live/bfpilot/route_review.py)把每条路线与第一条对照。多走几个点也可能踩空地、重复进店、少留一件能飞进出口的加工品。界面上的「比较每条路」能逐条看。
- [执行反馈](../blackflow/pilot_live/bfpilot/run_memory.py)只依据后续画面更新。点一下货架只能说明选中了商品。确认购买后再回到商店核对锭数，才能知道钱有没有扣对。若中间进过战斗、换层或界面没读清，资源变化会另外标注。

## 谁做决定

| 使用方式 | 启动后会怎样 |
| --- | --- |
| 连续会话 API | 指定模型 ID，助手通过本机 `/v1/responses` 续接上次答复。需要服务支持保存和续接响应。 |
| 本地模型 | 指定模型 ID，走 `/v1/chat/completions`。助手每次带上最新局面和最近六轮的简要记录，服务端可以不保存会话。 |
| 宿主 Agent | 在 Codex、Claude Code 等客户端选模型，用同一个对话处理后续请求。命令行 `start` 和 MCP `blackflow(start)` 默认用这个方式。 |
| 内置规则 | 桌面版初次打开时默认选中。适合身边没有 Agent 或模型服务的时候，直接按脚本策略执行。 |

### 选好模型，接着上次的决定往下走

桌面版选「连续会话 API」或「本地模型」，填端口，点「刷新列表」再选模型。服务没提供列表时可以手填完整模型 ID。命令行也可以先列出模型，再用样例地图试一次。这两条命令都不会操作模拟器。离线试算独立进行，不写入正在玩的那局。

```powershell
python -X utf8 rhodes.py models --port 11434
python -X utf8 rhodes.py context --file examples/map1.txt --operator 塔露拉:2 --llm responses --model "你的模型ID" --model-port 11434
```

开始实机探索用 `python -u -X utf8 rhodes.py start --settings examples/civilization.json --llm responses --model "你的模型ID" --model-port 11434`。只支持普通聊天接口时把 `responses` 换成 `local`。暂停后用 `python -u -X utf8 rhodes.py resume`，无需重填模型。配置文件里的对应字段是 `llm_mode`、`llm_model` 和 `llm_port`。MCP 先调 `list_decision_models`，再把这三个参数交给 `blackflow` 的 `start`。**开始和恢复都会操作模拟器。**

连续会话模式会请求服务保存响应，下一轮带上 `previous_response_id`。本机服务必须支持 `store=true`、自动截断和 JSON 对象输出。服务重启后丢了记录、返回的模型 ID 与指定值不同，或答复未通过校验，助手会停下并保留上次成功的记录。修改下拉框只对新局生效。模型 ID 请用服务实际返回的名字，别名可能被解析成另一个名字。

长局里早期对话可能因上下文限制被截断。对按用量收费的服务，续接也可能产生历史输入费用，详见 [OpenAI 的会话说明](https://developers.openai.com/api/docs/guides/conversation-state)。助手只连接本机回环地址。如果本机服务会把请求转给云端，队伍、地图和攻略也会发过去。模型名一栏不要填密钥。

### 给 Agent 的请求和答复

选「宿主 Agent」，或让 Agent 在后台运行 `python -u -X utf8 rhodes.py start --llm agent --settings examples/civilization.json`。桌面版已经在跑时，直接读取请求。助手不能替客户端切换或核验模型。能拿到 `CODEX_THREAD_ID` 时，助手会核对答复是否来自原对话。客户端没有提供对话编号时，请自行留在同一个对话里。

1. 在游戏外试一轮，给上面的样例命令加 `--llm agent`，保持进程运行。新开一个终端执行 `python -X utf8 rhodes.py decision`。也可以用 MCP 工具 `pending_decision`。看到 `waiting=false` 时先看任务日志，可能正在读屏或已经交给玩家。
2. 按 `instructions` 核查 `goals`、`state`、`screen` 和 `map`，比较 `choices`。`evidence` 列出对应攻略原文、文件路径和编号。对照分队与结局，留意旧录像的条件。`preview_only=true` 代表只做推演。
3. 用实际返回的请求编号、候选编号和引用编号答复。下面只是写法，引用号每轮都会变。也可以用 MCP 工具 `answer_decision`。

```powershell
python -X utf8 rhodes.py choose <请求编号> R2 --why "多打一场仍能到出口。先确认有把握守住这关。" --cite 2
```

4. 确认信息不足就选 `STOP`，说明原因。一次答复只授权本次选定的操作。助手复读页面，再检查动作权限和价格。收到答复不代表执行成功。每轮最多等待 5 分钟，超时、暂停、编号不符或页面变化都不会自动改走第一条路线。到战斗交接时交还玩家，已在等待战后结算的助手无需重复启动。

### 把操作交给脚本

每次先看本轮 `tools`、`choices`、`evidence` 和 `feedback`。确认所选事件的效果、招募对象或交易后，脚本会读新画面并核对原请求和执行记录。只有目标、消耗和预期资源相符才能接着确认。招募还会检查选中卡名、等级、进阶、临时标记和希望扣款预览。新出现的费用、选项、数量选择或识别疑点会留给模型。只有一项可选也可能需要判断。

| 目标 | 工具和返回值 |
| --- | --- |
| 快速读取 | `game_actions(wait_seconds=15, focus=true)` 精简事件和招募的旧记录，保留当前选项、攻略和资源。涉及旧地图、技能表或已有藏品效果时，用 `pending_decision` 取同轮原文。地图和零件比较保留完整数据。 |
| 整套开局 | 文明开化分队 6 希望、通用或机械师体系，在选择招募组合时可用一次 `call_game_action` 选择标有「整套开局」的编号和当轮工具。助手自动核对坚不可摧、三张券、机械师 2、卡达 0、诺威尔 2 和最终三人队，再进入探索。遇到有价值的临时招募、目标缺失、价格变动或页面不符时重新决策。原单步选项保留。 |
| 连续找人 | `find_recruits(id, names, why, cite, max_pages=4, direction="forward")` 只翻页。普通招募支持 `direction="back"` 往回找，收藏品增益招募仅支持向后翻新页。传 1 至 8 个准确名字，翻页上限可设为 1 至 6 页。每步核对探索、招募券、希望、留存和翻页结果。看到目标、新的临时或随机卡、读数可疑或无法翻页时停下。 |
| 翻过了目标 | `pages` 按顺序保留扫过的卡，`automatic=true` 表示脚本自动翻过的中间页。`target_passed` 表示在中间页发现了目标。普通招募可用 `next` 的新请求编号和 `direction="back"` 找回。只用当前页的编号选人。 |
| 增益招募 | 选择标明「选定并招募」的选项会消耗本次收藏品增益。脚本复核选中前后的姓名、0 希望标价、希望余额、留存数和增益提示，一致才确认。普通「选干员」只预览。 |
| 已决定给谁增益 | `recruit_free_boost(id, name, why, cite, max_pages=4)` 或命令行 `recruit-free-boost` 从当前增益页翻到唯一指定干员，仅在明确显示 0 希望时提交选人。会消耗这次增益。核对后续回执，`submitted` 只表示已提交。遇到新临时招募、同名卡或不确定的标价，交回当前页。 |
| 选一次 | `call_game_action(id, tool, choice, why, cite, wait_seconds=15, focus=true)` 等待下一个需要选择的页面，事件、招募和购买的相符确认可由助手直接完成。 |
| 执行整单 | `call_game_batch(id, choices, why, cite, reserve=0, focus=true)` 可提交同页、同方向的购买或出售清单，或一件已决定的节点、招募、事件操作。按顺序传本轮编号，购买时传实际预留锭数。先核对整单箱位和现金，买卖后核实回执、价格和剩余商品。遇到新选择、价格变动或超载风险就停下。 |

命令行使用相同的决策接口。以下为独立写法，尖括号和编号均须换成本轮实际值。一次只选一种提交方式。

```powershell
python -B -X utf8 rhodes.py decision --wait 15 --focus
python -B -X utf8 rhodes.py find-recruits <请求编号> 诺威尔 乌啾 --max-pages 4 --why "查找医疗候选" --cite 1 --focus
python -B -X utf8 rhodes.py find-recruits <新请求编号> 凯尔希·思衡托 --direction back --max-pages 3 --why "回看翻过的高星干员" --cite 1 --focus
python -B -X utf8 rhodes.py recruit-free-boost <请求编号> 古米 --max-pages 4 --why "本次增益仅给零希望古米" --cite 1 --focus
python -B -X utf8 rhodes.py choose-batch <请求编号> A2 A4 --reserve 15 --why "买两件并保留下一店预算" --cite 1 --focus
python -B -X utf8 rhodes.py latency --steps 200
```

收到 `next` 时直接检查这份局面。`waiting=false` 表示当前没有新请求。核对 `submitted`、`feedback` 和执行日志，不能按旧编号重发。脚本确认会在日志中注明原选择的步号 `script_from`，不会生成一份新的模型答复。

### 单独给攻略页选模型

攻略问答走普通聊天接口，独立于实机探索。先拿离线地图试一下服务，再启动攻略页。

```powershell
python -X utf8 rhodes.py context --file examples/map1.txt --operator 塔露拉:2 --llm local --model "你的模型名" --model-port 11434
python -X utf8 rhodes.py library --model "你的模型名" --model-port 11434
```

端口默认 11434，主机固定为 `127.0.0.1`。游戏和攻略问答分别启用模型。只开普通 `library` 时，页面显示本地检索结果和规则说明。开启模型后，攻略页会验证引用编号是否存在，无法验证引用内容一定支持结论。回答缺少有效编号时显示本地资料。实机决策不会用这种回退方式代替模型答复。

### 连续运行与复盘

Agent 可以调用 `decision --wait 15` 等待下一轮。答复时加 `--wait 15`，就能在同一条命令里等下一份请求，结果在 `next` 里。两个 MCP 工具对应参数是 `wait_seconds`，最长 30 秒。等不到就查执行日志，别把同一个编号提交两次。

用 `python -X utf8 rhodes.py review` 或 MCP 的 `review_run` 可以读最近一局的反馈。运行时保留最近 10 条决策和 5 条提醒。回顾记录不会启动模拟器，也不会导入战斗操作。

## 怎么读这份局面

| 字段 | 看哪些细节 |
| --- | --- |
| `mission` | 本局结局、阵容、存取款计划和本层机会。先看 `constraints` 和 `priority`，按适用攻略核算实际收益。收益接近时再用 `preferences` 取舍。 |
| `comparison` | 使用完整路线候选的模式会提供这一项。各方案的战斗次数、事件机会、未揭示节点、空地、重复路程、零件消耗和实托邦影响。 |
| `comparison.floor_index` | 按列、行查一个格子有哪些走法，哪些候选会经过它。分支里的 `coverage.later` 按正常出层、追猎和黑潭返回分组，列出后续有机会去的地方。同组的格子可能分属不同路线。 |
| `feedback` | 上几轮的预期、实测、可以归因的变化和待核对项。 |
| `screen` | 本次识别的资源栏、已选节点、商店、招募、奖励或事件选项。 |
| `state.run` | 目标结局、难度、希望、生命、护盾、行动力、锭数、指挥经验、零件箱。`read_now` 是这一帧读到的值，`unknown` 和 `conflicts` 提醒你哪些值缺失或有矛盾。 |
| `state.squad` | 等级、精二、技能、临时和离队状态。派去先行一步的干员暂时不能出战。 |
| `state.parts` | 每件零件的效果、次数、估价、图鉴初始价和上次看见的步数。相同名称也分开记录。当前卖价还要看出售页。 |
| `state.relics`、`state.offers` | 已有藏品与当前待选物分列。比如医者-新典训优先给诺威尔，还得确认她在队且能进阶。`counts` 单列面板总数与记名差额。 |
| `map` | 同一坐标系内的节点和边、角色位置、走过的顺序、店铺访问次数、作战详情、居民、实托邦、独立区域、出口和移动限制。坐标按列、行排列。`map_source=previous` 是同局同层的上次地图，局部页面不能证明其他节点还没变化。 |
| `map.coverage` | `hidden` 是游戏保密的内容。`unread` 是识别失败。`unseen` 是还没核实的节点。屏外战斗缺名字会提示，在进入前还得读清。 |
| `map.forecast` | 隐藏格的结构提示、相对权重、名额竞争与揭示范围。预测不改变实测格子或可执行动作。 |
| `part_context` | 对照库存和当前可选零件，核对一跳范围、余次、被动触发、售出最后一件和新获得的影响。 |
| `choices` | Agent 自主选路只列当前首步。完整路线模式另含每段路径、目的、移动方式、预计得分和剩余行动力。持有生逝时 `growth` 还列出移动前后的现金、方针扣款和估价增加。 |
| `blocking` | 实机移动前必须补读的项目。屏外仍有缺口、拓扑冲突或库存数不一致时，助手会尝试复核，仍读不准就停下。 |

### 三层进紫洞后怎么走

一次实机探索中，进洞前有 4 点行动力。进入「换心联结」后，洞里只有 3 点。助手把三层主图单独保存，在洞里重新核对了 9 格、10 条连线和 7 个有内容的节点。四个问号只记录为「未知的诡秘」。直到走近后，模型才知道其中一个是「失与得」。

这次队里有涂装佩洛。前两步徒步走完两个「失与得」，各得 5 锭。最后一步用报废轮子直达「得偿所愿」，多拿一件藏品。回到主图，助手从画面重新读到 4 点行动力，并沿用原来的黄店访问记录。下一局要重新看洞的类型、零件和连线。

「回滚文明」的交换页面分两步操作。模型用 `game_exchange_preview` 选一格看说明，再对照持有清单、左侧名称和实际效果。三者一致才提供 `game_exchange_give`。翻页或返回会取消上次预览。交换前后藏品总数可能相同，所以还要核对具体换到了什么。

### Agent 自主选路与完整路线候选

使用 `--llm agent` 时由原对话独立规划。工具把整层节点、边、已访记录、居民、实托邦、全部零件和本步可选落点交给 Agent。沿每条可行走法推演至出口，单独比较追猎代价与猜错后的备选方向，只交本轮第一步。移动后按新读数重算。详见[读屏、落点预测和操作耗时](rogue-ui-and-prediction.md)。

下面的路线搜索和分支说明用于返回 `comparison` 和成套路线的模式。

路线搜索受移动规则、步数和搜索宽度限制。查看 `route_search` 可核对每次搜索的完整路线数、被剪掉的后续分支数和首步缺少详情的方案数。模型比较所有通过检查的完整候选，包括首步一样的不同走法。步行段按规划器选择的可行路径计算。未知格、战斗结果和随机掉落都会改变后续选择。

先调 `decision_status` 核对当前服务是否接上了原对话。返回 `matched` 表示绑定一致，`missing_thread` 表示服务没收到会话标识，`different_thread` 才表示标识冲突。使用原对话的终端启动项目客户端时，只继承本次进程的 `CODEX_THREAD_ID`，不要把某一局的值写进配置。在宿主模式下，模型名和推理档位由宿主选择，工具看不到的字段无法核实。

桌面客户端若返回 `missing_thread`，可以在原 Codex 对话的终端调用同一组 MCP 工具。先用 `.runtime/agent/Scripts/python.exe -B -X utf8 scripts/agent_mcp.py status` 验证 `matched`。把最后一个参数换成 `read --wait 15` 查看本轮，再用 `choose <id> <tool> <choice> --why "理由" --cite <编号> --wait 15` 提交。只使用本轮返回的编号。

路线超过 160 条时，模型先用 `game_route_branch` 逐步缩小范围。每组列出共同走法、可能的出层方式和各项收益范围。不同指标的最高值可能来自不同路线。分支没有分歧时直接查看下一步，直到能一次比较候选。极端情况下仍可分批提名。任何 `ballot.final=false` 的选择都不会移动。

超过 12 条时，`via` 按顺序引用 `comparison.segments` 中的路段，`stats` 的字段顺序见 `stats_fields`。最终用 `game_route` 选择完整路线。装载零件后，项目再检查地图、资源和队伍。只有原路线仍可执行、关键状态一致时，才会交给模型复核。模型可选 `game_replan` 重看全部分支。确认前往仍要核对关卡、路径和消耗。任一轮选择 STOP 都会暂停。

宿主 Agent 规划时，一次 `game_actions` 就能取得已核对的地图、行动力、零件和当前资源。地图完整可见且两次识别的版型、位置、节点、徽标、连线一致时，普通事件、商店和未揭开的格子可以只读地图。节点的 `label_verified` 仅表示已核对标签，无法据此知道隐藏内容、商店库存和实际前往费用。战斗名称、居民占领等仍需核实详情。地图有遮挡、实托邦范围不明或信息冲突时，脚本补读后再交给模型。

零件箱打开时同时读取可见的移动件余次。箱内件数、估价和已知记录不一致，或图标读数不完整时，按实际缺项补查。地图上只有零件箱汇总数字，无法凭它推断未读过的清单。

对照当前分队、楼层和结局的攻略，逐一看 `state.parts` 中的每件零件。`comparison.parts` 按名称列出背包序号、实测次数和使用上限，减去路线的 `uses` 就是预计剩余次数。文明开化一结局二层会比较保留和使用普通移动件的方案，按 `carry_targets` 核对三层所需的移动能力。指定保留的零件、全图移动限制和战前检查仍然生效。

关卡名有时要等节点面板打开后才看得清。如果攻略建议跳过，模型会看到原因，可以选前往，也可以关闭面板重新规划。只有选择关闭才会记下这次放弃的关卡。没有能上场的六星、面板费用与计划不符等限制依然生效。内置规则模式仍按打跳表处理。

### 读图、查价和路线复核

一局中连续调用工具时，可用 `scripts/agent_mcp.py stream` 维持原 MCP 连接。第一行会返回绑定状态，之后每行发一个 JSON 对象。先发 `{"action":"read","wait":15}`。提交时用 `action` 为 `choose` 的对象，带上本轮的 `id`、`tool`、`choice`、`why` 和 `cite`。连接只接收原探索的请求。用 `{"action":"close"}` 断开客户端。

先看 `map.coverage` 的位置、节点和连线校验。地图中已经看到的问号仍有不确定性。自主选路用 `map.forecast` 和 `part_context` 区分确定收益和机会。在提供 `comparison.routes` 的模式下可以查看完整路线，`economy.direct` 记录可直接计算的变化，`conditional` 记录要完成事件或打赢才能拿到的收益。出现 `game_route_back` 时可以返回上一级比较，不会消耗行动力。搜索发生剪枝时，结论只适用于已核对的候选。

商店底栏的零件箱可见时，用 `game_open_box` 翻查各页，再看 `state.run.part_price_check`。核对估价、剩余次数和同名零件数量。若一整箱只漏掉一项价签，能按总价补足的数字标为差额推算。卖出前再看实际售卖报价。价格变化或库存对不上时，下一次选路会发起复核。

同一个 `stream` 也可发送 `action` 为 `batch` 或 `find` 的对象。两者都带 `id`、`why`、`cite`。前者加 `choices` 和可选的 `reserve`，后者加 `names` 和可选的 `max_pages`。`read` 和 `choose` 接受 `wait`。四者都支持布尔值 `focus`。

用 `game_latency(steps=200)` 只读汇总当前局最近 1 至 5000 步，逐页查看样本数、中位数和 P95，旧日志缺失值不补零。`read` 包含截屏、等待稳定和识别。`capture_to_request` 从本步读屏计至请求发布，`observed_to_request` 统计读到画面后准备请求的时间。`request_wait` 包含宿主领取请求、判断和送回答复。`answer_to_input` 从助手读到答复计至第一次请求控制器操作，`script_to_input` 是无需模型的步骤从开始到首次输入的时间。它们均以毫秒计。动作耗时 `exec.ms` 可能包含过场，几列有重叠，不能直接相加。可用 `scripts/ui_timings.py` 按页面复查。

同机新版识别服务还会拆分取帧、文字识别、局面提取、控件匹配、页面分类和样本记录。先比较 `poll_sleep` 与 `overlay_rechecks`，判断是否有弹窗或提交提示反复遮挡。再比较 `ocr` 和 `info`，分别定位文字和局面提取耗时。切换版本后旧日志缺少的字段仍然留空。

提交选择时使用 `wait_seconds` 等待下一轮。若收到 `next.waiting=false`，检查 `next.reason`。收到 `player_battle` 时由玩家接管战斗，保持只读观察。收到 `session_returned` 时查询会话和最后一次执行结果。这两个通知只结束当前工具的等待。不要重发上轮选择，也不要把通知当成成功结算。

`recent_recruits` 单列最近五次有完整起止记录的战利品招募。领券完成至展示页收起的总秒数见 `elapsed_s`，确认后到收起的秒数见 `after_confirm_s`，两者都包含暂停与恢复时间。用 `requests`、`stops` 和 `request_wait_ms` 区分重复请求、识别停顿和等答复。缺步和仍在进行的招募不计入。

地图有变化时，先核对当前楼层、位置、每一格、每条连线和居民标记。条件满足时只点开新揭示或发生变化的节点。核对不通过会重新侦察。原始记录里的「侦察分段」列出准备、定位、点击、等待、详情识别和关面板复核各用了多久。迷雾下仍然显示「未知」的节点，在比较收益时只能算机会。

同名零件要逐件看。零件箱提供件数和估价，移动方式面板才显示剩余次数。比如「可移动 3 次」说明一台新引擎能用几次，「剩余 1 次」才是这台还能用几次。只有缺一件报价且能和总价核平时，才允许用差额推算，结果会注明来源。总估价不能直接拿来购物。

模型在 `mission.team.medical_training` 里能看到诺威尔是否可以进阶。她在正式队伍中、没有外出且确认尚未精二时，医者-新典训的优先级高于一般通用藏品。拿到以后先找她的卡。没有可生效的目标时，重新比较其他选项。

## 复盘与隐私

每轮请求保存在 `.runtime/decisions/<编号>/request.json`。答复在 `reply.json`，`closed.json` 表示这一轮等待已经结束。实际动作和结果还要核对探索日志。目录包含队伍和操作记录，分享时请用 Git 导出。外部 Agent 读取局面时，数据会按该 Agent 的配置处理。想让数据留在自己的电脑上，就选完全在本机运行的模型或内置规则。

- [决策提示词](../guide/prompts/decision.md) · [输入和候选路线](../blackflow/pilot_live/bfpilot/llm_decision.py) · [动作复核](../blackflow/pilot_live/bfpilot/decision_options.py)
- [地图读取](../blackflow/pilot_live/bfpilot/map_context.py) · [背包和队伍](../blackflow/pilot_live/bfpilot/inventory_context.py) · [视频目录](video-library.md)
