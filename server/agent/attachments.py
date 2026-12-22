"""Chat attachment and project reference table parsing, safe path resolution & PII masking."""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from agent.shared import WorkdeskAgentDeps, _ensure_active, _now_as_of, mask_id_card, mask_phone


_REF_PHONE_RE = re.compile(r"(手机|电话|mobile|phone|tel|联系方式)", re.IGNORECASE)
_REF_IDCARD_RE = re.compile(r"(身份证|证件|id_?card)", re.IGNORECASE)
_REF_NAME_RE = re.compile(r"^(姓名|名字|name|人员|员工姓名)$", re.IGNORECASE)
_REF_DEPT_RE = re.compile(r"(部门|单位|机构|dept|组织)", re.IGNORECASE)
_REF_GENDER_RE = re.compile(r"(性别|gender|sex)", re.IGNORECASE)
_BARE_MOBILE_RE = re.compile(r"^1[3-9]\d{9}$")
_BARE_IDCARD_RE = re.compile(r"^\d{17}[\dXx]$")


def _get_project_task(storage: Any, project_id: str) -> dict[str, Any] | None:
    if storage is None or not project_id:
        return None
    if hasattr(storage, "get_task"):
        try:
            t = storage.get_task(project_id)
            if isinstance(t, dict):
                return t
        except Exception:
            pass
    if hasattr(storage, "get_full_state"):
        try:
            st = storage.get_full_state() or {}
            for t in st.get("tasks") or []:
                if isinstance(t, dict) and str(t.get("id") or "") == project_id:
                    return t
        except Exception:
            pass
    return None


def _resolve_safe_reference_path(storage: Any, raw_path: str) -> Path | None:
    raw = str(raw_path or "").strip()
    if not raw:
        return None
    try:
        p = Path(raw).resolve()
    except Exception:
        return None
    if not p.is_file():
        return None
    data_dir = getattr(storage, "data_dir", None)
    if data_dir is not None:
        try:
            base = Path(data_dir).resolve()
            p.relative_to(base)
        except Exception:
            return None
    return p




MAX_CHAT_ATTACHMENT_BYTES = 15 * 1024 * 1024
_CHAT_TABLE_EXTS = {".xlsx", ".xlsm", ".xls", ".csv"}
_CHAT_IMAGE_MEDIA_TYPES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_CHAT_TEXT_EXTS = {".txt", ".md", ".json", ".log", ".tsv", ".yaml", ".yml", ".xml", ".html", ".htm", ".ini", ".conf"}
_STAGE_ID_RE = re.compile(r"^stg_[a-f0-9]{6,24}$")


def _mask_text_pii(text: str) -> str:
    if not text:
        return ""
    masked = re.sub(r"(?<!\d)(\d{3})\d{11}(\d{3}[\dXx])(?!\d)", r"\1***********\2", text)
    masked = re.sub(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)", r"\1****\2", masked)
    return masked


def _resolve_safe_chat_attachment_path(storage: Any, att: dict[str, Any]) -> Path | None:
    if storage is None or not isinstance(att, dict):
        return None
    staging_root = getattr(storage, "staging_dir", None)
    if staging_root is None:
        data_dir = getattr(storage, "data_dir", None)
        if data_dir is not None:
            staging_root = Path(data_dir) / "staging"
    if staging_root is None:
        return None
    try:
        root = Path(staging_root).resolve()
    except Exception:
        return None
    if not root.exists():
        return None

    stage_id = str(att.get("stage_id") or "").strip()
    if stage_id and _STAGE_ID_RE.match(stage_id):
        ext = str(att.get("ext") or "").strip().lower()
        if ext and not ext.startswith("."):
            ext = f".{ext}"
        if ext and re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
            cand = (root / f"{stage_id}{ext}").resolve()
            if cand.is_relative_to(root) and cand.exists() and cand.is_file():
                return cand
        for cand in sorted(root.glob(f"{stage_id}.*")):
            try:
                rc = cand.resolve()
                if rc.is_relative_to(root) and rc.is_file():
                    return rc
            except Exception:
                continue

    raw_path = str(att.get("stage_path") or att.get("path") or "").strip()
    if raw_path:
        try:
            p = Path(raw_path).resolve()
            if p.is_relative_to(root) and p.exists() and p.is_file():
                return p
        except Exception:
            pass
    return None


