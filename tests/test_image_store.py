import os
import time
import unittest
from unittest import mock

import aiosqlite

from module import image_store as store
from module import send_component_v2 as sender

CHANNEL = "123456789012345678"


class ConfigTest(unittest.TestCase):
    def env(self, **values):
        return mock.patch.dict(os.environ, values, clear=True)

    def test_channel_accepts_id_or_link(self):
        for value in (CHANNEL, f"https://discord.com/channels/1/{CHANNEL}"):
            with self.env(IMAGE_STORAGE_CHANNEL=value):
                self.assertEqual(store.storage_channel_id(), CHANNEL)
        with self.env(IMAGE_STORAGE_CHANNEL=f"https://example.com/channels/1/{CHANNEL}"):
            self.assertIsNone(store.storage_channel_id())

    def test_max_images(self):
        for values, expected in (
            ({}, 10),
            ({"FACEBOOK_MAX_IMAGES": "20"}, 10),
            ({"FACEBOOK_MAX_IMAGES": "20", "IMAGE_STORAGE_CHANNEL": CHANNEL}, 20),
            ({"FACEBOOK_MAX_IMAGES": "99", "IMAGE_STORAGE_CHANNEL": CHANNEL}, 24),
            ({"FACEBOOK_MAX_IMAGES": "x"}, 10),
        ):
            with self.env(**values):
                self.assertEqual(store.max_images(), expected, values)

    def test_post_key_drops_only_tracking(self):
        self.assertEqual(
            store.post_key("https://www.facebook.com/story.php?story_fbid=1&id=2&mibextid=z"),
            "https://www.facebook.com/story.php?story_fbid=1&id=2",
        )


class CacheTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await aiosqlite.connect(":memory:")
        await store.create_table(self.db)

    async def asyncTearDown(self):
        await self.db.close()

    async def lookup(self, alive=True, post="p", file="a.jpg"):
        with mock.patch.object(store, "_is_alive", mock.AsyncMock(return_value=alive)):
            return await store.cached_url(self.db, None, post, file)

    async def test_hit_needs_same_post_file_and_working_link(self):
        await store.remember(self.db, "p", "a.jpg", "https://cdn.example/a.jpg")
        self.assertEqual(await self.lookup(), "https://cdn.example/a.jpg")
        self.assertIsNone(await self.lookup(post="other"))
        self.assertIsNone(await self.lookup(file="b.jpg"))
        self.assertIsNone(await self.lookup(alive=False))

    async def test_expires(self):
        past = format(int(time.time()) - 1, "x")
        await store.remember(self.db, "p", "a.jpg", f"https://cdn.example/a.jpg?ex={past}")
        self.assertIsNone(await self.lookup())

    async def test_positions_cached_attached_stored(self):
        await store.remember(self.db, "p", "0.jpg", "https://cdn.example/0")
        urls = [f"https://img.example/{i}.jpg" for i in range(12)]
        download = mock.AsyncMock(side_effect=lambda s, url, h: (b"x", url.split("/")[-1]))
        upload = mock.AsyncMock(return_value=["https://cdn.example/10", None])
        with mock.patch.object(store, "_is_alive", mock.AsyncMock(return_value=True)), \
                mock.patch.object(sender, "download_image", download), \
                mock.patch.object(sender, "upload_to_storage", upload), \
                mock.patch.dict(os.environ, {"IMAGE_STORAGE_CHANNEL": CHANNEL}):
            gallery, attached, keys = await sender._prepare_images(None, self.db, {}, "p", urls)
        self.assertEqual(gallery[0], "https://cdn.example/0")
        self.assertEqual(gallery[1], "attachment://1_1.jpg")
        self.assertEqual(gallery[10:], ["https://cdn.example/10", None])
        self.assertEqual(len(attached), 9)
        self.assertEqual(sorted(keys), list(range(1, 10)))


if __name__ == "__main__":
    unittest.main()
