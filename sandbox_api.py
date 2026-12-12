from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from database import (
    initialize_database,
    save_conversation,
    load_all_conversations,
    delete_conversation as db_delete_conversation,
)
from vm_sandbox import VMError, vm_request

MODEL_URL = os.getenv("MODEL_URL", os.getenv("LLAMA_URL", "http://127.0.0.1:8080"))
DEFAULT_SYSTEM = os.getenv(
    "SYSTEM_PROMPT",
    "You are a helpful local assistant. Chat runs on the Mac and the model is local. "
    "list_files, read_file, write_file, and run_command execute on the Ubuntu VM over SSH, "
    "with ~/sandbox as the only directory. Use paths relative to ~/sandbox. "
    "Do not use absolute paths, '..', sudo, or SSH. "
    "If you need a package installed, ask the user to install it on the VM."
)
MAX_CONVERSATIONS = int(os.getenv("MAX_CONVERSATIONS", "20"))

app = FastAPI(title="Sandbox API", version="0.4.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_conversations: dict[str, dict] = {}

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()

def create_title(message: str, max_length: int = 60) -> str:
    normalized = " ".join(message.split())
    return normalized if len(normalized) <= max_length else normalized[: max_length - 3].rstrip() + "..."

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files and directories inside ~/sandbox on the Ubuntu VM.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside ~/sandbox (default '.')"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file from ~/sandbox on the Ubuntu VM.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside ~/sandbox"}
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write or overwrite a text file inside ~/sandbox on the Ubuntu VM.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a shell command on the Ubuntu VM. The working directory is ~/sandbox. Relative paths only.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Command to run inside ~/sandbox"}
                },
                "required": ["command"],
            },
        },
    },
]

def tool_result(data: dict) -> str:
    if not data.get("ok"):
        return f"Tool error: {data.get('error', 'unknown error')}"
    return str(data.get("output", ""))

def execute_tool(name: str, args: dict) -> str:
    try:
        if name == "list_files":
            data = vm_request("list", path=args.get("path") or ".")
        elif name == "read_file":
            if "path" not in args:
                return "Tool error: missing path"
            data = vm_request("read", path=args["path"])
        elif name == "write_file":
            if "path" not in args:
                return "Tool error: missing path"
            data = vm_request("write", path=args["path"], content=args.get("content", ""))
        elif name == "run_command":
            if "command" not in args:
                return "Tool error: missing command"
            data = vm_request("run", command=args["command"])
        else:
            return f"Unknown tool: {name}"
        return tool_result(data)
    except VMError as exc:
        return f"Tool error: {exc}"
    except Exception as exc:
        return f"Tool error: {exc}"

def sandbox_call(op: str, **kwargs) -> dict:
    try:
        data = vm_request(op, **kwargs)
    except VMError as exc:
        raise HTTPException(502, str(exc)) from exc
    if not data.get("ok"):
        raise HTTPException(400, data.get("error", "sandbox request failed"))
    return data

@app.on_event("startup")
async def startup():
    initialize_database()
    for conv in load_all_conversations():
        _conversations[conv["conversation_id"]] = conv

class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    conversation_id: str | None = None
    max_tokens: int = Field(default=1024, ge=1, le=4096)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    top_p: float = Field(default=0.9, gt=0.0, le=1.0)

class ChatResponse(BaseModel):
    response: str
    conversation_id: str
    messages: list[dict]

class SandboxWrite(BaseModel):
    path: str = Field(min_length=1)
    content: str | None = None
    content_b64: str | None = None

@app.get("/health")
async def health():
    model: dict = {"status": "down"}
    model_ok = False
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{MODEL_URL}/health")
            response.raise_for_status()
            body = response.json()
            model = body if isinstance(body, dict) else {"status": "ok"}
            model_ok = True
    except Exception as exc:
        model = {"status": "down", "error": str(exc)}
    return {
        "status": "ok" if model_ok else "degraded",
        "model_ok": model_ok,
        "model": model,
        "conversations": len(_conversations),
    }

@app.get("/v1/sandbox/files")
def sandbox_files(path: str = "."):
    data = sandbox_call("list", path=path)
    if data.get("missing"):
        raise HTTPException(404, data.get("output", "Path does not exist"))
    return {"path": path, "entries": data.get("entries", [])}

