import base64
import os
from pathlib import Path

import httpx
import streamlit as st

BACKEND = os.getenv("BACKEND_URL", "http://127.0.0.1:8000")

st.set_page_config(page_title="Sandbox", page_icon="🖤", layout="wide")

def init_state():
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "conversation_id" not in st.session_state:
        st.session_state.conversation_id = None
    if "backend" not in st.session_state:
        st.session_state.backend = BACKEND

init_state()

def api(path: str) -> str:
    return st.session_state.backend.rstrip("/") + path

def api_detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except Exception:
        detail = None
    if detail:
        return str(detail)
    return f"HTTP {response.status_code}"

def checked(response: httpx.Response) -> httpx.Response:
    if response.is_error:
        raise RuntimeError(api_detail(response))
    return response

def health() -> tuple[bool, bool, str]:
    try:
        response = httpx.get(api("/health"), timeout=5)
        checked(response)
        body = response.json()
        model_ok = bool(body.get("model_ok"))
        status = "connected" if model_ok else "API up, model server down"
        return True, model_ok, status
    except Exception as exc:
        return False, False, str(exc)

def list_convs() -> list[dict]:
    try:
        response = httpx.get(api("/v1/conversations"), timeout=10)
        checked(response)
        return response.json()
    except Exception:
        return []

def load_conv(cid: str):
    response = httpx.get(api(f"/v1/conversations/{cid}"), timeout=10)
    checked(response)
    data = response.json()
    st.session_state.conversation_id = cid
    st.session_state.messages = [
        m for m in data.get("messages", [])
        if m.get("role") in ("user", "assistant")
    ]

def delete_conv(cid: str):
    httpx.delete(api(f"/v1/conversations/{cid}"), timeout=10)
    if st.session_state.conversation_id == cid:
        st.session_state.messages = []
        st.session_state.conversation_id = None

def new_chat():
    st.session_state.messages = []
    st.session_state.conversation_id = None

def send(message: str) -> str:
    payload: dict = {"message": message}
    if st.session_state.conversation_id:
        payload["conversation_id"] = st.session_state.conversation_id
    response = httpx.post(api("/v1/chat"), json=payload, timeout=600)
    checked(response)
    data = response.json()
    st.session_state.conversation_id = data["conversation_id"]
    st.session_state.messages = [
        m for m in data.get("messages", [])
        if m.get("role") in ("user", "assistant")
    ]
    return data["response"]

def guess_lang(name: str) -> str:
    return {
        ".py": "python", ".js": "javascript", ".ts": "typescript",
        ".json": "json", ".md": "markdown", ".yaml": "yaml", ".yml": "yaml",
        ".sh": "bash", ".csv": "csv", ".html": "html", ".css": "css", ".sql": "sql",
    }.get(Path(name).suffix.lower(), "text")

st.title("🖤 Sandbox")
st.caption("MLX on this Mac · tools on the Ubuntu VM, locked to ~/sandbox")

api_ok, model_ok, status = health()

with st.sidebar:
    st.header("Chats")
    if st.button("＋ New", use_container_width=True, type="primary"):
        new_chat()
        st.rerun()

    if api_ok:
        for conv in list_convs():
            cid = conv["conversation_id"]
            title = conv.get("title") or "Untitled"
            col1, col2 = st.columns([0.8, 0.2])
            with col1:
                if st.button(title, key=f"open_{cid}", use_container_width=True):
                    load_conv(cid)
                    st.rerun()
            with col2:
                if st.button("🗑", key=f"del_{cid}"):
                    delete_conv(cid)
                    st.rerun()
    else:
        st.caption("Backend offline")

    st.divider()
    st.text_input("Backend", key="backend")
    if model_ok:
        st.success(status)
    elif api_ok:
        st.warning(status)
    else:
        st.error("unreachable")

chat_col, file_col = st.columns([0.65, 0.35])

with chat_col:
    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])

with file_col:
    st.subheader("Sandbox files")
    st.caption("Ubuntu VM · ~/sandbox")
    uploaded = st.file_uploader("Drop a script or data file")
    if uploaded and not api_ok:
        st.error("Backend offline")
    elif uploaded:
        name = Path(uploaded.name).name
        if not name or name in {".", ".."} or name != uploaded.name:
            st.error("Use a plain file name")
        else:
            payload = {
                "path": name,
                "content_b64": base64.b64encode(uploaded.getvalue()).decode("ascii"),
            }
            try:
                response = httpx.put(api("/v1/sandbox/file"), json=payload, timeout=60)
                checked(response)
                st.success(f"Saved {name}")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    entries: list[dict] = []
    if api_ok:
        try:
            response = httpx.get(api("/v1/sandbox/files"), timeout=30)
            checked(response)
            entries = response.json().get("entries", [])
        except Exception as exc:
            st.caption(f"Cannot list VM sandbox: {exc}")

    dirs = [entry for entry in entries if entry.get("is_dir")]
    files = [entry for entry in entries if not entry.get("is_dir")]
    if dirs:
        st.caption("Directories: " + ", ".join(entry["name"] + "/" for entry in dirs))
    if not files:
        st.caption("No files yet")
    for entry in files:
        name = entry["name"]
        with st.expander(name):
            try:
                response = httpx.get(api("/v1/sandbox/file"), params={"path": name}, timeout=30)
                checked(response)
                data = response.json()
                st.code((data.get("text") or "")[:8000], language=guess_lang(name))
                st.download_button(
                    "Download",
                    data=base64.b64decode(data.get("content_b64") or ""),
                    file_name=name,
                    key=f"dl_{name}",
                )
            except Exception as exc:
                st.caption(str(exc))

if prompt := st.chat_input("Message the sandbox…", disabled=not model_ok):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.spinner("thinking…"):
        try:
            reply = send(prompt)
        except Exception as exc:
            reply = f"Error: {exc}"
    st.session_state.messages.append({"role": "assistant", "content": reply})
    st.rerun()
