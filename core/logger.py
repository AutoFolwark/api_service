import asyncio
import json
import time
from contextlib import asynccontextmanager
from functools import wraps
from typing import Any, Dict, Optional

from loguru import logger as loguru_logger


@asynccontextmanager
async def async_timer(
    process_name: str,
    logger_instance=None,
    log_start: bool = False,
    extra_data: Optional[Dict[str, Any]] = None,
):
    _logger = logger_instance or logger
    _extra = extra_data or {}

    start_time = time.perf_counter()

    if log_start:
        _logger.info(f"Starting: {process_name}", **_extra)

    try:
        yield
    except Exception as e:
        end_time = time.perf_counter()
        execution_time = end_time - start_time

        _logger.error(
            f"{process_name} failed after {execution_time:.3f} sec: {format_exception(e)}",
            execution_time=execution_time,
            process_name=process_name,
            error_type=type(e).__name__,
            **_extra,
        )
        raise
    else:
        end_time = time.perf_counter()
        execution_time = end_time - start_time

        _logger.info(
            f"{process_name} completed in {execution_time:.3f} sec",
            execution_time=execution_time,
            process_name=process_name,
            **_extra,
        )


def log_async_execution_time(
    process_name: Optional[str] = None,
    logger_instance=None,
    extra_data: Optional[Dict[str, Any]] = None,
):
    def decorator(func):
        if not asyncio.iscoroutinefunction(func):
            raise TypeError(f"Function {func.__name__} must be async")

        @wraps(func)
        async def wrapper(*args, **kwargs):
            _process_name = process_name or f"{func.__module__}.{func.__name__}"
            async with async_timer(
                _process_name, logger_instance, extra_data=extra_data
            ):
                return await func(*args, **kwargs)

        return wrapper

    return decorator


logger = loguru_logger


def format_exception(exc: BaseException) -> str:
    detail = getattr(exc, "detail", None)
    text = str(exc)
    if isinstance(detail, str) and detail and detail not in text:
        return f"{text}: {detail}"
    return text


def truncate_log_value(value: Any, max_chars: int = 2000) -> str:
    serialized = json.dumps(value, ensure_ascii=False, default=str)
    if len(serialized) <= max_chars:
        return serialized
    return (
        f"{serialized[:max_chars]}... [truncated; {len(serialized)} characters total]"
    )
