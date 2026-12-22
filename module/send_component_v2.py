from typing import Literal
import asyncio
import html
import json
import logging
from logging import Logger
import aiohttp
import aiosqlite
import os
from urllib.parse import urlparse
import time
import discord

from module.facebook_image import FACEBOOK_CDN_HEADERS, get_facebook_post_image, _is_login_walled
from .component_v2 import ComponentV2Builder
from .text_card import render
from .image_store import (
    FILES_PER_MESSAGE,
    cached_url,
    file_key,
    image_form,
    max_images,
    post_key,
    remember,
    storage_channel_id,
    upload_to_storage,
)

logger: Logger = logging.getLogger("discord")

# Discord docs say 4000, but Container + MediaGallery payloads 500 above ~3615.
DISCORD_COMPONENT_TEXT_LIMIT = 3600
TRUNCATION_SUFFIX = "..."
FETCHING_MESSAGE = "> Fetching data..."
ERROR_MESSAGE = (
    "**Error: Can't get post detail**\n"
    "-# *This message will be deleted in 30 seconds.*"
)
ERROR_DELETE_AFTER_SECONDS = 30
NO_MENTIONS_PAYLOAD = {
    "parse": [],
    "replied_user": False,
    "roles": [],
    "users": [],
}


def _truncate_description_for_discord(title: str, description: str | None) -> str:
    if not description:
        return ""

    max_description_len = DISCORD_COMPONENT_TEXT_LIMIT - len(title)
    if max_description_len <= len(TRUNCATION_SUFFIX):
        return TRUNCATION_SUFFIX[:max_description_len]

    if len(description) <= max_description_len:
        return description

    return description[:max_description_len - len(TRUNCATION_SUFFIX)] + TRUNCATION_SUFFIX


def _message_edit_url(channel_id: int, message_id: int) -> str:
    return f"https://discord.com/api/v10/channels/{channel_id}/messages/{message_id}"


async def edit_facebook_error_reply(reply_message: discord.Message) -> None:
    await reply_message.edit(
        content=ERROR_MESSAGE,
        allowed_mentions=discord.AllowedMentions.none(),
    )
    await asyncio.sleep(ERROR_DELETE_AFTER_SECONDS)
    await reply_message.delete()

async def download_image(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict[str, str] | None = None,
) -> tuple[bytes, str] | tuple[None, None]:
    """Downloads an image from a URL and returns its bytes and filename.

    Args:
        session (aiohttp.ClientSession): Active aiohttp session for making requests
        url (str): URL of the image to download
        headers (dict[str, str] | None): Optional request headers

    Returns:
        tuple[bytes, str] | tuple[None, None]: A tuple containing:
            - bytes | None: Image data in bytes if successful, None if failed
            - str | None: Filename if successful, None if failed
    """
    url = html.unescape(url).strip()
    try:
        async with session.get(url, headers=headers) as response:
            if response.status == 200:
                # ดึงข้อมูลรูปภาพเป็น bytes
                image_bytes = await response.read()
                # พยายามดึงชื่อไฟล์จาก URL
                path = urlparse(url).path
                filename = os.path.basename(path).split('?')[0] # เอาแค่ชื่อไฟล์ ตัด query string ออก
                if not filename: # ถ้าไม่มีชื่อไฟล์ใน URL ก็ตั้งชื่อเอง
                    filename = f"downloaded_image_{int(time.time())}.jpg"
                return image_bytes, filename
            else:
                logger.warning("Failed to download image: status=%s url=%s", response.status, url[:120])
                return None, None
    except Exception as e:
        logger.warning("Failed to download image: %s url=%s", e, url[:120])
        return None, None

async def send_facebook_video(
    discord_bot_token: str, 
    message: discord.Message,
    reply_message: discord.Message,
    session: aiohttp.ClientSession, 
    video_url: str,
    facebook_url: str,
) -> tuple[bool, int, str]:
    """Sends a Facebook video as a message in Discord using the Discord API.

    Args:
        discord_bot_token (str): Discord bot token for authentication
        message (discord.Message): The Discord message to reply to
        session (aiohttp.ClientSession): Active aiohttp session for making requests
        video_url (str): URL of the Facebook video to send
        facebook_url (str): URL of the Facebook post containing the video

    Returns:
        tuple[bool, int, str]: A tuple containing:
            - bool: Success status of the request
            - int: HTTP status code
            - str: Error message if request failed, empty string if successful
    """
    channel_id = message.channel.id
    headers = {
        "Authorization": f"Bot {discord_bot_token}",
        "Content-Type": "application/json"
    }
    post_data = None
    try:
        post_data = await get_facebook_post_image(facebook_url)
    except Exception:
        logger.warning("Facebook video post metadata scrape failed: url=%s", facebook_url, exc_info=True)

    post_owner = (post_data or {}).get("post_owner")
    title_text = f"### [{post_owner or 'Facebook video'}]({facebook_url})"
    author_text = (post_data or {}).get("post_author")
    header_text = title_text
    if author_text:
        header_text = f"{title_text}\n-# {author_text}"
    description_text = _truncate_description_for_discord(
        header_text,
        (post_data or {}).get("description"),
    )

    components = ComponentV2Builder()
    container = components.container(accent_color=0x1877F2)
    container.text(title_text)
    if author_text:
        container.text(f"-# {author_text}")
    if description_text:
        container.text(description_text)
    container.separator()
    container.gallery().media(video_url).end_gallery()
    action_row = container.action_row()
    action_row.button(style=5, label="View on Facebook", url=facebook_url)
    action_row.end_action_row()
    container.end_container()

    payload = components.to_payload()
    payload["content"] = ""
    payload["allowed_mentions"] = NO_MENTIONS_PAYLOAD
    request_url = _message_edit_url(channel_id, reply_message.id)
    async with session.patch(request_url, json=payload, headers=headers) as resp:
        if resp.status in [200, 201]:
            return True, resp.status, ""
        error_msg = await resp.text()
        logger.error(
            "Discord API rejected Facebook video: status=%s url=%s response=%s",
            resp.status,
            video_url[:120],
            error_msg[:500],
        )
        return False, resp.status, error_msg

