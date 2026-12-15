"""What a prtgmpprobe 4.x says about its session with the PRTG core.

4.x dials the core itself and logs whether the core let it in, which is the
one place the platform can learn that the access token is entered in PRTG
and the probe approved there. The helper reads it from the service's
journal (version 25 on); 3.x never learns it and reports nothing.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Literal, cast

CoreSession = Literal["up", "refused", "down", "none"]
_STATES: frozenset[str] = frozenset({"up", "refused", "down", "none"})

# prtgmpprobe 4.x logs its whole access token at start, as "<probe id>:<key>~".
# The helper masks it from version 25 on; an older helper does not, so the
# platform masks again before a journal line goes anywhere.
_ACCESS_TOKEN = re.compile(
    r"([0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}):[0-9A-Za-z]{16,}~?"
)


def parse_core_session(value: str | None) -> CoreSession | None:
    """None where the helper said nothing - a 3.x probe or an older helper."""
    if value not in _STATES:
        return None
    return cast(CoreSession, value)


def parse_core_session_at(value: str | None) -> datetime | None:
    if not value or not value.isdigit():
        return None
    try:
        return datetime.fromtimestamp(int(value), UTC)
    except (OverflowError, OSError, ValueError):
        return None


def mask_access_tokens(text: str) -> str:
    """Keep the probe id, drop the key that would let anyone pose as it."""
    return _ACCESS_TOKEN.sub(r"\1:***", text)
