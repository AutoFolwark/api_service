"""Cache keys that ignore per-request objects such as the API client and DB session."""

import hashlib
from collections.abc import Callable
from typing import Any

from fastapi_cache import FastAPICache
from starlette.requests import Request
from starlette.responses import Response

from core.logger import logger
from services.field_translations import COOKIE_NAME, DEFAULT_LOCALE, get_locale


def query_key_builder(
    func: Callable[..., Any],
    namespace: str = "",
    *,
    request: Request | None = None,
    response: Response | None = None,
    args: tuple[Any, ...] | None = None,
    kwargs: dict[str, Any] | None = None,
) -> str:
    if request is not None:
        query = "&".join(
            f"{key}={value}"
            for key, value in sorted(request.query_params.multi_items())
        )
        # Responses are translated, so each locale needs its own entry.
        locale = get_locale(request)
        raw = f"{request.url.path}?{query}#{COOKIE_NAME}={locale}"
    else:
        raw = f"{func.__module__}:{func.__name__}#{COOKIE_NAME}={DEFAULT_LOCALE}"
    digest = hashlib.md5(raw.encode()).hexdigest()
    return f"{namespace}:{digest}"


async def clear_cache_namespaces(*namespaces: str) -> None:
    """Drop cached responses for the given route namespaces.

    A missing cache (Redis down at startup) must not fail the request that
    changed the data.
    """
    for namespace in namespaces:
        try:
            await FastAPICache.clear(namespace=namespace)
        except Exception as exc:
            logger.warning(f"Could not clear cache namespace {namespace}: {exc}")
