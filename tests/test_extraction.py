import numpy as np
import pymupdf

from manualrag.ingest.extract import _split_cells, extract_document, remove_ruling_lines


def _pages(settings, name):
    pdf = next(settings.manuals_dir.glob(f"{name}*.pdf"))
    return extract_document(pdf, settings.figures_dir, ocr_dpi=300)


def test_native_tables_keep_headers(settings):
    pages = _pages(settings, "CE-DT-100_RevC")
    tables = {t.caption: t for p in pages for t in p.tables}
    fuse = tables["Table 3-1 Primary fuse selection at 12.47 kV"]
    assert fuse.header[0] == "kVA"
    assert ["500", "23.1 A", "C12 (40 A)", "80 A"] in fuse.rows


def test_vector_diagram_labels_are_extracted(settings):
    pages = _pages(settings, "CE-DT-100_RevC")
    figs = [f for p in pages for f in p.figures if f.kind == "vector"]
    assert len(figs) == 1
    sld = figs[0]
    assert sld.caption.startswith("Figure 4-1")
    for label in ["SOURCE A 12.47 kV", "SOURCE B 12.47 kV", "LBS-2 600A"]:
        assert label in sld.labels
    assert sld.png_path and pymupdf.Pixmap(sld.png_path).width > 100


def test_table_grid_lines_are_not_figures(settings):
    pages = _pages(settings, "CE-SR-210")
    # page 1 has two tables and no drawing
    assert pages[0].figures == []
    assert len(pages[0].tables) == 2


def test_raster_chart_is_a_figure(settings):
    pages = _pages(settings, "CE-DT-100_RevC")
    charts = [f for p in pages for f in p.figures if f.kind == "raster"]
    assert charts and charts[0].caption.startswith("Figure 5-1")


def test_scanned_page_is_ocred_with_table(settings):
    pages = _pages(settings, "CE-FS-050")
    page = pages[0]
    assert page.ocr and page.ocr_confidence > 70
    table = page.tables[0]
    assert table.header == ["Transformer kVA", "Voltage", "Fuse link"]
    assert any(r[0] == "50" and r[-1] == "6K" for r in table.rows)


def test_ruling_line_removal_erases_long_lines():
    img = np.full((200, 400, 3), 255, np.uint8)
    img[100, 20:380] = 0  # long horizontal rule
    cleaned = remove_ruling_lines(img)
    assert cleaned[100, 200] == 255


def test_split_cells_uses_gaps():
    words = [
        {"text": "100", "x0": 0, "x1": 20},
        {"text": "7.2", "x0": 80, "x1": 95},
        {"text": "kV", "x0": 98, "x1": 110},
        {"text": "12K", "x0": 150, "x1": 170},
    ]
    assert [t for t, _ in _split_cells(words)] == ["100", "7.2 kV", "12K"]
