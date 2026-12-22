"""Generate realistic, fully synthetic utility equipment manuals as PDFs.

Everything here is invented for demonstration ("Contoso Energy" is a fictional
utility). The manuals deliberately contain the things that make real technical
manuals hard for RAG:

* rating tables (transformer nameplates, fuse sizing, relay settings)
* vector line drawings (single-line diagram, trip-circuit wiring diagram)
* a raster line chart (top-oil temperature rise vs. load)
* numbered procedures with safety warnings
* an image-only "scanned" field guide that needs OCR
* an older, superseded revision with conflicting values (for data-quality checks)

Run:  python -m manualrag.synth.generate_manuals --out data/manuals
"""

from __future__ import annotations

import argparse
import io
import json
import random
from pathlib import Path

import matplotlib
import pymupdf as fitz

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from PIL import Image, ImageFilter  # noqa: E402
from reportlab.graphics.shapes import Circle, Drawing, Line, Rect, String  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.pagesizes import LETTER  # noqa: E402
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # noqa: E402
from reportlab.lib.units import inch  # noqa: E402
from reportlab.platypus import (  # noqa: E402
    Image as RLImage,
)
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

UTILITY = "Contoso Energy"

_styles = getSampleStyleSheet()
H1 = ParagraphStyle("H1", parent=_styles["Heading1"], fontSize=16, spaceAfter=8)
H2 = ParagraphStyle("H2", parent=_styles["Heading2"], fontSize=13, spaceAfter=6)
BODY = ParagraphStyle("Body", parent=_styles["BodyText"], fontSize=10, leading=13)
WARN = ParagraphStyle("Warn", parent=BODY, textColor=colors.HexColor("#8a1c1c"), fontName="Helvetica-Bold")
CAPTION = ParagraphStyle("Caption", parent=BODY, fontSize=9, fontName="Helvetica-Oblique")

_TABLE_STYLE = TableStyle(
    [
        ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dde3ea")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
)


def _table(rows: list[list[str]], widths: list[float] | None = None) -> Table:
    t = Table(rows, colWidths=widths, repeatRows=1)
    t.setStyle(_TABLE_STYLE)
    return t


def _p(text: str, style: ParagraphStyle = BODY) -> Paragraph:
    return Paragraph(text, style)


def _footer(doc_id: str, rev: str):
    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.drawString(inch, 0.55 * inch, f"{UTILITY}  |  {doc_id}  Rev {rev}")
        canvas.drawRightString(7.5 * inch, 0.55 * inch, f"Page {doc.page}")
        canvas.restoreState()

    return draw


# --------------------------------------------------------------------------- #
# Diagrams (vector) and charts (raster)
# --------------------------------------------------------------------------- #
def single_line_diagram() -> Drawing:
    """Loop-feed pad-mount transformer single-line diagram (vector graphics)."""
    d = Drawing(460, 210)
    y = 150
    d.add(String(10, y + 20, "SOURCE A  12.47 kV", fontSize=8))
    d.add(Line(20, y, 110, y))
    d.add(Rect(110, y - 10, 40, 20, fillColor=None))
    d.add(String(112, y - 25, "LBS-1 600A", fontSize=7))
    d.add(Line(150, y, 330, y))
    d.add(Rect(330, y - 10, 40, 20, fillColor=None))
    d.add(String(332, y - 25, "LBS-2 600A", fontSize=7))
    d.add(Line(370, y, 450, y))
    d.add(String(380, y + 20, "SOURCE B  12.47 kV", fontSize=8))
    # tap to fuse and transformer
    d.add(Line(240, y, 240, 120))
    d.add(Rect(232, 95, 16, 25, fillColor=None))
    d.add(String(252, 105, "BAY-O-NET FUSE + ELSP", fontSize=7))
    d.add(Line(240, 95, 240, 80))
    d.add(Circle(240, 68, 12, fillColor=None))
    d.add(Circle(240, 48, 12, fillColor=None))
    d.add(String(258, 60, "T1  500 kVA  12470GrdY/7200 - 480Y/277 V", fontSize=7))
    d.add(Line(240, 36, 240, 15))
    d.add(String(248, 18, "SECONDARY 480Y/277 V TO LOAD", fontSize=7))
    return d


def trip_circuit_diagram() -> Drawing:
    """Breaker trip-circuit wiring diagram (vector graphics)."""
    d = Drawing(460, 200)
    d.add(String(10, 180, "125 VDC (+)", fontSize=8))
    d.add(Line(20, 170, 440, 170))
    d.add(String(10, 20, "125 VDC (-)", fontSize=8))
    d.add(Line(20, 30, 440, 30))
    for x, label in [(90, "51 RELAY OUTPUT"), (210, "52a AUX CONTACT"), (330, "52TC TRIP COIL")]:
        d.add(Line(x, 170, x, 130))
        d.add(Rect(x - 18, 100, 36, 30, fillColor=None))
        d.add(String(x - 30, 88, label, fontSize=7))
        d.add(Line(x, 100, x, 30))
    d.add(String(150, 140, "TB1-4", fontSize=7))
    d.add(String(270, 140, "TB1-7", fontSize=7))
    d.add(String(150, 60, "CT RATIO 600:5 MR", fontSize=7))
    d.add(String(360, 60, "RED LIGHT = BREAKER CLOSED", fontSize=7))
    return d


def oil_temperature_chart() -> io.BytesIO:
    """Top-oil temperature rise vs. per-unit load (raster line graph)."""
    load = [0.25, 0.5, 0.75, 1.0, 1.1, 1.2, 1.3]
    onan = [8, 17, 30, 45, 52, 60, 69]
    fig, ax = plt.subplots(figsize=(5.2, 2.8), dpi=150)
    ax.plot(load, onan, marker="o", label="Top-oil rise (deg C)")
    ax.axhline(55, linestyle="--", color="red", label="55 C rated rise limit")
    ax.set_xlabel("Load (per unit of nameplate kVA)")
    ax.set_ylabel("Top-oil rise (deg C)")
    ax.set_title("Top-oil temperature rise vs load")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=7)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    buf.seek(0)
    return buf


