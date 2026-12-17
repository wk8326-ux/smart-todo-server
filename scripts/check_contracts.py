"""Static contract checker for cross-layer attribute calls in server/.

Catches historical recurring bugs before commit/deploy:
- Calling a LogisticsStore method directly on WorkdeskStorage (e.g. deps.storage.room_action)
- Misspelling bridge._chat_store as bridge.chat_store
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from domains.logistics import LogisticsStore
from storage import WorkdeskStorage

STORAGE_INSTANCE_ATTRS = {
    "data_dir",
    "staging_dir",
    "playbooks_dir",
    "inbox_dir",
    "logistics",
    "backup_dir",
    "logs_dir",
    "tmp_dir",
    "tasks_file",
    "settings_file",
    "cloud_dir",
}

LOGISTICS_INSTANCE_ATTRS = {
    "data_dir",
    "base_dir",
    "cache_db_path",
}


def check_storage_contracts() -> list[str]:
    errors: list[str] = []
    valid_storage = set(dir(WorkdeskStorage)) | STORAGE_INSTANCE_ATTRS
    valid_logistics = set(dir(LogisticsStore)) | LOGISTICS_INSTANCE_ATTRS

    for py_file in sorted(SERVER_DIR.rglob("*.py")):
        rel = py_file.relative_to(ROOT)
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), str(rel))
        except SyntaxError as exc:
            errors.append(f"{rel}:{exc.lineno}: SyntaxError: {exc.msg}")
            continue

        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            attr = node.attr
            val = node.value
            # Pattern 1: <x>.storage.<attr>
            if isinstance(val, ast.Attribute) and val.attr == "storage":
                if attr not in valid_storage:
                    hint = " (did you mean .storage.logistics." + attr + "?)" if attr in valid_logistics else ""
                    errors.append(f"{rel}:{node.lineno}: WorkdeskStorage has no attribute '{attr}'{hint}")
            # Pattern 2: <x>.storage.logistics.<attr>
            elif (
                isinstance(val, ast.Attribute)
                and val.attr == "logistics"
                and isinstance(val.value, ast.Attribute)
                and val.value.attr == "storage"
            ):
                if attr not in valid_logistics:
                    errors.append(f"{rel}:{node.lineno}: LogisticsStore has no attribute '{attr}'")
            # Pattern 3: bridge.chat_store typo
            elif isinstance(val, ast.Name) and val.id == "bridge" and attr == "chat_store":
                errors.append(f"{rel}:{node.lineno}: LocalWebBridge uses '_chat_store', not 'chat_store'")
    return errors


def main() -> int:
    errs = check_storage_contracts()
    if errs:
        print(f"[check_contracts] FAILED ({len(errs)} issues):")
        for e in errs:
            print("  -", e)
        return 1
    print("[check_contracts] OK: all cross-layer storage/logistics/bridge attribute references valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
