# Third-party dependencies and sources

Rhodes Pilot includes modified code from [Maa-Agent](https://github.com/TURLEing/Maa-Agent), licensed under [AGPL-3.0-only](LICENSE). This distribution also adapts the local arknights-fast and BlackFlow modules.

## Materials in the archive

The archive includes recognition templates and numerical features derived from the game, metadata, BlackFlow reference tables, structured playbooks and community guide notes. See [knowledge/](knowledge/) for source names, video IDs and links.

The code license grants no rights to upstream artwork, databases, game data, strategies, transcripts or other third-party material. Game and character rights remain with their respective owners. Check the permissions and terms for each source before redistributing any of these materials.

Rhodes Pilot is an independent community tool. The archive excludes the game client, full gameplay footage, the emulator, MaaCore binaries and PaddleOCR model weights. During observation the software copies selected models and templates from your MAA installation into a local cache. Do not publish that cache as project-owned assets.

## Upstream projects and data

| Source | License or terms to check |
| --- | --- |
| [MAA Core](https://github.com/MaaAssistantArknights/MaaAssistantArknights) | Read the AGPLv3 license text and the additional README notices. |
| [maa-cli](https://github.com/MaaAssistantArknights/maa-cli) | AGPLv3 license text |
| [MaaFramework 5.14.3](https://github.com/MaaXYZ/MaaFramework/tree/v5.14.3) | LGPLv3. Installed as the `maafw` Python dependency. |
| [Pillow](https://github.com/python-pillow/Pillow), [NumPy](https://github.com/numpy/numpy), [OpenCV](https://github.com/opencv/opencv) | Each project's upstream LICENSE |
| [Optional MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | MIT |
| [PRTS Wiki](https://prts.wiki/) | The roster tool fetches operator metadata on demand and records its source. |
| [PRTS Copilot](https://prts.plus/) | Review each script author's terms. The archive includes no third-party MAA Copilot downloads. |

These acknowledgements do not change any upstream license.
