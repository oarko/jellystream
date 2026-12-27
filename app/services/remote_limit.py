"""
The media server's bitrate limit for viewers outside the home network.

Jellyfin is the only server supported so far; another one needs its own
_read_...() returning RemoteLimits. The quality chosen inside a player app is
not included: servers only learn that when playback starts.
"""

import asyncio
import time
from dataclasses import dataclass, field
from typing import List, Optional

from app.core.config import settings
from app.core.logging_config import get_logger
from app.integrations.jellyfin import JellyfinClient

logger = get_logger(__name__)

_CACHE_SECONDS = 60
_TIMEOUT_SECONDS = 5
_cache: Optional[tuple] = None      # (time read, RemoteLimits)


@dataclass
class RemoteLimits:
    """Limits in kbit/s, 0 = no limit. Each user's is the one that applies to them."""
    server_kbps: int = 0
    users: List[dict] = field(default_factory=list)     # {"id", "name", "limit_kbps"}

    def limit_for(self, user_id: Optional[str] = None) -> int:
        """One user's limit, or without a (known) user the lowest of any."""
        for user in self.users:
            if user_id and user["id"] == user_id:
                return user["limit_kbps"]
        limits = [u["limit_kbps"] for u in self.users] or [self.server_kbps]
        return min((v for v in limits if v > 0), default=0)


async def _read_jellyfin() -> RemoteLimits:
    if not settings.JELLYFIN_URL or not settings.JELLYFIN_API_KEY:
        raise RuntimeError("Jellyfin URL and API key are not configured")
    client = JellyfinClient(base_url=settings.JELLYFIN_URL, api_key=settings.JELLYFIN_API_KEY)
    config, users = await asyncio.gather(client.get_server_configuration(), client.get_users())
    server = max(0, config.get("RemoteClientBitrateLimit") or 0) // 1000
    found = []
    for user in users:
        policy = user.get("Policy") or {}
        if policy.get("IsDisabled") or policy.get("EnableRemoteAccess") is False:
            continue        # can't watch remotely, so mustn't drag everyone else down
        # Jellyfin uses a user's own limit instead of the server's, even if it's higher.
        own = max(0, policy.get("RemoteClientBitrateLimit") or 0) // 1000
        found.append({"id": user["Id"], "name": user.get("Name", ""), "limit_kbps": own or server})
    return RemoteLimits(server, found)


async def get_remote_limits(fresh: bool = False) -> RemoteLimits:
    """Read the limits (kept for a minute). Raises if the media server can't be read."""
    global _cache
    if not fresh and _cache and time.monotonic() - _cache[0] < _CACHE_SECONDS:
        return _cache[1]
    limits = await asyncio.wait_for(_read_jellyfin(), timeout=_TIMEOUT_SECONDS)
    _cache = (time.monotonic(), limits)
    logger.debug(f"get_remote_limits: server={limits.server_kbps}, users={len(limits.users)}")
    return limits
