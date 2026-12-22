"""Page-level extraction for technical manuals.

For every page we produce *lines* (with font size, bold flag and bbox),
*tables* (header + rows) and *figures* (cropped PNG + labels + caption).
Native PDF text is used when present; image-only pages fall back to OCR.

Design notes
------------
* Tables are detected with PyMuPDF's `find_tables` on native pages. On scanned
  pages we reconstruct table rows from Tesseract word positions: a large
  horizontal gap between words marks a column boundary.
* Figures come in two flavours: raster images (e.g. a chart) and vector line
  drawings (single-line and wiring diagrams). Vector drawings that sit inside a
  table are table grid lines, not figures, so they are excluded.
* Text inside a figure (component labels such as "LBS-1 600A") is kept as the
  figure's labels and not duplicated into body text.
"""

from __future__ import annotations

import logging
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

log = logging.getLogger(__name__)

try:  # OCR is optional at import time so the package loads without Tesseract
    import cv2
    import numpy as np
    import pytesseract
    from PIL import Image
except ImportError:  # pragma: no cover
    pytesseract = None

CAPTION_RE = re.compile(r"^(Table|Figure)\s+\d+(-\d+)?\b", re.I)


@dataclass
class Line:
    text: str
    bbox: tuple[float, float, float, float]
    size: float = 10.0
    bold: bool = False
    conf: float | None = None  # OCR confidence 0..100


@dataclass
class TableData:
    header: list[str]
    rows: list[list[str]]
    bbox: tuple[float, float, float, float]
    caption: str = ""


@dataclass
class FigureData:
    bbox: tuple[float, float, float, float]
    kind: str  # "vector" | "raster"
    labels: list[str] = field(default_factory=list)
    caption: str = ""
    png_path: str | None = None


@dataclass
class PageData:
    number: int  # 1-based
    lines: list[Line]
    tables: list[TableData]
    figures: list[FigureData]
    ocr: bool = False
    ocr_confidence: float | None = None
    height: float = 792.0


def _inside(inner, outer, pad: float = 2.0) -> bool:
    return (
        inner[0] >= outer[0] - pad
        and inner[1] >= outer[1] - pad
        and inner[2] <= outer[2] + pad
        and inner[3] <= outer[3] + pad
    )


def _clean(s: str | None) -> str:
    return " ".join((s or "").replace("\n", " ").split())


# --------------------------------------------------------------------------- #
# Native pages
# --------------------------------------------------------------------------- #
def _native_lines(page: pymupdf.Page) -> list[Line]:
    out: list[Line] = []
    for block in page.get_text("dict")["blocks"]:
        for ln in block.get("lines", []):
            spans = [s for s in ln["spans"] if s["text"].strip()]
            if not spans:
                continue
            text = _clean("".join(s["text"] for s in spans))
            size = max(s["size"] for s in spans)
            bold = any("Bold" in s["font"] for s in spans)
            out.append(Line(text, tuple(ln["bbox"]), size, bold))
    return out


def _native_tables(page: pymupdf.Page) -> list[TableData]:
    tables = []
    for t in page.find_tables().tables:
        rows = [[_clean(c) for c in r] for r in t.extract()]
        rows = [r for r in rows if any(r)]
        if len(rows) < 2:
            continue
        tables.append(TableData(header=rows[0], rows=rows[1:], bbox=tuple(t.bbox)))
    return tables


def _vector_figure_regions(page: pymupdf.Page, exclude: list[tuple]) -> list[tuple]:
    """Union of vector drawing rectangles that are not table grid lines."""
    rects = []
    for d in page.get_drawings():
        r = d["rect"]
        bb = (r.x0, r.y0, r.x1, r.y1)
        if any(_inside(bb, ex, pad=4) for ex in exclude):
            continue
        rects.append(bb)
    if len(rects) < 4:  # a lone rule line is not a figure
        return []
    # merge overlapping / nearby rects into clusters
    clusters: list[list[float]] = []
    for bb in sorted(rects, key=lambda b: b[1]):
        for c in clusters:
            if bb[1] <= c[3] + 40 and bb[3] >= c[1] - 40:
                c[0], c[1] = min(c[0], bb[0]), min(c[1], bb[1])
                c[2], c[3] = max(c[2], bb[2]), max(c[3], bb[3])
                break
        else:
            clusters.append(list(bb))
    regions = []
    for c in clusters:
        w, h = c[2] - c[0], c[3] - c[1]
        if w * h > 8000:  # ignore tiny decorations
            regions.append((c[0] - 20, c[1] - 32, c[2] + 160, c[3] + 14))
    return regions


