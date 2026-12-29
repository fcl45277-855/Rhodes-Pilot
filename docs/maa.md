# 让 Agent 调度 MAA

“帮我把日常清了，基建无人机加速贸易站，公招两次。刷 3 次 1-7，去好友家收信用，不买东西，最后领任务奖励和邮件。”

下面是这一句话对应的 MCP 请求。先在[安装说明](../使用说明.md)配置本机服务。预览不需要进入游戏。

```json
{
  "parts": ["startup", "base", "recruit", "friends", "mail", "awards"],
  "drones": "Money",
  "recruit_times": 2,
  "stage": "1-7",
  "count": 3,
  "execute": false
}
```

把这组参数交给 `maa_daily`。预览中应有 6 项任务，访友的 `shopping` 为 `false`，任务奖励和邮件由同一个 Award 处理。需要本机 MAA 解析配置时加 `check_cli=true`。确认符合玩家指令后，在相同参数中设置 `execute=true`，只提交一次。

## 绑定与核验

1. 已绑定的设备用 `connect_maa()` 诊断。首次使用可调用 `connect_maa(index=1, launch=true, install_core=true)`。示例中的 1 必须替换成玩家指定的 MuMu 实例号。先安装 maa-cli，登录由玩家完成。
2. 查看 `inspect_game(mode="ui")`。游戏在前台时核对画面，遇到战斗、未完成的探索、交易确认或账号验证，先交给玩家。黑流助手与 MAA 共享设备锁。
3. MCP 调用先返回 `job_id`。若调用仍在运行，用 `job_status(job_id)` 查同一项。预检成功只表示本机 maa-cli 能解析配置。实际提交后，返回的 `run_id` 才是 MAA 队列编号。
4. 用 `maa_operation(action="poll", run_id="…")` 查看进度。可加 `observe=true` 获取当前识别结果。结束后检查 `maa.task_summary`、`maa.after` 和游戏画面，逐项列出已完成、待核实及失败任务。某项中断时只考虑补做未完成项目。
5. `maa_operation(action="cancel", run_id="…", execute=true)` 请求停止执行器。此操作不会主动退出游戏战斗。只有玩家明确要求放弃时才能使用 `exit-battle`，并同时传入 `execute=true` 与 `confirm_abandon=true`。

## 选择日常项目

省略 `parts` 时执行下面全部项目。默认会消耗无人机、公招许可和信用，使用活动免费单抽。没有指定 `stage` 时不刷图。明确传入列表就只安排所选项目，未含 `startup` 时请先打开游戏。

| parts | 做什么 | 常用参数 |
| --- | --- | --- |
| startup | 启动游戏并进入首页 | 默认官服 |
| base | 换班、无人机、线索 | `drones="Money"` 加速贸易站，`"_NotUse"` 不用无人机 |
| recruit | 公开招募 | `recruit_times` 为 1 到 4，默认 4，不用加急许可 |
| friends | 访友收信用 | 单选时关闭购物 |
| shopping | 收取并使用信用 | `buy_first` 优先列表，`blacklist` 排除列表 |
| mail | 领取邮件 | 可与任务奖励合并 |
| free_pull | 限定池免费单抽 | 无需付费寻访 |
| events | 活动签到和可领的活动奖励 | 取决于当前活动和本机 MAA 资源 |
| awards | 领取日常和周常任务奖励 | 安排在刷图、访友等操作之后 |

指定购物偏好会关闭信用溢出强购。保留信用上限用 `reserve_max_credit=true`，只看折扣用 `only_buy_discount=true`。两项仅作用于普通购买轮次，显式提供 `buy_first` 时优先列表先执行。

## 组合其他 MAA 功能

`maa_catalog()` 列出接口。用 `maa_catalog(query="Award", limit=20)` 搜索本机资源，若有 `next_offset` 可继续翻页。将 [完整队列示例](../examples/maa-queue.json) 的 `tasks` 传给 `maa_queue`。参数名沿用 [MAA 集成文档](https://docs.maa.plus/zh-cn/protocol/integration.html)，具体可用项以安装版本、服务器和当前资源为准。

| 入口 | 支持的任务 |
| --- | --- |
| maa_queue | StartUp、CloseDown、Infrast、Recruit、Mall、Award、Fight |
| maa_queue | Depot 仓库、OperBox 干员、Roguelike 集成战略、Reclamation 生息演算 |
| maa_queue | SSSCopilot 保全派驻、ParadoxCopilot 悖论模拟、VideoRecognition 视频识别、Custom 资源节点 |
| maa_operation | Copilot 普通作业走 run-copilot，指定预期关卡。SingleStep 续战走 resume，指定原 run_id 和动作文件。另有回首页、关卡导航、剿灭导航和结算核验 |

每个队列元素包含 `type` 和可选的 `params`、`name`。作业和视频的 `filename` 使用项目内相对路径，私人文件放在 `.runtime/`。Custom 的 `task_names` 必须能在当前 MAA 资源里查到。检查对应节点的用途再执行，节点可能触发消费或离开当前界面。关闭游戏的 CloseDown 只能排在最后。默认超时 3600 秒，可通过 `timeout` 调整。普通代理默认一次，不加理智。使用 MAA 自身的 Roguelike 前应先确认现有探索的处理方式。想让 Agent 逐步选路时请使用 [黑流工具](decisions.md)。

## 命令行

```powershell
# 不需要模拟器
python -X utf8 rhodes.py daily --parts friends mail awards --plan
python -X utf8 rhodes.py maa-catalog

# 已安装 maa-cli 且在本机绑定设备
python -X utf8 rhodes.py doctor
python -X utf8 rhodes.py maa-catalog Award --limit 20
python -X utf8 rhodes.py daily --parts startup base recruit friends mail awards --recruit-times 2 --stage 1-7 --count 3 --dry-run
python -X utf8 rhodes.py maa queue examples/maa-queue.json
```

`daily` 去掉 `--dry-run` 会直接运行。要在后台排队并取得 MAA 编号，用下面这组命令。请先核对示例中的关卡和次数。

```powershell
python -X utf8 rhodes.py maa queue examples/maa-queue.json --execute
python -X utf8 rhodes.py maa poll <run_id> --observe
```

开发时可运行 `python -B -X utf8 check.py`。安装 MCP 并绑定 MAA 后，用 `.runtime/agent/Scripts/python.exe -B -X utf8 check_mcp.py --maa-dry-run` 从客户端经 stdio 调用本机 MAA，检查整套任务的解析结果，不发送游戏操作。
