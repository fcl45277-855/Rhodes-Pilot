# 战斗实录怎么交接

实机会话把实录路径和玩家确认发给核对会话后，核对会话直接离线办理，不等第二次指令。按实录目录去重，已完成的场次检查回执即可。批量交接逐场独立处理，任何疑点只保留该场录像。核对会话不操作模拟器，不重启助手。只授权学习时用 `learning_only`，不得加入自动战斗。

自动录制只采集模拟器里的战斗画面。通常由玩家确认这场是本人手打零漏。若玩家已明确授权识别本人手打零漏后自动交接，核实后直接发给指定会话，不再逐场询问。对照同场手打来源、实际触控、胜利结算、完整击杀与生命护盾变化，排除掉血标记、补血掩盖漏怪、自动或混合操作。仅血量不变不足以认定。证据不全时保留待核。玩家明确不学的场次跳过，确认漏怪按原流程处理。学习授权不改变自动回放权限。

## 留下足以复核这场战斗的记录

手动录像会单独保存最后一次识别到的编队画面 `opening-formation.jpg`。它不占用战斗帧号。进入选人页后旧图失效，返回编队页才重新记录。战中有干员面板时，优先核对面板里实际携带的技能。没有开技、没有面板且编队图也无法辨认时，保留原片，不沿用上一战的技能号。

长期授权场次在交接单、零漏证据和识别回执里使用相同的 `verification`。其中 `recording` 填实录目录名，`manual` 填布尔值，`handover` 写手打交接依据，`kills` 记录如 `33/33` 的结算进度，`life_plus_shield` 记录战斗前后生命与护盾合计。用 `settlement` 指向同场结算证据，`result` 写复核结果。

每场用一个独立的 `.runtime/battle-handoff/<场次>/`，不要混用同关的普通版、紧急版或不同阵容。交接方在这里写入 `handoff.json`。

| 字段 | 从哪里取 |
| --- | --- |
| `recording` | 这场实录目录的本机绝对路径，位于 `blackflow/desktop_app/userdata/sessions/<会话>/pilot/battles/` |
| `stage`、`floor`、`variant` | 实录 `plan.json` 里的 `stage_name`、`floor`、`variant` |
| `by`、`leaks`、`quote` | 分别为手打者 `"user"`、数字 `0` 和玩家授权原话。长期授权须另记 `authorization: standing`、`verified_by: agent` 和同场证据 `verification`，禁止写成玩家逐场确认 |

导入方逐项对照 `battle.mjpeg`、`battle.index.jsonl` 和 `touches.jsonl`，核实开局箱位、部署位置、朝向、召唤物归属、技能、停技、撤退和触发时机。只有实际部署的干员计入要求，召唤物算在主人名下。找不到完整画面或有操作存疑时，列明疑点，保留原片。

## 先保存打法，再写识别结果

从二层开始，每场记录附开战时的收藏品。优先读同场 `opening_collectibles.json`，旧场次用同场 `context.json` 的 `collectibles` 和 `collectibles_hud_count`。交接、核对回执及确认打法的 `conditions` 都要带上清单、面板总数、是否对齐及来源。数量不符或来源不明时标为未核齐，不从战后奖励或下一战补齐。藏品用于解释当时的费用和战力，不自动变成全套回放要求。

把核实的打法写入 `blackflow/battle_plans/user_confirmed/`。在 `blackflow/planner_ai/zero_leak_evidence.json` 的 `entries` 数组中追加这场的 `recording`（只填实录目录名）、`by`、`leaks`、`quote` 和 `uc`（打法文件名）。保留其他场次。是否启用自动回放仍按玩家授权决定。

打法的每一步都要写 `gestures`（从 1 开始的触控序号数组）和 `frames`（从 0 开始的视频帧序号数组）。预备选择和切换倍速分别记在打法顶层的 `preparation` 和 `speed_change`，也要附上这两个数组。其他已经看清的界面操作记入 `ui_actions` 数组，每项另写 `reason` 解释用途。每条触控只能归属一处，全部触控都要有对应记录。无法解释的操作填入回执的 `unresolved`，保留录像，不能当作无效点击跳过。

将学习计划登记到 `blackflow/planner_ai/shared_playbooks.json`。运行 `python -B -X utf8 verify.py` 检查保存结果及自动回放范围，核对实际操作和手势覆盖后，最后写入该场交接目录的 `recognition.json`。各项计数来自实际复核，不能只根据脚本倒推。

| 字段 | 记录内容 |
| --- | --- |
| `recording`、`user_confirmed` | 实录目录名、已保存的打法文件名 |
| `stage`、`stage_id`、`floor`、`variant`、`box_layout` | 关卡名、关卡 ID、层数、版本和已核实的完整箱位 |
| `frames`、`gestures` | 完整视频帧数、触控记录条数。一次部署可能含多条手势 |
| `required`、`elite`、`summon_owner` | 三个对象，分别记录干员到技能号、干员到精英化等级、召唤物到主人的对应关系 |
| `steps`、`deploys`、`summons`、`retreats` | 总操作数、部署总数（含召唤）、召唤数、撤退数 |
| `skills`、`skill_activations`、`skill_stops` | 技能操作总数、开启次数、主动停止次数 |
| `recognized`、`unresolved` | 全部核实后才填 `true` 和 `[]`。还有疑点时填 `false` 并逐条列出 |

## 检查录像是否已清理

助手运行中会自动检查。导入会话完成工作时也执行一次，方便在游戏已经结束时立即清理。

```powershell
python -B -X utf8 blackflow/battlerec/retention.py
```

核对同目录的 `video-cleaned.json`。只有 `phase` 为 `deleted` 才算清理完成。若停在 `verified`，先关闭占用录像的预览窗口，再执行同一条命令。没有回执时，检查交接路径、玩家确认、手势与视频完整性以及打法逐步记录。不要手动清空实录目录。

实录和确认原话只保存在本机。发布项目时不要打包交接目录、玩家证据和原始录像。
