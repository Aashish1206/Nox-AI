import json
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

import uvicorn
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from backend import db
from backend.llm import generate_chat_reply, get_llm_config, stream_chat_reply
from backend.tools import list_tools
from backend.voice import synthesize_speech_bytes, transcribe_audio


def _log_timing(stage: str, ms: float, extra: str = "") -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
    suffix = f" {extra}" if extra else ""
    print(f"[timing] {ts} stage={stage} ms={ms:.1f}{suffix}", flush=True)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="jarvis-core",
    version="1.0.0",
    description="Lightweight, portable local-first Windows assistant backend.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "*",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    session_id: str = Field(default="default", min_length=1)
    message: str = Field(..., min_length=1)


class ChatResponse(BaseModel):
    reply: str
    tools_used: list[dict[str, Any]]


class SpeakRequest(BaseModel):
    text: str = Field(..., min_length=1)
    voice: str | None = None
    rate: str | None = None
    pitch: str | None = None
    volume: str | None = None


@app.get("/health")
def health() -> dict[str, Any]:
    cfg = get_llm_config()
    return {
        "status": "ok",
        "llm_provider": cfg["provider"],
        "model_name": cfg["model_name"],
        "db_path": str(db.DB_PATH),
        "tool_count": len(list_tools()),
    }


@app.get("/tools")
def get_tools() -> dict[str, Any]:
    tools = list_tools()
    return {"count": len(tools), "tools": tools}


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest) -> ChatResponse:
    history = db.get_recent_messages(req.session_id, limit=10)
    memories = db.find_relevant_memories(req.message, limit=5)

    try:
        reply, tools_used = generate_chat_reply(
            session_id=req.session_id,
            user_message=req.message,
            history=history,
            memories=memories,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LLM provider error: {exc}") from exc

    db.add_message(req.session_id, "user", req.message)
    db.add_message(req.session_id, "assistant", reply)

    return ChatResponse(reply=reply, tools_used=tools_used)


@app.get("/memories")
def get_memories() -> dict[str, Any]:
    memories = db.list_memories()
    return {"count": len(memories), "memories": memories}


@app.delete("/memories/{memory_id}")
def remove_memory(memory_id: int) -> dict[str, Any]:
    deleted = db.delete_memory(memory_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Memory {memory_id} not found.")
    return {"deleted": True, "id": memory_id}


@app.get("/sessions/{session_id}/messages")
def get_session_history(session_id: str) -> dict[str, Any]:
    messages = db.get_session_messages(session_id)
    return {"session_id": session_id, "count": len(messages), "messages": messages}


@app.post("/chat/stream")
def chat_stream(req: ChatRequest) -> StreamingResponse:
    history = db.get_recent_messages(req.session_id, limit=10)
    memories = db.find_relevant_memories(req.message, limit=5)

    def event_iter():
        try:
            for event in stream_chat_reply(
                session_id=req.session_id,
                user_message=req.message,
                history=history,
                memories=memories,
            ):
                if event["type"] == "done":
                    db.add_message(req.session_id, "user", req.message)
                    db.add_message(req.session_id, "assistant", event["reply"])
                yield json.dumps(event, ensure_ascii=False) + "\n"
        except Exception as exc:
            yield json.dumps({"type": "error", "detail": str(exc)}, ensure_ascii=False) + "\n"

    return StreamingResponse(event_iter(), media_type="application/x-ndjson")


@app.post("/voice/speak")
async def voice_speak(req: SpeakRequest) -> Response:
    audio_bytes = await synthesize_speech_bytes(
        req.text,
        voice=req.voice,
        rate=req.rate,
        pitch=req.pitch,
        volume=req.volume,
    )
    return Response(
        content=audio_bytes,
        media_type="audio/mpeg",
        headers={"Content-Length": str(len(audio_bytes))},
    )


@app.post("/voice/transcribe")
async def voice_transcribe(file: UploadFile = File(...)) -> dict[str, Any]:
    t0 = time.perf_counter()
    res = await transcribe_audio(file)
    _log_timing("stt_done", (time.perf_counter() - t0) * 1000.0, f"provider={res.get('provider')}")
    return res


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8010"))
    uvicorn.run("backend.main:app", host="127.0.0.1", port=port, reload=True)