# --------------------------------------------------------------------------- #
# Manual content
# --------------------------------------------------------------------------- #
NAMEPLATE = [
    ["kVA", "Primary", "Secondary", "Impedance %Z", "BIL (kV)", "Oil (gal)", "Weight (lb)"],
    ["75", "12470GrdY/7200", "208Y/120", "3.10", "95", "62", "1,850"],
    ["150", "12470GrdY/7200", "208Y/120", "3.30", "95", "78", "2,600"],
    ["300", "12470GrdY/7200", "480Y/277", "4.20", "95", "110", "3,900"],
    ["500", "12470GrdY/7200", "480Y/277", "4.80", "95", "145", "5,200"],
    ["750", "12470GrdY/7200", "480Y/277", "5.75", "95", "190", "6,800"],
    ["1000", "12470GrdY/7200", "480Y/277", "5.75", "95", "230", "8,100"],
]

FUSES = [
    ["kVA", "Full-load amps @12.47 kV", "Bay-O-Net sensing fuse", "ELSP backup fuse"],
    ["75", "3.5 A", "C04 (6 A)", "30 A"],
    ["150", "6.9 A", "C08 (15 A)", "30 A"],
    ["300", "13.9 A", "C10 (25 A)", "65 A"],
    ["500", "23.1 A", "C12 (40 A)", "80 A"],
    ["750", "34.7 A", "C14 (65 A)", "125 A"],
    ["1000", "46.3 A", "C16 (80 A)", "150 A"],
]

APPROACH = [
    ["Nominal voltage (phase-phase)", "Minimum approach distance", "Arc-flash PPE category"],
    ["120 - 480 V", "Avoid contact", "PPE Cat 2 (8 cal/cm2)"],
    ["12.47 kV", "2 ft 2 in", "PPE Cat 4 (40 cal/cm2)"],
    ["34.5 kV", "2 ft 9 in", "PPE Cat 4 (40 cal/cm2)"],
]

TROUBLE = [
    ["Symptom", "Likely cause", "Action"],
    ["No secondary voltage", "Bay-O-Net fuse blown", "De-energize, replace fuse per Section 6.3"],
    ["Low secondary voltage", "Tap changer on wrong position", "Set tap to position C (nominal)"],
    ["Top-oil above 95 C", "Overload or low oil level", "Reduce load, check oil gauge"],
    ["Pressure relief valve operated", "Internal fault", "Remove from service, notify engineering"],
]

