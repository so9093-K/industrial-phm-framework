"""Explicitly configured, schema-constrained Chat/Responses-compatible explanation transport."""

from __future__ import annotations

import ipaddress
import json
import re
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


def response_output_text(document: object) -> str:
    """The output text of a Responses API document; anything else is an error."""
    if not isinstance(document, dict):
        raise AnalysisExplanationError("OpenAI Responses API response must be a JSON object")
    output = document.get("output")
    if not isinstance(output, list):
        raise AnalysisExplanationError("OpenAI Responses API response requires output items")

    texts: list[str] = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "output_text":
                continue
            text = part.get("text")
            if isinstance(text, str) and text.strip():
                texts.append(text.strip())
    if not texts:
        raise AnalysisExplanationError("OpenAI Responses API response contained no output text")
    return "\n".join(texts)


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
_FENCED = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)
_FENCE_MARK = re.compile(r"^```(?:json)?")


def _schema_instructed(
    messages: list[dict[str, str]], schema: dict[str, object]
) -> list[dict[str, str]]:
    """The same conversation, with the answer schema stated in the system instructions."""
    rule = (
        "응답은 아래 JSON Schema를 따르는 JSON 객체 하나만 출력하세요. "
        "코드 블록 표시나 설명 문장을 붙이지 마세요.\n" + json.dumps(schema, ensure_ascii=False)
    )
    if messages and messages[0]["role"] == "system":
        return [
            {"role": "system", "content": messages[0]["content"] + "\n\n" + rule},
            *messages[1:],
        ]
    return [{"role": "system", "content": rule}, *messages]


def _json_text(text: object) -> object:
    """A JSON object from plain output, without a surrounding code fence."""
    if not isinstance(text, str):
        return text
    fenced = _FENCED.match(text)
    return fenced.group(1) if fenced else text


def _answer_object(text: str, schema: dict[str, object]) -> object:
    """The answer among the JSON values a local model wrote, in order.

    Some local servers put the schema into the prompt instead of constraining decoding; the
    model then may echo that schema before its answer, or keep writing after it. A value equal
    to the schema is not an answer. Callers still check every field of what is returned.
    """
    decoder = json.JSONDecoder()

    def unfenced(rest: str) -> str:
        # 값마다 코드 울타리('```json', '```')를 열고 닫거나, 닫지 않고 이어 쓰기도 한다.
        while rest.startswith("```"):
            rest = _FENCE_MARK.sub("", rest, count=1).lstrip()
        return rest

    rest = unfenced(text.strip())
    values: list[object] = []
    while rest and len(values) < 4:
        try:
            value, end = decoder.raw_decode(rest)
        except ValueError:
            if values:
                break
            raise
        values.append(value)
        rest = unfenced(rest[end:].lstrip())
    return next((value for value in values if value != schema), values[0])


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


def complete_json(
    provider: ExplanationProvider,
    messages: list[dict[str, str]],
    schema: dict[str, object],
    *,
    max_tokens: int = 1200,
) -> object:
    """One schema-constrained completion; Chat Completions first, Responses as fallback.

    When the provider cannot be reached and has a fallback, the fallback answers instead.
    """
    try:
        return _json(provider, messages, schema, max_tokens=max_tokens)
    except ExplanationProviderUnavailable:
        if provider.fallback is None:
            raise
        return _json(provider.fallback, messages, schema, max_tokens=max_tokens)


def _json(
    provider: ExplanationProvider,
    messages: list[dict[str, str]],
    schema: dict[str, object],
    *,
    max_tokens: int,
) -> object:
    post = _poster(provider)

    named = {"name": "phm_answer", "schema": schema, "strict": True}
    try:
        try:
            data = post(
                "/chat/completions",
                {
                    "model": provider.model,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": 0.2,
                    "response_format": {"type": "json_schema", "json_schema": named},
                },
            )
            if not isinstance(data, dict):
                raise AnalysisExplanationError("invalid chat explanation response")
            text = data["choices"][0]["message"]["content"]
        except HTTPError as error:
            # Servers without Chat schema support (or its fields) still offer Responses.
            if error.code not in _UNSUPPORTED:
                raise
            system = "\n".join(m["content"] for m in messages if m["role"] == "system")
            turns = [m for m in messages if m["role"] != "system"]
            try:
                data = post(
                    "/responses",
                    {
                        "model": provider.model,
                        "store": False,
                        "instructions": system,
                        "input": [{"role": m["role"], "content": m["content"]} for m in turns],
                        "max_output_tokens": max_tokens,
                        "text": {"format": {"type": "json_schema", **named}},
                    },
                )
                text = response_output_text(data)
            except HTTPError as fallback:
                # A model profile without structured output still answers plain Chat. The
                # schema becomes an instruction; callers still check every returned field.
                if fallback.code not in _UNSUPPORTED:
                    raise
                data = post(
                    "/chat/completions",
                    {
                        "model": provider.model,
                        "messages": _schema_instructed(messages, schema),
                        "max_tokens": max_tokens,
                        "temperature": 0.2,
                    },
                )
                if not isinstance(data, dict):
                    raise AnalysisExplanationError(
                        "invalid chat explanation response"
                    ) from fallback
                text = _json_text(data["choices"][0]["message"]["content"])
        if not isinstance(text, str) or not text.strip():
            raise AnalysisExplanationError("empty explanation response")
        return _answer_object(text, schema)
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


# Status verdicts the product never makes from a stored result; a score under its threshold
# is a distance from training data, not "normal". Negations such as "정상 판정이 아닙니다" pass.
_VERDICT = re.compile(
    r"정상\s*(?:범위|상태|작동|운전|가동|입니다|이다|으로\s*(?:판단|보))"
    r"|이상\s*(?:없음|이\s*없)"
    r"|고장\s*(?:입니다|상태|으로\s*판단)"
    r"|이상\s*징후(?:가)?\s*심각하지\s*않"
    r"|위험(?:이|도(?:가)?)?\s*(?:낮|적)"
)


def verdict_phrases(text: str) -> list[str]:
    """Status verdicts the explanation asserted although no stored result makes them."""
    return sorted({match.group() for match in _VERDICT.finditer(text)})
