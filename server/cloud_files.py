"""Browser file transfers. Downloads use registered business files, never data/ itself."""
from __future__ import annotations

import io
from pathlib import Path
import re
import secrets
import tempfile
from typing import BinaryIO
import zipfile

MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024
TABLE_EXTS = {".xlsx", ".xlsm", ".xls", ".csv"}


def clean_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', name.replace('\\', '/').split('/')[-1]).strip(' .')
    return name[:180] or 'file.bin'


def validate_file(data: bytes, name: str, *, table: bool = False) -> None:
    if not data or len(data) > MAX_FILE_BYTES:
        raise ValueError('文件为空或超过 15MB 限制')
    ext = Path(name).suffix.lower()
    if table and ext not in TABLE_EXTS:
        raise ValueError('仅支持 .xlsx / .xlsm / .xls / .csv 表格')
    if ext in {'.xlsx', '.xlsm', '.docx', '.pptx'}:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                items = z.infolist()
                if len(items) > 10000 or sum(i.file_size for i in items) > MAX_DECOMPRESSED_BYTES:
                    raise ValueError('文件解压后过大')
                if '[Content_Types].xml' not in z.namelist():
                    raise ValueError('Office 文件格式无效')
                # Enforce actual decompressed byte limit (ZipInfo.file_size header can be forged).
                total_decompressed = 0
                for info in items:
                    if info.is_dir():
                        continue
                    with z.open(info, 'r') as entry:
                        while True:
                            chunk = entry.read(65536)
                            if not chunk:
                                break
                            total_decompressed += len(chunk)
                            if total_decompressed > MAX_DECOMPRESSED_BYTES:
                                raise ValueError('文件解压后过大')
        except zipfile.BadZipFile as exc:
            raise ValueError('Office 文件损坏或格式无效') from exc
    if table:
        from domains.excel import _read_rows_matrix
        rows, _ = _read_rows_matrix(data, name, max_rows=100)
        if not rows or not any(any(str(v or '').strip() for v in row) for row in rows):
            raise ValueError('表格无法读取或没有内容，请另存为有效的 Excel / CSV 文件')


def project_dir(storage, task_id: str) -> Path:
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', task_id) or storage.get_task(task_id) is None:
        raise ValueError('项目不存在或标识无效')
    root = (storage.data_dir / 'uploads').resolve()
    directory = (root / task_id).resolve()
    if not directory.is_relative_to(root):
        raise ValueError('项目目录无效')
    return directory


def save_table(storage, task_id: str, name: str, data: bytes, role: str, *, replace_id: str = '', primary: bool = False) -> dict:
    if role not in {'master', 'reference'}:
        raise ValueError('表格角色无效')
    name = clean_name(name)
    validate_file(data, name, table=True)
    directory = project_dir(storage, task_id)
    # Keep the old file as a recoverable version; swap only the registration.
    with storage._tasks_lock():
        task = storage.get_task(task_id)
        tables = list(task.get('linked_tables') or [])
        old = next((t for t in tables if t.get('id') == replace_id), None) if replace_id else None
        if replace_id and old is None:
            raise ValueError('要替换的关联表格不存在，请刷新后重试')
        if primary:
            old = next((t for t in tables if t.get('role') == 'master'), None)
        directory.mkdir(parents=True, exist_ok=True)
        saved = directory / (secrets.token_hex(8) + '_' + name)
        saved.write_bytes(data)
        table = {**(old or {}), 'id': (old or {}).get('id') or 'tbl_' + secrets.token_hex(8),
                 'name': name, 'path': str(saved), 'role': role}
        if old:
            tables[tables.index(old)] = table
        else:
            tables.append(table)
        try:
            storage.update_task_meta(task_id, linked_tables=tables, workspace_dir=task.get('workspace_dir') or '')
        except Exception:
            saved.unlink(missing_ok=True)
            raise
    return table


def registered_files(storage) -> tuple[set[Path], dict[Path, str]]:
    files: set[Path] = set()
    names: dict[Path, str] = {}

    def add(raw, name=''):
        if raw:
            p = Path(str(raw)).resolve()
            files.add(p)
            if name:
                names[p] = clean_name(str(name))

    for task in storage.list_tasks():
        add(task.get('master_file'))
        for table in task.get('linked_tables') or []:
            add(table.get('path'), table.get('name'))
        for field in ('timeline', 'artifacts'):
            for item in task.get(field) or []:
                if isinstance(item, dict):
                    add(item.get('path'), item.get('name'))
        for version in task.get('versions') or []:
            for field in ('backup_snapshot', 'output_snapshot'):
                add(version.get(field))
            for item in version.get('artifacts') or []:
                if isinstance(item, dict):
                    add(item.get('path'), item.get('name'))
        for snapshot in storage.list_task_snapshots(task['id']):
            add(snapshot.get('snapshot_path'))
    for pb in storage.list_playbooks():
        add(pb.get('template_path'))
    return files, names


def resolve_download(storage, raw: str) -> tuple[Path, str]:
    path = Path(raw).resolve()
    files, names = registered_files(storage)
    # Registration alone is insufficient: administrators can register arbitrary paths.
    roots = [(storage.data_dir / d).resolve() for d in ('uploads', 'projects', 'inbox', 'templates')]
    if path not in files or not any(path.is_relative_to(r) for r in roots):
        raise PermissionError('仅可下载已登记的上传文件和项目产物')
    if not path.is_file():
        raise FileNotFoundError('文件不存在；旧电脑文件需要重新上传')
    return path, names.get(path, path.name)


def project_archive_file(storage, task_id: str) -> tuple[BinaryIO, int]:
    """Build project ZIP into a SpooledTemporaryFile to avoid large in-memory spikes."""
    project_dir(storage, task_id)
    spool: BinaryIO = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024, mode='w+b')
    size = 0
    count = 0
    try:
        with zipfile.ZipFile(spool, 'w', zipfile.ZIP_DEFLATED) as archive:
            for category in ('projects', 'uploads', 'inbox'):
                root = (storage.data_dir / category / task_id).resolve()
                allowed = (storage.data_dir / category).resolve()
                if not root.is_relative_to(allowed):
                    raise PermissionError('项目目录无效')
                if not root.is_dir():
                    continue
                for candidate in root.rglob('*'):
                    path = candidate.resolve()
                    if not path.is_relative_to(root) or not path.is_file():
                        continue
                    size += path.stat().st_size
                    count += 1
                    if size > 64 * 1024 * 1024 or count > 1000:
                        raise ValueError('项目文件超过打包上限，请逐个下载文件')
                    archive.write(path, category + '/' + str(candidate.relative_to(root)).replace('\\', '/'))
        spool.flush()
        total_bytes = spool.tell()
        spool.seek(0)
        return spool, total_bytes
    except Exception:
        spool.close()
        raise


def project_archive(storage, task_id: str) -> bytes:
    spool, _ = project_archive_file(storage, task_id)
    try:
        return spool.read()
    finally:
        spool.close()
