"""Run one turn from the terminal and print the trace. Needs the A2A agent running.

    .venv/bin/python smoke.py C001 smoke-1 "What does Mei Lin hold?"
"""
import asyncio
import json
import sys

from langchain_core.messages import HumanMessage

from runtime import Runtime


async def main(client_id: str, thread: str, text: str):
    rt = await Runtime().start()
    try:
        cfg = {"configurable": {"thread_id": thread}}
        async for mode, chunk in rt.graph.astream(
                {"messages": [HumanMessage(text)], "client_id": client_id, "rm_id": "RM-07"}, cfg,
                stream_mode=["custom"]):
            ev = dict(chunk)
            ev.pop("t", None)
            print(json.dumps(ev, default=str)[:400])
        state = await rt.graph.aget_state(cfg)
        print("\nANSWER:\n" + state.values["messages"][-1].content)
    finally:
        await rt.stop()


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:4]))
