"""Zero-dependency lightweight node monitor (local /proc sampler + remote HTTPS heartbeat receiver).

Tracks only masked metadata + CPU/Load/Memory percentages & rolling 24-point sparkline history
in memory (zero disk I/O, zero third-party packages).
"""
from __future__ import annotations

from collections import deque
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any


def _mask_ip(raw_ip: str) -> str:
    s = str(raw_ip or "").strip()
    if not s:
        return ""
    if "***" in s:
        return s
    parts = s.split(".")
    if len(parts) == 4 and all(p.isdigit() for p in parts):
        return f"{parts[0]}.{parts[1]}.***.{parts[3]}"
    return s


def _read_linux_cpu_ticks() -> tuple[int, int] | None:
    p = Path("/proc/stat")
    if not p.is_file():
        return None
    try:
        first = p.read_text(encoding="utf-8", errors="ignore").splitlines()[0]
        parts = first.split()
        if not parts or parts[0] != "cpu":
            return None
        nums = [int(x) for x in parts[1:9]]
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        total = sum(nums)
        return total, idle
    except Exception:
        return None


def _read_linux_mem_mb() -> tuple[float, float, float] | None:
    p = Path("/proc/meminfo")
    if not p.is_file():
        return None
    try:
        info: dict[str, int] = {}
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if ":" not in line:
                continue
            k, rest = line.split(":", 1)
            toks = rest.strip().split()
            if toks and toks[0].isdigit():
                info[k.strip()] = int(toks[0])
        total_kb = info.get("MemTotal", 0)
        if total_kb <= 0:
            return None
        avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
        used_kb = max(0, total_kb - avail_kb)
        total_mb = round(total_kb / 1024.0, 1)
        used_mb = round(used_kb / 1024.0, 1)
        pct = round((used_kb / total_kb) * 100.0, 1)
        return pct, used_mb, total_mb
    except Exception:
        return None


def _read_linux_load1() -> float:
    p = Path("/proc/loadavg")
    if p.is_file():
        try:
            tok = p.read_text(encoding="utf-8", errors="ignore").strip().split()[0]
            return round(float(tok), 2)
        except Exception:
            pass
    try:
        return round(float(os.getloadavg()[0]), 2)
    except Exception:
        return 0.0