RELAY = [
    ["Device", "Function", "Pickup", "Time dial / delay", "Curve"],
    ["50P", "Phase instantaneous OC", "4800 A primary", "0.0 s", "-"],
    ["51P", "Phase time OC", "600 A primary", "TD 3.0", "U3 very inverse"],
    ["51N", "Ground time OC", "240 A primary", "TD 2.0", "U3 very inverse"],
    ["79", "Reclosing", "2 shots", "5 s / 15 s", "-"],
]

BREAKER = [
    ["Inspection item", "Interval", "Acceptance criterion"],
    ["Contact resistance", "Annual", "Less than 150 micro-ohms per pole"],
    ["Trip timing", "Annual", "Trip time 3 cycles (50 ms) or less"],
    ["SF6 gas pressure", "Monthly", "Above 65 psig at 20 C"],
    ["Operation counter", "Monthly", "Record count; overhaul at 10,000 operations"],
]

KLINK = [
    ["Transformer kVA", "Voltage", "Fuse link"],
    ["10", "7.2 kV", "1K"],
    ["25", "7.2 kV", "3K"],
    ["50", "7.2 kV", "6K"],
    ["100", "7.2 kV", "12K"],
    ["167", "7.2 kV", "20K"],
]


def build_transformer_manual(path: Path, rev: str = "C", legacy: bool = False) -> None:
    """CE-DT-100 pad-mount transformer manual. `legacy` makes an older revision
    whose impedance and fuse values disagree with the current one."""
    nameplate = [r[:] for r in NAMEPLATE]
    fuses = [r[:] for r in FUSES]
    if legacy:
        nameplate[4][3] = "4.50"  # 500 kVA %Z differed in Rev B
        fuses[4][2] = "C10 (25 A)"  # 500 kVA fuse differed in Rev B

    doc = SimpleDocTemplate(str(path), pagesize=LETTER, title=f"CE-DT-100 Rev {rev}")
    s: list = []
    s += [
        _p(f"{UTILITY}", H1),
        _p("CE-DT-100: Pad-Mounted Distribution Transformer", H1),
        _p("Installation, Operation and Maintenance Manual", H2),
        _p(f"Revision {rev}. Effective {'2023-04-01' if legacy else '2025-06-15'}.", BODY),
        _p(
            "This manual covers three-phase, oil-filled, loop-feed pad-mounted "
            "distribution transformers rated 75 kVA to 1000 kVA on the 12.47 kV system.",
            BODY,
        ),
        PageBreak(),
        _p("1 Safety", H1),
        _p(
            "WARNING: Treat all equipment as energized until it has been de-energized, "
            "tested for absence of voltage, and grounded. Apply lockout/tagout (LOTO) "
            "before opening the high-voltage compartment.",
            WARN,
        ),
        _p(
            "Only qualified electrical workers may open the transformer cabinet. "
            "Maintain the minimum approach distances and wear the arc-flash PPE listed "
            "in Table 1-1.",
            BODY,
        ),
        Spacer(1, 6),
        _p("Table 1-1 Minimum approach distance and arc-flash PPE", CAPTION),
        _table(APPROACH),
        _p("2 Ratings", H1),
        _p(
            "Standard ratings are listed in Table 2-1. Impedance is measured at the rated "
            "tap and 85 C reference temperature. Basic insulation level (BIL) is 95 kV for "
            "all 12.47 kV units.",
            BODY,
        ),
        _p("Table 2-1 Nameplate ratings", CAPTION),
        _table(nameplate),
        PageBreak(),
        _p("3 Overcurrent protection", H1),
        _p(
            "Each transformer is protected by a Bay-O-Net expulsion sensing fuse in series "
            "with a current-limiting ELSP backup fuse. Select fuses from Table 3-1. Never "
            "substitute a larger fuse than listed.",
            BODY,
        ),
        _p("Table 3-1 Primary fuse selection at 12.47 kV", CAPTION),
        _table(fuses),
        _p("4 Single-line diagram", H1),
        _p(
            "Figure 4-1 shows the loop-feed arrangement. Load-break switches LBS-1 and LBS-2 "
            "allow the transformer to be fed from Source A or Source B. The tap to the "
            "transformer passes through the Bay-O-Net fuse and ELSP fuse.",
            BODY,
        ),
        single_line_diagram(),
        _p("Figure 4-1 Single-line diagram, loop-feed pad-mount transformer", CAPTION),
        PageBreak(),
        _p("5 Loading and temperature", H1),
        _p(
            "Figure 5-1 shows top-oil temperature rise against load. The rated average "
            "winding rise is 65 C and the rated top-oil rise is 55 C. Short-time loading up "
            "to 1.2 per unit for 2 hours is acceptable when ambient is below 30 C.",
            BODY,
        ),
        RLImage(oil_temperature_chart(), width=5.2 * inch, height=2.8 * inch),
        _p("Figure 5-1 Top-oil temperature rise vs load", CAPTION),
        PageBreak(),
        _p("6 Procedures", H1),
        _p("6.1 Energizing a new transformer", H2),
    ]
    steps = [
        "Verify the nameplate kVA and voltages match the work order.",
        "Confirm the tap changer is in position C (nominal) and the dual-voltage switch is set.",
        "Megger the windings: minimum 1000 megohms high-to-ground at 5 kV DC.",
        "Install fuses from Table 3-1 and close the cabinet.",
        "Close LBS-1, then verify secondary voltage is 480Y/277 V plus or minus 5 percent.",
    ]
    s += [_p(f"Step {i}. {t}", BODY) for i, t in enumerate(steps, 1)]
    s += [
        _p("6.2 Oil sampling", H2),
        _p(
            "Take an oil sample annually from the drain valve. Dissolved gas analysis "
            "acetylene above 2 ppm requires engineering review within 7 days.",
            BODY,
        ),
        _p("6.3 Replacing a Bay-O-Net fuse", H2),
        _p(
            "WARNING: Never pull a Bay-O-Net fuse under load above 200 A. Open the secondary load first.",
            WARN,
        ),
    ]
    steps2 = [
        "Open the secondary main breaker to drop the load.",
        "Use a hot stick to unlatch the Bay-O-Net holder and wait 10 seconds to vent pressure.",
        "Withdraw the holder and replace the fuse with the size from Table 3-1.",
        "Reinsert the holder and latch it, then restore load.",
    ]
    s += [_p(f"Step {i}. {t}", BODY) for i, t in enumerate(steps2, 1)]
    s += [_p("7 Troubleshooting", H1), _p("Table 7-1 Troubleshooting guide", CAPTION), _table(TROUBLE)]
    doc.build(s, onFirstPage=_footer("CE-DT-100", rev), onLaterPages=_footer("CE-DT-100", rev))


