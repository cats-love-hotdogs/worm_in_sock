"""
rate_limiter.py - Bộ giới hạn tần suất (RPM) và thử lại an toàn cho Google AI Studio Free Tier.

Cung cấp:
- FreeTierRateLimiter: Thread-safe sliding window + stagger + global cooldown
- parse_retry_delay, is_daily_quota_error, is_rate_limit_error, is_transient_error
- call_with_retry: Exponential backoff kết hợp cooldown dùng chung giữa các luồng
"""

from __future__ import annotations

import collections
import random
import re
import threading
import time
from typing import Callable, TypeVar

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None

T = TypeVar("T")

_RETRY_DELAY_PATTERNS = (
    re.compile(r'retryDelay["\']?\s*[:=]\s*["\']?(\d+(?:\.\d+)?)s', re.IGNORECASE),
    re.compile(r'retry\s+in\s+(\d+(?:\.\d+)?)s', re.IGNORECASE),
)

_DAILY_QUOTA_HINTS = ("perday", "per_day", "daily", "rpd")
_QUOTA_INDICATORS = ("quota", "limit", "429", "resource_exhausted", "exceeded")
_TRANSIENT_CODES = {500, 502, 503, 504}
_TRANSIENT_HINTS = (
    "unavailable",
    "deadline_exceeded",
    "service unavailable",
    "internal error",
    "bad gateway",
    "gateway timeout",
    "connection reset",
    "timed out",
    "timeout",
    "500",
    "502",
    "503",
    "504",
)


class DailyQuotaExhaustedError(RuntimeError):
    """Ném ra khi hạn mức request theo ngày (RPD) của Free Tier đã cạn."""


class FreeTierRateLimiter:
    """
    Bộ giới hạn RPM thread-safe theo cửa sổ trượt (sliding window) cho Free Tier.

    Đảm bảo cùng lúc 3 ràng buộc:
    1. Tối đa `rpm` requests trong `window_seconds` (mặc định 61s để trừ hao trễ mạng).
    2. Khoảng cách tối thiểu `min_interval_seconds` giữa 2 request liên tiếp (tránh burst).
    3. Tôn trọng `cooldown_until` toàn cục khi một luồng gặp lỗi 429.
    """

    def __init__(
        self,
        rpm: int = 5,
        window_seconds: float = 61.0,
        min_interval_seconds: float = 1.5,
    ) -> None:
        self.rpm = max(1, int(rpm))
        self.window_seconds = float(window_seconds)
        self.min_interval_seconds = float(min_interval_seconds)
        self._lock = threading.Lock()
        self._timestamps: collections.deque[float] = collections.deque()
        self._last_request_ts: float = 0.0
        self._cooldown_until: float = 0.0

    def acquire(self, label: str = "") -> None:
        """Chờ cho tới khi được phép gửi request tiếp theo và ghi nhận timestamp."""
        while True:
            wait_seconds = 0.0
            with self._lock:
                now = time.monotonic()

                # Loại bỏ các timestamp đã nằm ngoài cửa sổ trượt
                cutoff = now - self.window_seconds
                while self._timestamps and self._timestamps[0] <= cutoff:
                    self._timestamps.popleft()

                # 1. Global cooldown do lỗi 429 từ luồng bất kỳ
                if self._cooldown_until > now:
                    wait_seconds = max(wait_seconds, self._cooldown_until - now)

                # 2. Giới hạn RPM trong sliding window
                if len(self._timestamps) >= self.rpm:
                    oldest = self._timestamps[0]
                    window_wait = (oldest + self.window_seconds) - now
                    wait_seconds = max(wait_seconds, window_wait)

                # 3. Giãn cách tối thiểu giữa hai request liên tiếp
                if self._last_request_ts > 0.0:
                    stagger_wait = (self._last_request_ts + self.min_interval_seconds) - now
                    wait_seconds = max(wait_seconds, stagger_wait)

                if wait_seconds <= 0.0:
                    self._timestamps.append(now)
                    self._last_request_ts = now
                    return

            if wait_seconds >= 2.0:
                target = label or "request"
                print(
                    f"⏳ [RateLimit] Chờ {wait_seconds:.1f}s ({self.rpm} RPM) trước khi gửi {target}...",
                    flush=True,
                )
            time.sleep(min(wait_seconds, 5.0) if wait_seconds > 5.0 else wait_seconds)

    def notify_rate_limit(self, delay_seconds: float, reason: str = "") -> None:
        """Áp đặt cooldown dùng chung cho mọi luồng khi gặp lỗi 429/quota."""
        safe_delay = max(1.0, float(delay_seconds))
        with self._lock:
            target = time.monotonic() + safe_delay
            if target > self._cooldown_until:
                self._cooldown_until = target


