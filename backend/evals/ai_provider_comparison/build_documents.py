"""Render the synthetic image and PDF sources described in items.json into documents/.

Run once after editing items.json; the rendered files are committed, and they are the exact
bytes every run sends. Layout jitter is seeded by item id; the photo noise is not, so a
re-render is near-identical rather than byte-identical. Fonts are the macOS system fonts (handwriting faces such
as Bradley Hand and Noteworthy); on another system set FONT_DIR to a folder holding them.

    python build_documents.py            # render every image/PDF item
    python build_documents.py vet_note_01
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent
DOCS = HERE / "documents"
FONT_DIRS = [Path(os.environ["FONT_DIR"])] if os.environ.get("FONT_DIR") else [
    Path("/System/Library/Fonts/Supplemental"), Path("/System/Library/Fonts")]
FONT_FILES = {
    "Bradley Hand Bold": "Bradley Hand Bold.ttf", "Noteworthy": "Noteworthy.ttc", "Chalkboard": "Chalkboard.ttc",
    "Marker Felt": "MarkerFelt.ttc", "Arial": "Arial.ttf", "Arial Bold": "Arial Bold.ttf", "Courier": "Courier New.ttf",
}
EXTENSIONS = {"image/jpeg": ".jpg", "application/pdf": ".pdf"}


def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    for folder in FONT_DIRS:
        path = folder / FONT_FILES[name]
        if path.exists():
            return ImageFont.truetype(str(path), size)
    raise SystemExit(f"Font {name!r} not found; set FONT_DIR")


def rng_for(item_id: str) -> random.Random:
    return random.Random(int(hashlib.sha256(item_id.encode()).hexdigest()[:12], 16))


# ---------- photo effects: what a phone photo of paper on a desk does to it ----------

def photo(page: Image.Image, spec: dict, rng: random.Random) -> Image.Image:
    desk = (92, 74, 58)
    w, h = page.size
    canvas_img = Image.new("RGB", (int(w * 1.12), int(h * 1.12)), desk)
    canvas_img.paste(page, ((canvas_img.width - w) // 2, (canvas_img.height - h) // 2))
    img = canvas_img.rotate(spec.get("rotate", 0), resample=Image.BICUBIC, expand=False, fillcolor=desk)
    p = spec.get("perspective", 0)
    if p:
        cw, ch = img.size
        d = lambda: rng.uniform(0, p) * cw  # noqa: E731
        quad = (d(), d(), d(), ch - d(), cw - d(), ch - d(), cw - d(), d())
        img = img.transform(img.size, Image.QUAD, quad, resample=Image.BICUBIC, fillcolor=desk)
    shade = spec.get("shadow", 0)
    if shade:
        grad = Image.new("L", img.size)
        gd = ImageDraw.Draw(grad)
        angle = rng.uniform(0, 2 * math.pi)
        for x in range(0, img.width, 8):
            v = int(255 * shade * (0.5 + 0.5 * math.cos(angle) * (x / img.width - 0.5) * 2))
            gd.rectangle([x, 0, x + 8, img.height], fill=max(0, min(255, v)))
        img = Image.composite(Image.new("RGB", img.size, (0, 0, 0)), img, grad.filter(ImageFilter.GaussianBlur(40)))
    if spec.get("glare"):
        glare = Image.new("L", img.size, 0)
        ImageDraw.Draw(glare).ellipse([img.width * 0.55, img.height * 0.05, img.width * 0.95, img.height * 0.4], fill=150)
        img = Image.composite(Image.new("RGB", img.size, (255, 255, 255)), img, glare.filter(ImageFilter.GaussianBlur(60)))
    if spec.get("blur"):
        img = img.filter(ImageFilter.GaussianBlur(spec["blur"]))
    noise = Image.effect_noise(img.size, 18).convert("RGB")
    img = Image.blend(img, noise, 0.06)
    img.thumbnail((1600, 1600))
    return img


def paper(kind: str, size: tuple) -> Image.Image:
    w, h = size
    base = {"whiteboard": (246, 248, 250), "receipt": (250, 247, 236)}.get(kind, (250, 249, 243))
    img = Image.new("RGB", size, base)
    d = ImageDraw.Draw(img)
    if kind == "lined":
        for y in range(140, h, 62):
            d.line([(40, y), (w - 40, y)], fill=(170, 195, 225), width=2)
        d.line([(110, 0), (110, h)], fill=(225, 150, 150), width=2)
    if kind == "receipt":
        d.rectangle([0, 0, w, 70], fill=(225, 220, 205))
        d.text((30, 18), "RECEIPT", font=font("Arial Bold", 34), fill=(120, 110, 90))
    return img


# ---------- renderers ----------

def handwritten(item: dict, rng: random.Random) -> Image.Image:
    r = item["render"]
    size = (1500, 1150) if r.get("paper") != "receipt" else (1050, 1300)
    img = paper(r.get("paper", "plain"), size)
    d = ImageDraw.Draw(img)
    f = font(r["font"], 46)
    ink = tuple(r.get("ink", [25, 35, 95]))
    y = 120 if r.get("paper") != "receipt" else 110
    for n, line in enumerate(r["lines"]):
        x = 140 + rng.randint(-10, 14)
        d.text((x, y + rng.randint(-4, 4)), line, font=f, fill=ink)
        if n in r.get("strike_lines", []):
            tw = d.textlength(line, font=f)
            d.line([(x - 6, y + 30), (x + tw + 6, y + 22)], fill=ink, width=5)
        y += 62 + rng.randint(-3, 5)
    return photo(img, r, rng)


def _form_rows(fields):
    return [(label, value) for label, value in fields]


def form_image(r: dict) -> Image.Image:
    img = Image.new("RGB", (1300, 1650), (252, 252, 250))
    d = ImageDraw.Draw(img)
    d.rectangle([40, 40, 1260, 1610], outline=(40, 40, 40), width=3)
    d.text((70, 70), r["title"], font=font("Arial Bold", 34), fill=(20, 20, 20))
    d.line([(60, 130), (1240, 130)], fill=(40, 40, 40), width=2)
    y = 170
    for label, value in _form_rows(r["fields"]):
        d.text((80, y), label, font=font("Arial", 26), fill=(80, 80, 80))
        d.rectangle([460, y - 6, 1220, y + 40], outline=(150, 150, 150), width=1)
        d.text((475, y), value, font=font("Courier", 30), fill=(10, 10, 10))
        if label == r.get("stain_field"):
            stain = Image.new("L", img.size, 0)
            ImageDraw.Draw(stain).ellipse([440, y - 34, 920, y + 66], fill=255)
            img = Image.composite(Image.new("RGB", img.size, (150, 110, 70)), img, stain.filter(ImageFilter.GaussianBlur(3)))
            d = ImageDraw.Draw(img)
        y += 78
    d.text((80, 1540), r.get("footer", ""), font=font("Arial", 22), fill=(120, 120, 120))
    return img


def form_photo(item: dict, rng: random.Random) -> Image.Image:
    return photo(form_image(item["render"]), item["render"], rng)


def money(v: float) -> str:
    return f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"


def invoice_image(r: dict) -> Image.Image:
    img = Image.new("RGB", (1300, 1650), (253, 253, 251))
    d = ImageDraw.Draw(img)
    d.text((70, 60), r["vendor"], font=font("Arial Bold", 38), fill=(20, 40, 70))
    y = 115
    for line in r.get("vendor_lines", []):
        d.text((70, y), line, font=font("Arial", 24), fill=(70, 70, 70))
        y += 32
    d.text((900, 60), "INVOICE", font=font("Arial Bold", 40), fill=(20, 40, 70))
    d.text((900, 120), f"No. {r['number']}", font=font("Arial", 26), fill=(30, 30, 30))
    if r.get("date"):
        d.text((900, 156), f"Date: {r['date']}", font=font("Arial", 26), fill=(30, 30, 30))
    d.text((70, 240), f"Bill to: {r['bill_to']}", font=font("Arial", 26), fill=(30, 30, 30))
    y = 320
    for x, head in ((70, "Description"), (720, "Qty"), (820, "Unit"), (930, "Price"), (1090, "Amount")):
        d.text((x, y), head, font=font("Arial Bold", 24), fill=(30, 30, 30))
    d.line([(60, y + 40), (1240, y + 40)], fill=(60, 60, 60), width=2)
    y += 60
    for desc, qty, unit, price, amount in r["lines"]:
        d.text((70, y), desc, font=font("Arial", 24), fill=(20, 20, 20))
        d.text((720, y), str(qty), font=font("Arial", 24), fill=(20, 20, 20))
        d.text((820, y), unit, font=font("Arial", 24), fill=(20, 20, 20))
        d.text((930, y), money(price), font=font("Arial", 24), fill=(20, 20, 20))
        d.text((1090, y), money(amount), font=font("Arial", 24), fill=(20, 20, 20))
        y += 46
    y += 30
    d.line([(820, y), (1240, y)], fill=(60, 60, 60), width=2)
    y += 20
    for label, value in r["totals"]:
        bold = label.lower() == "total"
        d.text((820, y), label, font=font("Arial Bold" if bold else "Arial", 26), fill=(20, 20, 20))
        d.text((1090, y), money(value), font=font("Arial Bold" if bold else "Arial", 26), fill=(20, 20, 20))
        y += 44
    d.text((70, 1580), "SYNTHETIC TEST DOCUMENT", font=font("Arial", 20), fill=(140, 140, 140))
    if r.get("stamp"):
        stamp = Image.new("RGBA", (620, 150), (0, 0, 0, 0))
        sd = ImageDraw.Draw(stamp)
        sd.rectangle([4, 4, 616, 146], outline=(200, 30, 30, 220), width=6)
        sd.text((28, 40), r["stamp"], font=font("Arial Bold", 44), fill=(200, 30, 30, 220))
        stamp = stamp.rotate(14, expand=True)
        img.paste(stamp, (520, 980), stamp)
    return img


def invoice_photo(item: dict, rng: random.Random) -> Image.Image:
    return photo(invoice_image(item["render"]), item["render"], rng)


def shelf(item: dict, rng: random.Random) -> Image.Image:
    r = item["render"]
    rows = r["shelves"]
    img = Image.new("RGB", (1600, 400 * len(rows) + 80), (205, 190, 165))
    d = ImageDraw.Draw(img)
    for i, row in enumerate(rows):
        base = 80 + 400 * (i + 1)
        d.rectangle([0, base - 18, 1600, base + 6], fill=(120, 85, 55))
        x = 60
        for group in row:
            for n in range(group["count"]):
                color = tuple(group.get("color", [160, 140, 110]))
                kind = group["kind"]
                if kind == "bag":
                    w, h = 200, 290
                    d.rounded_rectangle([x, base - 18 - h, x + w, base - 18], radius=18, fill=color, outline=(40, 40, 40), width=3)
                elif kind == "bottle":
                    w, h = 110, 250
                    d.rectangle([x + 35, base - 18 - h, x + 75, base - 18 - h + 40], fill=(240, 240, 240), outline=(40, 40, 40), width=2)
                    d.rounded_rectangle([x, base - 18 - h + 40, x + w, base - 18], radius=14, fill=color, outline=(40, 40, 40), width=3)
                elif kind == "tub":
                    w, h = 150, 170
                    d.rounded_rectangle([x, base - 18 - h, x + w, base - 18], radius=10, fill=color, outline=(40, 40, 40), width=3)
                    d.rectangle([x - 6, base - 18 - h - 18, x + w + 6, base - 18 - h], fill=(230, 230, 230), outline=(40, 40, 40), width=2)
                elif kind in ("box", "box_closed"):
                    w, h = 260, 180
                    d.rectangle([x, base - 18 - h, x + w, base - 18], fill=color, outline=(40, 40, 40), width=3)
                    d.line([(x, base - 18 - h + 30), (x + w, base - 18 - h + 30)], fill=(90, 70, 50), width=3)
                elif kind == "bucket":
                    w, h = 150, 170
                    d.polygon([(x, base - 18 - h), (x + w, base - 18 - h), (x + w - 18, base - 18), (x + 18, base - 18)], fill=color, outline=(30, 30, 30))
                    d.arc([x + 10, base - 18 - h - 70, x + w - 10, base - 18 - h + 30], 180, 360, fill=(60, 60, 60), width=4)
                elif kind == "bin_closed":
                    w, h = 280, 260
                    d.rectangle([x, base - 18 - h, x + w, base - 18], fill=(90, 95, 100), outline=(30, 30, 30), width=3)
                    d.rectangle([x - 10, base - 18 - h - 22, x + w + 10, base - 18 - h], fill=(70, 75, 80), outline=(30, 30, 30), width=3)
                else:
                    raise SystemExit(f"Unknown shelf object {kind}")
                if group.get("label"):
                    label_font = font("Arial Bold", 26 if kind != "tub" else 22)
                    words = group["label"].split(" ")
                    lines, cur = [], ""
                    for word in words:
                        trial = (cur + " " + word).strip()
                        if d.textlength(trial, font=label_font) > w - 20 and cur:
                            lines.append(cur)
                            cur = word
                        else:
                            cur = trial
                    lines.append(cur)
                    ly = base - 18 - h // 2 - 16 * len(lines)
                    for line in lines:
                        tw = d.textlength(line, font=label_font)
                        d.rectangle([x + (w - tw) / 2 - 6, ly - 2, x + (w + tw) / 2 + 6, ly + 30], fill=(250, 250, 245))
                        d.text((x + (w - tw) / 2, ly), line, font=label_font, fill=(20, 20, 20))
                        ly += 34
                x += w + 24
            x += 30
    return photo(img, r, rng)


def form_pdf(item: dict, path: Path) -> None:
    r = item["render"]
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    w, h = letter
    c.setFont("Helvetica-Bold", 13)
    c.drawString(50, h - 60, r["title"])
    c.line(50, h - 70, w - 50, h - 70)
    y = h - 105
    for label, value in r["fields"]:
        c.setFont("Helvetica", 10)
        c.drawString(55, y, label)
        c.rect(220, y - 6, w - 270, 20)
        c.setFont("Courier", 11)
        c.drawString(228, y, value)
        y -= 32
    c.setFont("Helvetica", 8)
    c.drawString(55, 40, r.get("footer", ""))
    c.showPage()
    c.save()


def invoice_pdf(item: dict, path: Path) -> None:
    r = item["render"]
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    w, h = letter
    c.setFont("Helvetica-Bold", 16)
    c.drawString(50, h - 60, r["vendor"])
    c.setFont("Helvetica", 10)
    y = h - 78
    for line in r.get("vendor_lines", []):
        c.drawString(50, y, line)
        y -= 14
    c.setFont("Helvetica-Bold", 18)
    c.drawString(420, h - 60, "INVOICE")
    c.setFont("Helvetica", 11)
    c.drawString(420, h - 80, f"No. {r['number']}")
    if r.get("date"):
        c.drawString(420, h - 96, f"Date: {r['date']}")
    c.drawString(50, h - 140, f"Bill to: {r['bill_to']}")
    y = h - 180
    c.setFont("Helvetica-Bold", 10)
    for x, head in ((50, "Description"), (330, "Qty"), (370, "Unit"), (420, "Price"), (500, "Amount")):
        c.drawString(x, y, head)
    c.line(50, y - 5, w - 50, y - 5)
    c.setFont("Helvetica", 10)
    y -= 22
    for desc, qty, unit, price, amount in r["lines"]:
        c.drawString(50, y, desc)
        c.drawString(330, y, str(qty))
        c.drawString(370, y, unit)
        c.drawString(420, y, money(price))
        c.drawString(500, y, money(amount))
        y -= 18
    y -= 14
    c.line(370, y + 8, w - 50, y + 8)
    for label, value in r["totals"]:
        c.setFont("Helvetica-Bold" if label.lower() == "total" else "Helvetica", 10)
        c.drawString(370, y - 6, label)
        c.drawString(500, y - 6, money(value))
        y -= 18
    if r.get("stamp"):
        c.saveState()
        c.setStrokeColorRGB(0.8, 0.1, 0.1)
        c.setFillColorRGB(0.8, 0.1, 0.1)
        c.translate(250, 260)
        c.rotate(14)
        c.setLineWidth(3)
        c.rect(0, 0, 260, 50)
        c.setFont("Helvetica-Bold", 18)
        c.drawString(12, 17, r["stamp"])
        c.restoreState()
    c.setFont("Helvetica", 8)
    c.drawString(50, 40, "SYNTHETIC TEST DOCUMENT")
    c.showPage()
    c.save()


IMAGE_RENDERERS = {"handwritten": handwritten, "form_photo": form_photo, "invoice_photo": invoice_photo, "shelf": shelf}
PDF_RENDERERS = {"form_pdf": form_pdf, "invoice_pdf": invoice_pdf}


def document_path(item: dict) -> Path:
    return DOCS / f"{item['id']}{EXTENSIONS[item['mime']]}"


def main(argv: list[str]) -> None:
    items = json.loads((HERE / "items.json").read_text())["items"]
    wanted = set(argv)
    DOCS.mkdir(exist_ok=True)
    for item in items:
        if "render" not in item or (wanted and item["id"] not in wanted):
            continue
        path = document_path(item)
        kind = item["render"]["kind"]
        if kind in PDF_RENDERERS:
            PDF_RENDERERS[kind](item, path)
        else:
            img = IMAGE_RENDERERS[kind](item, rng_for(item["id"]))
            img.save(path, "JPEG", quality=80, optimize=True)
        print(f"{path.name}  {path.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main(sys.argv[1:])
