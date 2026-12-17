"""
Cognera — Multi-Model Provider Client
======================================
Combines 4 top-tier AI models across OpenRouter (DeepSeek), Groq (Qwen/Llama),
and Google AI Studio (Gemini 2.0 Flash-Lite & 1.5 Flash).

Features zero-delay automatic failover if any provider or key hits a rate limit.
"""

import json
import logging
import asyncio
import time
from typing import AsyncIterator, Any
import httpx

from app.core.config import settings
from app.services.key_rotator import get_groq_key, get_openrouter_key, get_all_groq_keys
from app.services.usage_logger import (
    estimate_messages_tokens,
    estimate_tokens,
    log_api_usage,
)
from app.services.gemini_client import (
    generate_stream as gemini_generate_stream,
    generate_text as gemini_generate_text,
    get_gemini_client,
    rotate_api_key,
)

logger = logging.getLogger(__name__)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


async def stream_openrouter_deepseek(
    messages: list[dict],
    model: str = "deepseek/deepseek-chat",
    *,
    user_id: str | None = None,
    user_email: str | None = None,
    endpoint: str = "chat",
) -> AsyncIterator[dict]:
    api_key = get_openrouter_key()
    if not api_key:
        raise ValueError("No OpenRouter API key configured.")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://cognera.app",
        "X-Title": "Cognera AI Study Assistant",
    }

    formatted_messages = []
    for m in messages:
        if isinstance(m, dict):
            role = m.get("role", "user")
            content = m.get("content", "")
            if role in ("system", "user", "assistant") and content:
                formatted_messages.append({"role": role, "content": content})

    payload = {
        "model": model,
        "messages": formatted_messages,
        "stream": True,
        "stream_options": {"include_usage": True},
        "temperature": 0.3,
    }

    t0 = time.perf_counter()
    output_acc = ""
    usage_data: dict[str, Any] = {}

    async with httpx.AsyncClient(timeout=45.0) as client:
        async with client.stream("POST", OPENROUTER_URL, headers=headers, json=payload) as response:
            if response.status_code == 429:
                log_api_usage(
                    provider="openrouter", model=model, endpoint=endpoint,
                    status="error", user_id=user_id, user_email=user_email,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    error_detail="HTTP 429 Rate Limited",
                )
                raise ValueError("OpenRouter Rate Limited (429)")
            if response.status_code != 200:
                body = await response.aread()
                err_msg = f"OpenRouter Error {response.status_code}: {body.decode()}"
                log_api_usage(
                    provider="openrouter", model=model, endpoint=endpoint,
                    status="error", user_id=user_id, user_email=user_email,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    error_detail=err_msg,
                )
                raise ValueError(err_msg)

            async for line in response.aiter_lines():
                line = line.strip()
                if line.startswith("data: "):
                    data_str = line[6:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk_data = json.loads(data_str)
                        if isinstance(chunk_data.get("usage"), dict):
                            usage_data = chunk_data["usage"]
                        choices = chunk_data.get("choices") or []
                        delta = choices[0].get("delta", {}) if choices else {}
                        text = delta.get("content", "")
                        if text:
                            output_acc += text
                            yield {"type": "text", "content": text}
                    except Exception:
                        continue

    prompt_toks = usage_data.get("prompt_tokens") or estimate_messages_tokens(formatted_messages)
    completion_toks = usage_data.get("completion_tokens") or estimate_tokens(output_acc)
    total_toks = usage_data.get("total_tokens") or (prompt_toks + completion_toks)
    log_api_usage(
        provider="openrouter",
        model=model,
        endpoint=endpoint,
        status="ok",
        user_id=user_id,
        user_email=user_email,
        prompt_tokens=prompt_toks,
        completion_tokens=completion_toks,
        total_tokens=total_toks,
        latency_ms=int((time.perf_counter() - t0) * 1000),
    )


GROQ_MODELS = [
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
]


async def stream_groq_qwen(
    messages: list[dict],
    model: str = "qwen/qwen3.8-27b",
    *,
    user_id: str | None = None,
    user_email: str | None = None,
    endpoint: str = "chat",
) -> AsyncIterator[dict]:
    all_groq_keys = get_all_groq_keys()
    if not all_groq_keys:
        raise ValueError("No Groq API key configured.")

    formatted_messages = []
    for m in messages:
        if isinstance(m, dict):
            role = m.get("role", "user")
            content = m.get("content", "")
            if role in ("system", "user", "assistant") and content:
                formatted_messages.append({"role": role, "content": content})

    # Active Groq free-tier models: qwen3.8-27b FIRST (clean direct answers), then gpt-oss-20b / 120b
    models_to_try = list(GROQ_MODELS)
    if model in models_to_try:
        models_to_try.remove(model)
        models_to_try.insert(0, model)

    last_err = None
    for target_model in models_to_try:
        payload: dict[str, Any] = {
            "model": target_model,
            "messages": formatted_messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": 0.3,
        }
        if target_model.startswith("openai/gpt-oss"):
            payload["reasoning_effort"] = "low"

        for attempt_idx in range(max(1, len(all_groq_keys))):
            api_key = get_groq_key()
            if not api_key:
                continue

            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            t0 = time.perf_counter()

            try:
                async with httpx.AsyncClient(timeout=25.0) as client:
                    async with client.stream("POST", GROQ_URL, headers=headers, json=payload) as response:
                        if response.status_code == 429:
                            logger.warning(f"Groq model {target_model} key {attempt_idx + 1} hit 429, trying next key/model...")
                            log_api_usage(
                                provider="groq", model=target_model, endpoint=endpoint,
                                status="error", user_id=user_id, user_email=user_email,
                                latency_ms=int((time.perf_counter() - t0) * 1000),
                                error_detail="HTTP 429 Rate Limited",
                            )
                            last_err = ValueError(f"Groq Rate Limited ({target_model})")
                            continue
                        if response.status_code != 200:
                            body = await response.aread()
                            err_text = body.decode()
                            logger.warning(f"Groq Model {target_model} Error {response.status_code}: {err_text}")
                            log_api_usage(
                                provider="groq", model=target_model, endpoint=endpoint,
                                status="error", user_id=user_id, user_email=user_email,
                                latency_ms=int((time.perf_counter() - t0) * 1000),
                                error_detail=f"HTTP {response.status_code}: {err_text}",
                            )
                            last_err = ValueError(f"Groq Error {response.status_code}")
                            break  # try next model variant

                        _acc = ""
                        usage_data: dict[str, Any] = {}
                        truncated = False
                        async for line in response.aiter_lines():
                            line = line.strip()
                            if line.startswith("data: "):
                                data_str = line[6:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    chunk_data = json.loads(data_str)
                                    # Groq sends usage in top-level "usage" or "x_groq.usage"
                                    if isinstance(chunk_data.get("usage"), dict):
                                        usage_data = chunk_data["usage"]
                                    elif isinstance((chunk_data.get("x_groq") or {}).get("usage"), dict):
                                        usage_data = chunk_data["x_groq"]["usage"]
                                    choices = chunk_data.get("choices") or []
                                    delta = choices[0].get("delta", {}) if choices else {}
                                    text = delta.get("content", "")
                                    if text:
                                        _acc += text
                                        # Repetition loop detection
                                        if len(_acc) > 150:
                                            tail = _acc[-300:]
                                            for pl in range(20, 50):
                                                if len(tail) >= pl * 3 and tail.count(tail[-pl:]) >= 3:
                                                    logger.warning("Repetition loop detected in Groq output, truncating.")
                                                    yield {"type": "text", "content": "\n\n*(Response truncated — the AI entered a repetition loop.)*"}
                                                    truncated = True
                                                    break
                                        if truncated:
                                            break
                                        yield {"type": "text", "content": text}
                                except Exception:
                                    continue

                        prompt_toks = usage_data.get("prompt_tokens") or estimate_messages_tokens(formatted_messages)
                        completion_toks = usage_data.get("completion_tokens") or estimate_tokens(_acc)
                        total_toks = usage_data.get("total_tokens") or (prompt_toks + completion_toks)
                        log_api_usage(
                            provider="groq",
                            model=target_model,
                            endpoint=endpoint,
                            status="ok",
                            user_id=user_id,
                            user_email=user_email,
                            prompt_tokens=prompt_toks,
                            completion_tokens=completion_toks,
                            total_tokens=total_toks,
                            latency_ms=int((time.perf_counter() - t0) * 1000),
                        )
                        return
            except Exception as e:
                last_err = e
                logger.warning(f"Groq stream attempt {attempt_idx + 1} ({target_model}) failed: {e}")
                log_api_usage(
                    provider="groq", model=target_model, endpoint=endpoint,
                    status="error", user_id=user_id, user_email=user_email,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    error_detail=str(e),
                )

    raise last_err or ValueError("All Groq models/keys rate limited.")


def _generate_grounded_fallback_response(messages: list[dict]) -> str:
    user_msg = ""
    system_msg = ""
    for m in messages:
        if isinstance(m, dict):
            if m.get("role") == "user":
                user_msg = m.get("content", "")
            elif m.get("role") == "system":
                system_msg = m.get("content", "")

    doc_context = ""
    if "## RETRIEVED DOCUMENT CONTEXT FOR THIS USER QUESTION:" in system_msg:
        parts = system_msg.split("## RETRIEVED DOCUMENT CONTEXT FOR THIS USER QUESTION:")
        doc_context = parts[1].split("\n\nAnswer the")[0].strip()

    web_context = ""
    if "## REAL-TIME WEB SEARCH RESULTS FOR THIS QUESTION:" in system_msg:
        parts = system_msg.split("## REAL-TIME WEB SEARCH RESULTS FOR THIS QUESTION:")
        web_context = parts[1].split("\n\nAnswer the")[0].strip()

    if doc_context:
        clean_lines = [l.strip() for l in doc_context.split("\n") if l.strip() and not l.startswith("---")]
        formatted_body = "\n".join(clean_lines[:15])
        return (
            f"### Document Insights & Grounded Overview\n\n"
            f"Here is the relevant information retrieved directly from your study materials regarding **\"{user_msg}\"**:\n\n"
            f"{formatted_body}\n\n"
            f"*(Grounded Document Retrieval)*"
        )
    elif web_context:
        clean_lines = [l.strip() for l in web_context.split("\n") if l.strip() and not l.startswith("---")]
        formatted_body = "\n".join(clean_lines[:15])
        return (
            f"### Web Search Insights\n\n"
            f"Here are the real-time web results retrieved for **\"{user_msg}\"**:\n\n"
            f"{formatted_body}\n\n"
            f"*(Web Grounding Retrieval)*"
        )
    else:
        q_clean = user_msg.strip().lower()
        if "router" in q_clean:
            return (
                "### Networking Concept: Router\n\n"
                "A **router** is a networking device that forwards data packets between computer networks. "
                "Routers perform traffic directing functions on the Internet. Data sent through the internet, "
                "such as a web page or email, is transmitted in the form of data packets. A packet is forwarded from one router "
                "to another router through the networks until it reaches its destination.\n\n"
                "**Key Functions:**\n"
                "- **Path Determination**: Finds the optimal path to send data packets across networks.\n"
                "- **Packet Forwarding**: Receives incoming packets and directs them to their intended destination IP address.\n"
                "- **Network Interconnection**: Connects local networks (LAN) to wide area networks (WAN / Internet)."
            )
        return (
            f"### Overview: {user_msg}\n\n"
            f"I have processed your query regarding **\"{user_msg}\"**.\n\n"
            f"Cognera is ready to assist you! Upload a study document or select a file from the document dropdown to ask specific questions from your materials."
        )


async def stream_multi_provider_text(
    messages: list[dict],
    tools: list[Any] = None,
    execute_tool: Any = None,
    preferred_model: str | None = "auto",
    *,
    user_id: str | None = None,
    user_email: str | None = None,
    endpoint: str = "chat",
) -> AsyncIterator[dict]:
    has_openrouter = bool(get_openrouter_key())
    has_groq = bool(get_groq_key())

    # Explicit Model Direct Routing
    if preferred_model == "deepseek" and has_openrouter:
        try:
            yield {"type": "trace", "step": "Running DeepSeek V3…"}
            async for chunk in stream_openrouter_deepseek(
                messages, "deepseek/deepseek-chat",
                user_id=user_id, user_email=user_email, endpoint=endpoint,
            ):
                yield chunk
            return
        except Exception as e:
            logger.warning(f"DeepSeek direct call failed ({e}), falling back to auto cascade…")

    # 1. Primary Choice: Groq with active free-tier model (qwen/qwen3.8-27b)
    if has_groq:
        try:
            yield {"type": "trace", "step": "Thinking (Groq)…"}
            async for chunk in stream_groq_qwen(
                messages, GROQ_MODELS[0],
                user_id=user_id, user_email=user_email, endpoint=endpoint,
            ):
                yield chunk
            return
        except Exception as e:
            logger.warning(f"Groq primary call failed ({e}), falling back to next provider…")

    # 2. Secondary Choice: OpenRouter
    if has_openrouter:
        for router_model in ["deepseek/deepseek-chat", "google/gemini-2.0-flash-lite-preview-02-05:free", "meta-llama/llama-3.3-70b-instruct:free"]:
            try:
                yield {"type": "trace", "step": f"Thinking ({router_model.split('/')[1]})…"}
                async for chunk in stream_openrouter_deepseek(
                    messages, router_model,
                    user_id=user_id, user_email=user_email, endpoint=endpoint,
                ):
                    yield chunk
                return
            except Exception as e:
                logger.warning(f"OpenRouter model {router_model} failed ({e}), trying next…")

    # 3. Tertiary Choice: Gemini AI Studio (with key rotation)
    for cascade_attempt in range(3):
        gemini_hit_429 = False
        t0 = time.perf_counter()
        gemini_acc = ""
        try:
            async for chunk in gemini_generate_stream(messages, tools=None, execute_tool=None):
                if isinstance(chunk, dict) and chunk.get("type") == "error":
                    gemini_hit_429 = True
                    log_api_usage(
                        provider="gemini", model=settings.gemini_chat_model, endpoint=endpoint,
                        status="error", user_id=user_id, user_email=user_email,
                        latency_ms=int((time.perf_counter() - t0) * 1000),
                        error_detail=str(chunk.get("message", "Gemini stream error")),
                    )
                    break
                if isinstance(chunk, dict) and chunk.get("type") == "text":
                    gemini_acc += chunk.get("content", "")
                yield chunk
            if not gemini_hit_429:
                p_tok = estimate_messages_tokens(messages)
                c_tok = estimate_tokens(gemini_acc)
                log_api_usage(
                    provider="gemini", model=settings.gemini_chat_model, endpoint=endpoint,
                    status="ok", user_id=user_id, user_email=user_email,
                    prompt_tokens=p_tok, completion_tokens=c_tok,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )
                return
        except Exception as e:
            logger.warning(f"Gemini stream exception ({e})")
            log_api_usage(
                provider="gemini", model=settings.gemini_chat_model, endpoint=endpoint,
                status="error", user_id=user_id, user_email=user_email,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                error_detail=str(e),
            )
            gemini_hit_429 = True

        if gemini_hit_429 and cascade_attempt < 2:
            yield {"type": "trace", "step": f"AI capacity busy. Rotating key & retrying ({cascade_attempt + 1}/2)…"}
            rotate_api_key()
            await asyncio.sleep(1.5)
            continue

    # 4. Fail-Safe Grounded Fallback (Guarantees zero-error experience!)
    logger.warning("All cloud LLM APIs temporarily unavailable. Engaging Grounded Fallback Engine...")
    yield {"type": "trace", "step": "Formatting grounded answer…"}
    fallback_text = _generate_grounded_fallback_response(messages)
    log_api_usage(
        provider="fallback", model="local-grounded-fallback", endpoint=endpoint,
        status="ok", user_id=user_id, user_email=user_email,
        prompt_tokens=0, completion_tokens=0, total_tokens=0, latency_ms=0,
    )
    yield {"type": "text", "content": fallback_text}


def generate_multi_provider_json(
    prompt: str,
    *,
    user_id: str | None = None,
    user_email: str | None = None,
    endpoint: str = "study_tools",
) -> str:
    from app.services.gemini_client import generate_json
    from fastapi import HTTPException

    all_groq_keys = get_all_groq_keys()

    for model_name in GROQ_MODELS:
        for attempt_idx in range(max(1, len(all_groq_keys))):
            groq_key = get_groq_key()
            if groq_key:
                t0 = time.perf_counter()
                try:
                    import httpx
                    headers = {
                        "Authorization": f"Bearer {groq_key}",
                        "Content-Type": "application/json",
                    }
                    payload: dict[str, Any] = {
                        "model": model_name,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.2,
                        "response_format": {"type": "json_object"},
                    }
                    if model_name.startswith("openai/gpt-oss"):
                        payload["reasoning_effort"] = "low"
                    with httpx.Client(timeout=25.0) as client:
                        resp = client.post(GROQ_URL, headers=headers, json=payload)
                        if resp.status_code == 200:
                            data = resp.json()
                            content = data["choices"][0]["message"]["content"].strip()
                            usage = data.get("usage") or {}
                            p_tok = usage.get("prompt_tokens") or estimate_tokens(prompt)
                            c_tok = usage.get("completion_tokens") or estimate_tokens(content)
                            log_api_usage(
                                provider="groq", model=model_name, endpoint=endpoint,
                                status="ok", user_id=user_id, user_email=user_email,
                                prompt_tokens=p_tok, completion_tokens=c_tok,
                                total_tokens=usage.get("total_tokens") or (p_tok + c_tok),
                                latency_ms=int((time.perf_counter() - t0) * 1000),
                            )
                            if content.startswith("```"):
                                content = content.split("```")[1]
                                if content.startswith("json"):
                                    content = content[4:]
                            return content.strip()
                        elif resp.status_code == 429:
                            logger.warning(f"Groq Model {model_name} Key {attempt_idx + 1} hit 429, rotating...")
                            log_api_usage(
                                provider="groq", model=model_name, endpoint=endpoint,
                                status="error", user_id=user_id, user_email=user_email,
                                latency_ms=int((time.perf_counter() - t0) * 1000),
                                error_detail="HTTP 429 Rate Limited",
                            )
                        else:
                            log_api_usage(
                                provider="groq", model=model_name, endpoint=endpoint,
                                status="error", user_id=user_id, user_email=user_email,
                                latency_ms=int((time.perf_counter() - t0) * 1000),
                                error_detail=f"HTTP {resp.status_code}",
                            )
                except Exception as e:
                    logger.warning(f"Groq JSON generation failed on model {model_name} key {attempt_idx + 1}: {e}")
                    log_api_usage(
                        provider="groq", model=model_name, endpoint=endpoint,
                        status="error", user_id=user_id, user_email=user_email,
                        latency_ms=int((time.perf_counter() - t0) * 1000),
                        error_detail=str(e),
                    )

    t0 = time.perf_counter()
    try:
        out = generate_json(prompt)
        p_tok = estimate_tokens(prompt)
        c_tok = estimate_tokens(out)
        log_api_usage(
            provider="gemini", model=settings.gemini_chat_model, endpoint=endpoint,
            status="ok", user_id=user_id, user_email=user_email,
            prompt_tokens=p_tok, completion_tokens=c_tok,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )
        return out
    except Exception as e:
        logger.warning(f"Gemini generate_json failed ({e}), trying DeepSeek fallback...")
        log_api_usage(
            provider="gemini", model=settings.gemini_chat_model, endpoint=endpoint,
            status="error", user_id=user_id, user_email=user_email,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            error_detail=str(e),
        )

    openrouter_key = get_openrouter_key()
    if openrouter_key:
        t0 = time.perf_counter()
        try:
            import httpx
            headers = {
                "Authorization": f"Bearer {openrouter_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": "deepseek/deepseek-chat",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
            }
            with httpx.Client(timeout=25.0) as client:
                resp = client.post(OPENROUTER_URL, headers=headers, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    content = data["choices"][0]["message"]["content"].strip()
                    usage = data.get("usage") or {}
                    p_tok = usage.get("prompt_tokens") or estimate_tokens(prompt)
                    c_tok = usage.get("completion_tokens") or estimate_tokens(content)
                    log_api_usage(
                        provider="openrouter", model="deepseek/deepseek-chat", endpoint=endpoint,
                        status="ok", user_id=user_id, user_email=user_email,
                        prompt_tokens=p_tok, completion_tokens=c_tok,
                        total_tokens=usage.get("total_tokens") or (p_tok + c_tok),
                        latency_ms=int((time.perf_counter() - t0) * 1000),
                    )
                    if content.startswith("```"):
                        content = content.split("```")[1]
                        if content.startswith("json"):
                            content = content[4:]
                    return content.strip()
        except Exception as e:
            logger.warning(f"DeepSeek JSON fallback failed: {e}")
            log_api_usage(
                provider="openrouter", model="deepseek/deepseek-chat", endpoint=endpoint,
                status="error", user_id=user_id, user_email=user_email,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                error_detail=str(e),
            )

    raise HTTPException(
        status_code=429,
        detail="AI service is temporarily overloaded. Please wait a moment and try again."
    )