async def _prepare_images(
    session: aiohttp.ClientSession,
    db: aiosqlite.Connection,
    headers: dict[str, str],
    post: str,
    image_urls: list[str],
) -> tuple[list[str | None], list[tuple[str, bytes]], dict[int, str]]:
    """Decides where each gallery image comes from.

    A cached Discord URL is reused. Otherwise the first 10 positions are attached
    to the reply and later ones are hosted in the storage channel.

    Returns the gallery URL per position (None if unavailable), the files to
    attach, and {position: cache file key} for the attached ones.
    """
    gallery_urls: list[str | None] = [None] * len(image_urls)
    attached: list[tuple[str, bytes]] = []
    attached_keys: dict[int, str] = {}
    stored: list[tuple[int, str, tuple[str, bytes]]] = []
    reused = 0

    for i, url in enumerate(image_urls):
        key = file_key(html.unescape(url).strip())
        if cached := await cached_url(db, session, post, key):
            gallery_urls[i] = cached
            reused += 1
            continue
        image_bytes, filename = await download_image(session, url, FACEBOOK_CDN_HEADERS)
        if not image_bytes or not filename:
            continue
        file = (f"{i}_{filename}", image_bytes)
        if i < FILES_PER_MESSAGE:
            attached.append(file)
            attached_keys[i] = key
            gallery_urls[i] = f"attachment://{file[0]}"
        else:
            stored.append((i, key, file))

    channel_id = storage_channel_id()
    if stored and channel_id:
        urls = await upload_to_storage(session, headers, channel_id, [f for _, _, f in stored])
        for (i, key, _), url in zip(stored, urls):
            if url:
                gallery_urls[i] = url
                await remember(db, post, key, url)

    if image_urls:
        logger.info("Facebook images: reused=%s of %s", reused, len(image_urls))
    return gallery_urls, attached, attached_keys


async def _render_text_card(
    session: aiohttp.ClientSession,
    card: dict,
) -> bytes | None:
    """Draws a text-on-background post. None means: show the post as text only."""
    try:
        background = None
        if url := card["background_url"]:
            url = html.unescape(url).strip()
            parsed = urlparse(url)
            if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".fbcdn.net"):
                logger.warning("Unexpected text card background host")
                return None
            background, _ = await download_image(session, url, FACEBOOK_CDN_HEADERS)
            if not background:
                return None
        return await asyncio.to_thread(
            render, card["text"], background, card["background_color"], card["text_color"]
        )
    except Exception:
        logger.warning("Could not draw the text card", exc_info=True)
        return None


async def _remember_attachments(
    response: aiohttp.ClientResponse,
    db: aiosqlite.Connection,
    post: str,
    gallery_urls: list[str | None],
    attached_keys: dict[int, str],
) -> None:
    """Caches the CDN URLs Discord assigned to the attached images.

    Never raises: the reply is already delivered.
    """
    try:
        message = await response.json()
        shown_urls = [
            item["media"]["url"]
            for container in message["components"]
            for component in container.get("components", [])
            if component["type"] == 12
            for item in component["items"]
        ]
        positions = [i for i, url in enumerate(gallery_urls) if url]
        if len(positions) != len(shown_urls):
            logger.warning("Unexpected gallery in Discord response, not caching")
            return
        for i, url in zip(positions, shown_urls):
            if i in attached_keys:
                await remember(db, post, attached_keys[i], url)
    except Exception:
        logger.warning("Could not cache attached images", exc_info=True)


