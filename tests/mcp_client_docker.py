# -*- coding: utf-8 -*-
"""Verify the MCP server through a real stdio session inside Docker Desktop.

This is a development smoke test, not a unit test: it starts
`docker run -i --rm pptquiz-mcp:latest` as a child process and speaks the MCP
protocol over stdio, exactly like WorkBuddy does.
"""
import asyncio
import json
import sys
import uuid
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
PPT_DIR = ROOT / "examples"
STORAGE_DIR = ROOT / ".docker-storage"
IMAGE = "pptquiz-mcp:latest"
SCOPE = "docker-smoke-" + uuid.uuid4().hex[:8]
OTHER_SCOPE = "docker-other-" + uuid.uuid4().hex[:8]


async def main():
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    params = StdioServerParameters(
        command="docker",
        args=[
            "run", "-i", "--rm",
            "--env-file", "C:/Users/hezb/.workbuddy/secrets/pptvs.env",
            "-e", "PPTVS_HOST_SHARE=%s" % ROOT.joinpath("..", "ppt-mcp-share").resolve().as_posix(),
            "-e", "PPTVS_HOST_STORAGE=%s" % ROOT.joinpath("..", "ppt-mcp-share", "storage").resolve().as_posix(),
            "-e", "PPTVS_HOST_TASKS=%s" % ROOT.joinpath("..", "ppt-mcp-share", "tasks").resolve().as_posix(),
            "-v", "%s:/ppt:ro" % PPT_DIR.as_posix(),
            "-v", "%s:/app/storage" % STORAGE_DIR.as_posix(),
            "-v", "%s:/app/tasks" % ROOT.joinpath("..", "ppt-mcp-share", "tasks").resolve().as_posix(),
            IMAGE,
        ],
        cwd=str(ROOT),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = [t.name for t in tools.tools]
            print("tools (%d): %s" % (len(names), ", ".join(sorted(names))))

            health = await session.call_tool("health", {"scope": SCOPE})
            payload = json.loads(health.content[0].text)
            print("health:", json.dumps(payload, ensure_ascii=False))
            if not payload.get("ok"):
                raise SystemExit("health failed")
            if payload.get("data", {}).get("scope") != SCOPE:
                raise SystemExit("health did not echo scope")
            print("isolation:", payload["data"].get("isolation"),
                  "tier:", payload["data"].get("tier"),
                  "parallel:", payload["data"].get("global_parallel"))

            paths = await session.call_tool("describe_paths", {"scope": SCOPE})
            pdata = json.loads(paths.content[0].text)
            print("paths:", json.dumps(pdata, ensure_ascii=False))
            if pdata.get("data", {}).get("mode") != "docker":
                raise SystemExit("describe_paths did not report docker mode")
            if not pdata.get("data", {}).get("host_tasks"):
                raise SystemExit("describe_paths missing host_tasks")

            artifacts = await session.call_tool(
                "list_artifacts", {"scope": SCOPE}
            )
            adata = json.loads(artifacts.content[0].text)
            print("list_artifacts:", adata.get("ok"), "tasks=",
                  len(adata.get("data", {}).get("tasks", [])))
            if not adata.get("ok"):
                raise SystemExit("list_artifacts failed")
            if adata.get("data", {}).get("scope") != SCOPE:
                raise SystemExit("list_artifacts leaked another scope")

            other = await session.call_tool(
                "list_artifacts", {"scope": OTHER_SCOPE}
            )
            odata = json.loads(other.content[0].text)
            if odata.get("data", {}).get("scope") != OTHER_SCOPE:
                raise SystemExit("second scope was not honored")
            print("scope split:", SCOPE, "vs", OTHER_SCOPE)

            sample = "/ppt/sample_presentation.pptx"
            parsed = await session.call_tool(
                "parse_ppt_from_path", {"path": sample, "scope": SCOPE}
            )
            result = json.loads(parsed.content[0].text)
            print("parse:", json.dumps(result, ensure_ascii=False)[:500])
            if not result.get("ok"):
                raise SystemExit("parse failed inside container")
            upload_id = result["data"]["upload_id"]

            cross = await session.call_tool(
                "analyze_slides", {"upload_id": upload_id, "scope": OTHER_SCOPE}
            )
            cdata = json.loads(cross.content[0].text)
            print("cross-scope upload:", cdata.get("error", {}).get("code"))
            if cdata.get("ok") or cdata.get("error", {}).get("code") != "UPLOAD_NOT_FOUND":
                raise SystemExit("cross-scope upload was not blocked")

            host_ppt = ROOT.joinpath("..", "ppt-mcp-share", "sample_presentation.pptx").resolve()
            host_parsed = await session.call_tool(
                "parse_ppt_from_path", {"path": host_ppt.as_posix(), "scope": SCOPE}
            )
            host_result = json.loads(host_parsed.content[0].text)
            print("host-path parse:", host_result.get("ok"))
            if not host_result.get("ok"):
                raise SystemExit("host path did not map into container")

            blocked = await session.call_tool(
                "parse_ppt_from_path", {"path": "/etc/passwd", "scope": SCOPE}
            )
            denied = json.loads(blocked.content[0].text)
            print("path boundary:", denied.get("error", {}).get("code"))
            if denied.get("ok") or denied.get("error", {}).get("code") != "PATH_NOT_ALLOWED":
                raise SystemExit("path allowlist did not block /etc/passwd")

            print("DOCKER MCP SMOKE OK")


if __name__ == "__main__":
    asyncio.run(main())
