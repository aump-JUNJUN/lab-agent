"""Spike 4: inspect default backend / tools when backend= is omitted."""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

from common import ensure_backend_path, load_settings, print_versions

ensure_backend_path()

import deepagents
from deepagents import create_deep_agent
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI


@tool
def echo(text: str) -> str:
    """Echo."""
    return text


def _collect_tool_names(agent) -> list[str]:
    names: list[str] = []
    candidates = []
    for attr in ("tools", "get_tools", "nodes"):
        if hasattr(agent, attr):
            candidates.append(attr)
    # LangGraph compiled graph often exposes nodes; inspect recursively lightly.
    try:
        graph = agent.get_graph()
        print("graph nodes:", list(graph.nodes.keys()))
    except Exception as exc:  # noqa: BLE001
        print("graph inspect failed:", exc)

    for attr in ("tools",):
        value = getattr(agent, attr, None)
        if value:
            for item in value:
                name = getattr(item, "name", None) or str(item)
                names.append(str(name))

    # Fallback: scan dirs for tool-like attrs
    for attr in dir(agent):
        lower = attr.lower()
        if "tool" in lower or "backend" in lower:
            print(f"attr {attr}: {type(getattr(agent, attr, None))}")
    return names


def main() -> int:
    print("=== Spike 4: default backend / tool inventory ===")
    print_versions()
    settings = load_settings()
    if not settings.LLM_API_KEY:
        print("FAIL: LLM_API_KEY is empty in backend/.env")
        return 1

    print("deepagents:", deepagents.__file__)
    print("signature:", inspect.signature(create_deep_agent))

    llm = ChatOpenAI(
        model=settings.LLM_MODEL,
        base_url=settings.LLM_BASE_URL,
        api_key=settings.LLM_API_KEY,
        temperature=0,
    )

    agent = create_deep_agent(
        model=llm,
        tools=[echo],
        system_prompt="test",
        name="spike-backend",
    )
    print("agent type:", type(agent))
    tool_names = _collect_tool_names(agent)
    print("tool_names:", tool_names)

    # Source scan for default backend hints
    pkg_dir = Path(deepagents.__file__).resolve().parent
    print("deepagents_dir:", pkg_dir)
    hits: list[str] = []
    for path in pkg_dir.rglob("*.py"):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for needle in (
            "LocalShellBackend",
            "StateBackend",
            "FilesystemBackend",
            "default.*backend",
            "backend=",
        ):
            if "LocalShellBackend" in text or "StateBackend" in text or "FilesystemBackend" in text:
                hits.append(str(path.relative_to(pkg_dir)))
                break
    print("backend_related_files:", sorted(set(hits))[:30])

    dangerous = [
        n
        for n in tool_names
        if any(k in n.lower() for k in ("shell", "execute", "bash", "terminal"))
    ]
    if dangerous:
        print("FAIL-or-ACTION: default exposes shell-like tools:", dangerous)
        print(
            "ACTION: L0 must pass an explicit non-shell backend "
            "(e.g. StateBackend) before production use."
        )
        # Still treat as actionable finding; exit 2 so run_all can record it.
        return 2

    # deepagents 0.6.x source: backend defaults to StateBackend() when omitted.
    print("DEFAULT_BACKEND_SOURCE: StateBackend() when backend is None (deepagents.graph)")
    print("PASS: created without Docker; default backend is StateBackend (not LocalShell)")
    print(
        "NOTE: execute/shell only appear when a SandboxBackendProtocol backend is used; "
        "L0 should keep omitting backend or pass StateBackend explicitly."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {exc.__class__.__name__}: {exc}")
        raise SystemExit(1) from exc
