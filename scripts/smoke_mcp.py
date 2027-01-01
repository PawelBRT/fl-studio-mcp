"""Start the fl_studio MCP server over stdio and call its tools like a client would.

Usage: python scripts/smoke_mcp.py [music-plan.json]   (a plan triggers a real render: FL must be closed)
"""
import asyncio, json, os, sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]

def payload(result):
    """Structured content when the server sends it, else the JSON text block."""
    return result.structured_content or json.loads(result.content[0].text)

async def main() -> int:
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    params = StdioServerParameters(command=sys.executable, args=["-B", "-m", "fl_studio.server"], env=env, cwd=str(ROOT))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        names = [tool.name for tool in (await session.list_tools()).tools]
        print("tools:", names)
        caps = payload(await session.call_tool("capabilities", {}))
        size = lambda value: len(json.dumps(value, separators=(",", ":")))
        print("capabilities overview:", size(caps), "characters")
        for entry in caps["tools"]:
            print(" ", entry["tool"], len(entry["operations"]), "operations,", entry["usable_now"], "usable now")
        print("capabilities(tool=fl_set):", size(payload(await session.call_tool("capabilities", {"tool": "fl_set"}))), "characters")
        print("capabilities(operation=mixer.volume_db):",
              size(payload(await session.call_tool("capabilities", {"operation": "mixer.volume_db"}))), "characters")
        if len(sys.argv) > 1:
            plan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
            check = payload(await session.call_tool("music_validate", {"plan": plan}))
            print("validate:", check["ok"], len(check["errors"]), "errors", len(check["warnings"]), "warnings")
            run = payload(await session.call_tool("music_run", {"plan": plan, "stems": False}))
            print("run:", run.get("status"), run.get("run_dir"), run.get("code"), run.get("message"))
            return 0 if run.get("ok") else 2
    return 0

sys.exit(asyncio.run(main()))
