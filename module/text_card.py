"""Draws Facebook's "text on a background" posts, which have no image file."""

import io
from functools import lru_cache
from pathlib import Path
from typing import Optional

import emoji
from PIL import Image, ImageDraw, ImageFont, ImageOps
from pythainlp.tokenize import word_tokenize

SIZE = (1124, 780)
TEXT_WIDTH = int(SIZE[0] * 0.86)
MAX_LINES = 6
LINE_HEIGHT = 87
FONT_SIZE = 60
EMOJI_SIZE = 66
ELLIPSIS = "..."

THAI_FONT = Path(__file__).parent.parent / "assets" / "fonts" / "NotoSansThaiLooped.ttf"
# From the fonts-noto-color-emoji package; it only has a 109px bitmap size.
EMOJI_FONT = Path("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf")
EMOJI_FONT_SIZE = 109

# A line is a list of (token, is_emoji).
Line = list[tuple[str, bool]]


@lru_cache(maxsize=1)
def _font() -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(str(THAI_FONT), FONT_SIZE)
    font.set_variation_by_name("Bold")
    return font


def _words(text: str) -> Line:
    return [(word, False) for word in word_tokenize(text, keep_whitespace=True)]


def _tokens(paragraph: str) -> Line:
    tokens: Line = []
    position = 0
    for found in emoji.emoji_list(paragraph):
        tokens += _words(paragraph[position:found["match_start"]])
        tokens.append((found["emoji"], True))
        position = found["match_end"]
    return tokens + _words(paragraph[position:])


def _token_width(token: tuple[str, bool]) -> float:
    text, is_emoji = token
    return EMOJI_SIZE if is_emoji else _font().getlength(text)


def line_width(line: Line) -> float:
    return sum(_token_width(token) for token in line)


def _strip(line: Line) -> Line:
    while line and not line[0][0].strip():
        line = line[1:]
    while line and not line[-1][0].strip():
        line = line[:-1]
    return line


def _wrap(paragraph: str) -> list[Line]:
    lines: list[Line] = []
    line: Line = []
    for token in _tokens(paragraph):
        # A single word wider than the card (a URL) is split into characters.
        too_wide = _token_width(token) > TEXT_WIDTH
        for part in ([(c, False) for c in token[0]] if too_wide else [token]):
            if line and line_width(line + [part]) > TEXT_WIDTH:
                lines.append(_strip(line))
                line = []
            line.append(part)
    lines.append(_strip(line))
    return lines


def layout(text: str) -> list[Line]:
    """Wraps text into at most MAX_LINES lines, ending with "..." when cut."""
    lines: list[Line] = []
    for paragraph in text.strip().split("\n"):
        lines += _wrap(paragraph)
        if len(lines) > MAX_LINES:
            break
    if len(lines) <= MAX_LINES:
        return lines
    lines = lines[:MAX_LINES]
    last = lines[-1]
    while last and line_width(last + [(ELLIPSIS, False)]) > TEXT_WIDTH:
        last = last[:-1]
    last = _strip(last)
    if last and not last[-1][1]:
        last[-1] = (last[-1][0] + ELLIPSIS, False)
    else:
        last.append((ELLIPSIS, False))
    lines[-1] = last
    return lines


def _rgb(argb: str) -> tuple[int, int, int]:
    return tuple(int(argb[i:i + 2], 16) for i in (2, 4, 6))


def _emoji_image(char: str) -> Optional[Image.Image]:
    if not EMOJI_FONT.exists():
        return None
    font = ImageFont.truetype(str(EMOJI_FONT), EMOJI_FONT_SIZE)
    box = font.getbbox(char)
    image = Image.new("RGBA", (box[2], box[3]))
    ImageDraw.Draw(image).text((0, 0), char, font=font, embedded_color=True)
    return ImageOps.contain(image.crop(box), (EMOJI_SIZE, EMOJI_SIZE))


def render(
    text: str,
    background: Optional[bytes],
    background_color: str,
    text_color: str,
) -> bytes:
    """Returns the card as PNG bytes. Colours are Facebook's AARRGGBB strings."""
    if background:
        source = Image.open(io.BytesIO(background)).convert("RGB")
        card = ImageOps.fit(source, SIZE, Image.Resampling.LANCZOS)
    else:
        card = Image.new("RGB", SIZE, _rgb(background_color))
    draw = ImageDraw.Draw(card)
    fill = _rgb(text_color)

    lines = layout(text)
    y = (SIZE[1] - LINE_HEIGHT * len(lines)) / 2 + LINE_HEIGHT / 2
    for line in lines:
        x = (SIZE[0] - line_width(line)) / 2
        run = ""
        # Neighbouring words are drawn together; emoji are pasted between runs.
        for token, is_emoji in line + [("", True)]:
            if not is_emoji:
                run += token
                continue
            draw.text((x, y), run, font=_font(), fill=fill, anchor="lm")
            x += _font().getlength(run)
            run = ""
            if token:
                image = _emoji_image(token)
                if image:
                    position = (int(x), int(y - image.height / 2))
                    card.paste(image, position, image)
                x += EMOJI_SIZE
        y += LINE_HEIGHT

    output = io.BytesIO()
    card.save(output, "PNG")
    return output.getvalue()
