"""Bounded spreadsheet reading; preserve formula provenance, never execute formulas."""
from __future__ import annotations
import csv
from html.parser import HTMLParser
import io
import json
from pathlib import Path
from itertools import islice
import re
from zipfile import ZipFile


class _HtmlTableParser(HTMLParser):
    def __init__(self, max_rows: int = 2016, max_cols: int = 256) -> None:
        super().__init__(convert_charrefs=True)
        self.max_rows = max_rows
        self.max_cols = max_cols
        self.rows: list[list[tuple[object, str | None]]] = []
        self._in_row = False
        self._in_cell = False
        self._cur_row: list[tuple[object, str | None]] = []
        self._cur_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_row = True
            self._cur_row = []
        elif t in {"td", "th"} and self._in_row:
            self._in_cell = True
            self._cur_buf = []
        elif t == "br" and self._in_cell:
            self._cur_buf.append(" ")

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cur_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in {"td", "th"} and self._in_cell:
            self._in_cell = False
            if len(self._cur_row) < self.max_cols:
                txt = re.sub(r"\s+", " ", "".join(self._cur_buf)).strip()
                self._cur_row.append((txt if txt else None, None))
            self._cur_buf = []
        elif t == "tr" and self._in_row:
            self._in_row = False
            if self._cur_row and len(self.rows) < self.max_rows:
                self.rows.append(self._cur_row)
            self._cur_row = []


def _format_xlrd_cell(cell, datemode: int):
    import xlrd
    ctype = cell.ctype
    val = cell.value
    if ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return None
    if ctype == xlrd.XL_CELL_DATE:
        try:
            y, m, d, hh, mm, ss = xlrd.xldate_as_tuple(val, datemode)
            if y == 0 and m == 0 and d == 0:
                return f"{hh:02d}:{mm:02d}"
            if hh or mm or ss:
                return f"{y:04d}-{m:02d}-{d:02d} {hh:02d}:{mm:02d}"
            return f"{y:04d}-{m:02d}-{d:02d}"
        except Exception:
            return str(val)
    if ctype == xlrd.XL_CELL_NUMBER:
        if isinstance(val, float) and val.is_integer():
            return str(int(val))
        return val
    if ctype == xlrd.XL_CELL_BOOLEAN:
        return "TRUE" if val else "FALSE"
    return val


def _read_xls_fallback_text_sheets(data: bytes, max_rows: int) -> list[tuple[str, list[list[tuple[object, str | None]]]]]:
    """Handle HTML-table / SpreadsheetML-XML / TSV exports saved with a .xls extension."""
    text = ""
    for enc in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        return []
    head_low = text[:4096].lower()
    if "<tr" in head_low and ("<td" in head_low or "<th" in head_low):
        parser = _HtmlTableParser(max_rows=max_rows + 16, max_cols=256)
        parser.feed(text)
        if parser.rows:
            return [("Sheet1", parser.rows)]
    if "<?xml" in head_low and ("<row" in head_low or "<worksheet" in head_low):
        try:
            import defusedxml.ElementTree as ET
            root = ET.fromstring(text.encode("utf-8"))
            sheets: list[tuple[str, list[list[tuple[object, str | None]]]]] = []
            for ws in root.iter():
                if ws.tag.split("}")[-1] == "Worksheet":
                    sname = next((v for k, v in ws.attrib.items() if k.split("}")[-1] == "Name"), "Sheet1")
                    rows = []
                    for row_el in ws.iter():
                        if row_el.tag.split("}")[-1] != "Row":
                            continue
                        if len(rows) >= max_rows + 16:
                            break
                        cur: list[tuple[object, str | None]] = []
                        for cell_el in row_el:
                            if cell_el.tag.split("}")[-1] != "Cell":
                                continue
                            idx_attr = next((v for k, v in cell_el.attrib.items() if k.split("}")[-1] == "Index"), None)
                            if idx_attr and idx_attr.isdigit():
                                target_idx = int(idx_attr) - 1
                                while len(cur) < min(target_idx, 256):
                                    cur.append((None, None))
                            txt = "".join(
                                (d.text or "") for d in cell_el.iter() if d.tag.split("}")[-1] == "Data"
                            ).strip()
                            if len(cur) < 256:
                                cur.append((txt if txt else None, None))
                        if cur:
                            rows.append(cur)
                    if rows:
                        sheets.append((sname, rows))
            if sheets:
                return sheets
        except Exception:
            pass
    if "\t" in text[:4096] or "," in text[:4096]:
        delim = "\t" if text[:4096].count("\t") >= text[:4096].count(",") else ","
        rows = [[(v, None) for v in row[:256]] for row in islice(csv.reader(io.StringIO(text), delimiter=delim), max_rows + 16)]
        if rows:
            return [("Sheet1", rows)]
    return []


