from __future__ import annotations

from typing import Any


EXCLUDED_STATS_USERS = {"_warma_"}


def normalize_stats_user_name(value: Any) -> str:
    return str(value or "").strip().lstrip("@").casefold()


def is_excluded_stats_user(value: Any) -> bool:
    return normalize_stats_user_name(value) in EXCLUDED_STATS_USERS
