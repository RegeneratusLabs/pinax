import io
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

from pinax.soil_engine import load_soilengine, soil_engine_dir
from pinax.soil_ingest import (
    IngestError, ingest_file, ingest_pdf, ingest_xlsx, parse_pdf_layout,
)

ROOT = Path(__file__).resolve().parent.parent


def engine_available():
    engine = soil_engine_dir(ROOT)
    return ((engine / "soilengine/cli.py").is_file()
            and (engine / "profiles/default.json").is_file())


def col_letter(index):
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def cell_xml(ref, spec):
    kind, value = spec
    if kind == "s":
        return f'<c r="{ref}" t="s"><v>{int(value)}</v></c>'
    if kind == "inline":
        return f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'
    if kind == "str":
        return f'<c r="{ref}" t="str"><v>{escape(str(value))}</v></c>'
    if kind == "bool":
        return f'<c r="{ref}" t="b"><v>{value}</v></c>'
    return f'<c r="{ref}"><v>{escape(str(value))}</v></c>'


def make_xlsx(cells, shared, merges=()):
    """Build a minimal xlsx from {(row_number, col_index): (kind, value)}."""
    rows = {}
    for (row, col), spec in cells.items():
        rows.setdefault(row, {})[col] = spec
    row_xml = []
    for row in sorted(rows):
        cells_xml = []
        for col in sorted(rows[row]):
            ref = f"{col_letter(col)}{row}"
            cells_xml.append(cell_xml(ref, rows[row][col]))
        row_xml.append(f'<row r="{row}">' + "".join(cells_xml) + "</row>")
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>" + "".join(row_xml) + "</sheetData>"
        + ("<mergeCells count=\"%d\">" % len(merges)
           + "".join(f'<mergeCell ref="{m}"/>' for m in merges)
           + "</mergeCells>" if merges else "")
        + "</worksheet>"
    )
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(shared)}" uniqueCount="{len(shared)}">'
        + "".join(f"<si><t>{escape(s)}</t></si>" for s in shared)
        + "</sst>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
    return buffer.getvalue()


def sample_xlsx():
    shared = [
        "E26-00-9999_EALT1_1",
        "North Paddock",
        "Exchangeable Calcium",
        "cmol+/kg",
        "mg/kg",
        "kg/ha",
        "Calcium",
        "** Rayment & Lyons 18F1",
    ]
    cells = {
        # Report ID row (shared string).
        (1, 0): ("inline", "Report ID"),
        (1, 1): ("s", 0),
        # Metadata: label anchored and merged across A:D, sample names under the value columns.
        (2, 0): ("inline", "Client Sample ID:"),
        # A stale value in a merged-range covered cell must be ignored.
        (2, 1): ("inline", "STALE-MERGED-VALUE"),
        (2, 4): ("s", 1),
        (2, 5): ("inline", "South Block"),
        (2, 6): ("str", "Deep Profile"),
        (3, 0): ("inline", "Sample Depth:"),
        (3, 4): ("inline", "15cm"),
        (3, 5): ("inline", "150mm"),
        (3, 6): ("inline", "45cm"),
        # Layout A header.
        (4, 0): ("inline", "Parameter"),
        (4, 1): ("inline", "Unit"),
        (4, 2): ("inline", "Method Reference"),
        (4, 3): ("inline", "LOR"),
        (4, 4): ("inline", "---"),
        (4, 5): ("inline", "---"),
        (4, 6): ("inline", "---"),
        # Repeated parameter name with three units.
        (5, 0): ("s", 2),
        (5, 1): ("s", 3),
        (5, 2): ("s", 7),
        (5, 3): ("inline", "<0.05"),
        (5, 4): ("num", "10.4"),
        (5, 5): ("num", "23.8"),
        (5, 6): ("num", "24.0"),
        (6, 0): ("s", 2),
        (6, 1): ("s", 4),
        (6, 2): ("s", 7),
        (6, 3): ("inline", "<10"),
        (6, 4): ("num", "2080"),
        (6, 5): ("num", "4760"),
        (6, 6): ("num", "4800"),
        (7, 0): ("s", 2),
        (7, 1): ("s", 5),
        (7, 2): ("s", 7),
        (7, 3): ("inline", "<22"),
        (7, 4): ("num", "5200"),
        (7, 5): ("num", "11900"),
        (7, 6): ("num", "12000"),
        # Same short name, different unit (base saturation %).
        (8, 0): ("str", "Calcium"),
        (8, 1): ("inline", "%"),
        (8, 2): ("s", 7),
        (8, 3): ("inline", "<0.01"),
        (8, 4): ("num", "67"),
        (8, 5): ("num", "74"),
        (8, 6): ("num", "86"),
        # A below-LOR cell with a space, a nullish cell and a numeric integer.
        (9, 0): ("inline", "Boron - CaCl2 extractable"),
        (9, 1): ("inline", "mg/kg"),
        (9, 2): ("inline", "** Rayment & Lyons 12C2"),
        (9, 3): ("inline", "<0.1"),
        (9, 4): ("inline", "< 0.1"),
        (9, 5): ("inline", "---"),
        (9, 6): ("num", "0.2"),
        (10, 0): ("inline", "pH (H2O)"),
        (10, 1): ("inline", "units"),
        (10, 2): ("inline", "Rayment & Lyons 4A1"),
        (10, 3): ("inline", "---"),
        (10, 4): ("num", "6.65"),
        (10, 5): ("inline", "n/a"),
        (10, 6): ("num", "8.10"),
    }
    return make_xlsx(cells, shared, merges=("A2:D2",))


class XlsxIngestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not engine_available():
            raise unittest.SkipTest("soilengine is not available (set PINAX_SOIL_DIR)")
        cls.mods = load_soilengine(ROOT)

    def test_xlsx_converts_to_canonical_csv_parsed_by_read_coa(self):
        data = sample_xlsx()
        csv_text, source = ingest_file(data, "north-paddock.xlsx", root=ROOT)
        self.assertEqual(source, "xlsx")
        self.assertIn("Report ID,E26-00-9999_EALT1_1", csv_text)
        self.assertEqual(csv_text.count("Client Sample ID:"), 1)
        self.assertNotIn("STALE-MERGED-VALUE", csv_text)
        self.assertIn("< 0.1", csv_text)
        self.assertIn("<10", csv_text)
        self.assertIn("---", csv_text)
        # Integer numeric cell prints without .0.
        self.assertIn(",10.4,23.8,24\n", csv_text)
        self.assertNotIn("24.0", csv_text)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "coa.csv"
            path.write_text(csv_text, encoding="utf-8")
            coa = self.mods.eal.read_coa(str(path))
        self.assertEqual(coa.report_id, "E26-00-9999_EALT1_1")
        self.assertEqual([s.sample_id for s in coa.samples],
                         ["North Paddock", "South Block", "Deep Profile"])
        sample = coa.samples[0]
        for key in (("Exchangeable Calcium", "cmol+/kg"),
                    ("Exchangeable Calcium", "mg/kg"),
                    ("Exchangeable Calcium", "kg/ha"),
                    ("Calcium", "%")):
            with self.subTest(key=key):
                self.assertIn(key, sample.results)
        self.assertAlmostEqual(sample.get("Exchangeable Calcium", "cmol+/kg").value, 10.4)
        self.assertAlmostEqual(sample.get("Exchangeable Calcium", "mg/kg").value, 2080.0)
        self.assertAlmostEqual(sample.get("Calcium", "%").value, 67.0)
        boron = sample.get("Boron - CaCl2 extractable", "mg/kg")
        self.assertEqual(boron.status, "below_lor")
        self.assertEqual(boron.raw, "< 0.1")
        self.assertIsNone(boron.value)
        nullish = coa.samples[1].get("Boron - CaCl2 extractable", "mg/kg")
        self.assertEqual(nullish.status, "missing")
        self.assertIsNone(coa.samples[1].get("pH (H2O)", "units").value)
        self.assertEqual(coa.samples[2].get("Exchangeable Calcium", "cmol+/kg").value, 24.0)

    def test_no_header_row_is_refused(self):
        data = make_xlsx({(1, 0): ("inline", "just a note")}, ["x"])
        with self.assertRaises(IngestError) as ctx:
            ingest_xlsx(data, "plain.xlsx", root=ROOT)
        self.assertEqual(ctx.exception.code, "xlsx_no_header")

    def test_header_beyond_the_engine_window_is_refused_by_ingest(self):
        cells = {(i, 0): ("inline", f"meta row {i}") for i in range(1, 17)}
        cells[(17, 0)] = ("inline", "Parameter")
        cells[(17, 1)] = ("inline", "Unit")
        cells[(17, 2)] = ("inline", "Method Reference")
        cells[(17, 3)] = ("inline", "LOR")
        cells[(17, 4)] = ("inline", "---")
        data = make_xlsx(cells, [])
        with self.assertRaises(IngestError) as ctx:
            ingest_xlsx(data, "late-header.xlsx", root=ROOT)
        self.assertEqual(ctx.exception.code, "xlsx_no_header")

    def test_too_many_sample_columns_is_refused_before_the_engine(self):
        max_samples = int(self.mods.eal.MAX_SAMPLES)
        cells = {(1, 0): ("inline", "Parameter"), (1, 1): ("inline", "Unit"),
                 (1, 2): ("inline", "Method Reference"), (1, 3): ("inline", "LOR")}
        for i in range(max_samples + 1):
            cells[(1, 4 + i)] = ("inline", "---")
        data = make_xlsx(cells, [])
        with self.assertRaises(IngestError) as ctx:
            ingest_file(data, "wide.xlsx", root=ROOT)
        self.assertEqual(ctx.exception.code, "xlsx_too_large")

    def test_non_xlsx_bytes_fall_through_the_ladder(self):
        with self.assertRaises(IngestError) as ctx:
            ingest_file(b"%PDF-1.0 not really", "broken.pdf", root=ROOT)
        self.assertNotEqual(ctx.exception.code, "xlsx_not_format")


