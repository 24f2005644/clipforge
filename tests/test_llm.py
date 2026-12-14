import httpx2 as httpx  # transport used by the openai SDK
import openai
import pytest

from clipforge.llm import (
    RateLimitExhausted,
    RetryableError,
    openai_retryable,
    with_retry,
)


def flaky(*errors: Exception, result: str = "ok"):
    errs = list(errors)
    calls = {"n": 0}

    def fn() -> str:
        calls["n"] += 1
        if errs:
            raise errs.pop(0)
        return result

    return fn, calls


def test_with_retry_honours_retry_after() -> None:
    fn, calls = flaky(RetryableError("429", retry_after=7.5))
    sleeps: list[float] = []
    out = with_retry(fn, max_retries=3, backoff_base=1, backoff_max=60, sleep=sleeps.append)
    assert out == "ok" and calls["n"] == 2 and sleeps == [7.5]


def test_with_retry_backs_off_exponentially_without_header() -> None:
    fn, _ = flaky(RetryableError("x"), RetryableError("x"))
    sleeps: list[float] = []
    with_retry(fn, max_retries=3, backoff_base=2, backoff_max=60, sleep=sleeps.append)
    assert 1.6 <= sleeps[0] <= 2.4 and 3.2 <= sleeps[1] <= 4.8


def test_with_retry_gives_up_after_max_retries() -> None:
    fn, calls = flaky(*[RetryableError("x")] * 5)
    with pytest.raises(RateLimitExhausted, match="after 2 retries"):
        with_retry(fn, max_retries=2, backoff_base=1, backoff_max=60, sleep=lambda _: None)
    assert calls["n"] == 3


def test_with_retry_fails_fast_on_huge_retry_after() -> None:
    fn, calls = flaky(RetryableError("429", retry_after=3600))
    with pytest.raises(RateLimitExhausted, match="daily limit"):
        with_retry(fn, max_retries=5, backoff_base=1, backoff_max=90, sleep=lambda _: None)
    assert calls["n"] == 1


def test_openai_429_maps_to_retryable_with_header() -> None:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(429, headers={"retry-after": "12"}, request=req)
    err = openai.RateLimitError("rate limited", response=resp, body=None)

    def boom() -> str:
        raise err

    with pytest.raises(RetryableError) as info:
        openai_retryable(boom)()
    assert info.value.retry_after == 12.0


def test_non_transient_errors_are_not_retried() -> None:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(401, request=req)

    def boom() -> str:
        raise openai.AuthenticationError("bad key", response=resp, body=None)

    with pytest.raises(openai.AuthenticationError):
        with_retry(openai_retryable(boom), max_retries=3, backoff_base=1, backoff_max=9)
