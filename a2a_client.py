"""Our side of A2A: discover the remote agent, send it a message, follow its task.

Note what we do NOT know here: the remote agent's model, prompt or rules.
We know only its card (name, skills, endpoint) and the protocol.
"""
from __future__ import annotations

import uuid
from typing import AsyncIterator

import httpx
from google.protobuf.json_format import MessageToDict

from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_message_text, get_text_parts
from a2a.types import Message, Part, Role, SendMessageRequest, TaskState

from config import A2A_URL


async def fetch_card(base_url: str = A2A_URL) -> dict:
    async with httpx.AsyncClient(timeout=10) as http:
        card = await A2ACardResolver(http, base_url).get_agent_card()
    return MessageToDict(card)


def _state_name(state: int) -> str:
    return TaskState.Name(state).replace("TASK_STATE_", "").lower()


async def ask_remote_agent(text: str, base_url: str = A2A_URL) -> AsyncIterator[dict]:
    """Send one message; yield simple dicts for every protocol event we receive."""
    client = await create_client(base_url, client_config=ClientConfig(streaming=True,
                                 httpx_client=httpx.AsyncClient(timeout=120)))
    msg = Message(message_id=str(uuid.uuid4()), role=Role.ROLE_USER, parts=[Part(text=text)])
    try:
        async for ev in client.send_message(SendMessageRequest(message=msg)):
            if ev.HasField("task"):
                t = ev.task
                yield {"kind": "task", "task_id": t.id, "state": _state_name(t.status.state)}
                for a in t.artifacts:
                    yield _artifact(a)
            elif ev.HasField("status_update"):
                su = ev.status_update
                yield {"kind": "status", "task_id": su.task_id, "state": _state_name(su.status.state),
                       "message": get_message_text(su.status.message) if su.status.HasField("message") else ""}
            elif ev.HasField("artifact_update"):
                yield _artifact(ev.artifact_update.artifact)
            elif ev.HasField("message"):
                yield {"kind": "message", "text": get_message_text(ev.message)}
    finally:
        await client.close()


def _artifact(a) -> dict:
    data = [MessageToDict(p.data) for p in a.parts if p.HasField("data")]
    return {"kind": "artifact", "name": a.name, "text": "\n".join(get_text_parts(a.parts)),
            "data": data[0] if data else None}


if __name__ == "__main__":
    import asyncio, json

    async def main():
        print(json.dumps(await fetch_card(), indent=1)[:600])
        async for e in ask_remote_agent(
                "Client C001, risk profile 2, age 64, not accredited, total SGD 830,000. "
                "Proposed after change: HGBF 45%, SGDMM 15%, GEIF 10%, ATGF 30%. This raises risk."):
            print(e)
    asyncio.run(main())
