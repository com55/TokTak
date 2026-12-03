"""Settings, upload cache and storage-channel uploads for gallery images."""
import json
import logging
import os
import re
import time
from typing import List, Optional
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse

import aiohttp
import aiosqlite

logger = logging.getLogger("discord")

# Discord's per-message attachment limit, also the media gallery maximum.
FILES_PER_MESSAGE = 10
# The Facebook album page lists this many photos in one request.
MAX_IMAGES_LIMIT = 24
CACHE_SECONDS = 24 * 60 * 60
TRACKING_PARAMS = {"mibextid", "rdid", "share_url"}


def storage_channel_id() -> Optional[str]:
    """IMAGE_STORAGE_CHANNEL: a channel ID or a copied channel link."""
    value = os.getenv("IMAGE_STORAGE_CHANNEL", "").strip()
    if not value:
        return None
    match = re.fullmatch(
        r"(?:https://(?:(?:ptb|canary)\.)?discord\.com/channels/\d+/)?(\d{15,21})/?", value
    )
    if not match:
        logger.warning("IMAGE_STORAGE_CHANNEL is not a channel ID or channel link")
        return None
    return match.group(1)


def max_images() -> int:
    """FACEBOOK_MAX_IMAGES, limited to 10 when there is no usable storage channel."""
    value = os.getenv("FACEBOOK_MAX_IMAGES", "").strip()
    try:
        wanted = int(value) if value else FILES_PER_MESSAGE
    except ValueError:
        logger.warning("FACEBOOK_MAX_IMAGES is not a number, using %s", FILES_PER_MESSAGE)
        wanted = FILES_PER_MESSAGE
    wanted = max(1, min(wanted, MAX_IMAGES_LIMIT))
    if wanted > FILES_PER_MESSAGE and not storage_channel_id():
        logger.warning(
            "FACEBOOK_MAX_IMAGES=%s needs IMAGE_STORAGE_CHANNEL, using %s",
            wanted, FILES_PER_MESSAGE,
        )
        return FILES_PER_MESSAGE
    return wanted


def post_key(url: str) -> str:
    parsed = urlparse(url)
    query = urlencode(
        [(k, v) for k, v in parse_qsl(parsed.query) if k not in TRACKING_PARAMS]
    )
    return parsed._replace(query=query, fragment="").geturl()


def file_key(url: str) -> str:
    return urlparse(url).path.rsplit("/", 1)[-1]


async def create_table(db: aiosqlite.Connection) -> None:
    await db.execute(
        "CREATE TABLE IF NOT EXISTS image_cache ("
        "post TEXT, file TEXT, url TEXT, expires INTEGER, PRIMARY KEY (post, file))"
    )
    await db.commit()


async def _is_alive(session: aiohttp.ClientSession, url: str) -> bool:
    # Discord accepts dead links without an error, so check before reusing one.
    async with session.get(
        url, headers={"Range": "bytes=0-0"}, timeout=aiohttp.ClientTimeout(total=10)
    ) as response:
        return response.status in (200, 206)


async def cached_url(
    db: aiosqlite.Connection, session: aiohttp.ClientSession, post: str, file: str
) -> Optional[str]:
    """A still working Discord URL for this image, or None. Never raises."""
    try:
        await db.execute("DELETE FROM image_cache WHERE expires <= ?", (int(time.time()),))
        await db.commit()
        async with db.execute(
            "SELECT url FROM image_cache WHERE post = ? AND file = ?", (post, file)
        ) as cursor:
            row = await cursor.fetchone()
        if row and await _is_alive(session, row[0]):
            return row[0]
    except Exception:
        logger.warning("Image cache lookup failed", exc_info=True)
    return None


async def remember(db: aiosqlite.Connection, post: str, file: str, url: str) -> None:
    """Store an uploaded image's URL. Never raises."""
    try:
        expires = int(time.time()) + CACHE_SECONDS
        signed_until = parse_qs(urlparse(url).query).get("ex")
        if signed_until:
            expires = min(expires, int(signed_until[0], 16))
        await db.execute(
            "INSERT OR REPLACE INTO image_cache (post, file, url, expires) VALUES (?, ?, ?, ?)",
            (post, file, url, expires),
        )
        await db.commit()
    except Exception:
        logger.warning("Image cache write failed", exc_info=True)


def image_form(payload: dict, files: List[tuple[str, bytes]]) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field("payload_json", json.dumps(payload), content_type="application/json")
    for i, (filename, data) in enumerate(files):
        form.add_field(f"files[{i}]", data, filename=filename, content_type="image/jpeg")
    return form


async def upload_to_storage(
    session: aiohttp.ClientSession,
    headers: dict,
    channel_id: str,
    files: List[tuple[str, bytes]],
) -> List[Optional[str]]:
    """Upload files to the storage channel; one URL (or None on failure) per file."""
    urls: List[Optional[str]] = []
    endpoint = f"https://discord.com/api/v10/channels/{channel_id}/messages"
    for start in range(0, len(files), FILES_PER_MESSAGE):
        batch = files[start:start + FILES_PER_MESSAGE]
        uploaded: List[Optional[str]] = [None] * len(batch)
        try:
            form = image_form({"allowed_mentions": {"parse": []}}, batch)
            async with session.post(endpoint, data=form, headers=headers) as response:
                if response.status in (200, 201):
                    attachments = (await response.json())["attachments"]
                    if len(attachments) == len(batch):
                        uploaded = [a["url"] for a in attachments]
                else:
                    logger.warning(
                        "Storage channel upload failed: status=%s response=%s",
                        response.status, (await response.text())[:300],
                    )
        except Exception:
            logger.warning("Storage channel upload failed", exc_info=True)
        urls.extend(uploaded)
    return urls
