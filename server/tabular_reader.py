"""Bounded spreadsheet reading; preserve formula provenance, never execute formulas."""
from __future__ import annotations
import csv
import io
import json
from pathlib import Path
from itertools import islice
from zipfile import ZipFile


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
    else:
        raise ValueError('仅支持 .xlsx、.xlsm、.csv；旧版 .xls 请另存为 .xlsx')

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