def _raster_figure_regions(page: pymupdf.Page) -> list[tuple]:
    regions = []
    for info in page.get_image_info():
        x0, y0, x1, y1 = info["bbox"]
        if (x1 - x0) * (y1 - y0) > 8000:
            regions.append((x0, y0, x1, y1))
    return regions


# --------------------------------------------------------------------------- #
# OCR pages
# --------------------------------------------------------------------------- #
def remove_ruling_lines(rgb: np.ndarray) -> np.ndarray:
    """Erase table grid lines before OCR.

    Tesseract reads cell borders as characters ('|', '[', 'I') and merges
    cells, which garbles tables. Long horizontal/vertical strokes are found
    with morphological opening and painted white; text strokes are too short
    to survive the opening, so they are untouched.
    """
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb
    binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15)
    horiz = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (60, 1)))
    vert = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 60)))
    mask = cv2.dilate(horiz | vert, np.ones((3, 3), np.uint8))
    clean = gray.copy()
    clean[mask > 0] = 255
    return cv2.medianBlur(clean, 3)


def _ocr_page(page: pymupdf.Page, dpi: int) -> tuple[list[Line], list[list[dict]], float]:
    """OCR a page. Returns lines in PDF coordinates, raw word rows (for table
    reconstruction) and the mean word confidence."""
    if pytesseract is None:
        raise RuntimeError("pytesseract/Pillow not installed; cannot OCR scanned pages")
    pix = page.get_pixmap(dpi=dpi)
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
    img = Image.fromarray(remove_ruling_lines(rgb))
    data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT, config="--psm 4")
    scale = 72.0 / dpi
    groups: dict[tuple, list[dict]] = {}
    for i, word in enumerate(data["text"]):
        if not word.strip() or float(data["conf"][i]) < 0:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        groups.setdefault(key, []).append(
            {
                "text": word,
                "x0": data["left"][i] * scale,
                "y0": data["top"][i] * scale,
                "x1": (data["left"][i] + data["width"][i]) * scale,
                "y1": (data["top"][i] + data["height"][i]) * scale,
                "h": data["height"][i] * scale,
                "conf": float(data["conf"][i]),
            }
        )
    lines, word_rows, confs = [], [], []
    for words in sorted(groups.values(), key=lambda ws: (round(ws[0]["y0"] / 4), ws[0]["x0"])):
        words.sort(key=lambda w: w["x0"])
        text = " ".join(w["text"] for w in words)
        bbox = (
            min(w["x0"] for w in words),
            min(w["y0"] for w in words),
            max(w["x1"] for w in words),
            max(w["y1"] for w in words),
        )
        conf = statistics.mean(w["conf"] for w in words)
        confs.extend(w["conf"] for w in words)
        size = statistics.median(w["h"] for w in words) * 1.35  # cap height -> font size
        lines.append(Line(text, bbox, size, False, conf))
        word_rows.append(words)
    return lines, word_rows, (statistics.mean(confs) if confs else 0.0)


def _split_cells(words: list[dict], min_gap: float = 14.0) -> list[tuple[str, float]]:
    """Group a row's words into cells; returns (text, x0) per cell."""
    cells: list[tuple[str, float]] = []
    cur, x0 = [words[0]["text"]], words[0]["x0"]
    for prev, w in zip(words, words[1:], strict=False):
        if w["x0"] - prev["x1"] > min_gap:
            cells.append((" ".join(cur), x0))
            cur, x0 = [], w["x0"]
        cur.append(w["text"])
    cells.append((" ".join(cur), x0))
    return cells