def parse_retry_delay(err: Exception) -> float | None:
    """Trích xuất thời gian retry (giây) từ thông báo lỗi của Gemini API."""
    msg = str(err)
    for pattern in _RETRY_DELAY_PATTERNS:
        match = pattern.search(msg)
        if match:
            try:
                val = float(match.group(1))
                if val > 0:
                    return val
            except ValueError:
                continue
    return None


def _extract_status_code(err: Exception) -> int | None:
    """Lấy HTTP status code nếu exception có thuộc tính code/status_code."""
    for attr in ("code", "status_code"):
        val = getattr(err, attr, None)
        if isinstance(val, int):
            return val
    return None


def is_daily_quota_error(err: Exception) -> bool:
    """Kiểm tra lỗi có phải do cạn hạn mức ngày (RPD) không."""
    lower = str(err).lower()
    has_daily = any(hint in lower for hint in _DAILY_QUOTA_HINTS)
    has_quota = any(ind in lower for ind in _QUOTA_INDICATORS) or _extract_status_code(err) == 429
    return has_daily and has_quota


def is_rate_limit_error(err: Exception) -> bool:
    """Kiểm tra lỗi có phải 429 / RESOURCE_EXHAUSTED / rate limit / quota không."""
    if _extract_status_code(err) == 429:
        return True
    lower = str(err).lower()
    return (
        "429" in lower
        or "resource_exhausted" in lower
        or "rate limit" in lower
        or "quota" in lower
    )


def is_transient_error(err: Exception) -> bool:
    """Kiểm tra lỗi tạm thời phía mạng hoặc server (5xx, timeout, connection)."""
    if isinstance(err, (TimeoutError, ConnectionError)):
        return True
    if httpx is not None and isinstance(err, (httpx.TimeoutException, httpx.ConnectError)):
        return True
    code = _extract_status_code(err)
    if code in _TRANSIENT_CODES:
        return True
    lower = str(err).lower()
    return any(hint in lower for hint in _TRANSIENT_HINTS)


def call_with_retry(
    fn: Callable[[], T],
    rate_limiter: FreeTierRateLimiter,
    label: str = "API",
    max_retries: int = 5,
) -> T:
    """
    Thực thi `fn()` qua `rate_limiter` với retry tự động cho 429 và lỗi tạm thời.

    - Nếu hết quota ngày (RPD): fail-fast ngay lập tức bằng DailyQuotaExhaustedError.
    - Nếu lỗi 429/RPM/TPM: đặt cooldown dùng chung trên rate_limiter và retry.
    - Nếu lỗi 5xx/mạng: backoff lũy thừa có jitter và retry.
    - Các lỗi client khác (400/401/403/404): ném lại ngay không retry.
    """
    for attempt in range(max_retries + 1):
        rate_limiter.acquire(label)
        try:
            return fn()
        except Exception as err:
            if is_daily_quota_error(err):
                raise DailyQuotaExhaustedError(
                    f"[{label}] Hạn mức request theo ngày (RPD) của Google AI Studio Free Tier "
                    f"đã hết. Vui lòng thử lại sau hoặc dùng key khác.\nChi tiết: {err}"
                ) from err

            if is_rate_limit_error(err) and attempt < max_retries:
                base_delay = parse_retry_delay(err)
                if base_delay is None:
                    base_delay = min(65.0, 15.0 * (2 ** attempt))
                delay = base_delay + random.uniform(1.0, 3.5)
                rate_limiter.notify_rate_limit(delay, str(err)[:120])
                print(
                    f"⚠️  [{label}] Gặp 429/quota (lần {attempt + 1}/{max_retries}), "
                    f"tạm nghỉ {delay:.1f}s...",
                    flush=True,
                )
                continue

            if is_transient_error(err) and attempt < max_retries:
                delay = min(45.0, 4.0 * (2 ** attempt)) + random.uniform(0.5, 2.0)
                err_summary = (str(err).splitlines()[0] if str(err) else "")[:160]
                detail = f"{type(err).__name__}: {err_summary}" if err_summary else type(err).__name__
                print(
                    f"⚠️  [{label}] Lỗi tạm thời ({detail}), "
                    f"thử lại sau {delay:.1f}s (lần {attempt + 1}/{max_retries})...",
                    flush=True,
                )
                time.sleep(delay)
                continue

            raise
