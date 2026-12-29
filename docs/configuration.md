# Which MAA profile does the agent use?

On Windows, `python -X utf8 rhodes.py setup --launch` writes the project's profile to `.runtime/maa/profiles/default.json`. Use `python -X utf8 rhodes.py doctor` to check that profile. For custom MuMu and MAA paths, see the [Windows setup guide](../使用说明.md).

The rest of this page covers the standalone `python -m maa_agent` commands. They can use a separate maa-cli installation and profile. Check the address before sending any game input, especially when you have more than one emulator.

## Find the active profile

The adapter reads JSON and TOML profiles for maa-cli 0.7.x. It uses `maa dir config` and `maa dir data` to discover directories, including macOS paths with spaces. It respects `MAA_CONFIG_DIR`, `MAA_DATA_DIR` and XDG overrides.

If several files have the same profile name, maa-cli checks JSON, YAML, YML and TOML in that order. When it finds YAML or YML first, the adapter reports the unsupported format. Convert that file to JSON or TOML before continuing.

| Environment variable | What to set |
| --- | --- |
| `MAA_AGENT_CLI` | Full path to `maa` or `maa.exe`. Otherwise the adapter checks PATH and the usual Windows installation directory. |
| `MAA_AGENT_CONFIG_DIR` | Directory containing `profiles/PROFILE.json` or `.toml` |
| `MAA_AGENT_PROFILE` | Name of the profile. The default name is `default`. |
| `MAA_AGENT_DATA_DIR` | MAA data directory containing `resource/` |
| `MAA_AGENT_RUNTIME_DIR` | Writable directory for observations and jobs. Defaults to `.runtime` in the checkout. |

Paths support `~` expansion. The adapter gives these config and data overrides priority over maa-cli's own settings. It passes the chosen directories to child processes as `MAA_CONFIG_DIR` and `MAA_DATA_DIR` so that observation and execution use the same installation.

## Check the device

Set `connection.address` explicitly using the address from MuMu. Older profiles can still use `connection.device`. For `adb_path`, supply an absolute path or a command on PATH. The ADB preset defaults to `adb`. MuMuPro uses MuMu's bundled ADB. The current AdbController cannot observe PlayCover.

Run `python -m maa_agent doctor` to check the profile, MaaCore, OCR models, templates, ADB connection and native Python dependencies. This check sends no game input. See [macOS deployment](macos.md) for setup and troubleshooting on Apple Silicon.

The original Windows tests used maa-cli 0.7.5, MAA Core 6.20.1 and MaaFramework 5.14.3. The observer reads the PaddleOCR models and templates from the installed Core resources. If they are missing, repair the official MAA installation.
