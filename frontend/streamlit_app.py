from __future__ import annotations

import os
import requests
import streamlit as st

API_URL = os.getenv("LIFEOS_API_URL", "http://localhost:8000")

st.set_page_config(page_title="LifeOS Agent", page_icon="🧠", layout="wide")

st.title("🧠 LifeOS — Agentic Daily Planner")
st.caption("Tool-calling agents collect your daily context, SummarizerAgent minimizes sensitive text, then an LLM planner turns it into an action plan.")

with st.sidebar:
    st.header("Setup")
    st.write("Start the backend first. You can now sync through MCP-style tools instead of manually loading emails.")

    if st.button("Sync My Day (MCP-style)", type="primary", use_container_width=True):
        try:
            response = requests.post(f"{API_URL}/sync/today", params={"reset": True}, timeout=60)
            st.success(response.json())
        except Exception as exc:
            st.error(f"Could not sync today: {exc}")

    if st.button("Load sample data (legacy)", use_container_width=True):
        try:
            response = requests.post(f"{API_URL}/ingest/sample", timeout=30)
            st.success(response.json())
        except Exception as exc:
            st.error(f"Could not reach backend: {exc}")

    st.divider()
    st.subheader("Upload text document")
    uploaded = st.file_uploader("Upload .txt file", type=["txt"])
    if uploaded and st.button("Ingest document", use_container_width=True):
        files = {"file": (uploaded.name, uploaded.getvalue(), "text/plain")}
        response = requests.post(f"{API_URL}/upload/document", files=files, timeout=30)
        st.success(response.json())

    st.divider()
    st.caption("Tip: Add OPENAI_API_KEY in .env to make the planner use a real LLM. Without it, LifeOS runs in deterministic demo mode.")
    if st.button("Show MCP/Privacy status", use_container_width=True):
        try:
            response = requests.get(f"{API_URL}/mcp/status", timeout=15)
            st.json(response.json())
        except Exception as exc:
            st.error(f"Status failed: {exc}")

agentic_tab, brief_tab, ask_tab, tasks_tab = st.tabs(["Agentic Day", "Daily Brief V1", "Ask LifeOS", "Tasks"])


def render_brief(data: dict) -> None:
    st.success(data.get("headline", "Daily brief ready"))
    st.caption(f"LLM mode: {data.get('llm_mode', 'demo')}")

    if data.get("missing_information"):
        st.warning("Missing information: " + ", ".join(data.get("missing_information", [])))

    col1, col2 = st.columns([1.2, 1])
    with col1:
        st.markdown("### Today’s Focus")
        for item in data.get("focus_items", []):
            st.markdown(f"**{item.get('title', 'Untitled action')}**")
            st.write(f"Priority: `{item.get('priority')}` | Due: `{item.get('due_date')}`")
            st.caption(item.get("reason"))
            st.divider()

    with col2:
        st.markdown("### Suggested Schedule")
        for slot in data.get("suggested_schedule", []):
            st.markdown(f"**{slot.get('time')}** — {slot.get('title')}")
            st.caption(slot.get("reason"))

        st.markdown("### Draft Replies")
        for draft in data.get("drafts", []):
            with st.expander(draft.get("subject", "Draft reply")):
                if draft.get("to"):
                    st.caption(f"To: {draft.get('to')}")
                st.write(draft.get("body"))

    if data.get("privacy_report"):
        st.markdown("### Privacy & Token-Saving Report")
        st.json(data.get("privacy_report"))

    st.markdown("### Agent Trace")
    if data.get("agent_trace"):
        st.dataframe(data.get("agent_trace"), use_container_width=True)
    else:
        st.caption("No agent trace available.")

    st.markdown("### Document Retrieval Trace")
    for source in data.get("retrieval_trace", []):
        metadata = source.get("metadata", {}) if isinstance(source, dict) else {}
        label = f"{metadata.get('type', 'source')} | score {source.get('score')}" if isinstance(source, dict) else "source"
        with st.expander(label):
            st.write(source.get("text") if isinstance(source, dict) else source)
            if metadata:
                st.json(metadata)


with agentic_tab:
    st.subheader("Ask: What do I have today?")
    st.write("This version uses specialized agents + MCP-style or external MCP HTTP tools + SummarizerAgent + an LLM planner.")
    col_a, col_b = st.columns([1, 1])
    with col_a:
        if st.button("1) Sync live context", use_container_width=True):
            try:
                response = requests.post(f"{API_URL}/sync/today", params={"reset": True}, timeout=60)
                st.success(response.json())
            except Exception as exc:
                st.error(f"Sync failed: {exc}")
    with col_b:
        if st.button("2) Generate Agentic Daily Plan", type="primary", use_container_width=True):
            try:
                response = requests.post(f"{API_URL}/brief/agentic", timeout=90)
                render_brief(response.json())
            except Exception as exc:
                st.error(f"Agentic plan failed: {exc}")

with brief_tab:
    st.subheader("Generate your original daily command center")
    if st.button("Generate Daily Brief V1", type="primary"):
        try:
            response = requests.post(f"{API_URL}/brief", timeout=60)
            render_brief(response.json())
        except Exception as exc:
            st.error(f"Failed to generate brief: {exc}")

with ask_tab:
    st.subheader("Ask across emails, documents, notes, and calendar")
    question = st.text_input("Question", value="What do I need to send Daniel?")
    if st.button("Ask", use_container_width=True):
        try:
            response = requests.post(f"{API_URL}/ask", json={"question": question, "top_k": 8}, timeout=60)
            data = response.json()
            st.markdown("### Answer")
            st.write(data.get("answer"))
            st.markdown("### Retrieval Trace")
            for source in data.get("sources", []):
                with st.expander(f"Score {source.get('score')} | {source.get('metadata', {}).get('type')}"):
                    st.write(source.get("text"))
                    st.json(source.get("metadata"))
        except Exception as exc:
            st.error(f"Ask failed: {exc}")

with tasks_tab:
    st.subheader("Extracted Tasks")
    if st.button("Refresh tasks"):
        try:
            response = requests.get(f"{API_URL}/tasks", timeout=30)
            tasks = response.json()
            st.dataframe(tasks, use_container_width=True)
        except Exception as exc:
            st.error(f"Could not load tasks: {exc}")
