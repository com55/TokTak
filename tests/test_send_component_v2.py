import unittest
from unittest import mock

from module import send_component_v2 as sender


class FacebookImagePostTest(unittest.IsolatedAsyncioTestCase):
    async def test_post_without_description_sends_no_empty_text(self):
        # Discord rejects the whole message if any text block is empty.
        post = {"post_owner": "Example Page", "description": None, "images": []}
        session = mock.MagicMock()
        session.patch.return_value.__aenter__.return_value.status = 200

        with mock.patch.object(sender, "get_facebook_post_image", mock.AsyncMock(return_value=post)):
            sent, _, _ = await sender.send_facebook_image(
                "token", mock.MagicMock(), mock.MagicMock(), session,
                "https://www.facebook.com/share/p/example/", None,
            )

        self.assertTrue(sent)
        container = session.patch.call_args.kwargs["json"]["components"][0]
        texts = [c["content"] for c in container["components"] if "content" in c]
        self.assertEqual(len(texts), 1)
        self.assertTrue(all(texts))


if __name__ == "__main__":
    unittest.main()