@app.get("/v1/sandbox/file")
def sandbox_file(path: str):
    data = sandbox_call("read", path=path)
    if data.get("missing"):
        raise HTTPException(404, data.get("output", "Not a file or does not exist"))
    return {
        "path": path,
        "text": data.get("text", ""),
        "content_b64": data.get("content_b64", ""),
        "truncated": bool(data.get("truncated")),
    }

@app.put("/v1/sandbox/file")
def sandbox_write(body: SandboxWrite):
    if body.content is None and body.content_b64 is None:
        raise HTTPException(400, "content or content_b64 is required")
    kwargs = {"path": body.path}
    if body.content_b64 is not None:
        kwargs["content_b64"] = body.content_b64
    else:
        kwargs["content"] = body.content
    data = sandbox_call("write", **kwargs)
    return {"path": body.path, "output": data.get("output", "")}

@app.post("/v1/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    conversation_id = req.conversation_id or str(uuid.uuid4())
    now = utc_now()

    existing = _conversations.get(conversation_id)
    if existing:
        history = list(existing["messages"])
        created_at = existing["created_at"]
        title = existing["title"]
    else:
        history = [{"role": "system", "content": DEFAULT_SYSTEM}]
        created_at = now
        title = create_title(req.message)

    history.append({"role": "user", "content": req.message})

    # simple tool loop (max 5 rounds)
    for _ in range(5):
        payload = {
            "messages": history,
            "max_tokens": req.max_tokens,
            "temperature": req.temperature,
            "top_p": req.top_p,
            "tools": TOOLS,
            "tool_choice": "auto",
            # MLX forwards this into the tokenizer chat template.
            "chat_template_kwargs": {"enable_thinking": False},
        }

        try:
            async with httpx.AsyncClient(timeout=2000.0) as client:
                response = await client.post(f"{MODEL_URL}/v1/chat/completions", json=payload)
                response.raise_for_status()
                data = response.json()
        except Exception as exc:
            raise HTTPException(500, f"Generation failed: {exc}") from exc

        msg = data["choices"][0]["message"]
        history.append(msg)

        tool_calls = msg.get("tool_calls")
        if not tool_calls:
            break

        for tc in tool_calls:
            fn = tc["function"]
            name = fn["name"]
            try:
                args = json.loads(fn["arguments"])
            except Exception:
                args = {}
            result = await asyncio.to_thread(execute_tool, name, args)
            history.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": result,
            })

    answer = history[-1].get("content", "") if history[-1].get("role") == "assistant" else ""

    conv = {
        "conversation_id": conversation_id,
        "title": title,
        "messages": history,
        "created_at": created_at,
        "updated_at": now,
    }
    _conversations[conversation_id] = conv

    system_prompt = history[0]["content"] if history and history[0]["role"] == "system" else DEFAULT_SYSTEM
    save_conversation(conversation_id, title, system_prompt, history, created_at, now)

    if len(_conversations) > MAX_CONVERSATIONS:
        oldest = sorted(_conversations.values(), key=lambda c: c["updated_at"])[0]
        _conversations.pop(oldest["conversation_id"], None)
        db_delete_conversation(oldest["conversation_id"])

    return ChatResponse(response=answer, conversation_id=conversation_id, messages=history)

@app.get("/v1/conversations")
def list_conversations():
    convs = sorted(_conversations.values(), key=lambda c: c["updated_at"], reverse=True)
    return [
        {
            "conversation_id": c["conversation_id"],
            "title": c["title"],
            "created_at": c["created_at"],
            "updated_at": c["updated_at"],
        }
        for c in convs
    ]

@app.get("/v1/conversations/{conversation_id}")
def get_conversation(conversation_id: str):
    conv = _conversations.get(conversation_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    return conv

@app.delete("/v1/conversations/{conversation_id}")
def reset_conversation(conversation_id: str):
    cleared = _conversations.pop(conversation_id, None) is not None
    if cleared:
        db_delete_conversation(conversation_id)
    return {"conversation_id": conversation_id, "cleared": cleared}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
