"""Minimal MCP Apps host for the demo: renders ui://case-review/review.html in a sandboxed iframe
and bridges its postMessage JSON-RPC to the case-review server (in-process MCP client).

    python advanced/review_host.py            # http://127.0.0.1:8100/?case=L3A_MOCK_021
"""

from __future__ import annotations

import json

import uvicorn
from case_review import UI_URI, build_server
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

SERVER = build_server()
APP_TOOLS = {"review_case", "flag_case"}  # the only tools the view may call

HOST_HTML = """<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><title>MCP Apps host</title>
<style>body{font:14px system-ui;margin:0;background:#f4f6fa}header{padding:8px 12px;background:#1a3355;
color:#fff}iframe{border:0;width:100%;background:#fff}main{padding:10px}</style></head><body>
<header>Demo host · case-review · <select id="case"></select> <span id="log"></span></header>
<main><iframe id="view" sandbox="allow-scripts"></iframe></main>
<script>
"use strict";
const frame = document.getElementById("view"), params = new URLSearchParams(location.search);
const post = (m) => frame.contentWindow.postMessage(m, "*");
async function call(name, args) {
  const r = await fetch("/api/call", {method: "POST", body: JSON.stringify({name, arguments: args})});
  return r.json();
}
async function showCase(caseId) {
  post({jsonrpc: "2.0", method: "ui/notifications/tool-input", params: {arguments: {case_id: caseId}}});
  post({jsonrpc: "2.0", method: "ui/notifications/tool-result", params: await call("review_case", {case_id: caseId})});
}
window.addEventListener("message", async (event) => {
  if (event.source !== frame.contentWindow) return;
  const msg = event.data;
  if (msg.method === "ui/initialize") {
    post({jsonrpc: "2.0", id: msg.id, result: {protocolVersion: "2026-01-26",
      hostInfo: {name: "day24-demo-host", version: "1.0.0"}, hostCapabilities: {}, hostContext: {}}});
  } else if (msg.method === "ui/notifications/initialized") {
    await showCase(document.getElementById("case").value);
    if (params.get("flag")) {  // demo shortcut for headless screenshots: same tools/call path
      const r = await call("flag_case", {case_id: document.getElementById("case").value, reason_code: params.get("flag")});
      document.getElementById("log").textContent = r.content[0].text;
    }
  } else if (msg.method === "tools/call") {
    post({jsonrpc: "2.0", id: msg.id, result: await call(msg.params.name, msg.params.arguments)});
    document.getElementById("log").textContent = "tools/call " + msg.params.name;
  } else if (msg.method === "ui/notifications/size-changed") {
    frame.style.height = (msg.params.height + 20) + "px";
  }
});
(async () => {
  const sel = document.getElementById("case");
  for (const id of await (await fetch("/api/cases")).json()) sel.add(new Option(id, id));
  sel.value = params.get("case") || sel.options[0].value;
  sel.onchange = () => showCase(sel.value);
  frame.srcdoc = await (await fetch("/api/resource")).text();
})();
</script></body></html>"""


async def _call(name: str, arguments: dict) -> dict:
    async with Client(SERVER) as client:
        result = await client.call_tool(name, arguments)
    return result.model_dump(by_alias=True, exclude_none=True, mode="json")


async def index(_: Request) -> HTMLResponse:
    return HTMLResponse(HOST_HTML)


async def resource(_: Request) -> HTMLResponse:
    async with Client(SERVER) as client:
        contents = (await client.read_resource(UI_URI)).contents[0]
    return HTMLResponse(contents.text)


async def cases(_: Request) -> JSONResponse:
    result = await _call("list_cases", {})
    return JSONResponse(result.get("structuredContent", {}).get("result", []))


async def call(request: Request) -> JSONResponse:
    body = json.loads(await request.body())
    if body.get("name") not in APP_TOOLS:
        return JSONResponse({"isError": True, "content": [{"type": "text", "text": "tool not allowed"}]})
    return JSONResponse(await _call(body["name"], body.get("arguments") or {}))


app = Starlette(routes=[Route("/", index), Route("/api/resource", resource),
                        Route("/api/cases", cases), Route("/api/call", call, methods=["POST"])])

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8100, log_level="warning")
