# 退出当前战斗

想自己接着打，用 `cancel` 请求停止执行器。游戏里的战斗可能还在继续，先核对执行器状态和当前画面。

**只有确定要放弃本场战斗时，才运行 `exit-battle`。** 放弃可能消耗理智，能返还多少以游戏提示为准。退出后助手不会自动开始下一局。

## 放弃本场并回到关卡准备页

在 Rhodes Pilot 里，用下面的命令退出。把 `RUN_ID` 换成这场 MAA 作业的编号，把 `H8-4` 换成你要回去的关卡。导航范围限当前章节。

```powershell
python -X utf8 rhodes.py maa exit-battle --run-id RUN_ID --expected-stage H8-4
```

如果你单独配置了 [Maa-Agent](configuration.md)，可以用它自己的入口。两条命令选一条执行。

```powershell
python -m maa_agent exit-battle --run-id RUN_ID --expected-stage H8-4
```

没有对应的执行器任务时可以省略 `--run-id`。其他程序仍占用设备时，助手会拒绝操作。如果不传 `--expected-stage`，确认已离开战斗后就停下。

## 怎么判断结果

| 返回值 | 接下来怎么做 |
| --- | --- |
| `exit_verified:true` | 已确认退出。指定关卡时还要看到 `stage.stage_verified:true`，再考虑开下一场 |
| `exit_succeeded_but_stage_not_verified` | 已经退出，但没确认回到指定关卡。先看画面，别再发放弃指令 |
| `exit_verified:false` | 无法确认战斗是否结束，查看最后一张截图 |
| `error` | 命令退出码为 1，按错误内容和截图排查 |

截图在 `.runtime/observations/`。退出步骤记录在 `.runtime/navigation/<id>/exit.json`，可通过返回的 `evidence_dir` 找到。即使目标关卡填错，已经完成的退出步骤也会保留。

## 助手会点哪些地方

助手最多等 30 秒让指定执行器停止，拿到设备独占锁后才操作游戏。它会根据当前画面打开退出菜单，确认放弃，关闭失败提示和结算界面。放弃只确认一次。结算动画可能吞掉点击，助手会重新观察，关闭结算最多试三次，间隔至少三秒。观察循环最长 90 秒，单次底层识别可能额外耗时。认不出的画面不会点击。

目前在 MuMu 上调试过国服普通战斗、暂停、放弃确认、失败提示和普通结算。遇到代理解锁、保存阵容或特殊活动弹窗，需要单独处理。测试覆盖了退出时的页面切换、未知和重复画面、结算重试上限及任务取消。
