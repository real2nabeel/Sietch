"""Steam profile pictures: their address, and a small in-memory store for the scoreboard."""
import asyncio
import logging
from urllib.parse import urlsplit

import aiohttp

logger = logging.getLogger(__name__)
MAX_BYTES = 1024 * 1024
MAX_STORED = 200


def avatar_url(avatar):
    """Resolve the stored avatar value to a usable image URL.

    The DB stores Steam's 40-char SHA-1 avatar hash (or, rarely, a full URL).
    """
    if not avatar:
        return None
    if avatar.startswith(("http://", "https://")):
        return avatar
    avatar = avatar.strip().lower()
    if len(avatar) == 40 and all(c in "0123456789abcdef" for c in avatar):
        return f"https://avatars.steamstatic.com/{avatar}_full.jpg"
    return None


class AvatarStore:
    """Downloads each picture once. A failed one is left out and tried again on the next call."""

    def __init__(self):
        self.pictures = {}

    async def get(self, avatars):
        """{stored avatar value: picture bytes} for the ones that are available."""
        wanted = {a for a in avatars if a}
        missing = [a for a in wanted if a not in self.pictures]
        if missing:
            if len(self.pictures) + len(missing) > MAX_STORED:
                self.pictures = {a: self.pictures[a] for a in wanted if a in self.pictures}
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                for avatar, data in zip(missing, await asyncio.gather(*(self._fetch(session, a) for a in missing))):
                    if data:
                        self.pictures[avatar] = data
        return {a: self.pictures[a] for a in wanted if a in self.pictures}

    async def _fetch(self, session, avatar):
        url = avatar_url(avatar)
        if not url or not (urlsplit(url).hostname or "").endswith(".steamstatic.com"):
            return None
        try:
            async with session.get(url, allow_redirects=False) as response:
                if response.status != 200:
                    return None
                data = await response.content.read(MAX_BYTES + 1)
                while len(data) <= MAX_BYTES and not response.content.at_eof():
                    data += await response.content.read(MAX_BYTES + 1 - len(data))
                return data if len(data) <= MAX_BYTES else None
        except (aiohttp.ClientError, asyncio.TimeoutError):
            logger.info("Could not load a Steam picture")
            return None
