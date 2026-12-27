"""Turn a supplier's soil certificate into the canonical EAL CSV shape.

Rung 0 is data already supplied on the item (``data.coa_csv`` or
``data.parameters``).  File rungs are added by the ingest ladder.
"""
from __future__ import annotations

import csv
import io
import logging
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .soil_engine import KNOWN_PARAMETERS, load_soilengine

NS_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
NS_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NS_PKGREL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_CELL_REF_RE = re.compile(r"^([A-Za-z]+)")
_MERGE_REF_RE = re.compile(r"^([A-Za-z]+)(\d+):([A-Za-z]+)(\d+)$")


class IngestError(ValueError):
    """One ingest rung refused the bytes, naming why and where."""

    def __init__(self, code: str, message: str, where: str | None = None):
        self.code = code
        self.message = message
        self.where = where
        suffix = f" ({where})" if where else ""
        super().__init__(f"{code}: {message}{suffix}")


def rows_to_csv(rows: list[list]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow(["" if cell is None else str(cell) for cell in row])
    return buffer.getvalue()


def _lookup(record: dict, *names):
    lowered = {str(k).lower(): v for k, v in record.items()}
    for name in names:
        if name in lowered and lowered[name] is not None:
            return lowered[name]
    return None


def _records_to_csv(records: list[dict]) -> str:
    sample_ids: list[str] = []
    for record in records:
        values = _lookup(record, "values")
        if isinstance(values, dict):
            for key in values:
                if str(key) not in sample_ids:
                    sample_ids.append(str(key))
        sample = _lookup(record, "sample", "sample id")
        if isinstance(sample, str) and sample not in sample_ids:
            sample_ids.append(sample)
    if not sample_ids:
        sample_ids = ["Sample"]
    rows = [["Client Sample ID:"] + [""] * 3 + sample_ids]
    rows.append(["Parameter", "Unit", "Method Reference", "LOR"] + ["---"] * len(sample_ids))
    for record in records:
        parameter = _lookup(record, "parameter", "name")
        if not isinstance(parameter, str) or not parameter.strip():
            raise IngestError("soil_parameters_invalid", "each parameter needs a name")
        unit = _lookup(record, "unit") or ""
        method = _lookup(record, "method", "method reference") or ""
        lor = _lookup(record, "lor") or ""
        values = _lookup(record, "values")
        sample = _lookup(record, "sample", "sample id")
        scalar = _lookup(record, "value")
        cells = []
        for sample_id in sample_ids:
            if isinstance(values, dict) and sample_id in values:
                cell = values[sample_id]
            elif isinstance(values, dict) and sample is not None and str(sample) == sample_id:
                cell = scalar
            elif not isinstance(values, dict) and scalar is not None and sample_id == sample_ids[0]:
                cell = scalar
            elif not isinstance(values, dict) and len(sample_ids) == 1:
                cell = scalar
            else:
                cell = ""
            cells.append("" if cell is None else cell)
        rows.append([parameter, unit, method, lor] + cells)
    return rows_to_csv(rows)


def canonical_from_data(data: dict | None) -> tuple[str, str] | None:
    """Return ``(canonical_csv, source)`` from item data, or None when absent."""
    data = data or {}
    coa_csv = data.get("coa_csv")
    if isinstance(coa_csv, str) and coa_csv.strip():
        return coa_csv, "data"
    if coa_csv is not None and not isinstance(coa_csv, str):
        raise IngestError("soil_coa_csv_invalid", "data.coa_csv must be CSV text")
    parameters = data.get("parameters")
    if parameters is None:
        return None
    if isinstance(parameters, str):
        return (parameters, "data") if parameters.strip() else None
    if isinstance(parameters, (list, tuple)):
        if not parameters:
            return None
        if all(isinstance(row, (list, tuple)) for row in parameters):
            return rows_to_csv([list(row) for row in parameters]), "data"
        if all(isinstance(row, dict) for row in parameters):
            return _records_to_csv(list(parameters)), "data"
        raise IngestError("soil_parameters_invalid",
                          "data.parameters must be CSV text, rows or objects")
    if isinstance(parameters, dict):
        if not parameters:
            return None
        lowered = {str(k).lower() for k in parameters}
        if lowered & {"parameter", "name"}:
            return _records_to_csv([parameters]), "data"
        if all(isinstance(value, dict) for value in parameters.values()):
            records = []
            for name, value in parameters.items():
                records.append({"parameter": name, **value})
            return _records_to_csv(records), "data"
        raise IngestError("soil_parameters_invalid",
                          "data.parameters object needs named parameter records")
    raise IngestError("soil_parameters_invalid",
                      "data.parameters must be CSV text, rows or objects")


def _col_index(ref: str, fallback: int) -> int:
    match = _CELL_REF_RE.match(ref or "")
    if not match:
        return fallback
    value = 0
    for char in match.group(1).upper():
        value = value * 26 + (ord(char) - 64)
    return value - 1


def _xml_root(zf: zipfile.ZipFile, name: str, filename: str):
    try:
        raw = zf.read(name)
    except KeyError as exc:
        raise IngestError("xlsx_not_format", f"missing {name}", filename) from exc
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise IngestError("xlsx_not_format", f"unreadable {name}: {exc}", filename) from exc


def _format_number(text: str) -> str:
    raw = text.strip()
    if not raw:
        return ""
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return raw
    if not value.is_finite():
        return raw
    if value == value.to_integral_value():
        return format(value.to_integral_value(), "f")
    formatted = format(value, "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return "0" if formatted in ("", "-0") else formatted


def _shared_strings(zf: zipfile.ZipFile, names: set[str], filename: str) -> list[str]:
    if "xl/sharedStrings.xml" not in names:
        return []
    root = _xml_root(zf, "xl/sharedStrings.xml", filename)
    strings = []
    for item in root.findall(f"{NS_MAIN}si"):
        strings.append("".join(node.text or "" for node in item.iter(f"{NS_MAIN}t")))
    return strings


def _first_sheet_path(zf: zipfile.ZipFile, names: set[str], filename: str) -> str:
    workbook = _xml_root(zf, "xl/workbook.xml", filename)
    sheet = workbook.find(f"{NS_MAIN}sheets/{NS_MAIN}sheet")
    if sheet is None:
        raise IngestError("xlsx_not_format", "workbook has no worksheet", filename)
    rel_id = sheet.get(f"{NS_REL}id")
    if rel_id and "xl/_rels/workbook.xml.rels" in names:
        rels = _xml_root(zf, "xl/_rels/workbook.xml.rels", filename)
        for rel in rels.findall(f"{NS_PKGREL}Relationship"):
            if rel.get("Id") == rel_id:
                target = rel.get("Target") or ""
                if target.startswith("/"):
                    path = target.lstrip("/")
                else:
                    path = "xl/" + target.lstrip("./")
                if path in names:
                    return path
    fallback = "xl/worksheets/sheet1.xml"
    if fallback in names:
        return fallback
    raise IngestError("xlsx_not_format", "worksheet part is missing", filename)


def _read_xlsx_rows(data: bytes, filename: str) -> list[list[str]]:
    if not data.startswith(b"PK"):
        raise IngestError("xlsx_not_format", "not an xlsx workbook", filename)
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise IngestError("xlsx_not_format", "not an xlsx workbook", filename) from exc
    with archive as zf:
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names:
            raise IngestError("xlsx_not_format", "not an xlsx workbook", filename)
        shared = _shared_strings(zf, names, filename)
        sheet_path = _first_sheet_path(zf, names, filename)
        sheet = _xml_root(zf, sheet_path, filename)
        row_map: dict[int, dict[int, str]] = {}
        for index, row_el in enumerate(sheet.iter(f"{NS_MAIN}row"), start=1):
            try:
                row_number = int(row_el.get("r"))
            except (TypeError, ValueError):
                row_number = index
            cells: dict[int, str] = {}
            next_col = 0
            for cell in row_el.findall(f"{NS_MAIN}c"):
                col = _col_index(cell.get("r") or "", next_col)
                next_col = col + 1
                kind = cell.get("t")
                value = ""
                if kind == "inlineStr":
                    inline = cell.find(f"{NS_MAIN}is")
                    if inline is not None:
                        value = "".join(t.text or "" for t in inline.iter(f"{NS_MAIN}t"))
                elif kind == "s":
                    node = cell.find(f"{NS_MAIN}v")
                    if node is not None and node.text is not None:
                        try:
                            index = int(node.text.strip())
                        except ValueError:
                            index = -1
                        if 0 <= index < len(shared):
                            value = shared[index]
                elif kind == "str":
                    node = cell.find(f"{NS_MAIN}v")
                    if node is not None:
                        value = node.text or ""
                elif kind == "b":
                    node = cell.find(f"{NS_MAIN}v")
                    if node is not None:
                        value = "1" if (node.text or "").strip().lower() in ("1", "true") else "0"
                else:
                    node = cell.find(f"{NS_MAIN}v")
                    if node is not None and node.text is not None:
                        value = _format_number(node.text)
                if value != "":
                    cells[col] = value
            row_map[row_number] = cells
        # A merged range's anchor is the top-left cell; any stale value in a
        # covered cell is ignored rather than duplicated into another column.
        for merge in sheet.iter(f"{NS_MAIN}mergeCell"):
            match = _MERGE_REF_RE.match(merge.get("ref") or "")
            if not match:
                continue
            c1 = _col_index(match.group(1), 0)
            r1 = int(match.group(2))
            c2 = _col_index(match.group(3), 0)
            r2 = int(match.group(4))
            for row_number in range(r1, r2 + 1):
                row_cells = row_map.get(row_number)
                if row_cells is None:
                    continue
                for col in range(c1, c2 + 1):
                    if row_number == r1 and col == c1:
                        continue
                    row_cells.pop(col, None)
        rows: list[list[str]] = []
        for row_number in sorted(row_map):
            cells = row_map[row_number]
            if cells:
                width = max(cells) + 1
                rows.append([cells.get(i, "") for i in range(width)])
            else:
                rows.append([])
        return rows


def ingest_xlsx(data: bytes, filename: str = "", *, root=None) -> str:
    """Rung 1: an .xlsx certificate converted to canonical EAL CSV."""
    where = filename or "xlsx"
    rows = _read_xlsx_rows(data, where)
    header_idx = None
    lowered: list[str] = []
    # Match the engine reader's header window: first 15 rows, first 4 cells.
    for index, row in enumerate(rows[:15]):
        cells = [cell.strip().lower() for cell in row[:4]]
        if (("parameter" in cells and "unit" in cells)
                or ("method reference" in cells and "parameter" in cells)):
            header_idx = index
            lowered = [cell.strip().lower() for cell in row]
            break
    if header_idx is None:
        raise IngestError("xlsx_no_header",
                          "no row containing Parameter and Unit (or Method Reference)", where)
    try:
        pcol = lowered.index("parameter")
        ucol = lowered.index("unit")
    except ValueError as exc:
        raise IngestError("xlsx_no_header", "header needs Parameter and Unit cells", where) from exc
    lcol = lowered.index("lor") if "lor" in lowered else ucol + 1
    mcol = lowered.index("method reference") if "method reference" in lowered else None
    value_start = max(pcol, ucol, lcol, mcol if mcol is not None else 0) + 1

    header = list(rows[header_idx])
    data_rows = [list(row) for row in rows[header_idx + 1:] if any(str(c).strip() for c in row)]
    width = max([len(header)] + [len(row) for row in data_rows])
    n_samples = max(0, width - value_start)
    mods = load_soilengine(root)
    max_rows = int(mods.eal.MAX_ROWS)
    max_samples = int(mods.eal.MAX_SAMPLES)
    if len(data_rows) > max_rows:
        raise IngestError("xlsx_too_large",
                          f"the sheet has {len(data_rows)} data rows, more than soilengine's "
                          f"{max_rows} row limit", where)
    if n_samples > max_samples:
        raise IngestError("xlsx_too_large",
                          f"the sheet has {n_samples} sample columns, more than soilengine's "
                          f"{max_samples} sample limit", where)
    meta_rows = [list(row) for row in rows[:header_idx] if any(str(c).strip() for c in row)]
    if len(meta_rows) + 1 + len(data_rows) > max_rows:
        raise IngestError("xlsx_too_large",
                          f"the certificate would have {len(meta_rows) + 1 + len(data_rows)} rows, "
                          f"more than soilengine's {max_rows} row limit", where)
    header = header + [""] * (width - len(header))
    emitted = [row + [""] * (width - len(row)) for row in meta_rows]
    emitted.append(header)
    for row in data_rows:
        emitted.append(row + [""] * (width - len(row)))
    return rows_to_csv(emitted)


_LOGGER = logging.getLogger(__name__)
_UNIT_HINT_RE = re.compile(r"(?:^|\s)(?:mg/kg|cmol\+/kg|%)(?=\s|$)")
_REPORT_ID_RE = re.compile(r"E\d{2}-\d{2}-\d{4}")


def _pdf_fields(line: str) -> list[tuple[str, int]]:
    """Split a fixed-width layout line into (text, left_offset) fields on 2+ spaces."""
    line = line.expandtabs(8)
    fields: list[tuple[str, int]] = []
    i, n = 0, len(line)
    while i < n:
        while i < n and line[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        while i < n:
            if line[i].isspace() and (i + 1 >= n or line[i + 1].isspace()):
                break
            i += 1
        text = line[start:i].rstrip()
        if text:
            fields.append((text, start))
        while i < n and line[i].isspace():
            i += 1
    return fields


def _nearest(start_positions: list[tuple[int, int]], x: int) -> int:
    """Column index whose header start is nearest to x."""
    return min(start_positions, key=lambda pair: (abs(pair[1] - x), pair[0]))[0]


def _has_soil_rows(text: str) -> bool:
    for line in text.splitlines():
        if _UNIT_HINT_RE.search(line) and (re.search(r"\d", line) or "<" in line):
            return True
    return False


def parse_pdf_layout(text: str, filename: str = "") -> str:
    """Reconstruct a canonical EAL CSV from ``pdftotext -layout`` text.

    Values are placed in the sample column whose header starts nearest their
    left edge; duplicates or missing cells raise ``pdf_column_mismatch`` so a
    shifted column can never pass silently.
    """
    where = filename or "pdf"
    numbered = [(n, line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    header_pos = None
    header_fields: list[tuple[str, int]] = []
    for pos, (_line_no, line) in enumerate(numbered):
        fields = _pdf_fields(line)
        lowered = [text_.lower() for text_, _start in fields]
        if (("parameter" in lowered and "unit" in lowered)
                or ("method reference" in lowered and "parameter" in lowered)):
            header_pos = pos
            header_fields = fields
            break
    if header_pos is None:
        raise IngestError("pdf_no_header",
                          "no row containing Parameter and Unit (or Method Reference) was found", where)
    labels = [label for label, _start in header_fields]
    lowered = [label.lower() for label in labels]
    if "parameter" not in lowered or "unit" not in lowered:
        raise IngestError("pdf_no_header", "header needs Parameter and Unit cells", where)
    structural = [i for i, label in enumerate(lowered)
                  if label in ("parameter", "unit", "lor", "method reference")]
    sample_indices = [i for i in range(max(structural) + 1, len(header_fields))]
    if not sample_indices:
        raise IngestError("pdf_column_mismatch", "header has no sample columns", where)
    sample_positions = [(i, header_fields[i][1]) for i in sample_indices]
    all_positions = [(i, start) for i, (_label, start) in enumerate(header_fields)]
    param_idx = lowered.index("parameter")
    unit_idx = lowered.index("unit")
    ncols = len(header_fields)

    meta_rows: list[list[str]] = []
    for line_no, line in numbered[:header_pos]:
        fields = _pdf_fields(line)
        if not fields:
            continue
        label = fields[0][0]
        if not (label.endswith(":") or label.lower().startswith("report id")
                or _REPORT_ID_RE.search(line)):
            continue
        cells = [""] * ncols
        cells[0] = label
        for value, start in fields[1:]:
            index = _nearest(sample_positions, start)
            cells[index] = (cells[index] + " " + value).strip() if cells[index] else value
        meta_rows.append(cells)

    data_rows: list[list[str]] = []
    header_lower = [label.strip().lower() for label in labels]
    for line_no, line in numbered[header_pos + 1:]:
        fields = _pdf_fields(line)
        if not fields:
            continue
        if [text_.strip().lower() for text_, _start in fields] == header_lower:
            continue  # a repeated page header, not a data row
        cells: list[str | None] = [None] * ncols
        for value, start in fields:
            index = _nearest(all_positions, start)
            if cells[index] is not None:
                raise IngestError(
                    "pdf_column_mismatch",
                    f"two values landed in column {labels[index]!r}",
                    f"{where} row {line_no}: {line.strip()!r}",
                )
            cells[index] = value
        missing = [labels[i] for i, cell in enumerate(cells) if cell is None]
        if missing:
            raise IngestError(
                "pdf_column_mismatch",
                f"row has {len(fields)} cells, header has {ncols} (missing {', '.join(missing)})",
                f"{where} row {line_no}: {line.strip()!r}",
            )
        parameter = cells[param_idx]
        if parameter not in KNOWN_PARAMETERS:
            _LOGGER.warning(
                "pdf_unknown_parameter: %r (%s) at %s row %s",
                parameter, cells[unit_idx], where, line_no,
            )
        data_rows.append([cell for cell in cells if cell is not None])

    return rows_to_csv(meta_rows + [labels] + data_rows)


def ingest_pdf(data: bytes, filename: str = "", *, root=None) -> str:
    """Rung 2: a PDF with a text layer, read through ``pdftotext -layout``."""
    where = filename or "pdf"
    if not data.startswith(b"%PDF"):
        raise IngestError("pdf_not_pdf", "not a PDF", where)
    if shutil.which("pdftotext") is None:
        raise IngestError("pdf_no_pdftotext", "pdftotext (poppler) is not installed", where)
    try:
        proc = subprocess.run(
            ["pdftotext", "-layout", "-", "-"], input=data,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=False,
        )
    except FileNotFoundError as exc:
        raise IngestError("pdf_no_pdftotext", "pdftotext (poppler) is not installed", where) from exc
    except subprocess.TimeoutExpired as exc:
        raise IngestError("pdf_unreadable", "pdftotext timed out", where) from exc
    except OSError as exc:
        raise IngestError("pdf_unreadable", f"could not run pdftotext: {exc}", where) from exc
    if proc.returncode != 0:
        detail = (proc.stderr or b"").decode("utf-8", "replace").strip()[:200]
        raise IngestError("pdf_unreadable",
                          f"pdftotext exited {proc.returncode}" + (f": {detail}" if detail else ""),
                          where)
    text = (proc.stdout or b"").decode("utf-8", "replace")
    stripped = text.strip()
    if not stripped:
        raise IngestError("pdf_no_text_layer",
                          "the PDF has no text layer (likely a scan or photo)", where)
    pages = text.count("\f") + 1
    if pages > 1 and len(stripped) < 200:
        raise IngestError("pdf_no_text_layer",
                          f"only {len(stripped)} characters of text on {pages} pages; "
                          "the PDF has no usable text layer", where)
    if not _has_soil_rows(text):
        raise IngestError("pdf_no_text_layer",
                          "no row with a numeric soil value in mg/kg, cmol+/kg or % was found; "
                          "the PDF has no usable text layer", where)
    return parse_pdf_layout(text, where)


def transcribe_from_image_notes(text: str, where: str = "image") -> str:
    """Rung-3 seam: turn an operator's transcription notes into canonical CSV.

    v1 has no vision path.  The operator (or a future fine-tuned model)
    supplies the canonical CSV text; this seam only checks that it looks like
    a table with a Parameter/Unit header before passing it to the gate.
    """
    raw = str(text or "").strip()
    if not raw:
        raise IngestError("vision_unreadable",
                          "the operator supplied no transcription", where)
    try:
        rows = list(csv.reader(io.StringIO(raw)))
    except csv.Error as exc:
        raise IngestError("vision_unreadable",
                          f"the operator transcription is not readable CSV: {exc}",
                          where) from exc
    header = None
    for row in rows:
        lowered = {cell.strip().lower() for cell in row}
        if "parameter" in lowered and "unit" in lowered:
            header = row
            break
    if header is None:
        raise IngestError("vision_unreadable",
                          "the operator transcription has no Parameter/Unit header row "
                          "(sample 1); supply the transcribed certificate as CSV", where)
    return raw


def ingest_image(data: bytes, filename: str = "", *, notes: str = "") -> str:
    """Rung 3 seam: a scan or phone photo only goes through operator notes."""
    if isinstance(notes, str) and notes.strip():
        return transcribe_from_image_notes(notes, filename or "image")
    raise IngestError(
        "vision_unreadable",
        "a scan or phone photo needs the operator transcription route "
        "(no vision model is loaded in v1)",
        filename or "image",
    )


_NOT_THIS_RUNG = {"xlsx_not_format", "pdf_not_pdf"}


def ingest_file(data: bytes, filename: str = "", *, notes: str = "",
                root=None) -> tuple[str, str]:
    """Run the ingest ladder on file bytes: returns ``(canonical_csv, source)``."""
    root = Path(root) if root is not None else Path.cwd()
    errors: list[IngestError] = []
    for source, rung in (("xlsx", ingest_xlsx), ("pdf", ingest_pdf), ("vision", ingest_image)):
        try:
            if source == "vision":
                return rung(data, filename, notes=notes), source
            return rung(data, filename, root=root), source
        except IngestError as exc:
            errors.append(exc)
    for error in errors:
        if error.code not in _NOT_THIS_RUNG:
            raise error
    raise errors[-1]
