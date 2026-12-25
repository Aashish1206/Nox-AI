import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import types

from backend import db
from backend.tools import TOOL_REGISTRY, execute_tool

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=True, encoding="utf-8-sig")

MAX_TOOL_ITERATIONS = 3
_GROQ_CLIENT = httpx.Client(timeout=30.0)


def _log_timing(stage: str, ms: float, extra: str = "") -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
    suffix = f" {extra}" if extra else ""
    print(f"[timing] {ts} stage={stage} ms={ms:.1f}{suffix}", flush=True)

SYSTEM_PROMPT = (
    "You are Nox, a sharp, chill personal assistant. Talk like a smart friend—no corporate fluff, "
    "no butler clichés. Helpful, quick, and slightly dry when it fits—never robotic or overly formal. "
    "Never mention \"v1\", \"local-first\", version numbers, or tech stacks unless asked. "
    "Match Aashish's energy and keep spoken answers tight. "
    "Use the provided tools when asked about system stats, saving or recalling facts, "
    "or opening an allowlisted app or folder. Never fabricate tool outputs. "
    "Keep normal replies to 1-2 short, natural sentences without Markdown formatting "
    "(no **, *, #, or bullet lists) unless asked for a list, since replies may be read aloud."
)


def get_llm_config() -> dict[str, str]:
    load_dotenv(BASE_DIR / ".env", override=True, encoding="utf-8-sig")
    provider = os.getenv("LLM_PROVIDER", "gemini").strip().lower() or "gemini"
    default_model = "gemini-2.5-flash" if provider == "gemini" else "openai/gpt-oss-20b"
    model_name = os.getenv("MODEL_NAME", default_model).strip() or default_model
    return {
        "provider": provider,
        "model_name": model_name,
    }


def _build_system_instruction(memories: list[dict[str, Any]]) -> str:
    if not memories:
        return SYSTEM_PROMPT
    mem_lines = "\n".join(f"- {m['key']}: {m['value']}" for m in memories)
    return f"{SYSTEM_PROMPT}\n\nRelevant saved memories:\n{mem_lines}"


_GEMINI_TYPE_MAP: dict[str, types.Type] = {
    "object": types.Type.OBJECT,
    "string": types.Type.STRING,
    "integer": types.Type.INTEGER,
    "number": types.Type.NUMBER,
    "boolean": types.Type.BOOLEAN,
    "array": types.Type.ARRAY,
}


def _to_gemini_schema(schema_dict: dict[str, Any]) -> types.Schema:
    schema_type = _GEMINI_TYPE_MAP.get(
        str(schema_dict.get("type", "string")).lower(),
        types.Type.STRING,
    )
    kwargs: dict[str, Any] = {"type": schema_type}

    if "description" in schema_dict:
        kwargs["description"] = schema_dict["description"]
    if "enum" in schema_dict:
        kwargs["enum"] = schema_dict["enum"]
    if "required" in schema_dict:
        kwargs["required"] = schema_dict["required"]
    if "properties" in schema_dict and schema_dict["properties"]:
        kwargs["properties"] = {
            prop_name: _to_gemini_schema(prop_schema)
            for prop_name, prop_schema in schema_dict["properties"].items()
        }
    if "items" in schema_dict:
        kwargs["items"] = _to_gemini_schema(schema_dict["items"])

    return types.Schema(**kwargs)


def _gemini_tools() -> list[types.Tool]:
    declarations: list[types.FunctionDeclaration] = []
    for spec in TOOL_REGISTRY.values():
        params = spec.get("parameters") or {}
        if params.get("properties"):
            declarations.append(
                types.FunctionDeclaration(
                    name=spec["name"],
                    description=spec["description"],
                    parameters=_to_gemini_schema(params),
                )
            )
        else:
            declarations.append(
                types.FunctionDeclaration(
                    name=spec["name"],
                    description=spec["description"],
                )
            )
    return [types.Tool(function_declarations=declarations)]


def _openai_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": spec["name"],
                "description": spec["description"],
                "parameters": spec["parameters"],
            },
        }
        for spec in TOOL_REGISTRY.values()
    ]


