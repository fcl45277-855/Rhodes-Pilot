# Rhodes Pilot | AI decision-making for BlackFlow in Arknights

**[Download the Windows x64 installer](https://github.com/fcl45277-855/Rhodes-Pilot/releases/latest/download/Rhodes-Pilot-Setup-x64.exe)** · [Release notes and SHA256SUMS.txt](https://github.com/fcl45277-855/Rhodes-Pilot/releases/latest) · [中文](README.md)

**Is a shop worth triggering a hunt?** Rhodes Pilot reads the map, compares connected routes and weighs available moves, parts and collectible opportunities against your target ending. An MCP agent can choose routes, handle events, shop and recruit. Combat stays with the player except for approved first-floor replays that match the current conditions.

The game interface and guide notes are in Chinese. You can try the guide search and route planner without an emulator.

## Install on Windows 10 or 11

Run `Rhodes-Pilot-Setup-x64.exe` as your regular user. It installs under `%LOCALAPPDATA%\Programs\Rhodes Pilot` with its own Python, recognition libraries and MCP tools. No system Python, Git or administrator rights are required. The installer is unsigned. Compare its SHA-256 hash with the file on the same release before running it.

For offline use, open **Rhodes Pilot → 攻略库** in the Start menu. To play, install the Chinese game client in [MuMu 12](https://mumu.163.com/), log in and enable local ADB connections. Launch **Rhodes Pilot** from the desktop. Choose your instance if several are available. If prompted, browse to `MuMuManager.exe`. Setup reuses compatible local resources or downloads and verifies about 300 MB of components from GitHub. It connects to MuMu and opens the app without starting a run. Choose **Rhodes Pilot → 重新配置** in the Start menu to change instances.

The installer leaves your saves in place on uninstall. To use the commands below, open PowerShell in the installation folder and replace `python` with `.\runtime\python.exe`.

First launch benchmarks local DirectML adapters using sample text and portrait matching. The app remembers the fastest adapter that passed both checks. Calibration can take about a minute. If no adapter passes, the original recognition engine remains available. Use **Rhodes Pilot → 重新配置** to repeat the checks after a hardware change.

## Try it offline

For a [source checkout](https://github.com/fcl45277-855/Rhodes-Pilot/archive/refs/heads/main.zip), use Python 3.11–3.13 with SQLite FTS5. Open a terminal in the extracted folder. To browse the guide library locally, run `python -X utf8 rhodes.py library`. You can also ask a question or plan a route from the command line.

```powershell
python -X utf8 rhodes.py ask "一层离店必须留 20 锭吗？" --squad 文明开化分队 --ending I --floor 1
python -X utf8 rhodes.py plan --file examples/map1.txt --json
```

The first command asks whether to keep 20 ingots when leaving a shop on the first floor. It retrieves relevant passages and their sources. Add `--prompt` to give your agent the question, run details and evidence for a tailored answer. The second command computes a route through a sample map. Run `python -X utf8 check.py` for the offline tests.

## Open BlackFlow

After setup, run `python -B -X utf8 rhodes.py ui` to inspect the current screen. Use `python -B -X utf8 rhodes.py navigate` to reach the theme hub without starting a run. The project can launch the game from MuMu's home screen when only one supported client is installed. It reuses a running game.

On the Terminal, the assistant reads the Integrated Strategies card or locates the Long-term Exploration tab with a local MAA template. It waits for the theme card to stop moving before tapping. Battles, account verification and sensitive confirmations need a player. An unfamiliar screen may still have a visible menu or back button. If the assistant cannot verify a control, it waits.

## Inspect a decision

Run `python -X utf8 rhodes.py context --file examples/map1.txt --operator 塔露拉:2` to inspect the map, inventory, alternative routes and guide excerpts. The sample is incomplete, so use it for comparison only. The [decision guide](docs/decisions.md) walks through a detour and its effect on cash and movement points.

The CLI and MCP default to the host agent. Pick the model in your client and keep the same conversation open. Read `pending_decision` and reply with `answer_decision` until the run stops or the player takes over.

The desktop app starts with built-in rules. To choose a model served on your machine, run `python -X utf8 rhodes.py models --port 11434` or refresh the model list in the app. Use `--llm responses --model "your-model-id"` for a service that stores responses and supports `previous_response_id`. For Chat Completions, use `--llm local --model "your-model-id"`. The app sends the latest game state and summaries of the last six turns. Resuming an exploration keeps its model and session. Starting a new exploration clears its conversation history.

## Play on MuMu

If you use a source checkout, install 64-bit Python with Tk and [maa-cli](https://github.com/MaaAssistantArknights/maa-cli). After enabling ADB and signing into the game in MuMu, run `1-setup.cmd` to configure the environment. Open `2-start.cmd` for the BlackFlow desktop app.

The Windows app generates `.runtime/codex-mcp.toml` and `.runtime/mcp-client.json` on first launch. To connect an external MCP client, add the `rhodes` entry to your existing client configuration.

To use a coding agent, open this folder in the agent and ask it to follow [AGENTS.md](AGENTS.md) for your task. Your agent provides the language model. You can start with a fresh chat and use the CLI directly or [configure the optional MCP stdio server](使用说明.md). Custom UI workflows can resume after an interruption.

On the first floor, Rhodes Pilot automatically plays battles that match an approved plan. It checks the stage variant, operators, skills and crate layout. You take over if a check fails or the run reaches floor two. Recording is off by default.

See [the Chinese guide](README.md) for examples and [third-party notices](THIRD_PARTY_NOTICES.md) before distributing a copy.

## Daily tasks

Give an MCP agent a single instruction to schedule base shifts, recruit twice, visit friends, repeat 1-7 three times and collect rewards. Preview the exact MAA queue before playing. Use `connect_maa`, `maa_catalog`, `maa_daily`, `maa_queue` and `maa_operation` for setup, task discovery, execution and verification. See the [MAA examples](docs/maa.md) in Chinese.

```powershell
python -X utf8 rhodes.py daily --parts startup base recruit friends mail awards --recruit-times 2 --stage 1-7 --count 3 --plan
```