STARTS = [0, 22, 36, 70, 82, 104]


def layout_row(cells):
    width = max((start + len(text) for text, start in zip(cells, STARTS) if text), default=0)
    buffer = [" "] * width
    for text, start in zip(cells, STARTS):
        for offset, char in enumerate(text):
            buffer[start + offset] = char
    return "".join(buffer).rstrip()


def pdf_layout_text(rows=None):
    if rows is not None:
        return "\n".join(layout_row(row) for row in rows) + "\n"
    lines = [
        layout_row(["Report ID", "", "", "", "E26-00-9999_EALT1_1", ""]),
        layout_row(["Client Sample ID:", "", "", "", "North Paddock", "South Block"]),
        layout_row(["Sample Depth:", "", "", "", "15cm", "150mm"]),
        layout_row(["Parameter", "Unit", "Method Reference", "LOR",
                    "North Paddock", "South Block"]),
        layout_row(["Exchangeable Calcium", "cmol+/kg", "** Rayment & Lyons 18F1",
                    "<0.05", "10.4", "23.8"]),
        layout_row(["Exchangeable Calcium", "mg/kg", "** Rayment & Lyons 18F1",
                    "<10", "2080", "4760"]),
        layout_row(["Calcium", "%", "** Calculation", "<0.01", "67", "74"]),
    ]
    return "\n".join(lines) + "\n"


class PdfIngestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not engine_available():
            raise unittest.SkipTest("soilengine is not available (set PINAX_SOIL_DIR)")
        cls.mods = load_soilengine(ROOT)

    def test_layout_text_reconstructs_columns_by_header_offsets(self):
        csv_text = parse_pdf_layout(pdf_layout_text(), "certificate.pdf")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "coa.csv"
            path.write_text(csv_text, encoding="utf-8")
            coa = self.mods.eal.read_coa(str(path))
        self.assertEqual(coa.report_id, "E26-00-9999_EALT1_1")
        self.assertEqual([s.sample_id for s in coa.samples], ["North Paddock", "South Block"])
        first = coa.samples[0]
        self.assertEqual(first.get("Exchangeable Calcium", "cmol+/kg").value, 10.4)
        self.assertEqual(first.get("Exchangeable Calcium", "mg/kg").value, 2080.0)
        self.assertEqual(first.get("Calcium", "%").value, 67.0)
        self.assertEqual(first.get("Exchangeable Calcium", "cmol+/kg").raw, "10.4")
        self.assertEqual(coa.samples[1].get("Exchangeable Calcium", "cmol+/kg").value, 23.8)

    def test_duplicate_column_is_refused_naming_the_row(self):
        rows = [
            ["Parameter", "Unit", "Method Reference", "LOR", "North Paddock", "South Block"],
            ["Exchangeable Calcium", "cmol+/kg", "** RL", "<0.05", "10.4", "23.8"],
        ]
        text = pdf_layout_text(rows)
        # Put both values nearest the first sample column.
        lines = text.splitlines()
        line = lines[1]
        line = line[:82] + "10.4  23.8" + line[94:]
        lines[1] = line
        with self.assertRaises(IngestError) as ctx:
            parse_pdf_layout("\n".join(lines), "drift.pdf")
        self.assertEqual(ctx.exception.code, "pdf_column_mismatch")
        self.assertIn("row 2", ctx.exception.where)
        self.assertIn("Exchangeable Calcium", ctx.exception.where)

    def test_missing_cell_is_refused_as_column_mismatch(self):
        rows = [
            ["Parameter", "Unit", "Method Reference", "LOR", "North Paddock", "South Block"],
            ["Exchangeable Calcium", "cmol+/kg", "** RL", "<0.05", "10.4", ""],
        ]
        with self.assertRaises(IngestError) as ctx:
            parse_pdf_layout(pdf_layout_text(rows), "short.pdf")
        self.assertEqual(ctx.exception.code, "pdf_column_mismatch")
        self.assertIn("row 2", ctx.exception.where)

    def test_unknown_parameter_is_logged_not_fatal(self):
        rows = [
            ["Parameter", "Unit", "Method Reference", "LOR", "North Paddock", "South Block"],
            ["Unobtainium Extract", "mg/kg", "** RL", "<1", "10", "20"],
        ]
        with self.assertLogs("pinax.soil_ingest", level="WARNING") as logs:
            csv_text = parse_pdf_layout(pdf_layout_text(rows), "unknown.pdf")
        self.assertIn("pdf_unknown_parameter", "\n".join(logs.output))
        self.assertIn("Unobtainium Extract", "\n".join(logs.output))
        self.assertIn("Unobtainium Extract", csv_text)

    def _run_pdf(self, stdout):
        proc = subprocess.CompletedProcess(["pdftotext"], 0, stdout, b"")
        with mock.patch("pinax.soil_ingest.shutil.which", return_value="/usr/bin/pdftotext"), \
                mock.patch("pinax.soil_ingest.subprocess.run", return_value=proc) as run:
            result = ingest_pdf(b"%PDF-1.4\n" + b"x" * 20, "scan.pdf")
        self.assertEqual(run.call_args[0][0], ["pdftotext", "-layout", "-", "-"])
        return result

    def test_missing_text_layer_is_refused(self):
        with self.assertRaises(IngestError) as ctx:
            self._run_pdf(b"")
        self.assertEqual(ctx.exception.code, "pdf_no_text_layer")
        with self.assertRaises(IngestError) as ctx:
            self._run_pdf(b"page one\fpage two")
        self.assertEqual(ctx.exception.code, "pdf_no_text_layer")
        prose = ("This is a letter about a soil sample, no table here. " * 10).encode()
        with self.assertRaises(IngestError) as ctx:
            self._run_pdf(prose)
        self.assertEqual(ctx.exception.code, "pdf_no_text_layer")

    def test_repeated_page_header_is_skipped_not_emitted_as_data(self):
        text = pdf_layout_text()
        header = layout_row(["Parameter", "Unit", "Method Reference", "LOR",
                             "North Paddock", "South Block"])
        result = parse_pdf_layout(text + header + "\n", "multipage.pdf")
        self.assertEqual(result.count("Parameter,Unit,Method Reference,LOR"), 1)

    def test_percent_prose_is_not_mistaken_for_a_soil_row(self):
        prose = ("This letter notes 5% more compost than last season, with 12 bags "
                 "of lime and 3 soil tests. " * 6).encode()
        proc = subprocess.CompletedProcess(["pdftotext"], 0, prose, b"")
        with mock.patch("pinax.soil_ingest.shutil.which", return_value="/usr/bin/pdftotext"), \
                mock.patch("pinax.soil_ingest.subprocess.run", return_value=proc):
            with self.assertRaises(IngestError) as ctx:
                ingest_pdf(b"%PDF-1.4\n" + b"x" * 20, "letter.pdf")
        self.assertEqual(ctx.exception.code, "pdf_no_text_layer")

    def test_missing_pdftotext_falls_through(self):
        with mock.patch("pinax.soil_ingest.shutil.which", return_value=None):
            with self.assertRaises(IngestError) as ctx:
                ingest_pdf(b"%PDF-1.4\n", "scan.pdf")
        self.assertEqual(ctx.exception.code, "pdf_no_pdftotext")

    def test_text_layer_pdf_runs_through_the_ladder(self):
        body = pdf_layout_text().encode("utf-8")
        proc = subprocess.CompletedProcess(["pdftotext"], 0, body, b"")
        with mock.patch("pinax.soil_ingest.shutil.which", return_value="/usr/bin/pdftotext"), \
                mock.patch("pinax.soil_ingest.subprocess.run", return_value=proc):
            csv_text, source = ingest_file(b"%PDF-1.4\n" + b"x" * 20, "cert.pdf", root=ROOT)
        self.assertEqual(source, "pdf")
        self.assertIn("Exchangeable Calcium,cmol+/kg", csv_text)


