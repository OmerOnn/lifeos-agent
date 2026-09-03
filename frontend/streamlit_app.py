"""LifeOS chat UI.

A thin client over the backend: it renders conversations, sources, tool traces,
the Google connection status and the stored daily brief. All logic lives in the
API, so this file has no business rules of its own.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import requests
import streamlit as st

API_URL = os.getenv("LIFEOS_API_URL", "http://localhost:8000")
TIMEOUT = 120

st.set_page_config(page_title="LifeOS", page_icon="🧠", layout="wide")


# ------------------------------------------------------------------ transport
def _session() -> requests.Session:
    if "http" not in st.session_state:
        # A requests.Session keeps the backend's httpOnly session cookie, so the
        # browser (and this app) never handle a Google token directly.
        st.session_state.http = requests.Session()
    return st.session_state.http


def api_get(path: str, **params: Any) -> Dict[str, Any]:
    response = _session().get(f"{API_URL}{path}", params=params or None, timeout=TIMEOUT)
    return _unwrap(response)


def api_post(path: str, json: Optional[Dict[str, Any]] = None, **params: Any) -> Dict[str, Any]:
    response = _session().post(
        f"{API_URL}{path}", json=json, params=params or None, timeout=TIMEOUT
    )
    return _unwrap(response)


def _unwrap(response: requests.Response) -> Dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {"_error": {"code": "bad_response", "message": response.text[:300]}}
    if response.status_code >= 400 and isinstance(body, dict):
        return {"_error": body.get("error", {"code": "http_error", "message": response.text[:300]})}
    return body if isinstance(body, dict) else {"_list": body}


def show_error(payload: Dict[str, Any]) -> bool:
    error = payload.get("_error")
    if not error:
        return False
    st.error(f"**{error.get('code', 'error')}** — {error.get('message', 'Request failed.')}")
    if error.get("details"):
        st.caption(str(error["details"])[:400])
    return True


# --------------------------------------------------------------------- panels
def render_sources(sources: List[Dict[str, Any]]) -> None:
    if not sources:
        return
    flagged = sum(1 for source in sources if source.get("injection_flags"))
    label = f"📎 Sources ({len(sources)})" + (f" — ⚠️ {flagged} flagged" if flagged else "")
    with st.expander(label):
        for index, source in enumerate(sources, start=1):
            header = f"**{index}. {source.get('source_type')}** — {source.get('label') or '—'}"
            if source.get("injection_flags"):
                header += f"  ⚠️ `{', '.join(source['injection_flags'])}`"
            st.markdown(header)
            st.caption(source.get("text", "")[:600] or "—")
            st.divider()


def render_trace(trace: List[Dict[str, Any]]) -> None:
    if not trace:
        return
    with st.expander(f"🛠️ Tool trace ({len(trace)} call(s))"):
        st.dataframe(
            [
                {
                    "agent": entry.get("agent"),
                    "tool": entry.get("tool"),
                    "arguments": str(entry.get("arguments", ""))[:80],
                    "ok": entry.get("ok"),
                    "results": entry.get("result_count"),
                    "mode": entry.get("execution_mode"),
                    "data": entry.get("data_mode"),
                    "ms": entry.get("duration_ms"),
                    "error": entry.get("error_code"),
                }
                for entry in trace
            ],
            use_container_width=True,
            hide_index=True,
        )


def render_privacy(report: Dict[str, Any]) -> None:
    if not report:
        return
    with st.expander("🔒 Privacy report"):
        columns = st.columns(4)
        columns[0].metric("Emails kept", report.get("kept_for_summary", 0))
        columns[1].metric("Filtered out", report.get("filtered_out", 0))
        columns[2].metric("Chars reduced", f"{report.get('estimated_reduction_percent', 0)}%")
        columns[3].metric("Injection flags", report.get("blocks_with_injection_flags", 0))
        st.json(report, expanded=False)


def render_errors(errors: List[Dict[str, Any]]) -> None:
    for error in errors or []:
        st.warning(f"`{error.get('tool')}` → **{error.get('code')}**: {error.get('message')}")


# -------------------------------------------------------------------- sidebar
with st.sidebar:
    st.title("🧠 LifeOS")

    health = api_get("/health")
    if not show_error(health):
        st.caption(
            f"API `{health.get('version')}` · data **{health.get('data_mode')}** · "
            f"tools **{health.get('tool_mode')}** · LLM **{health.get('llm_mode')}**"
        )

    st.subheader("Google")
    google = api_get("/auth/google/status")
    if show_error(google):
        pass
    elif google.get("connected"):
        st.success(f"Connected: {google.get('google_email')}")
        st.caption("Gmail + Calendar, read-only.")
        if st.button("Disconnect Google", use_container_width=True):
            result = api_post("/auth/google/disconnect")
            if not show_error(result):
                st.success(result.get("message", "Disconnected."))
                st.rerun()
    else:
        if google.get("needs_reauth"):
            st.warning("Google access expired or was revoked — reconnect.")
        else:
            st.info(google.get("message", "Not connected."))
        if google.get("oauth_configured"):
            st.link_button(
                "Connect Google",
                f"{API_URL}/auth/google/start",
                use_container_width=True,
                type="primary",
            )
        else:
            st.caption("Set GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET in .env first.")

    st.divider()
    st.subheader("Sync")
    if st.button("Sync now", use_container_width=True, type="primary"):
        with st.spinner("Syncing Gmail and Calendar…"):
            result = api_post("/sync/today")
        if not show_error(result):
            if result.get("ok"):
                st.success(f"Synced: {result.get('counts')}")
            else:
                st.error("Sync finished with errors.")
                render_errors(
                    [
                        item["error"]
                        for item in result.get("results", [])
                        if not item.get("ok") and item.get("error")
                    ]
                )

    status = api_get("/sync/status")
    if not show_error(status):
        for source in status.get("sources", []):
            icon = (
                "✅"
                if source.get("last_status") == "ok"
                else ("⏭️" if source.get("last_status") == "skipped" else "❌")
            )
            st.caption(f"{icon} {source['source']}: {source.get('items_written', 0)} item(s)")
            if source.get("last_error"):
                st.caption(f"↳ {source['last_error'][:120]}")

    st.divider()
    st.subheader("Upload a document")
    uploaded = st.file_uploader("txt / md / csv / json", type=["txt", "md", "csv", "json"])
    if uploaded and st.button("Index document", use_container_width=True):
        response = _session().post(
            f"{API_URL}/upload/document",
            files={"file": (uploaded.name, uploaded.getvalue(), "text/plain")},
            timeout=TIMEOUT,
        )
        result = _unwrap(response)
        if not show_error(result):
            st.success(f"Indexed {result.get('file_name')} ({result.get('chunks')} chunks)")

    st.divider()
    st.caption("WhatsApp access is a future goal — not implemented in this version.")


chat_tab, brief_tab, tasks_tab, approvals_tab = st.tabs(
    ["💬 Chat", "📋 Daily brief", "✅ Tasks", "🤝 Approvals"]
)


# ----------------------------------------------------------------------- chat
with chat_tab:
    if "conversation_id" not in st.session_state:
        st.session_state.conversation_id = None
    if "history" not in st.session_state:
        st.session_state.history = []

    header_left, header_right = st.columns([4, 1])
    header_left.caption(
        "Ask in Hebrew or English. LifeOS picks the tools it needs — "
        "it does not run every agent on every question."
    )
    if header_right.button("New chat", use_container_width=True):
        st.session_state.conversation_id = None
        st.session_state.history = []
        st.rerun()

    for message in st.session_state.history:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
            if message["role"] == "assistant":
                render_errors(message.get("errors", []))
                render_sources(message.get("sources", []))
                render_trace(message.get("agent_trace", []))
                render_privacy(message.get("privacy_report", {}))

    prompt = st.chat_input("What should I focus on today?")
    if prompt:
        st.session_state.history.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner("Thinking…"):
                result = api_post(
                    "/chat",
                    json={
                        "message": prompt,
                        "conversation_id": st.session_state.conversation_id,
                    },
                )
            if show_error(result):
                st.session_state.history.pop()
            else:
                st.session_state.conversation_id = result.get("conversation_id")
                st.markdown(result.get("answer", ""))
                st.caption(
                    f"intent `{result.get('intent')}` · routing `{result.get('routing_mode')}` · "
                    f"tools: {', '.join(result.get('tools_used') or ['none'])}"
                )
                render_errors(result.get("errors", []))
                render_sources(result.get("sources", []))
                render_trace(result.get("agent_trace", []))
                render_privacy(result.get("privacy_report", {}))
                st.session_state.history.append(
                    {
                        "role": "assistant",
                        "content": result.get("answer", ""),
                        "sources": result.get("sources", []),
                        "agent_trace": result.get("agent_trace", []),
                        "privacy_report": result.get("privacy_report", {}),
                        "errors": result.get("errors", []),
                    }
                )

    conversations = api_get("/conversations", limit=10)
    if isinstance(conversations, dict) and conversations.get("_list"):
        with st.expander("Earlier conversations"):
            for conversation in conversations["_list"]:
                columns = st.columns([5, 1])
                columns[0].write(
                    f"**{conversation.get('title') or 'Untitled'}** · "
                    f"{conversation.get('message_count')} messages"
                )
                if columns[1].button("Open", key=f"open-{conversation['id']}"):
                    messages = api_get(f"/conversations/{conversation['id']}/messages")
                    st.session_state.conversation_id = conversation["id"]
                    st.session_state.history = [
                        {
                            "role": message["role"],
                            "content": message["content"],
                            "sources": message.get("sources", []),
                            "agent_trace": message.get("tool_trace", []),
                        }
                        for message in (messages.get("_list") or [])
                    ]
                    st.rerun()


# ---------------------------------------------------------------------- brief
def render_brief(brief: Dict[str, Any]) -> None:
    st.success(brief.get("headline", "Daily brief"))
    st.caption(
        f"{brief.get('date')} · {brief.get('timezone')} · data `{brief.get('data_mode')}` · "
        f"LLM `{brief.get('llm_mode')}` · generated {brief.get('generated_at', '')[:19]}"
    )
    render_errors(brief.get("errors", []))
    if brief.get("missing_information"):
        st.warning("Missing: " + " · ".join(brief["missing_information"]))

    left, right = st.columns([1.2, 1])
    with left:
        st.markdown("### Today's focus")
        for item in brief.get("focus_items", []) or [{"title": "Nothing detected"}]:
            st.markdown(f"**{item.get('title', 'Untitled')}**")
            st.write(
                f"priority `{item.get('priority', '—')}` · due `{item.get('due_date') or '—'}`"
            )
            if item.get("reason"):
                st.caption(item["reason"])
            st.divider()

    with right:
        st.markdown("### Suggested schedule")
        st.caption(
            "Built from your real calendar — nothing is scheduled over an existing event, "
            "and LifeOS cannot write to Google Calendar."
        )
        for slot in brief.get("suggested_schedule", []):
            icon = {"event": "📅", "task": "🎯", "overflow": "⏭️"}.get(slot.get("kind"), "•")
            st.markdown(f"{icon} **{slot.get('time')}** — {slot.get('title')}")
            if slot.get("reason"):
                st.caption(slot["reason"])

        if brief.get("free_slots"):
            st.markdown("### Free windows")
            st.caption(" · ".join(slot["label"] for slot in brief["free_slots"]))

        st.markdown("### Proposed drafts")
        st.caption("Proposals only. Approve them in the Approvals tab; nothing is ever sent.")
        for draft in brief.get("drafts", []):
            with st.expander(draft.get("subject", "Draft reply")):
                st.caption(f"To: {draft.get('to')} · status `{draft.get('status', 'pending')}`")
                st.write(draft.get("body"))

    if brief.get("task_extraction"):
        extraction = brief["task_extraction"]
        st.caption(
            f"Task extraction: {len(extraction.get('created', []))} new, "
            f"{len(extraction.get('already_existed', []))} already tracked."
        )
    render_privacy(brief.get("privacy_report", {}))
    render_trace(brief.get("agent_trace", []))
    render_sources(
        [
            {
                "source_type": (chunk.get("metadata") or {}).get("type", "chunk"),
                "label": (chunk.get("metadata") or {}).get("file_name", ""),
                "text": chunk.get("text", ""),
            }
            for chunk in brief.get("retrieval_trace", [])
        ]
    )


with brief_tab:
    actions = st.columns([1, 1, 3])
    if actions[0].button("Generate now", type="primary", use_container_width=True):
        with st.spinner("Running the daily brief workflow…"):
            generated = api_post("/brief")
        if not show_error(generated):
            st.session_state.brief = generated
    if actions[1].button("Load latest", use_container_width=True):
        latest = api_get("/brief/latest")
        if latest.get("_error", {}).get("code") == "not_found":
            st.info("No stored brief yet. Generate one, or enable the scheduler.")
        elif not show_error(latest):
            st.session_state.brief = latest

    if st.session_state.get("brief"):
        render_brief(st.session_state.brief)
    else:
        st.info("Generate a brief or load the most recent stored one.")


# ---------------------------------------------------------------------- tasks
with tasks_tab:
    status_filter = st.radio(
        "Status", ["open", "completed", "dismissed", "all"], horizontal=True, index=0
    )
    tasks = api_get("/tasks", status=status_filter, limit=100)
    task_list = tasks.get("_list") if isinstance(tasks, dict) else tasks
    if isinstance(tasks, dict) and tasks.get("_error"):
        show_error(tasks)
    elif not task_list:
        st.info(f"No {status_filter} tasks.")
    else:
        for task in task_list:
            columns = st.columns([5, 1, 1])
            columns[0].markdown(
                f"**{task['title']}** · `{task['priority']}` · due `{task.get('due_date') or '—'}`"
            )
            if task.get("reason"):
                columns[0].caption(task["reason"])
            if task["status"] == "open":
                if columns[1].button("Done", key=f"done-{task['id']}"):
                    api_post(f"/tasks/{task['id']}/complete")
                    st.rerun()
                if columns[2].button("Dismiss", key=f"dismiss-{task['id']}"):
                    api_post(f"/tasks/{task['id']}/dismiss")
                    st.rerun()
            elif columns[1].button("Reopen", key=f"reopen-{task['id']}"):
                api_post(f"/tasks/{task['id']}/reopen")
                st.rerun()
            st.divider()


# ------------------------------------------------------------------ approvals
with approvals_tab:
    st.caption(
        "LifeOS proposes; you decide. Gmail and Calendar are read-only in this version, so "
        "approving an email or calendar action records the decision without sending anything."
    )
    filter_status = st.radio(
        "Show", ["pending", "approved", "rejected", "executed", "all"], horizontal=True, index=0
    )
    proposals = api_get("/proposals", status=filter_status, limit=50)
    proposal_list = proposals.get("_list") if isinstance(proposals, dict) else proposals
    if isinstance(proposals, dict) and proposals.get("_error"):
        show_error(proposals)
    elif not proposal_list:
        st.info(f"No {filter_status} proposals.")
    else:
        for proposal in proposal_list:
            with st.container(border=True):
                st.markdown(f"**{proposal['action_type']}** · `{proposal['status']}`")
                if proposal.get("explanation"):
                    st.caption(proposal["explanation"])
                st.json(proposal.get("payload", {}), expanded=False)
                if proposal.get("result"):
                    st.caption(f"Result: {proposal['result']}")
                if proposal["status"] == "pending":
                    approve, reject = st.columns(2)
                    if approve.button("Approve", key=f"approve-{proposal['id']}", type="primary"):
                        api_post(f"/proposals/{proposal['id']}/approve")
                        st.rerun()
                    if reject.button("Reject", key=f"reject-{proposal['id']}"):
                        api_post(
                            f"/proposals/{proposal['id']}/reject", json={"note": "rejected in UI"}
                        )
                        st.rerun()
