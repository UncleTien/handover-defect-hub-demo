import asyncio
from collections.abc import Callable
from decimal import Decimal

import httpx

from config.settings import Settings
from services.sensitive_data_filter import MaskingSession, SensitiveDataError


class ExtractionError(ValueError):
    def __init__(self, code: str, *, detail: str | None = None, source_row: int | None = None):
        super().__init__(code)
        self.detail = detail
        self.source_row = source_row


# Optional OpenRouter request controls (Phase D.2.3). Schemas as documented by OpenRouter (chat completions reference, read 2026-11-23): `reasoning` {enabled, effort, max_tokens, exclude}
# with effort in max|xhigh|high|medium|low|minimal|none and "only one of effort and max_tokens"; `provider` {allow_fallbacks, require_parameters, order, only, ignore, max_price{prompt, completion}}
# with max_price in USD per million tokens. Both are sent ONLY when given; an unknown key or value is an error, never silently dropped.
REASONING_KEYS = {"enabled", "effort", "max_tokens", "exclude"}
REASONING_EFFORTS = {"max", "xhigh", "high", "medium", "low", "minimal", "none"}
PROVIDER_KEYS = {"allow_fallbacks", "require_parameters", "order", "only", "ignore", "max_price"}
MAX_PRICE_KEYS = {"prompt", "completion"}


def validate_reasoning(reasoning: dict | None) -> dict | None:
    if reasoning is None:
        return None
    if not isinstance(reasoning, dict) or not reasoning:
        raise ValueError("reasoning phải là một đối tượng không rỗng hoặc null")
    unknown = set(reasoning) - REASONING_KEYS
    if unknown:
        raise ValueError(f"reasoning có khóa không được hỗ trợ: {sorted(unknown)}")
    if "effort" in reasoning and reasoning["effort"] not in REASONING_EFFORTS:
        raise ValueError(f"reasoning.effort phải là một trong {sorted(REASONING_EFFORTS)}")
    if "effort" in reasoning and "max_tokens" in reasoning:
        raise ValueError('reasoning: chỉ được đặt một trong "effort" và "max_tokens" (OpenRouter từ chối cả hai)')
    if "max_tokens" in reasoning and (type(reasoning["max_tokens"]) is not int or reasoning["max_tokens"] < 1):
        raise ValueError("reasoning.max_tokens phải là số nguyên >= 1")
    for flag in ("enabled", "exclude"):
        if flag in reasoning and type(reasoning[flag]) is not bool:
            raise ValueError(f"reasoning.{flag} phải là true hoặc false")
    return reasoning


def validate_provider(provider: dict | None) -> dict | None:
    if provider is None:
        return None
    if not isinstance(provider, dict) or not provider:
        raise ValueError("provider phải là một đối tượng không rỗng hoặc null")
    unknown = set(provider) - PROVIDER_KEYS
    if unknown:
        raise ValueError(f"provider có khóa không được hỗ trợ: {sorted(unknown)}")
    for flag in ("allow_fallbacks", "require_parameters"):
        if flag in provider and type(provider[flag]) is not bool:
            raise ValueError(f"provider.{flag} phải là true hoặc false")
    for name in ("order", "only", "ignore"):
        if name in provider and (not isinstance(provider[name], list) or not provider[name] or not all(isinstance(x, str) and x for x in provider[name])):
            raise ValueError(f"provider.{name} phải là danh sách chuỗi không rỗng")
    if "max_price" in provider:
        price = provider["max_price"]
        if not isinstance(price, dict) or not price or set(price) - MAX_PRICE_KEYS:
            raise ValueError(f"provider.max_price chỉ nhận các khóa {sorted(MAX_PRICE_KEYS)} (USD cho mỗi triệu token)")
        for key, value in price.items():
            try:
                number = Decimal(str(value))
            except Exception:
                raise ValueError(f"provider.max_price.{key} không phải số") from None
            if isinstance(value, bool) or not number.is_finite() or number <= 0:
                raise ValueError(f"provider.max_price.{key} phải > 0")
    return provider


async def extract(
    settings: Settings, system: str, payload: str,
    transport: httpx.AsyncBaseTransport | None = None,
    *, on_attempt: Callable[[int, str], None] | None = None,
    max_attempts: int = 3, timeout: float | None = None, max_tokens: int | None = None,
    provider: dict | None = None, reasoning: dict | None = None,
    safety_session: MaskingSession | None = None,
) -> dict:
    settings.require_llm()
    provider, reasoning = validate_provider(provider), validate_reasoning(reasoning)
    if not 1 <= max_attempts <= 3:
        raise ValueError("max_attempts phải từ 1 đến 3")
    if transport is None and safety_session is None:
        raise ExtractionError("payload_safety_required")
    body = {
        "model": settings.model_id, "temperature": 0,
        "usage": {"include": True},
        **({"max_tokens": max_tokens} if max_tokens is not None else {}),
        **({"reasoning": reasoning} if reasoning is not None else {}),
        **({"provider": provider} if provider is not None else {}),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": payload},
        ],
    }
    try:
        protected = safety_session.protect(body) if safety_session is not None else None
    except SensitiveDataError as exc:
        raise ExtractionError(exc.code) from None
    async with httpx.AsyncClient(
        timeout=settings.timeout if timeout is None else timeout, transport=transport,
        headers={"Authorization": f"Bearer {settings.api_key}"},
    ) as client:
        for attempt in range(max_attempts):
            try:
                if safety_session is not None:
                    try:
                        safety_session.assert_safe(protected)
                    except SensitiveDataError as exc:
                        raise ExtractionError(exc.code) from None
                response = await client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    json=protected.body if protected is not None else body,
                )
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                reason = "timeout" if isinstance(exc, httpx.TimeoutException) else "network"
            else:
                if response.is_success:
                    if on_attempt:
                        on_attempt(attempt + 1, f"http_{response.status_code}")
                    try:
                        result = response.json(parse_float=Decimal)
                    except ValueError:
                        raise ExtractionError("provider_json") from None
                    if not isinstance(result, dict):
                        raise ExtractionError("provider_json")
                    return result
                reason = f"http_{response.status_code}"
                if response.status_code != 429 and response.status_code < 500:
                    if on_attempt:
                        on_attempt(attempt + 1, reason)
                    raise ExtractionError(reason)
            if on_attempt:
                on_attempt(attempt + 1, reason)
            if attempt + 1 < max_attempts:
                await asyncio.sleep(2 ** attempt)
    raise ExtractionError(reason)