class NodeMonitor:
    """In-memory lightweight monitor for frontend/backend server nodes."""

    def __init__(
        self,
        *,
        sample_interval_sec: float = 15.0,
        offline_after_sec: float = 45.0,
        max_points: int = 24,
    ) -> None:
        self.sample_interval_sec = max(5.0, float(sample_interval_sec))
        self.offline_after_sec = max(20.0, float(offline_after_sec))
        self.max_points = max(6, int(max_points))
        self._lock = threading.Lock()
        self._nodes: dict[str, dict[str, Any]] = {}
        self._stop_ev = threading.Event()
        self._thread: threading.Thread | None = None
        self._prev_cpu: tuple[int, int] | None = _read_linux_cpu_ticks()

    def record_heartbeat(
        self,
        *,
        node_id: str,
        name: str,
        role: str = "backend",
        region: str = "",
        ip_masked: str = "",
        cpu_pct: float = 0.0,
        mem_pct: float = 0.0,
        mem_used_mb: float = 0.0,
        mem_total_mb: float = 0.0,
        load1: float = 0.0,
        ts: float | None = None,
    ) -> dict[str, Any]:
        nid = str(node_id or "").strip()[:48]
        if not nid:
            raise ValueError("缺少 node_id")
        now = time.time() if ts is None else float(ts)
        c_pct = round(max(0.0, min(100.0, float(cpu_pct or 0.0))), 1)
        m_pct = round(max(0.0, min(100.0, float(mem_pct or 0.0))), 1)
        m_used = round(max(0.0, float(mem_used_mb or 0.0)), 1)
        m_tot = round(max(0.0, float(mem_total_mb or 0.0)), 1)
        l1 = round(max(0.0, float(load1 or 0.0)), 2)

        with self._lock:
            rec = self._nodes.get(nid)
            if rec is None:
                rec = {
                    "node_id": nid,
                    "name": str(name or nid).strip()[:48],
                    "role": str(role or "backend").strip()[:24],
                    "region": str(region or "").strip()[:16],
                    "ip_masked": _mask_ip(ip_masked),
                    "cpu_history": deque(maxlen=self.max_points),
                    "mem_history": deque(maxlen=self.max_points),
                    "last_seen": now,
                }
                self._nodes[nid] = rec
            else:
                if name:
                    rec["name"] = str(name).strip()[:48]
                if role:
                    rec["role"] = str(role).strip()[:24]
                if region:
                    rec["region"] = str(region).strip()[:16]
                if ip_masked:
                    rec["ip_masked"] = _mask_ip(ip_masked)
                rec["last_seen"] = now
            rec["cpu_pct"] = c_pct
            rec["mem_pct"] = m_pct
            rec["mem_used_mb"] = m_used
            rec["mem_total_mb"] = m_tot
            rec["load1"] = l1
            rec["cpu_history"].append(c_pct)
            rec["mem_history"].append(m_pct)
            return self._serialize_locked(rec, now)

    def sample_local_once(self) -> dict[str, Any] | None:
        mem = _read_linux_mem_mb()
        ticks = _read_linux_cpu_ticks()
        cpu_pct = 0.0
        if ticks is not None:
            if self._prev_cpu is not None:
                dt = ticks[0] - self._prev_cpu[0]
                di = ticks[1] - self._prev_cpu[1]
                if dt > 0:
                    cpu_pct = round(max(0.0, min(100.0, (1.0 - (di / dt)) * 100.0)), 1)
            self._prev_cpu = ticks
        mem_pct, mem_used_mb, mem_total_mb = mem if mem is not None else (0.0, 0.0, 0.0)
        load1 = _read_linux_load1()
        node_name = os.environ.get("WORKDESK_NODE_NAME", "").strip() or socket.gethostname() or "backend"
        node_region = os.environ.get("WORKDESK_NODE_REGION", "").strip() or ("AU" if os.environ.get("WORKDESK_SERVER_MODE") == "1" else "LOCAL")
        node_ip = os.environ.get("WORKDESK_NODE_IP_MASK", "").strip()
        return self.record_heartbeat(
            node_id="backend-main",
            name=node_name,
            role="backend",
            region=node_region,
            ip_masked=node_ip,
            cpu_pct=cpu_pct,
            mem_pct=mem_pct,
            mem_used_mb=mem_used_mb,
            mem_total_mb=mem_total_mb,
            load1=load1,
        )

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_ev.clear()
        try:
            self.sample_local_once()
        except Exception:
            pass

        def _loop() -> None:
            while not self._stop_ev.wait(self.sample_interval_sec):
                try:
                    self.sample_local_once()
                except Exception:
                    pass

        self._thread = threading.Thread(target=_loop, name="zywoo-node-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        th = self._thread
        if th is not None and th.is_alive():
            try:
                th.join(timeout=1.5)
            except Exception:
                pass
        self._thread = None

    def _serialize_locked(self, rec: dict[str, Any], now: float) -> dict[str, Any]:
        age_sec = max(0.0, now - float(rec.get("last_seen") or 0.0))
        return {
            "node_id": rec["node_id"],
            "name": rec["name"],
            "role": rec["role"],
            "region": rec["region"],
            "ip_masked": rec["ip_masked"],
            "online": age_sec <= self.offline_after_sec,
            "age_sec": round(age_sec, 1),
            "last_seen": int(rec.get("last_seen") or 0),
            "cpu_pct": float(rec.get("cpu_pct") or 0.0),
            "mem_pct": float(rec.get("mem_pct") or 0.0),
            "mem_used_mb": float(rec.get("mem_used_mb") or 0.0),
            "mem_total_mb": float(rec.get("mem_total_mb") or 0.0),
            "load1": float(rec.get("load1") or 0.0),
            "cpu_history": list(rec.get("cpu_history") or []),
            "mem_history": list(rec.get("mem_history") or []),
        }

    def snapshot(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            items = [self._serialize_locked(r, now) for r in self._nodes.values()]
        # Stable display order: frontend nodes first, then backend nodes
        items.sort(key=lambda x: (0 if x["role"] == "frontend" else 1, x["node_id"]))
        return items