def _read_docx_text(file_path: Path, max_chars: int = 120000) -> str:
    import zipfile
    import defusedxml.ElementTree as ET
    chunks: list[str] = []
    total = 0
    with zipfile.ZipFile(file_path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag == "p":
            txt = "".join(t.text or "" for t in el.iter() if t.tag.split("}")[-1] == "t").strip()
            if txt:
                chunks.append(txt)
                total += len(txt) + 1
                if total >= max_chars:
                    break
    return "\n".join(chunks)[:max_chars]


def _read_pdf_text(file_path: Path, max_chars: int = 120000) -> str:
    try:
        from pypdf import PdfReader
    except Exception:
        return ""
    reader = PdfReader(str(file_path))
    chunks: list[str] = []
    total = 0
    for idx, page in enumerate(reader.pages[:50]):
        txt = (page.extract_text() or "").strip()
        if txt:
            part = f"[第{idx + 1}页]\n{txt}"
            chunks.append(part)
            total += len(part) + 1
            if total >= max_chars:
                break
    return "\n\n".join(chunks)[:max_chars]


def _read_chat_attachment_content(
    file_path: Path,
    display_name: str,
    *,
    query: str = "",
    sheet: str = "",
    mode: str = "rows",
    columns: list[str] | None = None,
    offset: int = 0,
    limit: int = 30,
) -> dict[str, Any]:
    size = file_path.stat().st_size
    if size <= 0 or size > MAX_CHAT_ATTACHMENT_BYTES:
        return {"name": display_name, "error": "附件为空或超过 15MB 限制"}
    ext = (Path(display_name).suffix or file_path.suffix).lower()
    off = max(0, int(offset or 0))
    lim = max(1, min(int(limit or 30), 500))

    if ext in _CHAT_TABLE_EXTS:
        from tabular_reader import read_tables
        headers, records = read_tables(file_path, filename=display_name or file_path.name, max_rows=2000, strict_formulas=False, all_sheets=True)
        sheets: list[str] = []
        for rec in records:
            sh = str(rec.get("__sheet__") or "")
            if sh and sh not in sheets:
                sheets.append(sh)
        sh_filter = str(sheet or "").strip().lower()
        q_tokens = [tok for tok in re.split(r"\s+", str(query or "").strip().lower()) if tok]
        filtered: list[dict[str, str]] = []
        for rec in records:
            if sh_filter and sh_filter not in str(rec.get("__sheet__") or "").lower():
                continue
            if q_tokens:
                hay = " ".join(str(v or "") for k, v in rec.items() if not str(k).startswith("__")).lower()
                if not all(tok in hay for tok in q_tokens):
                    continue
            filtered.append(rec)
        mode_l = str(mode or "rows").strip().lower()
        if mode_l == "schema":
            distinct_summary: dict[str, dict[str, int]] = {}
            for col in headers[:30]:
                counts: dict[str, int] = {}
                too_many = False
                for r in filtered:
                    val = str(r.get(col) or "").strip()
                    if not val:
                        continue
                    val_m = re.sub(r"\b1[3-9]\d{9}\b", "1**********", val)[:40]
                    counts[val_m] = counts.get(val_m, 0) + 1
                    if len(counts) > 20:
                        too_many = True
                        break
                if counts and not too_many and len(counts) < max(2, len(filtered)):
                    distinct_summary[col] = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:20])
            samples: list[dict[str, str]] = []
            for rec in filtered[:3]:
                clean_rec = {k: v for k, v in rec.items() if not str(k).startswith("__") and str(v or "").strip()}
                masked_rec, _, _ = _mask_ref_row(clean_rec)
                if rec.get("__row__"):
                    masked_rec["__row__"] = str(rec["__row__"])
                samples.append(masked_rec)
            return {
                "name": display_name,
                "kind": "table_schema",
                "size": size,
                "sheets": sheets,
                "headers": headers,
                "total_rows": len(records),
                "matched_rows": len(filtered),
                "column_distinct_summary": distinct_summary,
                "sample_rows": samples,
                "hint": "已返回表结构与低基数列统计。如需明细请传 columns=[所需列] 投影查询；如需与总表对账请直接调用 reconcile_table_with_master。",
            }

        proj_cols = [str(c).strip() for c in (columns or []) if str(c).strip()]
        proj_set = set(proj_cols)
        sliced = filtered[off : off + lim]
        out_rows: list[dict[str, str]] = []
        for rec in sliced:
            clean_rec = {
                k: v for k, v in rec.items()
                if not str(k).startswith("__") and str(v or "").strip() and (not proj_set or str(k) in proj_set)
            }
            masked_rec, _, _ = _mask_ref_row(clean_rec)
            if rec.get("__sheet__"):
                masked_rec["__sheet__"] = str(rec["__sheet__"])
            if rec.get("__row__"):
                masked_rec["__row__"] = str(rec["__row__"])
            out_rows.append(masked_rec)
        return {
            "name": display_name,
            "kind": "table",
            "size": size,
            "sheets": sheets,
            "headers": headers,
            "projected_columns": proj_cols if proj_cols else None,
            "total_rows": len(records),
            "matched_rows": len(filtered),
            "offset": off,
            "showing": len(out_rows),
            "has_more": (off + len(out_rows)) < len(filtered),
            "next_offset": (off + len(out_rows)) if (off + len(out_rows)) < len(filtered) else None,
            "rows": out_rows,
        }

    text_content = ""
    kind = "text"
    if ext == ".docx":
        kind = "docx"
        text_content = _read_docx_text(file_path)
    elif ext == ".pdf":
        kind = "pdf"
        text_content = _read_pdf_text(file_path)
    elif ext in _CHAT_TEXT_EXTS:
        raw = file_path.read_bytes()
        for enc in ("utf-8-sig", "gb18030", "utf-16"):
            try:
                text_content = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
    elif ext in _CHAT_IMAGE_MEDIA_TYPES:
        return {
            "name": display_name,
            "kind": "image",
            "size": size,
            "supported": True,
            "media_type": _CHAT_IMAGE_MEDIA_TYPES[ext],
            "note": "图片附件已直接传入视觉模型，可直接识图读取内容",
        }
    else:
        return {
            "name": display_name,
            "kind": "binary",
            "size": size,
            "supported": False,
            "note": f"附件格式 {ext or '未知'} 暂不支持直接文本解析（支持图片 .jpg/.png/.webp/.gif 及 .xls/.xlsx/.xlsm/.csv/.docx/.pdf/.txt/.md/.json）",
        }

    masked_txt = _mask_text_pii(text_content)
    q = str(query or "").strip().lower()
    if q:
        lines = [ln for ln in masked_txt.splitlines() if q in ln.lower()]
        sliced_lines = lines[off : off + lim]
        return {
            "name": display_name,
            "kind": kind,
            "size": size,
            "total_chars": len(masked_txt),
            "matched_lines": len(lines),
            "offset": off,
            "has_more": (off + len(sliced_lines)) < len(lines),
            "content": "\n".join(sliced_lines)[:30000],
        }
    char_limit = min(max(lim * 200, 2000), 10000)
    chunk = masked_txt[off : off + char_limit]
    return {
        "name": display_name,
        "kind": kind,
        "size": size,
        "total_chars": len(masked_txt),
        "offset": off,
        "has_more": (off + len(chunk)) < len(masked_txt),
        "content": chunk,
    }


