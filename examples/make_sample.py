"""Generate examples/sample-report.pdf: a fictional one-page report with a
heading, a paragraph, a table, a labelled bar chart and an unlabelled line
chart. Rendered as an image, so it also exercises OCR like a scanned page.

    python examples/make_sample.py
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).with_name("sample-report.pdf")
W, H = 1654, 2339  # A4 at 200 dpi
img = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(img)


def font(size):
    return ImageFont.load_default(size=size)


d.text((120, 100), "Northwind Car Rentals", font=font(30), fill="#666")
d.text((120, 145), "Fleet Claims Review - H1 2026", font=font(60), fill="black")
d.text((120, 240), "Motor claims for the rental fleet by vehicle class, with the monthly loss\n"
                   "ratio for the first half of the year. All figures are fictional.", font=font(30), fill="#333")

# Table
rows = [("Vehicle class", "Vehicles", "Claims", "Paid (USD)"),
        ("Compact", "120", "18", "41,200"),
        ("SUV / 4WD", "85", "14", "52,900"),
        ("Van", "30", "6", "15,300"),
        ("Luxury", "22", "5", "38,750")]
x, y, cw, rh = 120, 360, [480, 280, 280, 330], 58
for i, row in enumerate(rows):
    cx = x
    for j, cell in enumerate(row):
        d.rectangle((cx, y + i * rh, cx + cw[j], y + (i + 1) * rh), outline="black", width=2,
                    fill="#eeeeee" if i == 0 else None)
        d.text((cx + 14, y + i * rh + 14), cell, font=font(28), fill="black")
        cx += cw[j]


def axes(x0, y0, x1, y1, title):
    d.text((x0, y0 - 70), title, font=font(36), fill="black")
    d.line((x0, y1, x1, y1), fill="black", width=3)
    d.line((x0, y0, x0, y1), fill="black", width=3)


# Bar chart with printed values
x0, y0, x1, y1 = 200, 840, 1450, 1360
axes(x0, y0, x1, y1, "Claims paid by vehicle class (USD thousands)")
data = [("Compact", 41.2), ("SUV / 4WD", 52.9), ("Van", 15.3), ("Luxury", 38.8)]
bw = (x1 - x0) / len(data)
for i, (name, v) in enumerate(data):
    bx = x0 + i * bw + bw * 0.2
    top = y1 - (v / 60) * (y1 - y0)
    d.rectangle((bx, top, bx + bw * 0.6, y1), fill="#3b6fd8")
    d.text((bx + bw * 0.18, top - 40), f"{v}", font=font(30), fill="black")
    d.text((bx, y1 + 15), name, font=font(28), fill="black")

# Line chart without value labels (values must be read off the axis)
x0, y0, x1, y1 = 200, 1560, 1450, 2060
axes(x0, y0, x1, y1, "Monthly loss ratio (%)")
for pct in (0, 20, 40, 60, 80):
    yy = y1 - pct / 80 * (y1 - y0)
    d.line((x0, yy, x1, yy), fill="#dddddd", width=1)
    d.text((x0 - 60, yy - 15), str(pct), font=font(26), fill="black")
months, vals = ["Jan", "Feb", "Mar", "Apr", "May", "Jun"], [62, 55, 48, 70, 66, 40]
step = (x1 - x0) / len(months)
pts = [(x0 + step * (i + 0.5), y1 - v / 80 * (y1 - y0)) for i, v in enumerate(vals)]
d.line(pts, fill="#d8603b", width=6)
for (px, py), m in zip(pts, months):
    d.ellipse((px - 10, py - 10, px + 10, py + 10), fill="#d8603b")
    d.text((px - 25, y1 + 15), m, font=font(28), fill="black")

d.text((120, 2190), "Prepared for demonstration purposes only.", font=font(26), fill="#777")
img.save(OUT, "PDF", resolution=200)
print(f"wrote {OUT}")