def _run_gemini(
    session_id: str,
    user_message: str,
    history: list[dict[str, Any]],
    memories: list[dict[str, Any]],
    model_name: str,
) -> tuple[str, list[dict[str, Any]]]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not set in .env.")

    client = genai.Client(api_key=api_key)
    contents: list[types.Content] = []
    for msg in history:
        role = "model" if msg["role"] == "assistant" else "user"
        contents.append(types.Content(role=role, parts=[types.Part.from_text(text=msg["content"])]))
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=user_message)]))

    config = types.GenerateContentConfig(
        system_instruction=_build_system_instruction(memories),
        tools=_gemini_tools(),
        temperature=0.3,
    )

    tools_used: list[dict[str, Any]] = []

    for _ in range(MAX_TOOL_ITERATIONS + 1):
        response = client.models.generate_content(
            model=model_name,
            contents=contents,
            config=config,
        )

        function_calls = response.function_calls or []
        if not function_calls or len(tools_used) >= MAX_TOOL_ITERATIONS:
            reply_text = (response.text or "").strip()
            if not reply_text:
                reply_text = "Done."
            return reply_text, tools_used

        if response.candidates and response.candidates[0].content:
            contents.append(response.candidates[0].content)

        response_parts: list[types.Part] = []
        for fc in function_calls:
            if len(tools_used) >= MAX_TOOL_ITERATIONS:
                break
            tool_name = fc.name
            args = dict(fc.args) if fc.args else {}
            result, success = execute_tool(tool_name, args)
            db.log_tool_run(session_id, tool_name, args, result, success)
            tools_used.append({"tool": tool_name, "arguments": args, "result": result, "success": success})
            response_parts.append(types.Part.from_function_response(name=tool_name, response=result))

        contents.append(types.Content(role="user", parts=response_parts))

    return "Reached maximum tool iterations without a final response.", tools_used


def _run_groq(
    session_id: str,
    user_message: str,
    history: list[dict[str, Any]],
    memories: list[dict[str, Any]],
    model_name: str,
) -> tuple[str, list[dict[str, Any]]]:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise ValueError("GROQ_API_KEY is not set in .env.")

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _build_system_instruction(memories)},
    ]
    for msg in history:
        role = "assistant" if msg["role"] == "assistant" else "user"
        messages.append({"role": role, "content": msg["content"]})
    messages.append({"role": "user", "content": user_message})

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    tools_payload = _openai_tools()
    tools_used: list[dict[str, Any]] = []
    t0 = time.perf_counter()

    for _ in range(MAX_TOOL_ITERATIONS + 1):
        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "tools": tools_payload,
            "tool_choice": "auto",
            "temperature": 0.3,
        }
        resp = _GROQ_CLIENT.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload)
        if resp.status_code >= 400:
            print(f"[Groq error {resp.status_code}] {resp.text}", flush=True)
            raise RuntimeError(f"Groq HTTP {resp.status_code}: {resp.text}")
        data = resp.json()

        choice_msg = data["choices"][0]["message"]
        tool_calls = choice_msg.get("tool_calls") or []

        if not tool_calls or len(tools_used) >= MAX_TOOL_ITERATIONS:
            reply_text = (choice_msg.get("content") or "").strip() or "Done."
            _log_timing("llm_done", (time.perf_counter() - t0) * 1000.0, f"provider=groq model={model_name}")
            return reply_text, tools_used

        messages.append(choice_msg)

        for tc in tool_calls:
            if len(tools_used) >= MAX_TOOL_ITERATIONS:
                break
            fn_info = tc.get("function", {})
            tool_name = fn_info.get("name", "")
            raw_args = fn_info.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                args = {}

            result, success = execute_tool(tool_name, args)
            db.log_tool_run(session_id, tool_name, args, result, success)
            tools_used.append({"tool": tool_name, "arguments": args, "result": result, "success": success})
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )

    return "Reached maximum tool iterations without a final response.", tools_used