def _ocr_tables(lines: list[Line], word_rows: list[list[dict]]) -> list[TableData]:
    """Rebuild tables on OCR pages.

    Data rows are consecutive lines that split into the same number (>= 2) of
    widely spaced cells. Column positions come from the data rows, because
    header words are often packed too tightly to split on gaps alone; each
    header word is then assigned to the column it starts in. The line just
    above the header is used as the caption if it starts with "Table".
    """
    tables: list[TableData] = []
    i = 0
    while i < len(lines):
        cells = _split_cells(word_rows[i])
        if len(cells) < 2 or i == 0:
            i += 1
            continue
        j, rows = i, []
        while j < len(lines):
            c = _split_cells(word_rows[j])
            if len(c) != len(cells):
                break
            rows.append(c)
            j += 1
        if len(rows) < 2:
            i += 1
            continue
        starts = [statistics.median(r[k][1] for r in rows) for k in range(len(cells))]
        header_words = word_rows[i - 1]
        header = [""] * len(starts)
        for w in header_words:
            col = max([k for k, x in enumerate(starts) if x <= w["x0"] + 12] or [0])
            header[col] = (header[col] + " " + w["text"]).strip()
        caption = lines[i - 2].text if i >= 2 and lines[i - 2].text.lower().startswith("table") else ""
        top, bottom = lines[i - 1].bbox, lines[j - 1].bbox
        bbox = (min(top[0], bottom[0]), top[1], max(top[2], bottom[2]), bottom[3])
        tables.append(TableData(header, [[t for t, _ in r] for r in rows], bbox, caption=caption))
        i = j
    return tables


# --------------------------------------------------------------------------- #
# Page assembly
# --------------------------------------------------------------------------- #
def _nearest_caption(lines: list[Line], bbox: tuple, prefix: str, below: bool) -> str:
    best, best_d = "", 1e9
    for ln in lines:
        if not ln.text.lower().startswith(prefix):
            continue
        d = ln.bbox[1] - bbox[3] if below else bbox[1] - ln.bbox[3]
        if -6 <= d < 80 and d < best_d:
            best, best_d = ln.text, d
    return best


def extract_page(page: pymupdf.Page, figures_dir: Path, doc_key: str, ocr_dpi: int = 300) -> PageData:
    number = page.number + 1
    native = page.get_text().strip()
    if len(native) < 25 and page.get_images():
        lines, word_rows, conf = _ocr_page(page, ocr_dpi)
        tables = _ocr_tables(lines, word_rows)
        figures: list[FigureData] = []  # a full-page scan is not itself a figure
        is_ocr = True
    else:
        lines = _native_lines(page)
        tables = _native_tables(page)
        for t in tables:
            t.caption = _nearest_caption(lines, t.bbox, "table", below=False)
        table_boxes = [t.bbox for t in tables]
        regions = [("vector", r) for r in _vector_figure_regions(page, table_boxes)]
        regions += [("raster", r) for r in _raster_figure_regions(page)]
        figures = []
        for kind, r in regions:
            # labels are short strings drawn inside the figure; long lines that
            # merely overlap the padded region are body paragraphs
            labels = [
                ln.text for ln in lines if _inside(ln.bbox, r) and len(ln.text) <= 50 and not CAPTION_RE.match(ln.text)
            ]
            figures.append(FigureData(r, kind, labels, _nearest_caption(lines, r, "figure", below=True)))
        conf, is_ocr = None, False

    # render figure crops (used by the UI and by the optional vision model)
    figures_dir.mkdir(parents=True, exist_ok=True)
    for k, f in enumerate(figures, 1):
        clip = pymupdf.Rect(f.bbox) & page.rect
        out = figures_dir / f"{doc_key}_p{number}_fig{k}.png"
        page.get_pixmap(clip=clip, dpi=150).save(out)
        f.png_path = str(out)
        if f.kind == "raster" and not f.labels and pytesseract is not None:
            img = Image.open(out)
            text = pytesseract.image_to_string(img)
            f.labels = [t for t in (_clean(x) for x in text.splitlines()) if len(t) > 2]

    return PageData(number, lines, tables, figures, is_ocr, conf, page.rect.height)


def extract_document(pdf_path: Path, figures_dir: Path, ocr_dpi: int = 300) -> list[PageData]:
    doc = pymupdf.open(pdf_path)
    try:
        key = re.sub(r"[^A-Za-z0-9_-]", "_", pdf_path.stem)
        return [extract_page(p, figures_dir, key, ocr_dpi) for p in doc]
    finally:
        doc.close()