class ImageSeamTests(unittest.TestCase):
    def test_no_notes_means_unreadable_refusal(self):
        with self.assertRaises(IngestError) as ctx:
            ingest_file(b"\xff\xd8\xff\xe0fake-jpeg", "scan.jpg", root=ROOT)
        self.assertEqual(ctx.exception.code, "vision_unreadable")

    def test_operator_notes_seam_returns_canonical_csv_as_vision_source(self):
        notes = "Parameter,Unit,Method Reference,LOR,---\n" \
                "Exchangeable Calcium,cmol+/kg,** RL,<0.05,10.4\n"
        from pinax.soil_ingest import transcribe_from_image_notes
        self.assertEqual(transcribe_from_image_notes(notes), notes.strip())
        csv_text, source = ingest_file(b"\xff\xd8\xff\xe0fake-jpeg", "scan.jpg",
                                       notes=notes, root=ROOT)
        self.assertEqual(source, "vision")
        self.assertEqual(csv_text, notes.strip())

    def test_operator_notes_without_a_table_are_refused(self):
        from pinax.soil_ingest import transcribe_from_image_notes
        with self.assertRaises(IngestError) as ctx:
            transcribe_from_image_notes("this is just a note, no table")
        self.assertEqual(ctx.exception.code, "vision_unreadable")
        with self.assertRaises(IngestError) as ctx:
            transcribe_from_image_notes("")
        self.assertEqual(ctx.exception.code, "vision_unreadable")


if __name__ == "__main__":
    unittest.main()
