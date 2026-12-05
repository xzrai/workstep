"""Provider HTTP client, model cache, and legacy public entry points.

Protocol rules live in provider_catalog; cc-switch parsing lives in
provider_cc_switch. Existing API callers may continue importing this module.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from engines.core.base import EngineModel, EngineTestResult
from engines.core.schema import validate_api_base_url
from services.config import config_store
from engines._config.claude import CLAUDE_MODEL_MAP_ALIASES
from services.provider_protocols import PROVIDER_PROTOCOLS
from services.provider_catalog import (
    PROTOCOL_LABELS,
    PROVIDER_TYPES,
    VALID_AUTH_STYLES,
    ProviderType,
    auth_headers,
    canonical_provider_protocol,
    default_provider_protocol,
    default_provider_protocols,
    detect_provider_type,
    get_type_meta,
    list_provider_types,
    mask_api_key,
    normalize_provider_base_url,
    normalize_provider_protocol,
    normalize_provider_protocols,
    provider_basic_url,
    provider_endpoint_url,
    provider_runtime_base_url,
    select_provider_protocol,
    validate_provider_values,
)
from services.provider_cc_switch import (
    CC_SWITCH_DEFAULT_BASE_URLS,
    _cc_switch_candidate,
    _parse_cc_switch_toml,
    scan_cc_switch_candidates,
)

CC_SWITCH_DB_PATH = Path.home() / ".cc-switch" / "cc-switch.db"


def scan_cc_switch_providers() -> list[dict[str, Any]]:
    """Discover every provider application type configured in cc-switch."""
    return scan_cc_switch_candidates(CC_SWITCH_DB_PATH)


def scan_cc_switch_codex_providers() -> list[dict[str, Any]]:
    """Backward-compatible alias for scanning supported cc-switch providers."""
    return scan_cc_switch_providers()


async def fetch_models(
    provider: dict,
    transport: httpx.AsyncBaseTransport | None = None,
    protocol: str | None = None,
) -> list[EngineModel]:
    """Fetch the provider's model list using its protocol-specific path.

    ``protocol`` 指定按哪种线协议解析地址（缺省取供应商默认协议）。
    """
    protocol = select_provider_protocol(provider, protocol)
    models_url = provider_endpoint_url(provider, protocol, "models")
    # 仅模型列表兼容：先追加 /models，失败再追加 /v1/models。
    # 不改写供应商基础地址，也不影响实际引擎调用。
    fallback_url = _anthropic_models_v1_fallback(provider, protocol)
    async with httpx.AsyncClient(
        headers=auth_headers(provider, protocol),
        timeout=15,
        transport=transport,
    ) as client:
        async def get_payload(url: str) -> Any:
            response = await client.get(url)
            response.raise_for_status()
            payload = response.json()
            if protocol == "anthropic_messages" and (
                not isinstance(payload, dict) or not isinstance(payload.get("data"), list)
            ):
                raise ValueError("Incorrect response format for supplier model list")
            return payload

        try:
            payload = await get_payload(models_url)
        except (httpx.HTTPError, ValueError):
            if fallback_url is None:
                raise
            payload = await get_payload(fallback_url)

    items = payload.get("data", []) if isinstance(payload, dict) else []
    models: dict[str, EngineModel] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        model_id = item["id"]
        label = item.get("display_name") or item.get("name") or model_id
        description = item.get("description")
        models[model_id] = EngineModel(
            id=model_id,
            label=str(label),
            description=(description.strip() or None) if isinstance(description, str) else None,
        )
    return sorted(models.values(), key=lambda item: item.label.lower())


def _anthropic_models_v1_fallback(provider: dict, protocol: str) -> str | None:
    """Return the `/v1/models` retry URL for Anthropic protocol, if applicable."""
    if protocol != "anthropic_messages":
        return None
    basic = provider_basic_url(provider, protocol)
    if not basic or urlsplit(basic).path.endswith("/v1"):
        return None
    return f"{basic.rstrip('/')}/v1/models"


def saved_models(provider_id: str, protocol: str = "") -> list[EngineModel]:
    """Return the locally saved model list for a provider (no network call)."""
    entry = config_store.get_provider_models(provider_id, protocol)
    raw_models = entry.get("models") or []
    result: list[EngineModel] = []
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id:
            continue
        result.append(EngineModel(
            id=model_id,
            label=str(item.get("label") or "").strip() or model_id,
            description=item.get("description"),
            supported_reasoning_efforts=item.get("supported_reasoning_efforts"),
            is_default=bool(item.get("is_default", False)),
        ))
    return result


def save_models(
    provider: dict, models: list[EngineModel], protocol: str = ""
) -> None:
    """Persist a provider's model list in the global config (no per-project DB)."""
    from datetime import datetime, timezone

    config_store.set_provider_models(
        str(provider.get("id") or ""),
        [model.to_dict() for model in models],
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
        protocol,
    )