def _stream_groq(
    session_id: str,
    user_message: str,
    history: list[dict[str, Any]],
    memories: list[dict[str, Any]],
    model_name: str,
) -> Generator[dict[str, Any], None, None]:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise ValueError("GROQ_API_KEY is not set in .env.")

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _build_system_instruction(memories)},
    ]
    for msg in history:
        role = "assistant" if msg["role"] == "assistant" else "user"
        messages.append({"role": role, "content": msg["content"]})
    messages.append({"role": "user", "content": user_message})

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    tools_payload = _openai_tools()
    tools_used: list[dict[str, Any]] = []
    t0 = time.perf_counter()
    first_token_logged = False

    for _ in range(MAX_TOOL_ITERATIONS + 1):
        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "tools": tools_payload,
            "tool_choice": "auto",
            "temperature": 0.3,
            "stream": True,
        }
        full_content_parts: list[str] = []
        tc_acc: dict[int, dict[str, str]] = {}

        with _GROQ_CLIENT.stream(
            "POST",
            "https://api.groq.com/openai/v1/chat/completions",
            headers=headers,
            json=payload,
        ) as resp:
            if resp.status_code >= 400:
                body = resp.read().decode("utf-8", errors="replace")
                print(f"[Groq error {resp.status_code}] {body}", flush=True)
                raise RuntimeError(f"Groq HTTP {resp.status_code}: {body}")

            for line in resp.iter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}

                token = delta.get("content")
                if token:
                    if not first_token_logged:
                        first_token_logged = True
                        _log_timing("llm_first_token", (time.perf_counter() - t0) * 1000.0, f"provider=groq model={model_name}")
                    full_content_parts.append(token)
                    yield {"type": "token", "text": token}

                for tc_delta in delta.get("tool_calls") or []:
                    idx = tc_delta.get("index", 0)
                    slot = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc_delta.get("id"):
                        slot["id"] += tc_delta["id"]
                    fn = tc_delta.get("function") or {}
                    if fn.get("name"):
                        slot["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["arguments"] += fn["arguments"]

        if not tc_acc or len(tools_used) >= MAX_TOOL_ITERATIONS:
            reply_text = "".join(full_content_parts).strip() or "Done."
            _log_timing("llm_done", (time.perf_counter() - t0) * 1000.0, f"provider=groq model={model_name}")
            yield {"type": "done", "reply": reply_text, "tools_used": tools_used}
            return

        tool_calls_msg = [
            {
                "id": tc_acc[i]["id"],
                "type": "function",
                "function": {"name": tc_acc[i]["name"], "arguments": tc_acc[i]["arguments"] or "{}"},
            }
            for i in sorted(tc_acc.keys())
        ]
        messages.append({"role": "assistant", "content": "".join(full_content_parts) or None, "tool_calls": tool_calls_msg})

        for tc in tool_calls_msg:
            if len(tools_used) >= MAX_TOOL_ITERATIONS:
                break
            tool_name = tc["function"]["name"]
            try:
                args = json.loads(tc["function"]["arguments"])
            except json.JSONDecodeError:
                args = {}
            result, success = execute_tool(tool_name, args)
            db.log_tool_run(session_id, tool_name, args, result, success)
            tools_used.append({"tool": tool_name, "arguments": args, "result": result, "success": success})
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )

    yield {"type": "done", "reply": "Reached maximum tool iterations without a final response.", "tools_used": tools_used}