def build_chat_attachment_prompt_context(storage: Any, attachments: list[dict[str, Any]]) -> str:
    """Build a compact, model-readable preview of chat-uploaded attachments."""
    if not attachments:
        return ""
    blocks: list[str] = []
    budget = 2800
    used = 0
    for att in attachments[:5]:
        if not isinstance(att, dict):
            continue
        aname = str(att.get("name") or "未命名附件").strip()
        fpath = _resolve_safe_chat_attachment_path(storage, att)
        if fpath is None:
            blocks.append(f"[附件: {aname}（未能定位暂存文件，请重新上传后再试）]")
            continue
        try:
            info = _read_chat_attachment_content(fpath, aname, limit=8)
        except Exception as exc:
            blocks.append(f"[附件: {aname}（解析失败：{exc}）]")
            continue
        if info.get("error"):
            blocks.append(f"[附件: {aname}（{info['error']}）]")
            continue
        if info.get("kind") == "table":
            hdrs = ", ".join(info.get("headers") or [])
            shs = ", ".join(info.get("sheets") or [])
            lines = [
                f"[对话附件: {aname} | 表格 | 工作表: {shs or 'Sheet1'} | 共 {info.get('total_rows', 0)} 行]",
                f"列名: {hdrs}",
            ]
            for r in (info.get("rows") or [])[:8]:
                compact = {k: v for k, v in r.items() if not str(k).startswith("__")}
                row_s = json.dumps(compact, ensure_ascii=False)
                if used + len(row_s) < budget:
                    lines.append(f"  第{r.get('__row__', '?')}行: {row_s}")
                    used += len(row_s)
            if info.get("has_more"):
                lines.append("（以上为前几行预览；请调用 read_chat_attachment 按关键词检索或分页读取全部行）")
            blocks.append("\n".join(lines))
        elif info.get("kind") == "image":
            size_kb = max(1, int(round(int(info.get("size") or 0) / 1024)))
            blocks.append(f"[对话附件: {aname} | 图片 ({size_kb} KB) | 已随本消息直接附带视觉原图，请直接看图识别内容]")
        elif info.get("kind") in {"text", "docx", "pdf"}:
            preview = str(info.get("content") or "")[: max(400, min(1200, budget - used))]
            used += len(preview)
            more_hint = "\n（内容较长，可调用 read_chat_attachment 继续检索或翻页）" if info.get("has_more") else ""
            blocks.append(f"[对话附件: {aname} | {info['kind']} | 共 {info.get('total_chars', 0)} 字]\n{preview}{more_hint}")
        else:
            blocks.append(f"[对话附件: {aname}（{info.get('note') or '暂不支持直接解析'}）]")
    return "\n\n".join(blocks)


