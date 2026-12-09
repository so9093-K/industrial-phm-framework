"""Explicitly configured, schema-constrained Chat/Responses-compatible explanation transport."""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class AnalysisExplanationError(RuntimeError):
    """Raised when analysis explanation input or generation fails."""


class ExplanationProviderUnavailable(AnalysisExplanationError):
    """Raised when the model server could not be reached or gave no usable reply."""


@dataclass(frozen=True, slots=True)
class ExplanationProvider:
    base_url: str = "http://127.0.0.1:9400/v1"
    model: str = "local-main"
    api_key: str | None = None
    allow_remote: bool = False
    # Explanations are written in the background. A local model that sat idle took 64 s to
    # answer its first request (its weights came back from swap), so 45 s turned that first
    # answer into the computed summary every time.
    timeout_seconds: float = 120.0
    # 이 서버에 닿지 않을 때(꺼져 있거나 응답이 없을 때) 같은 요청을 한 번 더 보낼 서버.
    fallback: ExplanationProvider | None = None

    def __post_init__(self) -> None:
        parsed = urlsplit(self.base_url)
        host = parsed.hostname or ""
        try:
            local = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
        if (
            parsed.scheme not in {"http", "https"}
            or not host
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or not parsed.path.rstrip("/").endswith("/v1")
            or (not local and (not self.allow_remote or parsed.scheme != "https"))
        ):
            raise AnalysisExplanationError("invalid configured explanation endpoint")
        if not self.model.strip() or not 0 < self.timeout_seconds <= 120:
            raise AnalysisExplanationError("invalid explanation model or timeout")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise AnalysisExplanationError("explanation provider redirect refused")


# Status codes with which a server declines a request shape rather than failing.
_UNSUPPORTED = frozenset({400, 404, 405, 422, 501})


def _poster(provider: ExplanationProvider) -> Callable[[str, dict[str, object]], object]:
    """POST one JSON request to the configured model server and read its JSON reply."""
    headers = {"Content-Type": "application/json"}
    if provider.api_key:
        headers["Authorization"] = "Bearer " + provider.api_key
    opener = build_opener(_NoRedirect())

    def post(path: str, payload: dict[str, object]) -> object:
        request = Request(
            provider.base_url.rstrip("/") + path,
            data=json.dumps(payload, ensure_ascii=False).encode(),
            headers=headers,
            method="POST",
        )
        with opener.open(request, timeout=provider.timeout_seconds) as response:
            data = response.read(2_000_001)
        if len(data) > 2_000_000:
            raise AnalysisExplanationError("explanation response exceeds limit")
        return json.loads(data)

    return post


def complete_chat(
    provider: ExplanationProvider,
    messages: list[dict[str, str]],
    *,
    max_tokens: int,
    tools: dict[str, str] | None = None,
) -> tuple[Literal["summary", "tool"], str]:
    """Read a chat answer or one argument-free analysis request from the offered tools.

    When the provider cannot be reached and has a fallback, the fallback answers instead.
    """
    try:
        return _chat(provider, messages, max_tokens=max_tokens, tools=tools)
    except ExplanationProviderUnavailable:
        if provider.fallback is None:
            raise
        return _chat(provider.fallback, messages, max_tokens=max_tokens, tools=tools)


def _chat(
    provider: ExplanationProvider,
    messages: list[dict[str, str]],
    *,
    max_tokens: int,
    tools: dict[str, str] | None = None,
) -> tuple[Literal["summary", "tool"], str]:
    payload: dict[str, object] = {
        "model": provider.model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.2,
    }
    if tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                },
            }
            for name, description in tools.items()
        ]
        payload["tool_choice"] = "auto"
    try:
        try:
            data = _poster(provider)("/chat/completions", payload)
        except HTTPError as error:
            if tools and error.code in _UNSUPPORTED:
                # A provider that declines tools can still answer from the current screen.
                return _chat(provider, messages, max_tokens=max_tokens)
            raise
        message = data["choices"][0]["message"] if isinstance(data, dict) else None
        if not isinstance(message, dict):
            raise AnalysisExplanationError("invalid chat explanation response")
        if calls := message.get("tool_calls"):
            if (
                tools
                and isinstance(calls, list)
                and len(calls) == 1
                and calls[0]["type"] == "function"
            ):
                function = calls[0]["function"]
                name = function["name"]
                if (
                    isinstance(name, str)
                    and name in tools
                    and json.loads(function["arguments"]) == {}
                ):
                    return "tool", name
            raise AnalysisExplanationError("invalid chat analysis request")
        text = message.get("content")
    except (
        HTTPError,
        URLError,
        TimeoutError,
        OSError,
        KeyError,
        IndexError,
        TypeError,
        ValueError,
    ) as error:
        raise ExplanationProviderUnavailable(
            "configured explanation provider unavailable"
        ) from error
    if not isinstance(text, str) or not text.strip():
        raise AnalysisExplanationError("empty explanation response")
    return "summary", text.strip()
