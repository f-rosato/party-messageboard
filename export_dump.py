"""Turn a messageboard SQL dump into PNG cards, a DOCX and a PDF.

    .venv/Scripts/python export_dump.py --preview   # only the first image, as PNG
    .venv/Scripts/python export_dump.py             # everything

Output (in ./output by default):
    images/NNN_name.png   every photo with name and message underneath
    messages.docx         the text messages (those without a photo)
    messageboard.pdf      everything, as two columns of cards

Look and feel is configured in the STYLE section below.
"""
import argparse
import gzip
import io
import re
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from docx import Document
from docx.shared import Pt, RGBColor
from PIL import Image, ImageCms, ImageDraw, ImageFont, ImageOps
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent

# ============================== STYLE ==============================
# Colours and fonts (shared by PNG and PDF)
CARD_BG = "#fbf8f1"
NAME_COLOR = "#8e0b20"
BODY_COLOR = "#2a1a12"
NAME_FONT = "C:/Windows/Fonts/georgiab.ttf"
BODY_FONT = "C:/Windows/Fonts/segoeui.ttf"
LINE_HEIGHT = 1.35          # multiple of the font size

# PNG: sizes are fractions of the image width, so all cards look alike
PNG_MIN_WIDTH = 1200        # smaller photos are enlarged to this width (pixels)
PNG_NAME_SIZE = 0.046
PNG_BODY_SIZE = 0.040
PNG_PADDING = 0.045         # space around the text
PNG_GAP = 0.010             # space between name and message

# PDF (A4)
PAGE_BG = "#0c3b2a"
PDF_MARGIN_X = 17 * mm      # with these values two portrait photos fit in a column
PDF_MARGIN_Y = 12 * mm
PDF_GUTTER = 6 * mm         # space between columns and between cards
PDF_LOOKAHEAD = 8           # a gap may be filled by one of the next N cards (1 = strict order)
PDF_NAME_SIZE = 12          # points
PDF_BODY_SIZE = 10.5
PDF_PADDING = 4 * mm
PDF_GAP = 1 * mm
PDF_RADIUS = 2.5 * mm       # rounded card corners
PDF_IMAGE_DPI = 250

# DOCX
DOCX_NAME_FONT = "Georgia"
DOCX_BODY_FONT = "Segoe UI"
DOCX_NAME_SIZE = 13
DOCX_BODY_SIZE = 11
# ===================================================================


@dataclass
class Message:
    id: int
    name: str
    body: str
    image: bytes | None


# ---------- Reading the dump ----------

ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


def unescape(field):
    """Decode one field of PostgreSQL's COPY text format (\\N means NULL)."""
    if field == r"\N":
        return None
    return re.sub(r"\\(.)", lambda m: ESCAPES.get(m[1], m[1]), field)


