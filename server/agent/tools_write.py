"""Write, plan-prepare & collaboration PydanticAI tool registrations."""
from __future__ import annotations

import json
import re
from typing import Any

from agent.attachments import _search_reference_table_rows
from agent.reconcile import (
    _apply_reconcile_job_impl,
    _batch_upsert_master_guests_impl,
    _reconcile_table_with_master_impl,
    _submit_agent_plan,
)
from agent.shared import (
    RoomPrefItem,
    WorkdeskAgentDeps,
    _allowed_hotel_set,
    _compact_business_plan_for_llm,
    _ensure_active,
    _perm_level,
    _prep_master_edit_tool,
    _prep_rooms_assign_tool,
    _prep_write_tool,
    _raise_recoverable_retry,
    _resolve_project_id,
    mask_phone,
)
from business_policy import capabilities
from business_service import BusinessService
from domains.schemas import derive_gender_from_id_card, is_active_guest
from store.chat_store import VALID_MODULES as CHAT_VALID_MODULES

try:
    from pydantic_ai import Agent, RunContext
except ImportError:  # pragma: no cover
    Agent = Any  # type: ignore[misc,assignment]
    RunContext = Any  # type: ignore[misc,assignment]


def register_write_tools(agent: Agent[WorkdeskAgentDeps, str]) -> None:
    @agent.tool(prepare=_prep_write_tool)
    def prepare_business_plan(ctx: RunContext[WorkdeskAgentDeps], kind: str, data: dict[str, Any]) -> dict[str, Any]:
        """预检住宿/接送机/餐食结构化计划（总表写入请勿调此工具，改用 apply_reconcile_job 或 batch_upsert_master_guests_tool）。kind: room_assign、transfer_action(action,payload)、meal_update(meal_id,guest_ids)。room_assign 支持 guest_ids、staff_hotel_id/client_hotel_id、hotel_by_guest、room_type_by_guest、room_type、check_in/check_out、cohabit_groups。返回需审核时不可自行批准。"""
        d=ctx.deps
        pid,err=_resolve_project_id(d,"")
        if err: return {'error':err}
        try:
            if d.ai_access!='propose': raise PermissionError('AI 仅可只读查询')
            _ensure_active(d)
            p=BusinessService(d.storage).prepare(pid,kind,data,account=d.account,is_admin=d.is_admin,notification_mode='notify',origin='agent')
            d.tool_events.append({'kind':'business_plan','plan_id':p['id'],'status':p['status']})
            return _compact_business_plan_for_llm(p)
        except PermissionError as exc:
            return {'error': str(exc)}
        except (ValueError, TypeError) as exc:
            msg = str(exc)
            if any(k in msg for k in ('不支持的业务操作', '不支持的总表字段', '必填', '仅支持')):
                return _raise_recoverable_retry(f"参数校验未通过：{msg}。请按合法字段修正后重试。")
            return {'error': msg}

    @agent.tool(prepare=_prep_write_tool)
    def execute_business_plan(ctx: RunContext[WorkdeskAgentDeps], plan_id: str) -> dict[str, Any]:
        """执行已预检的日常低风险计划。高危、复杂或破例只返回需人工审核；没有批准参数。"""
        d=ctx.deps
        pid,err=_resolve_project_id(d,"")
        if err: return {'error':err}
        try:
            if d.ai_access!='propose': raise PermissionError('AI 仅可只读查询')
            _ensure_active(d)
            p=BusinessService(d.storage).execute(pid,plan_id,account=d.account,is_admin=d.is_admin)
            d.tool_events.append({'kind':'business_plan','plan_id':p['id'],'status':p['status']})
            return p
        except (ValueError,PermissionError) as exc:
            return {'error':str(exc)}

    @agent.tool
    def reconcile_table_with_master(
        ctx: RunContext[WorkdeskAgentDeps],
        source: str = "attachment",
        filename: str = "",
        sheet: str = "",
    ) -> dict[str, Any]:
        """【核对外部表首选·第1步】将对话附件（source='attachment'）或项目参考表（source='reference'）与总表全量比对，在后端冻结不可变快照并返回 reconcile_job_id 与精简摘要（各桶计数、前5条样本、完整同名冲突名单、仅表内名单）。严禁先拉全表再比对。"""
        return _reconcile_table_with_master_impl(
            ctx.deps,
            source=source,
            filename=filename,
            sheet=sheet,
            project_id="",
        )

    @agent.tool(prepare=_prep_master_edit_tool)
    def apply_reconcile_job(
        ctx: RunContext[WorkdeskAgentDeps],
        reconcile_job_id: str,
        set_fields: dict[str, Any] | None = None,
        set_extra_fields: dict[str, Any] | None = None,
        copy_columns: dict[str, str] | None = None,
        exclude_names: list[str] | None = None,
        disambiguation_map: dict[str, str] | None = None,
        allow_skip_ambiguous: bool = False,
        create_missing: bool = False,
    ) -> dict[str, Any]:
        """【核对后批量落库·第2步】基于 reconcile_table_with_master 返回的 reconcile_job_id 快照，由后端代码一次性确定性更新所有匹配人员（支持 1~500 人，天然幂等防重）。票务扩展列固定为 6 列：去程=`去程出票`/`去程实际航班`/`去程票号`，返程=`返程出票`/`返程实际航班`/`返程票号`（严禁写笼统旧列「出票状态」「票号」「实际航班」或自造新列）。示例：set_extra_fields={'去程出票': '已出票'}，或 copy_columns={'票号': '去程票号', '航班号': 'arr_flight'}。多段联程写入 arr_flight/dep_flight 时必须用 ' / ' 写全纯航班/车次号（如 'CN7139 / EU2795'，勿混入日期、勿截断单段），后端与接送机原生自动取去程末段/返程首段。若快照存在未消歧同名冲突会被代码拦截，需传 disambiguation_map={姓名或行号: guest_id}。"""
        return _apply_reconcile_job_impl(
            ctx.deps,
            reconcile_job_id=reconcile_job_id,
            set_fields=set_fields,
            set_extra_fields=set_extra_fields,
            copy_columns=copy_columns,
            exclude_names=exclude_names,
            disambiguation_map=disambiguation_map,
            allow_skip_ambiguous=allow_skip_ambiguous,
            create_missing=create_missing,
            notification_mode="notify",
            project_id="",
        )

    @agent.tool(prepare=_prep_master_edit_tool)
    def upsert_master_guest_tool(
        ctx: RunContext[WorkdeskAgentDeps],
        name: str,
        dept: str = "",
        is_staff: bool | None = None,
        gender: str = "",
        mobile: str = "",
        id_card: str = "",
        vip_level: str = "",
        diet_note: str = "",
        source_note: str = "",
        self_travel: bool | None = None,
        arr_date: str = "",
        arr_flight: str = "",
        arr_time: str = "",
        dep_date: str = "",
        dep_flight: str = "",
        dep_time: str = "",
        attendance_status: str = "",
        extra_fields: dict[str, str] | None = None,
        guest_id: str = "",
    ) -> dict[str, Any]:
        """【仅限管理员/汇总表编辑权限】权威新增或更新汇总表人员，落库后自动向右侧「变更协同流」广播知会下游模块。
        - 标准字段直接传入：mobile（用户明文提供的手机号，严禁传含 '*' 的脱敏值）、id_card（用户明文提供的身份证号，自动推算性别）、source_note（备注）、self_travel=True（去/返程自理时自动写入 '自理' 标注，不再误报缺航班）；当部门/性别/手机号/身份证号存在空缺时，后端自动从项目参考表安全补齐。
        - 切勿把手机号、身份证号塞进 extra_fields，请直接传标准 mobile / id_card 参数；若要删除某个已有扩展列键，在 extra_fields 中将该键的值传为空串 "" 即可删除。
        - 多段联程请在 arr_flight/dep_flight 用 ' / ' 写全纯航班/车次号（如 'CN7139 / EU2795'，勿混入日期），arr_time/dep_time 同步用 ' / ' 对应（隔夜中转如 '12-19 07:40-09:25 / 12-20 08:00-10:25'，单程跨夜如 '20:20-06:51(+1)'）；返回结果已含 guest_id/has_mobile/has_id_card/self_travel，无需写完后再额外查表核验。"""
        deps = ctx.deps
        can_master = deps.is_admin or (
            not _allowed_hotel_set(deps) and _perm_level(deps, "master") == "edit"
        )
        if not can_master or deps.ai_access != "propose":
            return {"error": "权限不足：仅管理员或汇总表可编辑负责人可直接写入汇总表，请改用 propose_change_request 提交协同建议。"}
        pid, err = _resolve_project_id(deps, "")
        if err:
            return {"error": err}
        clean_name = str(name or "").strip()
        if not clean_name:
            return {"error": "姓名不能为空"}
        if not hasattr(deps.storage, "logistics"):
            return {"error": "保障台账存储未就绪"}

        # Check existing master guests to preserve untouched fields on update and prevent accidental duplicate overwrite
        board = deps.storage.get_logistics_board(pid) or {}
        existing_guests = board.get("guests") or []
        existing_row: dict[str, Any] | None = None
        req_gid = str(guest_id or "").strip()
        if req_gid:
            existing_row = next((g for g in existing_guests if str(g.get("guest_id") or "") == req_gid), None)
        else:
            same_name = [g for g in existing_guests if str(g.get("name") or "").strip() == clean_name]
            if len(same_name) == 1:
                existing_row = same_name[0]
            elif len(same_name) > 1:
                if dept.strip():
                    by_dept = [g for g in same_name if str(g.get("dept") or "").strip() == dept.strip()]
                    if len(by_dept) == 1:
                        existing_row = by_dept[0]
                if existing_row is None:
                    return {
                        "error": f"汇总表中存在 {len(same_name)} 位同名人员「{clean_name}」，请指定 guest_id 或先向用户确认部门。",
                        "needs_confirmation": True,
                        "candidates": [
                            {"guest_id": str(g.get("guest_id") or ""), "name": str(g.get("name") or ""), "dept": str(g.get("dept") or ""), "phone_masked": mask_phone(g.get("mobile") or g.get("phone") or "")}
                            for g in same_name[:6]
                        ],
                    }

        # Merge priority: explicit user args (non-masked) > existing master row > reference table autofill
        ex = existing_row or {}
        cleaned_extra: dict[str, str] = {}
        extra_mobile_fallback = ""
        extra_id_fallback = ""
        if isinstance(extra_fields, dict) and extra_fields:
            for k, v in extra_fields.items():
                ks = str(k or "").strip()
                vs = str(v or "").strip()
                if not ks:
                    continue
                if ks in ("手机号", "手机", "手机号码", "电话", "联系电话"):
                    if vs and "*" not in vs and not extra_mobile_fallback:
                        extra_mobile_fallback = vs
                    cleaned_extra[ks] = ""
                    continue
                if ks in ("身份证号", "身份证", "证件号", "证件号码"):
                    if vs and "*" not in vs and not extra_id_fallback:
                        extra_id_fallback = vs
                    cleaned_extra[ks] = ""
                    continue
                cleaned_extra[ks] = vs

        raw_mobile_arg = str(mobile or "").strip()
        if "*" in raw_mobile_arg:
            raw_mobile_arg = ""
        raw_id_arg = str(id_card or "").strip()
        if "*" in raw_id_arg:
            raw_id_arg = ""

        final_dept = str(dept or "").strip() or str(ex.get("dept") or "").strip()
        final_gender = str(gender or "").strip() or str(ex.get("gender") or "").strip()
        final_mobile = raw_mobile_arg or extra_mobile_fallback or str(ex.get("mobile") or ex.get("phone") or "").strip()
        final_id_card = raw_id_arg or extra_id_fallback or str(ex.get("id_card") or "").strip()

        # Deterministic rule: only query project reference tables when at least one standard field is still missing
        autofilled_fields: list[str] = []
        ref_source_name = ""
        ref_fields: dict[str, Any] = {}
        needs_ref = not (final_dept and final_gender and final_mobile and final_id_card) or (existing_row is None and is_staff is None)
        if needs_ref:
            ref_res = _search_reference_table_rows(
                deps.storage,
                pid,
                query=clean_name,
                limit=10,
                mask_pii=False,
                exact_name=True,
            )
            ref_hits = ref_res.get("matches") or []
            chosen_ref = None
            if len(ref_hits) == 1:
                chosen_ref = ref_hits[0]
            elif len(ref_hits) > 1:
                if final_dept:
                    by_d = [h for h in ref_hits if str((h.get("raw_fields") or {}).get("dept") or "").strip() == final_dept]
                    if len(by_d) == 1:
                        chosen_ref = by_d[0]
                if chosen_ref is None:
                    return {
                        "error": f"参考表中存在 {len(ref_hits)} 位同名人员「{clean_name}」，请先向用户核实部门或手机号末四位后再写入。",
                        "needs_confirmation": True,
                    }
            if chosen_ref:
                ref_source_name = str(chosen_ref.get("table_name") or "")
                ref_fields = dict(chosen_ref.get("raw_fields") or {})

        if not final_dept and ref_fields.get("dept"):
            final_dept = str(ref_fields["dept"]).strip()
            autofilled_fields.append("部门")

        ref_gender = str(ref_fields.get("gender") or "").strip()
        if ref_gender.startswith("[未计算公式") or ref_gender.startswith("="):
            ref_gender = ""
        if not final_gender and ref_gender in ("男", "女"):
            final_gender = ref_gender
            autofilled_fields.append("性别")

        if not final_mobile and ref_fields.get("mobile"):
            final_mobile = str(ref_fields["mobile"]).strip()
            autofilled_fields.append("手机号")

        if not final_id_card and ref_fields.get("id_card"):
            final_id_card = str(ref_fields["id_card"]).strip()
            autofilled_fields.append("身份证号")

        # Derive gender from 18-digit / 15-digit Chinese ID card when gender is still empty
        if not final_gender and final_id_card:
            inferred_gender = derive_gender_from_id_card(final_id_card)
            if inferred_gender:
                final_gender = inferred_gender
                autofilled_fields.append("性别(身份证推算)")

        if is_staff is not None:
            final_is_staff = 1 if bool(is_staff) else 0
        elif existing_row is not None:
            final_is_staff = int(ex.get("is_staff") or 0)
        elif ref_fields.get("is_staff_table"):
            final_is_staff = 1
            autofilled_fields.append("人员类型(工作人员)")
        else:
            final_is_staff = 0

        final_arr_flight = str(arr_flight or "").strip()
        final_dep_flight = str(dep_flight or "").strip()
        if self_travel is True:
            if not final_arr_flight:
                final_arr_flight = "自理"
            if not final_dep_flight:
                final_dep_flight = "自理"

        payload: dict[str, Any] = {
            "name": clean_name,
            "dept": final_dept,
            "gender": final_gender,
            "mobile": final_mobile,
            "id_card": final_id_card,
            "is_staff": final_is_staff,
            "vip_level": str(vip_level or "").strip() or str(ex.get("vip_level") or "").strip(),
            "diet_note": str(diet_note or "").strip() or str(ex.get("diet_note") or "").strip(),
            "source_note": str(source_note or "").strip() or str(ex.get("source_note") or "").strip(),
            "inviter": str(ex.get("inviter") or "").strip(),
            "inviter_phone": str(ex.get("inviter_phone") or "").strip(),
            "attendance_status": str(attendance_status or "").strip() or str(ex.get("attendance_status") or "confirmed"),
        }
        if existing_row is not None:
            payload["guest_id"] = str(existing_row.get("guest_id") or "")
        if any((arr_date, final_arr_flight, arr_time)):
            if arr_date: payload["arr_date"] = arr_date.strip()
            if final_arr_flight: payload["arr_flight"] = final_arr_flight
            if arr_time: payload["arr_time"] = arr_time.strip()
        if any((dep_date, final_dep_flight, dep_time)):
            if dep_date: payload["dep_date"] = dep_date.strip()
            if final_dep_flight: payload["dep_flight"] = final_dep_flight
            if dep_time: payload["dep_time"] = dep_time.strip()
        if cleaned_extra:
            payload["extra_fields"] = cleaned_extra

        try:
            res = _submit_agent_plan(deps, pid, 'master_upsert', {'guest': payload}, 'notify')
            if isinstance(res, dict) and not res.get("error"):
                res["has_mobile"] = bool(final_mobile)
                res["has_id_card"] = bool(final_id_card)
                res["self_travel"] = bool(self_travel is True or any(kw in f"{final_arr_flight} {final_dep_flight}" for kw in ("自理", "自行", "自驾")))
                if autofilled_fields:
                    res["autofilled_fields"] = autofilled_fields
                if ref_source_name:
                    res["ref_source_name"] = ref_source_name
            return res
        except (ValueError, PermissionError) as exc:
            return {'error': str(exc)}

    @agent.tool(prepare=_prep_master_edit_tool)
    def batch_upsert_master_guests_tool(
        ctx: RunContext[WorkdeskAgentDeps],
        guests: list[dict[str, Any]],
        create_missing: bool = False,
    ) -> dict[str, Any]:
        """【仅限管理员/汇总表编辑权限】单次批量更新或新增 1~200 名汇总表人员（如批量标记已出票、补充票号/航班/备注/VIP/手机号/证件号/自理/扩展字段）。每个元素为字典，至少含 name 或 guest_id，支持 dept、gender、is_staff、mobile（明文手机号，勿传含 '*' 脱敏串）、id_card（明文身份证号）、self_travel（True 自动标 '自理'）、vip_level、diet_note、attendance_status、source_note、arr_date/arr_flight/arr_time/arr_route/dep_date/dep_flight/dep_time/dep_route、extra_fields（将某键置为空串 "" 可删除该扩展列键；**项目表头默认锁定禁止 AI 新建扩展列，票务严格写固定 6 列：`去程出票`/`去程实际航班`/`去程票号` 与 `返程出票`/`返程实际航班`/`返程票号`，严禁写旧列 `出票状态`/`票号`/`实际航班`**）。多段联程请用 ' / ' 写全纯航班/车次号（如 'CN7139 / EU2795'，勿混入日期）并同步用 ' / ' 写全时刻/航线；未传字段自动保留原值。"""
        return _batch_upsert_master_guests_impl(
            ctx.deps,
            guests=guests,
            create_missing=create_missing,
            notification_mode="notify",
            project_id="",
        )

    @agent.tool(prepare=_prep_master_edit_tool)
    def remove_master_guest_tool(
        ctx: RunContext[WorkdeskAgentDeps],
        name: str,
        dept: str = "",
        guest_id: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        """【仅限管理员/汇总表编辑权限】生成待人工核对的具体人员移出计划，记录移出原因（reason）至归档表，并自动释放其未封账的酒店房态、接送机、餐食与行程，同时向右侧「变更协同流」广播知会下游模块。"""
        deps = ctx.deps
        can_master = deps.is_admin or (
            not _allowed_hotel_set(deps) and _perm_level(deps, "master") == "edit"
        )
        if not can_master or deps.ai_access != "propose":
            return {"error": "权限不足：仅管理员或汇总表可编辑负责人可直接从汇总表移出人员，请改用 propose_change_request 提交协同建议。"}
        pid, err = _resolve_project_id(deps, "")
        if err:
            return {"error": err}
        clean_name = str(name or "").strip()
        req_gid = str(guest_id or "").strip()
        if not clean_name and not req_gid:
            return {"error": "请提供要移出的人员姓名或 guest_id"}
        if not hasattr(deps.storage, "logistics"):
            return {"error": "保障台账存储未就绪"}

        board = deps.storage.get_logistics_board(pid) or {}
        existing_guests = board.get("guests") or []
        target_g: dict[str, Any] | None = None
        if req_gid:
            target_g = next((g for g in existing_guests if str(g.get("guest_id") or "") == req_gid), None)
        if target_g is None and clean_name:
            same_name = [g for g in existing_guests if str(g.get("name") or "").strip() == clean_name]
            if len(same_name) == 1:
                target_g = same_name[0]
            elif len(same_name) > 1:
                if dept.strip():
                    by_d = [g for g in same_name if str(g.get("dept") or "").strip() == dept.strip()]
                    if len(by_d) == 1:
                        target_g = by_d[0]
                if target_g is None:
                    return {
                        "error": f"汇总表中存在 {len(same_name)} 位同名人员「{clean_name}」，请先向用户确认部门后再执行移出。",
                        "needs_confirmation": True,
                        "candidates": [{"guest_id": g.get("guest_id"), "name": g.get("name"), "dept": g.get("dept")} for g in same_name],
                    }
        if target_g is None:
            return {"error": f"汇总表中未找到在册人员「{clean_name or req_gid}」，无需删除。"}

        gid = str(target_g["guest_id"])
        clean_reason = str(reason or "").strip()
        try:
            rm_data: dict[str, Any] = {'guest_ids': [gid]}
            if clean_reason:
                rm_data['reason'] = clean_reason
            return _submit_agent_plan(deps, pid, 'master_remove', rm_data, 'notify')
        except (ValueError, PermissionError) as exc:
            return {'error': str(exc)}

    @agent.tool(prepare=_prep_write_tool)
    def propose_change_request(
        ctx: RunContext[WorkdeskAgentDeps],
        summary: str,
        target_entity: str,
        affected_modules: list[str],
        impact_level: str = "L1",
    ) -> dict[str, Any]:
        """向右侧「变更协同流」发送一条变更知会（NOTIFY）或协同建议（L1，适用于无汇总表编辑权的协作者）。不会直接修改业务数据。affected_modules 可选: master, trips, transfers, rooms, meals。"""
        deps = ctx.deps
        if deps.ai_access != "propose":
            return {"error": "当前账号仅具 AI 只读问答权限，无权发起变更草案（如需开通请联系管理员在账号权限中调整）"}
        pid, err = _resolve_project_id(deps, "")
        if err:
            return {"error": err}
        if deps.chat_store is None:
            return {"error": "变更协同存储未就绪"}
        clean_mods = [str(m).strip().lower() for m in (affected_modules or []) if str(m).strip().lower() in (CHAT_VALID_MODULES - {"overview"})]
        if not clean_mods:
            clean_mods = ["master"]
        raw_lvl = str(impact_level or "").strip().upper()
        if raw_lvl == "L0":
            lvl = "L0"
        elif raw_lvl == "NOTIFY":
            lvl = "NOTIFY"
        else:
            lvl = "L1"
        clean_sum = str(summary or "").strip()[:500]
        clean_target = str(target_entity or "").strip()[:120]
        if not clean_sum:
            return {"error": "变更说明不能为空"}
        _ensure_active(deps)
        cr = deps.chat_store.create_change_request(
            project_id=pid,
            thread_id=deps.thread_id,
            proposer_id=deps.account_id,
            proposer_name=f"{deps.username}（AI 协同）",
            target_entity=clean_target or "项目变更",
            summary=clean_sum,
            impact_level=lvl,
            affected_modules=clean_mods,
        )
        deps.tool_events.append({
            "kind": "change_request",
            "req_id": cr["req_id"],
            "project_id": pid,
            "target_entity": cr["target_entity"],
            "summary": cr["summary"],
            "impact_level": cr["impact_level"],
            "affected_modules": cr["affected_modules"],
            "status": cr["status"],
        })
        return {
            "ok": True,
            "req_id": cr["req_id"],
            "status": cr["status"],
            "affected_modules": cr["affected_modules"],
            "message": "已发布至右侧变更协同流，相关模块负责人可一键标记跟进。",
        }

    @agent.tool(prepare=_prep_rooms_assign_tool)
    def set_guest_room_preferences(
        ctx: RunContext[WorkdeskAgentDeps],
        items: list[RoomPrefItem],
    ) -> dict[str, Any]:
        """批量设置人员的前置住宿偏好（同住绑定、必须单住、恢复默认、指定房型）。
        - 若未传 mode 但包含 2 人及以上且未传 unbind=true，自动按 mode="paired" 绑定同住。
        - 示例：[{"guest_names": ["胡世武", "王芳"], "mode": "paired", "room_type_pref": "大床"}, {"guest_names": ["赵国庆"], "mode": "solo", "room_type_pref": "套房"}]
        """
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, "")
        if err:
            return {"error": err}
        if not deps.is_admin and deps.ai_access == "read":
            return {"error": "当前账号 AI 权限为只读，无法修改住宿偏好"}
        caps = capabilities(deps.account, is_admin=deps.is_admin)["actions"]
        if "rooms.assign" not in caps:
            return {"error": "当前账号缺少住宿分配权限（rooms.assign），无法设置住宿偏好"}
        if not isinstance(items, list) or not items:
            return {"error": "items 不能为空，请提供至少一条住宿偏好设置"}

        board = deps.storage.get_logistics_board(pid)
        active_guests = [g for g in (board.get("guests") or []) if is_active_guest(g)]
        by_id = {str(g.get("guest_id") or ""): g for g in active_guests if g.get("guest_id")}
        by_name: dict[str, list[dict[str, Any]]] = {}
        for g in active_guests:
            nk = re.sub(r"\s+", "", str(g.get("name") or "")).lower()
            if nk:
                by_name.setdefault(nk, []).append(g)

        results: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for idx, raw_it in enumerate(items):
            if hasattr(raw_it, "model_dump"):
                it = raw_it.model_dump(exclude_unset=True)
            elif isinstance(raw_it, dict):
                it = raw_it
            else:
                errors.append({"index": idx, "error": "条目格式无效"})
                continue
            raw_ids = [str(x).strip() for x in (it.get("guest_ids") or []) if str(x).strip()]
            if it.get("guest_id"):
                gid_s = str(it.get("guest_id")).strip()
                if gid_s and gid_s not in raw_ids:
                    raw_ids.insert(0, gid_s)
            raw_names = [str(x).strip() for x in (it.get("guest_names") or []) if str(x).strip()]
            if it.get("guest_name"):
                gn_s = str(it.get("guest_name")).strip()
                if gn_s and gn_s not in raw_names:
                    raw_names.insert(0, gn_s)

            resolved_ids: list[str] = []
            resolved_names: list[str] = []
            item_err = ""
            for gid_i in raw_ids:
                if gid_i in by_id:
                    resolved_ids.append(gid_i)
                    resolved_names.append(str(by_id[gid_i].get("name") or gid_i))
                else:
                    item_err = f"未找到 guest_id={gid_i}"
                    break
            if not item_err:
                for nm in raw_names:
                    nk = re.sub(r"\s+", "", nm).lower()
                    hits = by_name.get(nk) or []
                    if not hits:
                        item_err = f"总表中未找到人员「{nm}」"
                        break
                    if len(hits) > 1:
                        depts = " / ".join(f"{h.get('name')}({h.get('dept') or '无部门'}, id={h.get('guest_id')})" for h in hits)
                        item_err = f"存在重名人员「{nm}」：{depts}，请传 guest_ids 精确指定"
                        break
                    gid_h = str(hits[0].get("guest_id") or "")
                    if gid_h not in resolved_ids:
                        resolved_ids.append(gid_h)
                        resolved_names.append(str(hits[0].get("name") or nm))
            if item_err or not resolved_ids:
                errors.append({"index": idx, "names": raw_names, "error": item_err or "未提供有效人员"})
                continue

            mode = it.get("mode")
            unbind = bool(it.get("unbind"))
            if mode is None and not unbind and len(resolved_ids) >= 2:
                mode = "paired"
            payload: dict[str, Any] = {"guest_ids": resolved_ids}
            if mode is not None:
                payload["mode"] = str(mode).strip()
            if unbind:
                payload["unbind"] = True
            if "room_type_pref" in it and it.get("room_type_pref") is not None:
                payload["room_type_pref"] = str(it.get("room_type_pref") or "").strip()

            try:
                r_act = deps.storage.logistics_room_action(pid, "set_room_pref", payload)
                item_warns = [str(w) for w in (r_act.get("warnings") or []) if str(w).strip()]
                entry: dict[str, Any] = {
                    "names": resolved_names,
                    "guest_ids": resolved_ids,
                    "mode": r_act.get("mode") or mode or "keep",
                    "room_type_pref": r_act.get("room_type_pref") if "room_type_pref" in r_act else payload.get("room_type_pref"),
                    "room_group_id": r_act.get("room_group_id") or "",
                }
                if item_warns:
                    entry["warnings"] = item_warns
                results.append(entry)
            except Exception as exc:
                errors.append({"index": idx, "names": resolved_names, "error": str(exc)})

        if results:
            deps.tool_events.append({
                "kind": "room_pref_updated",
                "tool": "set_guest_room_preferences",
                "status": "done",
                "updated_count": len(results),
            })
        all_warnings = [w for r in results for w in (r.get("warnings") or [])]
        ret_obj: dict[str, Any] = {
            "ok": len(errors) == 0,
            "updated_count": len(results),
            "results": results,
            "errors": errors,
        }
        if all_warnings:
            ret_obj["warnings"] = all_warnings
        return ret_obj

    @agent.tool(prepare=_prep_rooms_assign_tool)
    def plan_room_number_sync(
        ctx: RunContext[WorkdeskAgentDeps],
        items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """【修改真实房号 / 按真实房号落位首选】根据住客当前房态自动判定原地改房号、迁入已有房间、落位已有房或新建真实房号并落位，生成「原房号 -> 现房号 / 在住人员」映射预览待管理员点击「确认执行」原子落库（支持一键回滚）。
        - items 每条支持字段：
          - `guest_name` / `guest_id`（按人匹配）或 `from_room_no` / `room_id`（按房原地改号）
          - `target_room_no`（必填，真实房号如 "1516"）
          - `hotel_name` / `hotel_id`（可选，未分店人员在多酒店歧义时指定）
          - `room_type`（可选，如 "标间"/"大床"/"套房"，用于同号异型消歧或建房）
          - `dept`（可选，重名消歧）
          - `extra_bed`（可选 bool，是否加床 +1）
          - `stay_id` / `scope`（多段入住澄清后可指定具体 `stay_id` 仅迁该段，或 `scope="all"` 合并全期迁移）
          - `create_if_missing`（跨酒店/跨房型目标房号不存在，经用户确认新建后传 `True`）
        - 护栏：若返回 `need_clarify`（重名带部门/未分店需选酒店）、`ambiguous`（同酒店同房号不同房型）或 `conflicts`（撞号/破坏单住或同住/大床未绑同住），请先向用户清晰呈现并确认，严禁猜改。
        """
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, "")
        if err:
            return {"error": err}
        if not deps.is_admin and deps.ai_access != "propose":
            return {"error": "AI 仅可只读查询，无法提交房号同步计划"}
        caps = set(capabilities(deps.account, is_admin=deps.is_admin)["actions"])
        if "rooms.assign" not in caps:
            return {"error": "当前账号缺少住宿分配权限（rooms.assign），请改用 propose_change_request 发送协同建议。"}
        try:
            _ensure_active(deps)
            p = BusinessService(deps.storage).prepare(
                pid,
                "room_number_sync",
                {"items": items},
                account=deps.account,
                is_admin=deps.is_admin,
                notification_mode="notify",
                origin="agent",
            )
            pm = p.get("preview_meta") or {}
            ops = pm.get("mapping_rows") or p.get("diffs") or []
            if ops:
                deps.tool_events.append({
                    "kind": "business_plan",
                    "plan_id": p["id"],
                    "status": p["status"],
                })
            out = _compact_business_plan_for_llm(p)
            out["mapping_rows"] = pm.get("mapping_rows") or []
            out["need_clarify"] = pm.get("need_clarify") or []
            out["ambiguous"] = pm.get("ambiguous") or []
            out["conflicts"] = pm.get("conflicts") or []
            out["unresolved"] = pm.get("unresolved") or []
            out["has_executable_plan"] = bool(ops)
            return out
        except PermissionError as exc:
            return {"error": str(exc)}
        except (ValueError, TypeError) as exc:
            return {"error": str(exc)}

