import io
import unittest

from PIL import Image

from module import facebook_image as f
from module import text_card as t
from tests.test_facebook_image import extract, single

BG = "https://scontent.example.fbcdn.net/v/t39.1-6/bg_1_n.jpg"


def node(metadata, text="ข้อความทดสอบ", **extra):
    story = {"text_format_metadata": metadata, "message": {"text": text}}
    stub = {"__typename": "TextFormatMetadata"}
    content = {"text_format_metadata": stub, "comet_sections": {"message": {"story": story}}}
    return {"attachments": [], "comet_sections": {"content": {"story": content}}, **extra}


METADATA = {"background_color": "FFDDBFAE", "color": "FF635C56", "background_image": {"uri": BG}}


class ExtractTextCardTest(unittest.TestCase):
    def test_reads_background_and_text(self):
        self.assertEqual(extract(node(METADATA))["text_card"], {
            "text": "ข้อความทดสอบ", "background_url": BG,
            "background_color": "FFDDBFAE", "text_color": "FF635C56",
        })

    def test_plain_text_post_has_no_card(self):
        self.assertIsNone(extract(node(None))["text_card"])

    def test_photo_post_has_no_card(self):
        data = node(METADATA)
        data["attachments"] = [single(1)]
        self.assertIsNone(extract(data)["text_card"])

    def test_unsupported_gradient_has_no_card(self):
        metadata = {"background_color": "FF000000", "background_gradient_color": "FFFFFFFF"}
        self.assertIsNone(extract(node(metadata))["text_card"])


class LayoutTest(unittest.TestCase):
    def test_short_text_is_not_truncated(self):
        lines = t.layout("สวัสดีครับ 🔥")
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0][-1], ("🔥", True))

    def test_long_text_ends_with_ellipsis(self):
        lines = t.layout("ทดสอบข้อความยาว " * 60)
        self.assertEqual(len(lines), t.MAX_LINES)
        self.assertTrue(lines[-1][-1][0].endswith("..."))
        for line in lines:
            self.assertLessEqual(t.line_width(line), t.TEXT_WIDTH)

    def test_keeps_line_breaks(self):
        self.assertEqual(len(t.layout("หนึ่ง\nสอง")), 2)

    def test_long_word_is_split(self):
        for line in t.layout("a" * 200):
            self.assertLessEqual(t.line_width(line), t.TEXT_WIDTH)


class RenderTest(unittest.TestCase):
    def test_returns_png_of_card_size(self):
        png = t.render("สวัสดี 👨‍👩‍👧", None, "FF112233", "FFFFFFFF")
        image = Image.open(io.BytesIO(png))
        self.assertEqual((image.format, image.size), ("PNG", t.SIZE))
        self.assertEqual(image.convert("RGB").getpixel((0, 0)), (0x11, 0x22, 0x33))
