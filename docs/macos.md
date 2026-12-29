# 在 Apple Silicon 上用 MuMu 和 Maa-Agent

这份说明只涉及仓库里的 `maa_agent` 模块。黑流桌面助手和 `rhodes.py setup` 的 MuMu 自动配置目前面向 Windows。Mac 上请用 MuMu 的安卓客户端，观察器通过 ADB 读取画面，暂不支持 PlayCover。

准备原生 ARM64 Python 3.11 或更高版本，推荐 3.12。系统的 `/usr/bin/python3` 可能仍是 3.9，版本不够。下文按 maa-cli 0.7.5 和 MaaFramework 5.14.3 编写。

Maa-Agent 的原始验证记录使用 macOS 26.6、arm64、Python 3.12.14、maa-cli 0.7.5、MAA Core 6.21.1 和 MaaFramework 5.14.3。验证过的项目包括 ADB 连接、1280×720 截图、中文 OCR、首页识别，以及原生 MAA 的干员和仓库扫描、基建、公招、商店、领奖、芯片关代理。Copilot 自动配队和完整战斗流程还没有在这套环境下验证。

## 安装

缺少依赖时，可以参照官方 [maa-cli 安装说明](https://docs.maa.plus/zh-cn/manual/cli/install.html) 用 Homebrew 安装。已经有的依赖可以跳过。

```bash
brew install MaaAssistantArknights/tap/maa-cli uv
brew install --cask android-platform-tools
```

在仓库根目录创建虚拟环境。如果已有符合条件的 `.venv`，只运行安装依赖的那一行。

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e . numpy
```

如果还没有 MAA Core 和资源，运行 `maa install stable --batch`。首次下载较大，请保持网络可用。已有安装需要更新时，用 `maa update`。

在 MuMu 里启用 ADB 并启动要连接的实例。确保终端能找到 `maa` 和 `adb`。单独调用 Python 模块时，也可以用 `MAA_AGENT_CLI` 指定 maa 可执行文件。

只有一个实例在运行时，用下面的命令生成配置。它会读出实际的 ADB 端口、检查连接，再创建 `default.json`。如果同名配置已经存在，会原样保留。

```bash
.venv/bin/python -m maa_agent setup-macos
```

多个实例同时运行时，需要自己选一个。先看 `mumutool` 的输出，把 `PORT` 换成对应实例的 `adb_port`。端口不一定是 16384。

```bash
/Applications/MuMuPlayer.app/Contents/MacOS/mumutool info all
.venv/bin/python -m maa_agent setup-macos --address 127.0.0.1:PORT
```

如果已有配置，显式传入 `--address` 会报错，防止覆盖原来的地址。可以手动编辑 `$(maa dir config)/profiles/default.json`，也可以先设置 `export MAA_AGENT_PROFILE=maa-agent`，另建一份配置，后面的命令沿用同一设置。

MuMu 装在其他位置时，用 `--mumutool /path/to/mumutool` 指定路径。自动发现只接受唯一运行中的实例，失败时不会猜端口或另选 ADB 设备。`setup-macos` 自身不安装依赖、不启动模拟器，也不会登录或操作游戏。

## 检查和使用

```bash
.venv/bin/python -m maa_agent doctor
.venv/bin/python -m maa_agent observe
```

`doctor` 只检查配置、引擎、资源、ADB 与依赖。`observe` 会截图并识别文字。登录页有时显示 `unknown`，可以先在模拟器里登录目标账号，停在首页后再运行一次 `observe`。正常情况下会返回 `state: "home"`，截图和识别记录保存在 `.runtime/observations/`。

也可以运行 `.venv/bin/maa-agent doctor`。用 `source .venv/bin/activate` 激活环境后，后续命令可以省略 `.venv/bin/`。无需修改全局 Python 或设置模型密钥。

用 `maa dir config` 和 `maa dir data` 查实际目录。macOS 默认位置在 `~/Library/Application Support/com.loong.maa/` 下。要自定义目录或查看优先级，请读[配置说明](configuration.md)。

## 首次干员扫描

扫描会操作游戏界面。先确认账号，清除干员筛选条件，确保没有其他任务在跑，再按[初始化说明](onboarding.md)建立档案。将 `OPERATOR_NAME` 换成要查询的干员名。

```bash
mkdir -p debug
maa run "$PWD/tasks/scan-operators.json" --batch -vv --log-file=./debug/operators-new.log
.venv/bin/python scripts/operator_roster.py refresh-catalog
.venv/bin/python scripts/operator_roster.py import-scan debug/operators-new.log
.venv/bin/python scripts/operator_roster.py query OPERATOR_NAME
```

请用任务文件的绝对路径。maa-cli 会把相对路径当作配置目录里的任务文件。如果使用其他配置，给 `maa run` 加 `-p PROFILE`。直接调用 `maa` 时，用它自己的 `MAA_CONFIG_DIR` 和 `MAA_DATA_DIR` 选择目录，`MAA_AGENT_*` 只供项目读取。

扫描结果不含技能、专精或模组。切换账号前先备份档案，换号后再重新扫描。

## 常见问题

| 现象 | 先查哪里 |
| --- | --- |
| ADB 离线，或 `doctor` 只有 `adb_device` 失败 | 确认 MuMu 已启动，用 `mumutool info all` 核对端口。依次执行 `adb connect 127.0.0.1:PORT` 和 `adb -s 127.0.0.1:PORT get-state`。先排查连接，通常不必重装 Python 或 MAA |
| 同一台 MuMu 出现多条 ADB 地址 | 选 MuMu 返回的端口。连接配置用 `CompatMac`，触控用 `MaaTouch`，不要选 PlayCover 的 `MacPlayTools` |
| 缺少 Core 或 OCR 模型 | 首次安装用 `maa install stable --batch`，已有安装用 `maa update` |
| 截图尺寸不符 | 建议保持 16∶9 横屏。观察器会拒绝无法归一化到 1280×720 的截图 |
| 原生库加载失败 | 运行 `uname -m` 和 `.venv/bin/python -c 'import platform; print(platform.machine())'`，确认没有混用 Rosetta Python 和 ARM64 库 |
| `unknown variant OperProgress` | 先核对 CLI 支持的任务类型。这个错误不能说明 MaaCore 缺少训练能力。当前适配器没有正式的 Core API 后端，也没有开放完整的养成命令。临时 API 调用成功，或只更新 Core、稳定版 CLI，都不能保证这条流程能跑通 |

## 开发验证

```bash
.venv/bin/python -m unittest discover -s tests -v
```

测试覆盖了实例选择、保留已有配置、失败时不写配置、带空格的目录、子进程环境变量和 POSIX 设备锁。当前仓库的 [GitHub Actions](../.github/workflows/offline.yml) 在 Windows 上跑离线测试，不连接模拟器。Mac 上的验证请在本机完成。

要执行自动战斗，仍需按 [AGENTS.md](../AGENTS.md) 核对关卡、干员和结算结果。
