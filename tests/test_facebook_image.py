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