async def fetch_and_save_models(
    provider: dict, protocol: str | None = None
) -> list[EngineModel]:
    """Fetch a provider's model list once and persist it locally."""
    selected = select_provider_protocol(provider, protocol)
    models = await fetch_models(provider, protocol=selected)
    await asyncio.to_thread(save_models, provider, models, selected)
    return models


def require_managed_model(provider: dict, model: str) -> None:
    if config_store.managed_gateway_id and config_store.get_provider(str(provider.get('id') or '')) is None:
        raise ValueError('The selected supplier\'s authorization has expired. Please reselect the supplier.')
    if config_store.managed_gateway_id and provider.get("managed"):
        current = config_store.get_provider(str(provider.get('id') or ''))
        if (current is None
                or current.get('managed_gateway_id') != config_store.managed_gateway_id
                or any(current.get(key) != provider.get(key) for key in (
                    'api_key', 'models', 'protocol_base_urls', 'protocols', 'base_url',
                ))):
            raise ValueError('The selected supplier\'s authorization has expired. Please reselect the supplier.')
        if not current.get("enabled", True):
            raise ValueError("The selected supplier is disabled")
    if provider.get("managed") and not provider.get("enabled", True):
        raise ValueError("The selected supplier is disabled")
    if provider.get("managed") and model not in provider.get("models", []):
        raise ValueError("The selected model is not authorized by the platform vendor")


async def chat_completion(
    provider: dict,
    model: str,
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 4096,
    timeout: float = 60,
    transport: httpx.AsyncBaseTransport | None = None,
    thinking: str | None = None,
    reasoning_effort: str | None = None,
    protocol: str | None = None,
    usage_collector: dict | None = None,
) -> str:
    """One-shot OpenAI-compatible ``/chat/completions`` call (no agent machinery).

    Used by lightweight helpers like prompt enhancement: plain single-turn
    completion against the provider's chat/completions endpoint. ``thinking``
    accepts ``"disabled"`` to turn off reasoning on models that support it
    (e.g. DeepSeek); providers that reject the field fall back to a plain call.
    """
    model = (model or "").strip()
    await asyncio.to_thread(require_managed_model, provider, model)
    has_base_url = bool(
        provider.get("base_url") or provider.get("protocol_base_urls")
    )
    if not has_base_url or not model:
        raise ValueError("Supplier or model not configured")
    protocols = normalize_provider_protocols(
        provider.get("protocols") or provider.get("protocol"),
        str(provider.get("type") or "custom"),
    )
    if "openai_chat_completions" not in protocols:
        raise ValueError("This vendor does not support direct chat/completions")
    selected = select_provider_protocol(
        provider, protocol or "openai_chat_completions"
    )
    if selected != "openai_chat_completions":
        raise ValueError("This vendor does not support direct chat/completions")
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if thinking:
        payload["thinking"] = {"type": thinking}
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    url = provider_endpoint_url(provider, selected, "chat/completions")
    async with httpx.AsyncClient(
        headers=auth_headers(provider, selected),
        timeout=timeout,
        transport=transport,
    ) as client:
        response = await client.post(url, json=payload)
        if response.status_code in (400, 422) and "thinking" in payload:
            # 供应商不支持 thinking 参数：去掉后重试一次。
            payload.pop("thinking", None)
            response = await client.post(url, json=payload)
        response.raise_for_status()
        data = response.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"chat/completions response format is abnormal: {data}") from exc
    content = str(content or "")
    if not content:
        raise RuntimeError("Model did not return content, please retry")
    if usage_collector is not None:
        usage_collector.update(_response_usage(data, selected))
    return content


def _responses_text(data: Any) -> str:
    """Extract assistant text from an OpenAI Responses payload."""
    if not isinstance(data, dict):
        return ""
    direct = data.get("output_text")
    if isinstance(direct, str) and direct:
        return direct
    parts: list[str] = []
    for output in data.get("output", []):
        if not isinstance(output, dict):
            continue
        for item in output.get("content", []):
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if item.get("type") in {"output_text", "text"} and isinstance(text, str):
                parts.append(text)
    return "".join(parts)


