"""Open the long-lived things once: MCP session, short-term and long-term memory stores."""
from __future__ import annotations

import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass, field

from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.store.sqlite.aio import AsyncSqliteStore

from config import EMBED_DIMS, ROOT, RUNTIME, embed
from graph import build_graph

MCP_SERVERS = {
    "core_banking": {
        "transport": "stdio",
        "command": sys.executable,                 # same venv python
        "args": [str(ROOT / "mcp_server.py")],
    }
}


@dataclass
class Runtime:
    graph: object = None
    store: AsyncSqliteStore = None
    checkpointer: AsyncSqliteSaver = None
    mcp_session: object = None
    mcp_tools: list = field(default_factory=list)
    _stack: AsyncExitStack = field(default_factory=AsyncExitStack)

    async def start(self) -> "Runtime":
        st = self._stack
        # MCP: spawn the server process once and keep one session open.
        client = MultiServerMCPClient(MCP_SERVERS)
        self.mcp_session = await st.enter_async_context(client.session("core_banking"))
        self.mcp_tools = await load_mcp_tools(self.mcp_session)
        # Short-term memory: every graph step of every thread, in SQLite.
        self.checkpointer = await st.enter_async_context(
            AsyncSqliteSaver.from_conn_string(str(RUNTIME / "checkpoints.sqlite")))
        # Long-term memory: key-value store with vector search over the "text" field.
        self.store = await st.enter_async_context(AsyncSqliteStore.from_conn_string(
            str(RUNTIME / "memory_store.sqlite"),
            index={"dims": EMBED_DIMS, "embed": lambda texts: embed(texts, "SEMANTIC_SIMILARITY"),
                   "fields": ["text"]}))
        await self.store.setup()
        self.graph = build_graph(self.mcp_tools, self.mcp_session, self.checkpointer, self.store)
        return self

    async def stop(self) -> None:
        await self._stack.aclose()