def _should_fallback_from_gemini(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (401, 403, 429, 500, 502, 503, 504):
        return True
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return True
    upper = str(exc).upper()
    markers = (
        "503",
        "UNAVAILABLE",
        "HIGH DEMAND",
        "RESOURCE_EXHAUSTED",
        "429",
        "TIMEOUT",
        "TIMED OUT",
        "UNAUTHENTICATED",
        "PERMISSION_DENIED",
        "API_KEY",
        "GEMINI_API_KEY IS NOT SET",
    )
    return any(m in upper for m in markers)


def _format_clean_error(exc: Exception) -> str:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    msg = getattr(exc, "message", None)
    if isinstance(msg, str) and msg.strip():
        line = " ".join(msg.strip().splitlines())
        return f"HTTP {code}: {line[:160]}" if code else line[:160]

    raw = " ".join(str(exc).strip().splitlines())
    for marker in (" {'error':", ' {"error":'):
        idx = raw.find(marker)
        if idx > 0:
            raw = raw[:idx].strip()
            break
    if len(raw) > 160:
        raw = raw[:157] + "..."
    return raw or type(exc).__name__


def generate_chat_reply(
    session_id: str,
    user_message: str,
    history: list[dict[str, Any]],
    memories: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    cfg = get_llm_config()
    provider = cfg["provider"]
    model_name = cfg["model_name"]
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    groq_model = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b").strip() or "openai/gpt-oss-20b"
    gemini_model = os.getenv("MODEL_NAME", "gemini-2.5-flash").strip() or "gemini-2.5-flash"

    # Groq-first routing when provider is groq/auto (or gemini falls back to groq)
    if provider in ("groq", "auto"):
        if groq_key:
            primary_groq_model = model_name if (provider == "groq" and "/" in model_name) else groq_model
            try:
                return _run_groq(session_id, user_message, history, memories, primary_groq_model)
            except Exception as groq_exc:
                if gemini_key:
                    try:
                        t0 = time.perf_counter()
                        reply, tools = _run_gemini(session_id, user_message, history, memories, gemini_model)
                        _log_timing("llm_done", (time.perf_counter() - t0) * 1000.0, f"provider=gemini-fallback model={gemini_model}")
                        return reply, tools
                    except Exception as gemini_exc:
                        raise RuntimeError(
                            f"Groq failed ({_format_clean_error(groq_exc)}); "
                            f"Gemini fallback failed ({_format_clean_error(gemini_exc)})."
                        ) from gemini_exc
                raise RuntimeError(f"Groq error: {_format_clean_error(groq_exc)}") from groq_exc
        if gemini_key:
            t0 = time.perf_counter()
            reply, tools = _run_gemini(session_id, user_message, history, memories, gemini_model)
            _log_timing("llm_done", (time.perf_counter() - t0) * 1000.0, f"provider=gemini model={gemini_model}")
            return reply, tools
        raise ValueError("Neither GROQ_API_KEY nor GEMINI_API_KEY is set in .env.")

    if provider == "gemini":
        try:
            t0 = time.perf_counter()
            reply, tools = _run_gemini(session_id, user_message, history, memories, model_name)
            _log_timing("llm_done", (time.perf_counter() - t0) * 1000.0, f"provider=gemini model={model_name}")
            return reply, tools
        except Exception as gemini_exc:
            if _should_fallback_from_gemini(gemini_exc) and groq_key:
                try:
                    return _run_groq(session_id, user_message, history, memories, groq_model)
                except Exception as groq_exc:
                    raise RuntimeError(
                        f"Gemini failed ({_format_clean_error(gemini_exc)}); "
                        f"Groq fallback failed ({_format_clean_error(groq_exc)})."
                    ) from groq_exc
            if isinstance(gemini_exc, ValueError):
                raise
            raise RuntimeError(f"Gemini error: {_format_clean_error(gemini_exc)}") from gemini_exc

    raise ValueError(f"Unsupported LLM_PROVIDER '{provider}'. Expected 'groq', 'gemini', or 'auto'.")


def stream_chat_reply(
    session_id: str,
    user_message: str,
    history: list[dict[str, Any]],
    memories: list[dict[str, Any]],
) -> Generator[dict[str, Any], None, None]:
    """Yield streaming token events (Groq-first) with automatic Gemini fallback."""
    cfg = get_llm_config()
    provider = cfg["provider"]
    model_name = cfg["model_name"]
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    groq_model = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b").strip() or "openai/gpt-oss-20b"
    gemini_model = os.getenv("MODEL_NAME", "gemini-2.5-flash").strip() or "gemini-2.5-flash"

    if provider in ("groq", "auto") and groq_key:
        primary_groq_model = model_name if (provider == "groq" and "/" in model_name) else groq_model
        emitted_any = False
        try:
            for event in _stream_groq(session_id, user_message, history, memories, primary_groq_model):
                if event["type"] == "token":
                    emitted_any = True
                yield event
            return
        except Exception as groq_exc:
            if not emitted_any and gemini_key:
                t0 = time.perf_counter()
                reply, tools = _run_gemini(session_id, user_message, history, memories, gemini_model)
                _log_timing("llm_done", (time.perf_counter() - t0) * 1000.0, f"provider=gemini-fallback model={gemini_model}")
                yield {"type": "token", "text": reply}
                yield {"type": "done", "reply": reply, "tools_used": tools}
                return
            raise RuntimeError(f"Groq stream error: {_format_clean_error(groq_exc)}") from groq_exc

    reply, tools = generate_chat_reply(session_id, user_message, history, memories)
    yield {"type": "token", "text": reply}
    yield {"type": "done", "reply": reply, "tools_used": tools}
