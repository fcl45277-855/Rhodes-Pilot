# Build a roster for the current account

Sign into the account you want to scan. Clear all operator filters and make sure no other MAA task is running. The scan will move through the game interface.

The importer uses one current-account folder and cannot identify the account for you. If you switch accounts, use a separate checkout or back up `data/accounts/current/` before importing another roster.

## Scan and import on Windows

Run the commands from the project root in PowerShell. The first block selects the MuMu instance saved by `rhodes.py setup`. Skip it if you already have a separate maa-cli profile for the right device.

```powershell
$env:MAA_CONFIG_DIR = (Resolve-Path .runtime/maa).Path
$env:MAA_DATA_DIR = (Get-Content -Raw -Encoding utf8 .runtime/device.json | ConvertFrom-Json).data
$env:MAA_STATE_DIR = Join-Path (Get-Location).Path '.runtime/maa-state'
```

Make sure `maa` is on PATH. If you set only `MAA_AGENT_CLI`, use `& $env:MAA_AGENT_CLI` in place of `maa` below. The absolute task path matters because maa-cli resolves relative paths under its configuration directory.

```powershell
New-Item -ItemType Directory -Force debug | Out-Null
maa run "$((Get-Location).Path)/tasks/scan-operators.json" --batch -vv --log-file=./debug/operators-new.log
```

Wait for the full scan to finish. The next commands fetch the operator catalog from PRTS, import the scan and query one operator. Replace `OPERATOR_NAME` with the operator's Chinese name. If you use a local virtual environment, you can substitute `.venv\Scripts\python.exe` for `python`.

```powershell
python -X utf8 scripts/operator_roster.py refresh-catalog
python -X utf8 scripts/operator_roster.py import-scan debug/operators-new.log
python -X utf8 scripts/operator_roster.py query OPERATOR_NAME
```

For macOS, see the [Bash commands](macos.md#首次干员扫描).

## Read the results

Check the owned and Elite 2 counts before planning a squad. The importer requires a completed scan and refuses to replace a roster with one that covers fewer operators. If that happens, check for active filters before scanning again.

The results stay in `data/accounts/current/`. The original scan is in `scan.json`, the full list of owned operators is in `roster.json`, and the Elite 2 subset is in `elite2.json`. Check the full roster before treating an operator as missing. The scan does not cover skills, masteries or modules. Catalog content remains the property of its source.
