"""Peer-level 5-module definitions: field schemas, module-scoped system prompts, and sheet extraction."""
from __future__ import annotations

from typing import Any

PEER_MODULES = ("master", "trips", "transfers", "rooms", "meals")

MODULE_SPECS: dict[str, dict[str, Any]] = {
    "master": {
        "key": "master",
        "label": "汇总表维护",
        "export_kind": "all",
        "required_columns": ["姓名", "部门"],
        "optional_columns": ["性别", "手机号", "身份证号", "身份/职级", "备注"],
        "system_prompt": (
            "你当前处于【汇总表维护】模块视角。负责核对人员总名单、部门归属、基础证照与状态变动。"
            "若仅修改手机号、备注、单位抬头等 L0 基础信息可直接更新；若涉及新增/删减人员或行程、住宿、餐食变更，"
            "必须评估受影响模块并发起 L1 跨模块审批提案，禁止越权直接覆盖其他模块排期。"
        ),
    },
    "trips": {
        "key": "trips",
        "label": "航班信息",
        "export_kind": "trips",
        "required_columns": ["姓名", "去程航班/车次", "去程时间"],
        "optional_columns": ["部门", "去程日期", "返程日期", "返程航班/车次", "返程时间", "出行方式"],
        "system_prompt": (
            "你当前处于【航班信息】模块视角。负责核对往返航班/高铁车次、起降时间与航段异常。"
            "当抵达或返程时间发生变动时，必须提示并联动接送机、住宿（晚到/延住）与餐食模块发起审批确认。"
        ),
    },
    "transfers": {
        "key": "transfers",
        "label": "接送机安排",
        "export_kind": "transfers",
        "required_columns": ["姓名", "方向", "航班/车次"],
        "optional_columns": ["部门", "日期", "抵达/出发时间", "派车方案", "车牌/司机"],
        "system_prompt": (
            "你当前处于【接送机安排】模块视角。负责根据航班/车次抵达与出发时间聚合拼车、分配车队与核对落单人员。"
            "若发现航班信息缺失或时间冲突，请发起审批流通知航班负责人核实。"
        ),
    },
    "rooms": {
        "key": "rooms",
        "label": "住宿安排",
        "export_kind": "rooms",
        "required_columns": ["姓名", "酒店名称", "房型"],
        "optional_columns": ["部门", "性别", "房号", "入住日期", "退房日期", "同住人"],
        "system_prompt": (
            "你当前处于【住宿安排】模块视角。负责酒店分房、房型配额、拼房规则与入住/退房日期核对。"
            "所有对外给酒店的名单以右侧标准住宿表单为准；涉及人员取消或日期变动时需通过审批流同步总表与接送机。"
        ),
    },
    "meals": {
        "key": "meals",
        "label": "餐食安排",
        "export_kind": "all",
        "required_columns": ["姓名", "桌号"],
        "optional_columns": ["部门", "身份/职级", "饮食禁忌/备注", "出席状态"],
        "system_prompt": (
            "你当前处于【餐食安排】模块视角。负责宴会/工作餐排桌、席位均衡与饮食禁忌统计。"
            "当人员抵达时间变化影响当餐出席时，通过审批流确认增减人数并同步更新排桌表。"
        ),
    },
}


def get_module_spec(module: str) -> dict[str, Any]:
    key = str(module or "master").strip().lower()
    return MODULE_SPECS.get(key, MODULE_SPECS["master"])


def build_module_sheet_rows(board: dict[str, Any] | None, module: str) -> list[dict[str, str]]:
    """Extract clean, export-ready tabular rows for a specific module from the logistics board."""
    mod = str(module or "master").strip().lower()
    guests = (board or {}).get("guests") or []
    rows: list[dict[str, str]] = []
    for g in guests:
        if not isinstance(g, dict):
            continue
        name = str(g.get("name") or "").strip()
        if not name:
            continue
        dept = str(g.get("dept") or g.get("department") or "").strip()
        if mod == "master":
            rows.append({
                "姓名": name,
                "部门": dept,
                "性别": str(g.get("sex") or g.get("gender") or ""),
                "手机号": str(g.get("phone") or ""),
                "身份证号": str(g.get("id_card") or ""),
                "身份/职级": str(g.get("role") or g.get("title") or ""),
                "备注": str(g.get("note") or g.get("remarks") or ""),
            })
        elif mod == "trips":
            arr = g.get("arrival") if isinstance(g.get("arrival"), dict) else {}
            dep = g.get("departure") if isinstance(g.get("departure"), dict) else {}
            rows.append({
                "姓名": name,
                "部门": dept,
                "去程日期": str(arr.get("date") or g.get("arr_date") or ""),
                "去程航班/车次": str(arr.get("flight") or arr.get("code") or g.get("arr_flight") or ""),
                "去程时间": str(arr.get("time") or g.get("arr_time") or ""),
                "返程日期": str(dep.get("date") or g.get("dep_date") or ""),
                "返程航班/车次": str(dep.get("flight") or dep.get("code") or g.get("dep_flight") or ""),
                "返程时间": str(dep.get("time") or g.get("dep_time") or ""),
                "出行方式": "自理" if g.get("self_travel") else "统一保障",
            })
        elif mod == "transfers":
            arr = g.get("arrival") if isinstance(g.get("arrival"), dict) else {}
            rows.append({
                "姓名": name,
                "部门": dept,
                "方向": "接机/接站",
                "日期": str(arr.get("date") or g.get("arr_date") or ""),
                "航班/车次": str(arr.get("flight") or arr.get("code") or g.get("arr_flight") or ""),
                "抵达/出发时间": str(arr.get("time") or g.get("arr_time") or ""),
                "派车方案": str(g.get("transfer_bus") or g.get("arr_bus") or ("自理" if g.get("self_travel") else "待排车")),
            })
        elif mod == "rooms":
            rows.append({
                "姓名": name,
                "部门": dept,
                "性别": str(g.get("sex") or g.get("gender") or ""),
                "酒店名称": str(g.get("hotel") or g.get("hotel_name") or "待分配"),
                "房型": str(g.get("room_type") or ""),
                "房号": str(g.get("room_no") or g.get("room_id") or ""),
                "入住日期": str(g.get("check_in") or ""),
                "退房日期": str(g.get("check_out") or ""),
                "同住人": str(g.get("roommate") or ""),
            })
        elif mod == "meals":
            rows.append({
                "姓名": name,
                "部门": dept,
                "身份/职级": str(g.get("role") or g.get("title") or ""),
                "桌号": str(g.get("meal_table") or g.get("table_no") or "待排桌"),
                "饮食禁忌/备注": str(g.get("diet") or g.get("meal_note") or ""),
                "出席状态": str(g.get("meal_status") or "正常出席"),
            })
    return rows