async def send_facebook_image(
    discord_bot_token: str, 
    message: discord.Message,
    reply_message: discord.Message,
    session: aiohttp.ClientSession, 
    facebook_url: str,
    db: aiosqlite.Connection,
) -> tuple[bool, int, str]:
    """Sends a Facebook image post as a message in Discord using the Discord API.

    Args:
        discord_bot_token (str): Discord bot token for authentication
        message (discord.Message): The Discord message to reply to
        session (aiohttp.ClientSession): Active aiohttp session for making requests
        facebook_url (str): URL of the Facebook post containing images

    Returns:
        tuple[bool, int, str]: A tuple containing:
            - bool: Success status of the request
            - int: HTTP status code
            - str: Error message if request failed, empty string if successful
    """
    channel_id = message.channel.id
    request_url = _message_edit_url(channel_id, reply_message.id)
    headers = {
        "Authorization": f"Bot {discord_bot_token}"
    }
    max_retrys = 3
    current_retrys = 0
    post_data = None
    image_limit = max_images()
    while post_data is None and current_retrys < max_retrys:
        post_data = await get_facebook_post_image(facebook_url, image_limit)
        if post_data is None:
            current_retrys += 1
            logger.warning(
                "Facebook image scrape returned no data: url=%s retry=%s/%s",
                facebook_url,
                current_retrys,
                max_retrys,
            )

    if post_data is None:
        logger.error("Facebook image scrape failed after retries: url=%s", facebook_url)
        return False, 400, "Failed to get image form Facebook link."

    if _is_login_walled(
        None,
        None,
        post_data.get("post_owner"),
        post_data.get("description"),
    ):
        logger.warning("Facebook post is login-walled: url=%s", facebook_url)
        return False, 403, "Facebook post is not accessible."

    title_text = f"### [{post_data['post_owner']}]({facebook_url})"
    author_text = post_data.get("post_author")
    header_text = title_text
    if author_text:
        header_text = f"{title_text}\n-# {author_text}"
    description_text = _truncate_description_for_discord(header_text, post_data.get('description'))
    image_urls = post_data.get("images") or []
    post = post_key(facebook_url)
    gallery_urls, downloaded_files, new_files = await _prepare_images(
        session, db, headers, post, image_urls
    )
    if image_urls and not any(gallery_urls):
        logger.error(
            "Facebook image download failed: url=%s image_urls=%s",
            facebook_url,
            len(image_urls),
        )
        return False, 400, "Failed to download any images."
    shown_urls = [url for url in gallery_urls if url]
    # Images that could not be shown are still counted on the button.
    remaining_images = (post_data.get("extra_images") or 0) + len(image_urls) - len(shown_urls)

    text_card = post_data.get("text_card")
    if text_card and not image_urls:
        if card := await _render_text_card(session, text_card):
            downloaded_files = [("card.png", card)]
            shown_urls = ["attachment://card.png"]

    logger.info(
        "Sending Facebook image post: url=%s images=%s attached=%s desc_len=%s total_text=%s",
        facebook_url,
        len(shown_urls),
        len(downloaded_files),
        len(description_text),
        len(header_text) + len(description_text),
    )

    components = ComponentV2Builder()
    container = components.container(accent_color=0x1877F2)

    container.text(title_text)
    if author_text:
        container.text(f"-# {author_text}")
    if description_text:
        container.text(description_text)

    if shown_urls:
        container.separator()

        for start in range(0, len(shown_urls), FILES_PER_MESSAGE):
            gallery = container.gallery()
            for url in shown_urls[start:start + FILES_PER_MESSAGE]:
                # Discord re-signs its CDN links when they are sent without the
                # signature; attachment:// names have no query to strip.
                gallery.media(url.split("?")[0])
            gallery.end_gallery()

    action_row = container.action_row()
    if remaining_images > 0:
        image_word = "image" if remaining_images == 1 else "images"
        # A label only: disabled, so it never sends an interaction.
        action_row.button(
            style=2,
            label=f"And more {remaining_images} {image_word}",
            custom_id="facebook_more_images",
            disabled=True,
        )
    action_row.button(
        style=5,
        label="View on Facebook",
        url=facebook_url
    )
    action_row.end_action_row()

    container.end_container()

    payload = components.to_payload()
    payload["content"] = ""
    payload["allowed_mentions"] = NO_MENTIONS_PAYLOAD

    if downloaded_files:
        form_data = image_form(payload, downloaded_files)

        async with session.patch(request_url, data=form_data, headers=headers) as resp:
            if resp.status in [200, 201]:
                await _remember_attachments(resp, db, post, gallery_urls, new_files)
                return True, resp.status, ""
            error_msg = await resp.text()
            logger.error(
                "Discord API rejected Facebook image post: status=%s url=%s response=%s",
                resp.status,
                facebook_url,
                error_msg[:500],
            )
            return False, resp.status, error_msg

    json_headers = {
        **headers,
        "Content-Type": "application/json",
    }
    async with session.patch(request_url, json=payload, headers=json_headers) as resp:
        if resp.status in [200, 201]:
            return True, resp.status, ""
        error_msg = await resp.text()
        logger.error(
            "Discord API rejected Facebook post: status=%s url=%s response=%s",
            resp.status,
            facebook_url,
            error_msg[:500],
        )
        return False, resp.status, error_msg