def _response_usage(data: Any, protocol: str) -> dict:
    raw = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}

    def tokens(value: Any) -> int:
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    if protocol == "anthropic_messages":
        return {
            "input_tokens": tokens(raw.get("input_tokens")),
            "output_tokens": tokens(raw.get("output_tokens")),
            "cache_read_input_tokens": tokens(raw.get("cache_read_input_tokens")),
            "cache_creation_input_tokens": tokens(raw.get("cache_creation_input_tokens")),
            "cache_input_included": False,
        }
    if protocol == "openai_responses":
        details = raw.get("input_tokens_details") or {}
        input_key, output_key = "input_tokens", "output_tokens"
    else:
        details = raw.get("prompt_tokens_details") or {}
        input_key, output_key = "prompt_tokens", "completion_tokens"
    return {
        "input_tokens": tokens(raw.get(input_key)),
        "output_tokens": tokens(raw.get(output_key)),
        "cache_read_input_tokens": tokens(
            details.get("cached_tokens") if isinstance(details, dict) else None
        ),
        "cache_input_included": True,
    }


async def text_completion(
    provider: dict,
    model: str,
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 4096,
    timeout: float = 60,
    transport: httpx.AsyncBaseTransport | None = None,
    thinking: str | None = None,
    reasoning_effort: str | None = None,
    protocol: str | None = None,
    usage_collector: dict | None = None,
) -> str:
    """Run a one-shot text request through any configured provider protocol."""
    model = (model or "").strip()
    await asyncio.to_thread(require_managed_model, provider, model)
    has_base_url = bool(
        provider.get("base_url") or provider.get("protocol_base_urls")
    )
    if not has_base_url or not model:
        raise ValueError("Supplier or model not configured")
    selected = select_provider_protocol(provider, protocol)
    if selected == "openai_chat_completions":
        return await chat_completion(
            provider,
            model,
            messages,
            max_tokens=max_tokens,
            timeout=timeout,
            transport=transport,
            thinking=thinking,
            **({"reasoning_effort": reasoning_effort} if reasoning_effort else {}),
            protocol=selected,
            usage_collector=usage_collector,
        )

    if selected == "anthropic_messages":
        system_parts = [
            str(item.get("content") or "")
            for item in messages
            if item.get("role") == "system" and item.get("content")
        ]
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "stream": False,
            "messages": [
                {"role": item["role"], "content": item.get("content") or ""}
                for item in messages
                if item.get("role") in {"user", "assistant"}
            ],
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if reasoning_effort:
            payload["thinking"] = {"type": "adaptive"}
            payload["output_config"] = {"effort": {"minimal": "low", "xhigh": "max"}.get(reasoning_effort, reasoning_effort)}
        endpoint = "messages"
    elif selected == "openai_responses":
        payload = {
            "model": model,
            "input": messages,
            "max_output_tokens": max_tokens,
            "stream": False,
        }
        if reasoning_effort:
            payload["reasoning"] = {"effort": reasoning_effort}
        endpoint = "responses"
    else:
        raise ValueError("This vendor protocol does not support single-turn text calls")

    url = provider_endpoint_url(provider, selected, endpoint)
    async with httpx.AsyncClient(
        headers=auth_headers(provider, selected),
        timeout=timeout,
        transport=transport,
    ) as client:
        response = await client.post(url, json=payload)
        response.raise_for_status()
        data = response.json()

    if selected == "anthropic_messages":
        content = data.get("content", []) if isinstance(data, dict) else []
        result = "".join(
            str(item.get("text") or "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        )
    else:
        result = _responses_text(data)
    if not result:
        raise RuntimeError("Model did not return content, please retry")
    if usage_collector is not None:
        usage_collector.update(_response_usage(data, selected))
    return result


async def test_connection(
    provider: dict,
    timeout_seconds: float = 30,
    transport: httpx.AsyncBaseTransport | None = None,
    protocol: str | None = None,
) -> EngineTestResult:
    """Probe a provider by fetching its model list with a short timeout.

    ``protocol`` 指定按哪种线协议探测（缺省取供应商默认协议）。
    """
    started = time.monotonic()
    try:
        models = await asyncio.wait_for(
            fetch_models(provider, transport=transport, protocol=protocol),
            timeout=timeout_seconds,
        )
        duration_ms = int((time.monotonic() - started) * 1000)
        return EngineTestResult(
            success=True,
            message=f"连接成功，读取到 {len(models)} 个模型",
            duration_ms=duration_ms,
        )
    except asyncio.TimeoutError:
        duration_ms = int((time.monotonic() - started) * 1000)
        return EngineTestResult(
            success=False,
            message=f"Connection test timed out after {timeout_seconds:g} seconds",
            duration_ms=duration_ms,
        )
    except httpx.HTTPStatusError as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        return EngineTestResult(
            success=False,
            message=f"Connection failed (HTTP {exc.response.status_code})",
            duration_ms=duration_ms,
        )
    except Exception as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        return EngineTestResult(
            success=False,
            message=str(exc) or "连接失败",
            duration_ms=duration_ms,
        )
