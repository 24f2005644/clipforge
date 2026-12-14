"""Provider-agnostic chat client (Groq via the OpenAI SDK, or Anthropic) with 429 handling.

The pipeline only sees `ChatClient.complete(system, user) -> str`; provider SDKs are
imported here and nowhere else.
"""

import logging
import random
import time
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from clipforge.config import Settings

log = logging.getLogger(__name__)

T = TypeVar("T")


class ConfigError(RuntimeError):
    pass


class RetryableError(Exception):
    """A transient provider error (429, 5xx, connection). `retry_after` is in seconds."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class RateLimitExhausted(RuntimeError):
    pass


def _parse_retry_after(headers: Any) -> float | None:
    if headers is None:
        return None
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def with_retry(
    fn: Callable[[], T],
    *,
    max_retries: int,
    backoff_base: float,
    backoff_max: float,
    what: str = "request",
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Call `fn`, retrying `RetryableError`s.

    Waits for the server's `retry-after` when given, else exponential backoff with jitter.
    A `retry-after` longer than `backoff_max` usually means a daily cap was hit, so we fail
    fast instead of sleeping for hours.
    """
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except RetryableError as e:
            if attempt == max_retries:
                raise RateLimitExhausted(
                    f"{what} still failing after {max_retries} retries: {e}"
                ) from e
            if e.retry_after is not None:
                if e.retry_after > backoff_max:
                    raise RateLimitExhausted(
                        f"{what}: provider asked to wait {e.retry_after:.0f}s "
                        f"(> {backoff_max:.0f}s); a daily limit was probably reached: {e}"
                    ) from e
                wait = e.retry_after
            else:
                wait = min(backoff_max, backoff_base * 2**attempt) * random.uniform(0.8, 1.2)
            log.warning("%s: %s; retry %d/%d in %.1fs", what, e, attempt + 1, max_retries, wait)
            sleep(wait)
    raise AssertionError("unreachable")


class ChatClient(Protocol):
    model: str

    def complete(self, system: str, user: str) -> str: ...


def groq_openai_client(settings: Settings) -> Any:
    """An `openai.OpenAI` client pointed at Groq. SDK retries are off; `with_retry` owns them."""
    if settings.groq_api_key is None:
        raise ConfigError("GROQ_API_KEY is not set (add it to .env)")
    import openai

    return openai.OpenAI(
        api_key=settings.groq_api_key.get_secret_value(),
        base_url=settings.groq_base_url,
        max_retries=0,
        timeout=300,
    )


def openai_retryable(fn: Callable[[], T]) -> Callable[[], T]:
    """Translate transient OpenAI-SDK errors into `RetryableError`."""
    import openai

    def wrapped() -> T:
        try:
            return fn()
        except openai.RateLimitError as e:
            raise RetryableError(
                f"429 rate limited: {e.message}", _parse_retry_after(e.response.headers)
            ) from e
        except openai.InternalServerError as e:
            raise RetryableError(
                f"{e.status_code} server error", _parse_retry_after(e.response.headers)
            ) from e
        except (openai.APIConnectionError, openai.APITimeoutError) as e:
            raise RetryableError(f"connection error: {e}") from e

    return wrapped


class GroqChat:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = groq_openai_client(settings)
        self.model = settings.resolved_llm_model

    def complete(self, system: str, user: str) -> str:
        s = self._settings

        def call() -> str:
            resp = self._client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=s.llm_temperature,
                max_tokens=s.llm_max_tokens,
                response_format={"type": "json_object"},
            )
            return resp.choices[0].message.content or ""

        return with_retry(
            openai_retryable(call),
            max_retries=s.llm_max_retries,
            backoff_base=s.llm_backoff_base,
            backoff_max=s.llm_backoff_max,
            what=f"groq chat ({self.model})",
        )


class AnthropicChat:
    def __init__(self, settings: Settings) -> None:
        if settings.anthropic_api_key is None:
            raise ConfigError("ANTHROPIC_API_KEY is not set (add it to .env)")
        try:
            import anthropic
        except ImportError as e:
            raise ConfigError("LLM_PROVIDER=anthropic needs: uv sync --extra anthropic") from e
        self._anthropic = anthropic
        self._settings = settings
        self._client = anthropic.Anthropic(
            api_key=settings.anthropic_api_key.get_secret_value(), max_retries=0
        )
        self.model = settings.resolved_llm_model

    def complete(self, system: str, user: str) -> str:
        s = self._settings
        anthropic = self._anthropic

        def call() -> str:
            try:
                resp = self._client.messages.create(
                    model=self.model,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                    max_tokens=s.llm_max_tokens,
                    temperature=s.llm_temperature,
                )
            except anthropic.RateLimitError as e:
                raise RetryableError(
                    "429 rate limited", _parse_retry_after(e.response.headers)
                ) from e
            except anthropic.InternalServerError as e:
                raise RetryableError(f"{e.status_code} server error") from e
            except anthropic.APIConnectionError as e:
                raise RetryableError(f"connection error: {e}") from e
            return "".join(b.text for b in resp.content if b.type == "text")

        return with_retry(
            call,
            max_retries=s.llm_max_retries,
            backoff_base=s.llm_backoff_base,
            backoff_max=s.llm_backoff_max,
            what=f"anthropic chat ({self.model})",
        )


def get_chat_client(settings: Settings) -> ChatClient:
    if settings.llm_provider == "groq":
        return GroqChat(settings)
    return AnthropicChat(settings)
