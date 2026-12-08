"""Generate the synthetic bill images used by the receipt eval cases.

These are rendered, not photographed, so they are easier than real photos;
the eval report says so. Re-run after editing: python evals/make_receipts.py
"""

import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).parent / "receipts"

RECEIPTS = {
    "pizza.png": {
        "header": ["SLICE OF ITALY", "Koramangala, Bengaluru", "GSTIN 29ABCDE1234F1Z5"],
        "items": [
            ("Farmhouse Pizza (M)", "559.00"),
            ("Garlic Breadsticks", "139.00"),
            ("Choco Lava Cake x2", "214.00"),
        ],
        "totals": [
            ("Sub Total", "912.00"),
            ("CGST 2.5%", "22.80"),
            ("SGST 2.5%", "22.80"),
            ("Round Off", "0.40"),
            ("GRAND TOTAL", "958.00"),
        ],
    },
    "grocery.png": {
        "header": ["FRESHMART SUPERMARKET", "Sector 18, Noida", "Bill No: 48213"],
        "items": [
            ("Atta 5kg", "245.00"),
            ("Toor Dal 1kg", "165.00"),
            ("Milk 500ml x6", "198.00"),
            ("Eggs (30)", "210.00"),
            ("Instant Noodles 12pk", "168.00"),
            ("Bread", "50.00"),
            ("Onion 2kg", "80.00"),
            ("Tomato 1kg", "40.50"),
            ("Detergent 1kg", "89.00"),
        ],
        "totals": [("Discount", "0.00"), ("NET AMOUNT", "1245.50")],
    },
    "cafe.png": {
        "header": ["BREW & BEAN CAFE", "FC Road, Pune"],
        "items": [("Cold Coffee x2", "240.00"), ("Veg Club Sandwich", "160.00")],
        "totals": [("Subtotal", "400.00"), ("GST 5%", "20.00"), ("TOTAL", "420.00")],
    },
}


def render(spec: dict) -> Image.Image:
    font = ImageFont.load_default(size=22)
    bold = ImageFont.load_default(size=26)
    width, line = 520, 34
    rows = len(spec["header"]) + len(spec["items"]) + len(spec["totals"]) + 5
    img = Image.new("RGB", (width, rows * line + 40), "#fbf8f1")
    d = ImageDraw.Draw(img)
    y = 20
    for text in spec["header"]:
        d.text(((width - d.textlength(text, font=bold)) / 2, y), text, fill="#222", font=bold)
        y += line
    d.text((20, y), "-" * 60, fill="#555", font=font)
    y += line
    for name, price in spec["items"] + [("", "")] + spec["totals"]:
        if not name:
            d.text((20, y - 10), "-" * 60, fill="#555", font=font)
            y += line // 2
            continue
        f = bold if name.isupper() else font
        d.text((20, y), name, fill="#222", font=f)
        d.text((width - 20 - d.textlength(price, font=f), y), price, fill="#222", font=f)
        y += line
    d.text((20, y + 10), "Thank you! Visit again", fill="#555", font=font)
    # a little realism: slight tilt and blur, like a phone photo
    img = img.rotate(random.uniform(-1.5, 1.5), expand=True, fillcolor="#d9d4c7")
    return img.filter(ImageFilter.GaussianBlur(0.6))


def main() -> None:
    random.seed(7)
    OUT.mkdir(exist_ok=True)
    for name, spec in RECEIPTS.items():
        render(spec).save(OUT / name)
        print("wrote", OUT / name)


if __name__ == "__main__":
    main()
