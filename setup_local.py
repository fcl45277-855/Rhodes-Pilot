"""Compatibility entry and optional MCP installer for the current checkout."""
import subprocess
import sys
import venv

from rhodes import ROOT, LOCAL, BUNDLED, save


def main():
    if sys.argv[1:] != ["--mcp"]:
        return subprocess.call([sys.executable, "-B", "-X", "utf8", ROOT / "rhodes.py",
                                "setup", "--launch", *sys.argv[1:]])
    env = LOCAL / "agent"
    python = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if BUNDLED.is_file():
        python = BUNDLED
    else:
        if not python.is_file():
            venv.EnvBuilder(with_pip=True).create(env)
        subprocess.run([python, "-m", "pip", "install", "mcp==1.30.0"], check=True)
    subprocess.run([python, "-B", "-X", "utf8", ROOT / "check_mcp.py"], check=True)
    write_mcp_config(python)
    print("Generated .runtime/mcp-client.json and .runtime/codex-mcp.toml")


def write_mcp_config(python):
    config = {"command": str(python), "args": ["-E","-s","-B","-X","utf8",str(ROOT / "agent_server.py")]}
    save(LOCAL / "mcp-client.json", {"mcpServers":{"rhodes": config}})
    import json
    (LOCAL / "codex-mcp.toml").write_text(
        "[mcp_servers.rhodes]\ncommand = " + json.dumps(config["command"],ensure_ascii=False)
        + "\nargs = " + json.dumps(config["args"],ensure_ascii=False)
        + '\nenv_vars = ["CODEX_THREAD_ID"]\n', encoding="utf8")


if __name__ == "__main__":
    sys.exit(main())
