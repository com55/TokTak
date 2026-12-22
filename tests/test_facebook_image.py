import json
import unittest

from module import facebook_image as f


def photo(name, key="viewer_image"):
    return {"__typename": "Photo", key: {"uri": f"https://scontent.example/v/t39.1-6/{name}_1_n.jpg"}}


def page(node):
    other = {"recent_posts": [{"attachments": [
        {"styles": {"attachment": {"media": photo(900 + i, "photo_image")}}} for i in range(6)
    ]}]}
    blob = json.dumps({"data": {"node_v2": node, "cards": other}})
    return f'<html><script type="application/json" data-sjs>{blob}</script></html>'


def single(name):
    return {"styles": {"attachment": {"media": photo(name, "photo_image")}}}


def extract(node, og_image=None):
    meta = f'<meta property="og:image" content="{og_image}">' if og_image else ""
    mobile = f"<html><head>{meta}</head></html>"
    return f._extract_post_data(f._parse_soup(mobile), mobile, page(node))


class AttachedImagesTest(unittest.TestCase):
    def test_single_photo_ignores_other_posts(self):
        result = extract({"attachments": [single(101)]})
        self.assertEqual(len(result["images"]), 1)
        self.assertIn("/101_1_", result["images"][0])
        self.assertIsNone(result["extra_images"])

    def test_album_keeps_order_and_counts_the_rest(self):
        nodes = [{"media": photo(200 + i)} for i in range(5)]
        album = {"styles": {"attachment": {"all_subattachments": {"count": 36, "nodes": nodes}}}}
        result = extract({"attachments": [album]})
        self.assertEqual([u.split("/")[-1] for u in result["images"]],
                         [f"{200 + i}_1_n.jpg" for i in range(5)])
        self.assertEqual(result["extra_images"], 31)

    def test_shared_post_uses_attached_story(self):
        result = extract({"attachments": [], "attached_story": {"attachments": [single(301)]}})
        self.assertEqual(len(result["images"]), 1)

    def test_text_only_post_has_no_images(self):
        self.assertEqual(extract({"attachments": []})["images"], [])

    def test_text_only_post_ignores_preview_image(self):
        # Facebook fills og:image with the group or page picture in this case.
        cover = "https://scontent.example/v/t39.1-6/999_1_n.jpg"
        self.assertEqual(extract({"attachments": []}, og_image=cover)["images"], [])


class DescriptionTest(unittest.TestCase):
    BIO = 'Example Page. 1,234 followers · 56 talking about this. "A page bio...'
    STRANGER = "Text of some unrelated post that the page also carries"

    @staticmethod
    def node(caption, **extra):
        content = {"comet_sections": {}}
        if caption:
            content["comet_sections"]["message"] = {"story": {"message": {"text": caption}}}
        return {"attachments": [single(401)], "comet_sections": {"content": {"story": content}}, **extra}

    def describe(self, node, og_desc):
        stranger = json.dumps({"text": self.STRANGER})
        html = page(node) + f'<script type="application/json">{stranger}</script>'
        return f._resolve_description("Example Page", og_desc, html)

    def test_post_without_caption_has_no_description(self):
        self.assertIsNone(self.describe(self.node(None), self.BIO))

    def test_caption_comes_from_the_post(self):
        self.assertEqual(self.describe(self.node("Line one\n\nLine two"), "Line one Line..."),
                         "Line one\n\nLine two")

    def test_page_bio_is_dropped_when_the_page_has_no_post_data(self):
        html = "<html></html>"
        self.assertIsNone(f._resolve_description("Example Page", self.BIO, html))
        self.assertIsNone(f._resolve_description("Example Page", self.BIO, None))

    def test_caption_without_post_data_is_kept(self):
        self.assertEqual(f._resolve_description("Example Page", "A short caption", None),
                         "A short caption")

    def test_share_without_own_caption_keeps_the_preview_text(self):
        node = self.node(None, attached_story={"attachments": []})
        self.assertEqual(self.describe(node, "Shared text"), "Shared text")


class AlbumPageTest(unittest.TestCase):
    def test_reads_album_photos_in_order(self):
        edges = [{"node": {"image": {"uri": f"https://scontent.example/{i}_1_n.jpg"}}} for i in range(3)]
        blob = json.dumps({"data": {"album": {"media": {"edges": edges}}}})
        html = f'<script type="application/json">{blob}</script>'
        self.assertEqual(f._extract_album_page_images(html),
                         [e["node"]["image"]["uri"] for e in edges])

    def test_token_must_be_a_post_album(self):
        def token(value):
            return f._album_token(page({"attachments": [{"styles": {"attachment": {"mediaset_token": value}}}]}))
        self.assertEqual(token("pcb.123"), "pcb.123")
        self.assertIsNone(token("pcb.123&x=1"))


if __name__ == "__main__":
    unittest.main()