def clean(text):
    """Normalise newlines and drop control characters (DOCX can't hold them)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    return re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", "", text).strip()


def read_dump(path):
    opener = gzip.open if path.suffix == ".gz" else open
    messages, columns = [], None
    with opener(path, "rt", encoding="utf-8", newline="\n") as f:
        for line in f:
            line = line.rstrip("\n")
            if columns is None:
                m = re.match(r"COPY public\.messages \((.*)\) FROM stdin;", line)
                if m:
                    columns = m[1].split(", ")
            elif line == r"\.":
                break
            else:
                row = dict(zip(columns, map(unescape, line.split("\t"))))
                image = row["image"]
                messages.append(Message(
                    id=int(row["id"]),
                    name=clean(row["name"]),
                    body=clean(row["body"]),
                    image=bytes.fromhex(image.removeprefix(r"\x")) if image else None,
                ))
    if columns is None:
        sys.exit(f"No messages table found in {path}")
    return sorted(messages, key=lambda m: m.id)


def open_photo(data):
    """Decode a photo: upright, in sRGB, without transparency."""
    img = Image.open(io.BytesIO(data))
    icc = img.info.get("icc_profile")
    img = ImageOps.exif_transpose(img)
    if icc and img.mode == "RGB":
        try:
            img = ImageCms.profileToProfile(
                img, ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile("sRGB"))
        except ImageCms.PyCMSError:
            pass  # unusable profile: keep the pixels as they are
    if img.has_transparency_data:
        rgba = img.convert("RGBA")
        img = Image.new("RGBA", rgba.size, CARD_BG)
        img.alpha_composite(rgba)
    return img.convert("RGB")


# ---------- Emoji ----------
# Text fonts have no emoji (and Windows has no flags at all), so they are drawn
# as Twemoji pictures, downloaded once into .emoji_cache.

_E = "[\u203c\u2049\u2122\u2139\u2194-\u21aa\u231a-\u23ff\u25aa-\u27bf\u2934-\u2b55\U0001f000-\U0001faff]"
_E1 = f"{_E}\ufe0f?[\U0001f3fb-\U0001f3ff]?"
EMOJI = re.compile(
    f"([\U0001f1e6-\U0001f1ff]{{2}}|[0-9#*]\ufe0f?\u20e3|{_E1}(?:\u200d{_E1})*)")
EMOJI_URL = "https://cdn.jsdelivr.net/gh/jdecked/twemoji@15.1.0/assets/72x72/{}.png"
EMOJI_CACHE = HERE / ".emoji_cache"
_emoji = {}


def emoji_file(char):
    """Path of the picture for an emoji, or None if it can't be obtained."""
    if char not in _emoji:
        if "\u200d" not in char:
            char_key = char.replace("\ufe0f", "")
        else:
            char_key = char
        code = "-".join(f"{ord(c):x}" for c in char_key)
        path = EMOJI_CACHE / f"{code}.png"
        if not path.exists():
            try:
                with urllib.request.urlopen(EMOJI_URL.format(code), timeout=15) as r:
                    data = r.read()
                EMOJI_CACHE.mkdir(exist_ok=True)
                path.write_bytes(data)
            except OSError as e:
                print(f"  warning: no picture for emoji {code} ({e})", file=sys.stderr)
                path = None
        _emoji[char] = path
    return _emoji[char]


def split_emoji(text):
    """Split text into (piece, emoji picture or None)."""
    for i, piece in enumerate(EMOJI.split(text)):
        if piece:
            yield piece, emoji_file(piece) if i % 2 else None


# ---------- Text layout, shared by PNG and PDF ----------

def wrap(text, width, size, measure):
    """Break text into lines of (x, piece, emoji picture or None)."""
    lines = []
    for paragraph in text.split("\n"):
        line, x = [], 0
        for token in re.findall(r"\s+|\S+", paragraph):
            parts = [(p, e, size * 1.2 if e else measure(p)) for p, e in split_emoji(token)]
            token_width = sum(w for *_, w in parts)
            if x and x + token_width > width:
                lines.append(line)
                line, x = [], 0
                if token.isspace():
                    continue
            if token_width > width:  # longer than a whole line: break anywhere
                parts = [(c, e, size * 1.2 if e else measure(c))
                         for p, e, _ in parts for c in ([p] if e else p)]
            for piece, emoji, w in parts:
                if x and x + w > width:
                    lines.append(line)
                    line, x = [], 0
                line.append((x, piece, emoji))
                x += w
        lines.append(line)
    return lines


def layout_text(msg, width, name_size, body_size, gap, measure):
    """Lay out name and message. Returns (height, [(x, baseline, piece, emoji, font, size)])."""
    items, y = [], 0
    for text, font, size in ((msg.name, "name", name_size), (msg.body, "body", body_size)):
        if not text:
            continue
        if items:
            y += gap
        for line in wrap(text, width, size, lambda s: measure(s, font, size)):
            items += [(x, y + size * 1.03, piece, emoji, font, size) for x, piece, emoji in line]
            y += size * LINE_HEIGHT
    return y, items


COLORS = {"name": NAME_COLOR, "body": BODY_COLOR}


# ---------- 1) PNG ----------