def _collect_thread_attachments(deps: WorkdeskAgentDeps) -> list[dict[str, Any]]:
    raw_list: list[dict[str, Any]] = []
    if deps.thread_attachments:
        raw_list.extend(a for a in deps.thread_attachments if isinstance(a, dict))
    if deps.chat_store is not None and deps.thread_id:
        try:
            msgs = deps.chat_store.list_messages(deps.thread_id, owner_account_id=deps.account_id, limit=60) or []
            for m in reversed(msgs):
                for a in (m.get("attachments") or []):
                    if isinstance(a, dict):
                        raw_list.append(a)
        except Exception:
            pass
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for a in raw_list:
        key = str(a.get("stage_id") or a.get("stage_path") or a.get("path") or a.get("name") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        fpath = _resolve_safe_chat_attachment_path(deps.storage, a)
        out.append({
            "name": str(a.get("name") or (fpath.name if fpath else "附件")),
            "stage_id": str(a.get("stage_id") or ""),
            "size": int(a.get("size") or (fpath.stat().st_size if fpath else 0)),
            "path": fpath,
        })
    return out


def _read_chat_attachment_tool_impl(
    deps: WorkdeskAgentDeps,
    *,
    filename: str = "",
    query: str = "",
    sheet: str = "",
    mode: str = "rows",
    columns: list[str] | None = None,
    offset: int = 0,
    limit: int = 30,
) -> dict[str, Any]:
    _ensure_active(deps)
    atts = _collect_thread_attachments(deps)
    if not atts:
        return {"attachments": [], "note": "当前对话中尚未上传任何附件。"}
    fname = str(filename or "").strip().lower()
    target = None
    if fname:
        target = next((a for a in atts if fname in a["name"].lower() or (a["stage_id"] and fname == a["stage_id"].lower())), None)
    if target is None:
        target = atts[0]
    fpath: Path | None = target.get("path")
    if fpath is None:
        return {
            "attachments": [{"name": a["name"], "available": bool(a.get("path"))} for a in atts],
            "error": f"附件「{target['name']}」的暂存文件不存在或已清理，请重新上传。",
        }
    try:
        res = _read_chat_attachment_content(
            fpath,
            target["name"],
            query=query,
            sheet=sheet,
            mode=mode,
            columns=columns,
            offset=offset,
            limit=limit,
        )
        res["available_attachments"] = [{"name": a["name"], "available": bool(a.get("path"))} for a in atts]
        return res
    except Exception as exc:
        return {
            "name": target["name"],
            "error": f"读取附件失败：{exc}",
            "available_attachments": [{"name": a["name"], "available": bool(a.get("path"))} for a in atts],
        }


def _list_project_reference_tables(storage: Any, project_id: str) -> list[dict[str, Any]]:
    task = _get_project_task(storage, project_id)
    if not isinstance(task, dict):
        return []
    out: list[dict[str, Any]] = []
    for tbl in task.get("linked_tables") or []:
        if not isinstance(tbl, dict):
            continue
        role = str(tbl.get("role") or "").strip().lower()
        if role == "master":
            continue
        raw_path = str(tbl.get("path") or "").strip()
        resolved = _resolve_safe_reference_path(storage, raw_path)
        out.append({
            "id": str(tbl.get("id") or ""),
            "name": str(tbl.get("name") or (Path(raw_path).name if raw_path else "")),
            "role": role or "reference",
            "usage": str(tbl.get("usage") or "").strip(),
            "path": resolved,
        })
    return out


def _read_tabular_rows(file_path: Path, *, max_rows: int = 2000) -> tuple[list[str], list[dict[str, str]]]:
    from tabular_reader import read_tables
    return read_tables(file_path, max_rows=max_rows)


def _extract_standard_fields_from_ref_row(rec: dict[str, str], table_meta: dict[str, Any]) -> dict[str, Any]:
    name = ""
    dept = ""
    gender = ""
    mobile = ""
    id_card = ""
    for k, v in rec.items():
        val = str(v or "").strip()
        if not val or val.startswith("[未计算公式") or str(k).startswith("__"):
            continue
        kl = str(k or "").strip()
        if not name and (_REF_NAME_RE.match(kl) or "姓名" in kl):
            name = val
        elif not dept and _REF_DEPT_RE.search(kl):
            dept = val
        elif not gender and _REF_GENDER_RE.search(kl):
            gender = val
        elif not mobile and _REF_PHONE_RE.search(kl):
            mobile = re.sub(r"\s+", "", val)
        elif not id_card and _REF_IDCARD_RE.search(kl):
            id_card = re.sub(r"\s+", "", val)
    tbl_text = f"{table_meta.get('name') or ''} {table_meta.get('usage') or ''}"
    explicit_staff = next((str(v).strip().lower() in {'1','true','yes','是','员工','工作人员'} for k,v in rec.items() if str(k).strip() in {'是否工作人员','是否员工','is_staff'} and str(v).strip() and not str(v).startswith('[未计算公式')), None)
    is_staff_table = explicit_staff if explicit_staff is not None else any(tok in tbl_text for tok in ("工作人员", "员工", "内部", "staff"))
    return {
        "name": name,
        "dept": dept,
        "gender": gender,
        "mobile": mobile,
        "id_card": id_card,
        "is_staff_table": is_staff_table,
    }


def _mask_ref_row(rec: dict[str, str]) -> tuple[dict[str, str], bool, bool]:
    masked: dict[str, str] = {}
    has_mobile = False
    has_id_card = False
    for k, v in rec.items():
        val = str(v or "").strip()
        if not val:
            continue
        compact = re.sub(r"\s+", "", val)
        if _REF_PHONE_RE.search(k) or _BARE_MOBILE_RE.match(compact):
            has_mobile = True
            masked[k] = mask_phone(compact)
        elif _REF_IDCARD_RE.search(k) or _BARE_IDCARD_RE.match(compact):
            has_id_card = True
            masked[k] = mask_id_card(compact)
        else:
            # Formula provenance and notes can embed identifiers inside longer strings.
            val = re.sub(r'(?<!\d)(\d{3})\d{11}(\d{3}[\dXx])(?!\d)', r'\1***********\2', val)
            masked[k] = re.sub(r'(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)', r'\1****\2', val)
    return masked, has_mobile, has_id_card


def _search_reference_table_rows(
    storage: Any,
    project_id: str,
    *,
    query: str = "",
    table_name: str = "",
    names: list[str] | None = None,
    offset: int = 0,
    limit: int = 50,
    mask_pii: bool = True,
    exact_name: bool = False,
) -> dict[str, Any]:
    ref_tables = _list_project_reference_tables(storage, project_id)
    if not ref_tables:
        return {
            "tables": [],
            "total_matched": 0,
            "matches": [],
            "note": "当前项目尚未关联任何参考表。",
        }
    t_filter = str(table_name or "").strip().lower()
    selected = [
        t for t in ref_tables
        if not t_filter or t_filter in str(t.get("name") or "").lower() or t_filter in str(t.get("usage") or "").lower()
    ]
    if not selected:
        selected = ref_tables
    q = str(query or "").strip().lower()
    name_set = {str(n or "").strip().lower() for n in (names or []) if str(n or "").strip()}
    off = max(0, int(offset or 0))
    lim = max(1, min(int(limit or 30), 500))

    table_summaries: list[dict[str, Any]] = []
    matches: list[dict[str, Any]] = []
    for tbl in selected:
        fpath: Path | None = tbl.get("path")
        info: dict[str, Any] = {
            "name": tbl["name"],
            "usage": tbl["usage"],
            "available": bool(fpath is not None),
        }
        if fpath is None:
            table_summaries.append(info)
            continue
        try:
            headers, records = _read_tabular_rows(fpath)
        except Exception as exc:
            info["error"] = f"读取失败: {exc}"
            table_summaries.append(info)
            continue
        info["columns"] = headers
        info["row_count"] = len(records)
        info["truncated"] = any(r.get('__truncated__') for r in records)
        info["formula_note"] = '公式表达式与缓存状态可见；无缓存不会推算结果，也不会用作身份匹配'
        table_summaries.append(info)
        for rec in records:
            std = _extract_standard_fields_from_ref_row(rec, tbl)
            row_name_low = str(std.get("name") or "").strip().lower()
            if name_set:
                if row_name_low not in name_set:
                    continue
            elif exact_name:
                if not q or row_name_low != q:
                    continue
            elif q:
                hay = " ".join(str(v) for v in rec.values() if v).lower()
                if q not in hay:
                    continue
            if mask_pii:
                masked_fields, has_mobile, has_id_card = _mask_ref_row(rec)
                matches.append({
                    "table_name": tbl["name"],
                    "fields": masked_fields,
                    "has_mobile": has_mobile,
                    "has_id_card": has_id_card,
                })
            else:
                matches.append({
                    "table_name": tbl["name"],
                    "table_usage": tbl["usage"],
                    "raw_fields": std,
                })
    sliced = matches[off : off + lim]
    return {
        "tables": table_summaries,
        "total_matched": len(matches),
        "offset": off,
        "showing": len(sliced),
        "has_more": (off + len(sliced)) < len(matches),
        "next_offset": (off + len(sliced)) if (off + len(sliced)) < len(matches) else None,
        "matches": sliced,
    }


async def _prep_attachment_tool(
    ctx: Any, tool_def: Any
) -> Any:
    if not _collect_thread_attachments(ctx.deps):
        return None
    return tool_def


def load_chat_image_attachments(
    storage: Any,
    attachments: list[dict[str, Any]] | None,
    *,
    max_images: int = 5,
    max_bytes_per_image: int = 8 * 1024 * 1024,
) -> list[dict[str, Any]]:
    """Safely load staged image attachments as raw bytes + media_type for multimodal LLM input."""
    if not attachments or storage is None:
        return []
    out: list[dict[str, Any]] = []
    for att in attachments:
        if len(out) >= max_images:
            break
        if not isinstance(att, dict):
            continue
        aname = str(att.get("name") or "").strip()
        fpath = _resolve_safe_chat_attachment_path(storage, att)
        if fpath is None or not fpath.is_file():
            continue
        ext = (Path(aname).suffix or fpath.suffix).lower()
        media_type = _CHAT_IMAGE_MEDIA_TYPES.get(ext)
        if not media_type:
            continue
        try:
            size = fpath.stat().st_size
            if size <= 0 or size > max_bytes_per_image:
                continue
            raw = fpath.read_bytes()
        except OSError:
            continue
        out.append({"name": aname or fpath.name, "media_type": media_type, "data": raw})
    return out