def read_tables(source, filename='', *, max_rows=2000, strict_formulas=False, all_sheets=True):
    name = filename or str(source)
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    sheets = []
    if name.lower().endswith('.csv'):
        for enc in ('utf-8-sig', 'gb18030'):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError('无法识别 CSV 编码')
        sheets.append(('CSV', [[(v, None) for v in row] for row in islice(csv.reader(io.StringIO(text)), max_rows + 16)]))
    elif name.lower().endswith(('.xlsx', '.xlsm')):
        # Bound inflated files and dimensions before iterating untrusted uploads.
        with ZipFile(io.BytesIO(data)) as archive:
            if sum(z.file_size for z in archive.infolist()) > 100 * 1024 * 1024:
                raise ValueError('工作簿解压后过大，请拆分后上传')
        import openpyxl
        formulas = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        values = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            selected = formulas.worksheets if all_sheets else [formulas.active]
            for ws in selected[:32]:
                if ws.max_column and ws.max_column > 256:
                    raise ValueError(f'{ws.title} 超过 256 列，请删除多余格式列后重试')
                rows = []
                for frow, vrow in zip(ws.iter_rows(max_row=max_rows + 16, max_col=min(ws.max_column or 1, 256)), values[ws.title].iter_rows(max_row=max_rows + 16, max_col=min(ws.max_column or 1, 256))):
                    row = []
                    for fc, vc in zip(frow, vrow):
                        expr = str(fc.value) if fc.data_type == 'f' else None
                        if expr and vc.value is None and strict_formulas:
                            raise ValueError(f'{ws.title}!{fc.coordinate} 公式没有缓存结果，请在 Excel 中重新计算并保存后上传；不会将其作为空值覆盖')
                        row.append((vc.value, expr))
                    rows.append(row)
                sheets.append((ws.title, rows))
        finally:
            formulas.close()
            values.close()
    elif name.lower().endswith('.xls'):
        parsed_xls = False
        try:
            import xlrd
            book = xlrd.open_workbook(file_contents=data)
            try:
                selected_idxs = list(range(book.nsheets)) if all_sheets else [0]
                for s_idx in selected_idxs[:32]:
                    ws = book.sheet_by_index(s_idx)
                    if ws.ncols > 256:
                        raise ValueError(f'{ws.name} 超过 256 列，请删除多余格式列后重试')
                    rows = []
                    for r_idx in range(min(ws.nrows, max_rows + 16)):
                        row = [
                            (_format_xlrd_cell(ws.cell(r_idx, c_idx), book.datemode), None)
                            for c_idx in range(min(ws.ncols, 256))
                        ]
                        rows.append(row)
                    sheets.append((ws.name, rows))
                parsed_xls = True
            finally:
                book.release_resources()
        except ValueError:
            raise
        except Exception:
            fallback_sheets = _read_xls_fallback_text_sheets(data, max_rows)
            if fallback_sheets:
                sheets.extend(fallback_sheets)
                parsed_xls = True
        if not parsed_xls:
            raise ValueError('旧版 .xls 文件解析失败，请确认文件未加密或另存为 .xlsx 后重试')
    else:
        raise ValueError('仅支持 .xlsx、.xlsm、.xls、.csv 表格文件')

    headers, records = [], []
    for sheet, rows in sheets:
        def label(pair):
            return str(pair[0] if pair[0] is not None else '').strip()
        nonempty = [(i + 1, row) for i, row in enumerate(rows) if any(label(x) or x[1] for x in row)]
        if not nonempty:
            continue
        hi = next((i for i, (_, row) in enumerate(nonempty[:10]) if any('姓名' in label(x) or label(x).lower() == 'name' for x in row)), 0)
        used, columns = {}, []
        for idx, cell in enumerate(nonempty[hi][1]):
            base = label(cell) or f'列{idx+1}'
            used[base] = used.get(base, 0) + 1
            columns.append(base if used[base] == 1 else f'{base}_{used[base]}')
        headers.extend(c for c in columns if c not in headers)
        for rownum, row in nonempty[hi + 1:]:
            if len(records) >= max_rows:
                if strict_formulas:
                    raise ValueError(f'单次导入超过 {max_rows} 行，请拆分批次')
                if records:
                    records[-1]['__truncated__'] = '达到读取上限，请按工作表拆分参考文件'
                return headers, records
            rec, metadata = {}, {}
            for idx, col in enumerate(columns):
                value, expr = row[idx] if idx < len(row) else (None, None)
                rec[col] = str(value).strip() if value is not None else (f'[未计算公式 {expr}]' if expr else '')
                if expr:
                    metadata[col] = {'expression': expr, 'cached': value is not None}
            rec.update({'__sheet__': sheet, '__row__': str(rownum)})
            if metadata:
                rec['__formulas__'] = json.dumps(metadata, ensure_ascii=False)
            records.append(rec)
    return headers, records