def build_relay_manual(path: Path) -> None:
    doc = SimpleDocTemplate(str(path), pagesize=LETTER, title="CE-SR-210 Rev A")
    s = [
        _p(UTILITY, H1),
        _p("CE-SR-210: Substation Protective Relay and Circuit Breaker Maintenance", H1),
        _p("Revision A. Effective 2025-02-01.", BODY),
        _p("1 Feeder relay settings", H1),
        _p(
            "Distribution feeder relays use the settings in Table 1-1. Settings changes "
            "require approval from protection engineering.",
            BODY,
        ),
        _p("Table 1-1 Feeder overcurrent relay settings (CT ratio 600:5)", CAPTION),
        _table(RELAY),
        _p("2 Breaker inspection", H1),
        _p("Table 2-1 Circuit breaker inspection intervals", CAPTION),
        _table(BREAKER),
        PageBreak(),
        _p("3 Trip circuit", H1),
        _p(
            "Figure 3-1 shows the trip circuit. The 51 relay output contact energizes the 52TC "
            "trip coil through the 52a auxiliary contact. The red indicating light confirms the "
            "breaker is closed and the trip coil is continuous.",
            BODY,
        ),
        trip_circuit_diagram(),
        _p("Figure 3-1 Breaker trip circuit wiring diagram", CAPTION),
        _p("4 Trip test procedure", H1),
        _p(
            "WARNING: Notify the system operator and block reclosing (device 79) before trip testing.",
            WARN,
        ),
    ]
    steps = [
        "Block reclosing by placing the 79 cutout switch to OFF.",
        "Inject current at 2 times the 51P pickup with a test set.",
        "Record trip time; it must match the U3 curve within 5 percent.",
        "Restore the 79 cutout switch to ON and notify the system operator.",
    ]
    s += [_p(f"Step {i}. {t}", BODY) for i, t in enumerate(steps, 1)]
    doc.build(s, onFirstPage=_footer("CE-SR-210", "A"), onLaterPages=_footer("CE-SR-210", "A"))


