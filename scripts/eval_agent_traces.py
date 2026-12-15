#!/usr/bin/env python3
"""Offline CLI evaluator for exported agent_traces.jsonl or local chat.db.

Usage:
  python3 scripts/eval_agent_traces.py --jsonl agent_traces.jsonl
  python3 scripts/eval_agent_traces.py --db data/chat.db --days 7
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

from server.agent_eval import evaluate_agent_traces, load_traces_jsonl
from server.store.chat_store import ChatStore


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate Agent turn traces and print scorecard.")
    parser.add_argument("--jsonl", help="Path to exported agent_traces.jsonl")
    parser.add_argument("--db", help="Path to SQLite chat.db")
    parser.add_argument("--days", type=int, default=7, help="Lookback days when reading from --db")
    parser.add_argument("--limit", type=int, default=200, help="Max turns to evaluate")
    parser.add_argument("--json-out", action="store_true", help="Output raw JSON scorecard")
    args = parser.parse_args()

    if args.jsonl:
        turns = load_traces_jsonl(args.jsonl)[: args.limit]
    elif args.db:
        cs = ChatStore(Path(args.db))
        rep = cs.get_agent_observability_report(days=args.days, status="all", limit=args.limit)
        turns = rep.get("turns") or []
    else:
        parser.error("请指定 --jsonl <path> 或 --db <chat.db>")
        return 2

    scorecard = evaluate_agent_traces(turns)
    if args.json_out:
        print(json.dumps(scorecard, ensure_ascii=False, indent=2))
        return 0

    print(f"=== Agent 运行体检评分卡（共 {scorecard['total_turns']} 轮） ===")
    print(
        f"通过率: {scorecard['pass_rate'] * 100:.1f}% ({scorecard['passed_turns']}/{scorecard['total_turns']}) | "
        f"平均工具步数: {scorecard['avg_tools']} | 平均耗时: {scorecard['avg_latency_ms']}ms | "
        f"缓存命中率: {scorecard['cache_hit_rate'] * 100:.1f}%"
    )
    if scorecard["failure_buckets"]:
        print("\n异常根因分布:")
        for b in scorecard["failure_buckets"]:
            print(f"  - {b['issue']}: {b['count']} 次")
    print("\n优化建议:")
    for s in scorecard["suggestions"]:
        print(f"  * {s}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