def make_png(msg, path):
    photo = open_photo(msg.image)
    if photo.width < PNG_MIN_WIDTH:
        photo = photo.resize(
            (PNG_MIN_WIDTH, round(photo.height * PNG_MIN_WIDTH / photo.width)), Image.LANCZOS)
    w = photo.width
    pad, name_size, body_size = round(w * PNG_PADDING), round(w * PNG_NAME_SIZE), round(w * PNG_BODY_SIZE)
    fonts = {"name": ImageFont.truetype(NAME_FONT, name_size),
             "body": ImageFont.truetype(BODY_FONT, body_size)}
    text_h, items = layout_text(msg, w - 2 * pad, name_size, body_size, w * PNG_GAP,
                                lambda s, font, size: fonts[font].getlength(s))

    card = Image.new("RGB", (w, round(photo.height + text_h + 2 * pad)), CARD_BG)
    card.paste(photo, (0, 0))
    draw = ImageDraw.Draw(card)
    for x, baseline, piece, emoji, font, size in items:
        x, y = pad + x, photo.height + pad + baseline
        if emoji:
            side = round(size * 1.1)
            pic = Image.open(emoji).convert("RGBA").resize((side, side), Image.LANCZOS)
            card.paste(pic, (round(x), round(y - size * 0.92)), pic)
        else:
            draw.text((x, y), piece, font=fonts[font], fill=COLORS[font], anchor="ls")
    path.parent.mkdir(parents=True, exist_ok=True)
    card.save(path)


def png_name(msg):
    slug = re.sub(r"[^\w-]+", "_", msg.name).strip("_")[:40]
    return f"{msg.id:03d}_{slug}.png" if slug else f"{msg.id:03d}.png"


# ---------- 2) DOCX ----------

def make_docx(messages, path):
    doc = Document()
    for msg in messages:
        for text, font, size, color in (
                (msg.name, DOCX_NAME_FONT, DOCX_NAME_SIZE, NAME_COLOR),
                (msg.body, DOCX_BODY_FONT, DOCX_BODY_SIZE, BODY_COLOR)):
            if not text:
                continue
            is_name = text is msg.name
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(2 if is_name else 16)
            p.paragraph_format.keep_with_next = is_name and bool(msg.body)
            for piece, emoji in split_emoji(text):
                run = p.add_run()
                if emoji:
                    run.add_picture(str(emoji), height=Pt(size * 1.1))
                    continue
                run.text = piece
                run.bold = is_name
                run.font.name = font
                run.font.size = Pt(size)
                run.font.color.rgb = RGBColor.from_string(color.lstrip("#"))
    doc.save(path)


# ---------- 3) PDF ----------