def build_scanned_field_guide(path: Path, seed: int = 7) -> None:
    """Build a normal PDF, then rasterize, skew and add noise so it is image-only
    (no text layer) and must be OCR'd."""
    tmp = path.with_suffix(".src.pdf")
    doc = SimpleDocTemplate(str(tmp), pagesize=LETTER, title="CE-FS-050 Rev D")
    s = [
        _p(UTILITY, H1),
        _p("CE-FS-050: Overhead Line Fuse Coordination Field Guide", H1),
        _p("Revision D. Effective 2024-09-10.", BODY),
        _p("1 Fuse links for pole-mounted transformers", H1),
        _p(
            "Use K-rated (fast) fuse links for single-phase pole-mounted transformers at 7.2 kV. "
            "Select the link from Table 1-1.",
            BODY,
        ),
        _p("Table 1-1 K-link selection at 7.2 kV", CAPTION),
        _table(KLINK),
        _p("2 Refusing a cutout", H1),
        _p(
            "WARNING: Use a load-break tool when closing a cutout under load. Stand to the "
            "side, never directly under the cutout.",
            WARN,
        ),
        _p("Step 1. Confirm the downstream fault is cleared before refusing.", BODY),
        _p("Step 2. Install a new link of the size in Table 1-1.", BODY),
        _p("Step 3. Close the cutout with a firm single motion using the load-break tool.", BODY),
    ]
    doc.build(s)
    rnd = random.Random(seed)
    src = fitz.open(tmp)
    out = fitz.open()
    for page in src:
        pix = page.get_pixmap(dpi=200)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("L")
        img = img.rotate(rnd.uniform(-0.8, 0.8), fillcolor=255, expand=False)
        img = img.filter(ImageFilter.GaussianBlur(0.6))
        px = img.load()
        for _ in range(4000):  # speckle noise like a photocopy
            x, y = rnd.randrange(img.width), rnd.randrange(img.height)
            px[x, y] = 120
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        p = out.new_page(width=page.rect.width, height=page.rect.height)
        p.insert_image(p.rect, stream=buf.getvalue())
    out.save(path)
    src.close()
    tmp.unlink()


# Facts the generator guarantees are in the manuals; used for tests and evaluation.
GOLDEN_FACTS = [
    {"q": "What Bay-O-Net fuse is used for a 500 kVA transformer?", "a": ["C12"], "doc": "CE-DT-100"},
    {"q": "What is the impedance of the 750 kVA transformer?", "a": ["5.75"], "doc": "CE-DT-100"},
    {"q": "What BIL rating do the 12.47 kV transformers have?", "a": ["95"], "doc": "CE-DT-100"},
    {"q": "What arc-flash PPE category is required at 12.47 kV?", "a": ["Cat 4"], "doc": "CE-DT-100"},
    {"q": "What is the 51P pickup setting on feeder relays?", "a": ["600"], "doc": "CE-SR-210"},
    {"q": "What is the maximum breaker contact resistance?", "a": ["150"], "doc": "CE-SR-210"},
    {"q": "Which fuse link is used for a 50 kVA pole transformer at 7.2 kV?", "a": ["6K"], "doc": "CE-FS-050"},
    {"q": "What is the rated top-oil rise?", "a": ["55"], "doc": "CE-DT-100"},
    {"q": "What must be done before trip testing a breaker?", "a": ["reclosing"], "doc": "CE-SR-210"},
    {"q": "What does LBS-2 connect to in the single-line diagram?", "a": ["Source B"], "doc": "CE-DT-100"},
]


def generate(out_dir: Path, include_legacy: bool = False) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = [
        out_dir / "CE-DT-100_RevC_padmount_transformer.pdf",
        out_dir / "CE-SR-210_RevA_relay_breaker_maintenance.pdf",
        out_dir / "CE-FS-050_RevD_fuse_field_guide_SCANNED.pdf",
    ]
    build_transformer_manual(paths[0], rev="C")
    build_relay_manual(paths[1])
    build_scanned_field_guide(paths[2])
    if include_legacy:
        legacy = out_dir / "CE-DT-100_RevB_padmount_transformer.pdf"
        build_transformer_manual(legacy, rev="B", legacy=True)
        paths.append(legacy)
    (out_dir / "golden_facts.json").write_text(json.dumps(GOLDEN_FACTS, indent=2))
    return paths


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="data/manuals")
    ap.add_argument("--include-legacy", action="store_true", help="also write superseded Rev B")
    args = ap.parse_args()
    for p in generate(Path(args.out), args.include_legacy):
        print("wrote", p)


if __name__ == "__main__":
    main()
