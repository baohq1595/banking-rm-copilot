"""Shared settings: one place that knows how to reach Gemini on Vertex AI.

Settings come from environment variables, or from a `.env` file next to this
one (see `.env.example`). Every agent builds its model through `chat_model()`.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).parent
DATA = ROOT / "data"
RUNTIME = ROOT / "runtime"          # sqlite files, embedding cache (git-ignored)
RUNTIME.mkdir(exist_ok=True)


def _load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env reader: KEY=VALUE lines; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), os.path.expanduser(value.strip().strip('"').strip("'")))


_load_dotenv()

PROJECT = os.getenv("GCP_PROJECT", "")
LOCATION = os.getenv("GCP_LOCATION", "global")
CHAT_MODEL = os.getenv("CHAT_MODEL", "gemini-3.8-flash")
EMBED_MODEL = os.getenv("EMBED_MODEL", "gemini-embedding-001")
EMBED_DIMS = 768
EMBED_LOCATION = os.getenv("EMBED_LOCATION", "us-central1")

A2A_PORT = int(os.getenv("A2A_PORT", "9101"))
A2A_URL = f"http://127.0.0.1:{A2A_PORT}"
UI_PORT = int(os.getenv("UI_PORT", "8765"))
DB_MCP_PORT = int(os.getenv("DB_MCP_PORT", "9102"))
DB_MCP_URL = f"http://127.0.0.1:{DB_MCP_PORT}/mcp"


def _check_settings() -> None:
    if not PROJECT:
        raise RuntimeError("Set GCP_PROJECT (in .env or the environment): the Google Cloud project with Vertex AI enabled")
    key = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if key and not Path(key).exists():
        raise RuntimeError(f"GOOGLE_APPLICATION_CREDENTIALS points to a missing file: {key}")
    # No key file set: Google auth falls back to `gcloud auth application-default login`.


@lru_cache(maxsize=4)
def chat_model():
    from langchain_google_genai import ChatGoogleGenerativeAI

    _check_settings()

    return ChatGoogleGenerativeAI(
        model=CHAT_MODEL, vertexai=True, project=PROJECT, location=LOCATION,
        thinking_level="low",   # Gemini 3 ignores temperature; keep latency down
    )


@lru_cache(maxsize=1)
def genai_client():
    from google import genai

    _check_settings()

    # The embedding model is regional; the "global" endpoint 404s on batches.
    return genai.Client(vertexai=True, project=PROJECT, location=EMBED_LOCATION)


def embed(texts: list[str], task: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
    """Turn text into vectors. Same model for documents and queries."""
    from google.genai import types

    out: list[list[float]] = []
    for i in range(0, len(texts), 50):
        resp = genai_client().models.embed_content(
            model=EMBED_MODEL, contents=texts[i:i + 50],
            config=types.EmbedContentConfig(task_type=task, output_dimensionality=EMBED_DIMS),
        )
        out.extend(e.values for e in resp.embeddings)
    return out


def text_of(msg) -> str:
    """Gemini 3 returns content as a list of parts; flatten to plain text."""
    c = getattr(msg, "content", msg)
    if isinstance(c, str):
        return c
    return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c)