def make_pdf(messages, path):
    page_w, page_h = A4
    col_w = (page_w - 2 * PDF_MARGIN_X - PDF_GUTTER) / 2
    max_h = page_h - 2 * PDF_MARGIN_Y
    half_h = (max_h - PDF_GUTTER) / 2
    pdfmetrics.registerFont(TTFont("name", NAME_FONT))
    pdfmetrics.registerFont(TTFont("body", BODY_FONT))
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.setTitle("Messageboard")

    def new_page():
        pdf.setFillColor(PAGE_BG)
        pdf.rect(0, 0, page_w, page_h, stroke=0, fill=1)

    def draw_card(photo, img_w, img_h, text_h, items, x, top):
        card_h = img_h + text_h + 2 * PDF_PADDING
        pdf.saveState()
        clip = pdf.beginPath()
        clip.roundRect(x, top - card_h, col_w, card_h, PDF_RADIUS)
        pdf.clipPath(clip, stroke=0, fill=0)
        pdf.setFillColor(CARD_BG)
        pdf.rect(x, top - card_h, col_w, card_h, stroke=0, fill=1)
        if photo:
            px_w = min(photo.width, round(img_w / 72 * PDF_IMAGE_DPI))
            small = photo.resize((px_w, max(1, round(photo.height * px_w / photo.width))), Image.LANCZOS)
            jpeg = io.BytesIO()
            small.save(jpeg, "JPEG", quality=88)
            jpeg.seek(0)
            pdf.drawImage(ImageReader(jpeg), x + (col_w - img_w) / 2, top - img_h, img_w, img_h)
        for tx, baseline, piece, emoji, font, size in items:
            tx, ty = x + PDF_PADDING + tx, top - img_h - PDF_PADDING - baseline
            if emoji:
                pdf.drawImage(str(emoji), tx, ty - size * 0.18, size * 1.1, size * 1.1, mask="auto")
            else:
                pdf.setFillColor(COLORS[font])
                pdf.setFont(font, size)
                pdf.drawString(tx, ty, piece)
        pdf.restoreState()

    def prepare(msg):
        """Measure a card. Returns (height, arguments for draw_card)."""
        text_h, items = layout_text(
            msg, col_w - 2 * PDF_PADDING, PDF_NAME_SIZE, PDF_BODY_SIZE, PDF_GAP,
            lambda s, font, size: pdfmetrics.stringWidth(s, font, size))
        text_area = text_h + 2 * PDF_PADDING
        photo, img_w, img_h = None, 0, 0
        if msg.image:
            photo = open_photo(msg.image)
            # Full column width, but at most half a page high (a whole page if the text is long)
            room = half_h if text_area < half_h / 2 else max_h
            scale = min(col_w / photo.width, max(room - text_area, 30 * mm) / photo.height)
            img_w, img_h = photo.width * scale, photo.height * scale
        return img_h + text_area, (photo, img_w, img_h, text_h, items)

    new_page()
    used = [0, 0]  # height filled in each column
    remaining = list(messages)
    waiting = []   # the next cards, measured
    while remaining or waiting:
        while remaining and len(waiting) < PDF_LOOKAHEAD:
            waiting.append(prepare(remaining.pop(0)))
        # First waiting card that fits, trying the shorter column first
        columns = sorted((0, 1), key=lambda c: used[c])
        fit = next(((i, c) for i, (h, _) in enumerate(waiting) for c in columns
                    if used[c] + h <= max_h + 0.01), None)
        if fit is None and any(used):
            pdf.showPage()
            new_page()
            used = [0, 0]
            continue
        i, col = fit or (0, 0)  # a card taller than a page gets cut off
        card_h, card = waiting.pop(i)
        draw_card(*card, PDF_MARGIN_X + col * (col_w + PDF_GUTTER), page_h - PDF_MARGIN_Y - used[col])
        used[col] += card_h + PDF_GUTTER
    pdf.save()


# ---------- Command line ----------

def main():
    sys.stdout.reconfigure(errors="replace")  # names may not fit the console's encoding
    parser = argparse.ArgumentParser(description="Export a messageboard dump to PNG, DOCX and PDF.")
    parser.add_argument("dump", nargs="?", type=Path,
                        help=".sql or .sql.gz file (default: newest in messageboard_dump/)")
    parser.add_argument("-o", "--out", type=Path, default=HERE / "output", help="output folder")
    parser.add_argument("--preview", action="store_true",
                        help="only save the first image as PNG, to try out the style")
    args = parser.parse_args()

    if args.dump is None:
        dumps = sorted((HERE / "messageboard_dump").glob("*.sql*"))
        if not dumps:
            sys.exit("No dump found in messageboard_dump/")
        args.dump = dumps[-1]

    messages = read_dump(args.dump)
    photos = [m for m in messages if m.image]
    texts = [m for m in messages if not m.image]
    print(f"{args.dump.name}: {len(photos)} photos, {len(texts)} text messages")

    if args.preview:
        if not photos:
            sys.exit("There are no images in this dump")
        photos = photos[:1]
    for i, msg in enumerate(photos, 1):
        path = args.out / "images" / png_name(msg)
        make_png(msg, path)
        print(f"  [{i}/{len(photos)}] {path}")
    if args.preview:
        return

    args.out.mkdir(parents=True, exist_ok=True)
    make_docx(texts, args.out / "messages.docx")
    print(f"  {args.out / 'messages.docx'}")
    make_pdf(messages, args.out / "messageboard.pdf")
    print(f"  {args.out / 'messageboard.pdf'}")


if __name__ == "__main__":
    main()
