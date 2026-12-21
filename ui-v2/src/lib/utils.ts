import { clsx, type ClassValue } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

export const TOOL_LABELS: Record<string, string> = {
  get_project_overview: '项目态势总览',
  search_guests: '汇总表名单检索',
  search_reference_tables: '项目参考表检索',
  read_chat_attachment: '读取对话附件',
  reconcile_table_with_master: '外部表对账快照',
  apply_reconcile_job: '快照批量落库',
  batch_upsert_master_guests: '批量写入总表',
  remove_master_guest_tool: '归档删除总表人员',
  get_module_summary: '板块明细查询',
  search_project_rules: '项目规则检索',
  get_accommodation_context: '住宿库存核查',
  set_guest_room_preferences: '设置住宿偏好',
  lookup_transport_schedule: '航班/车次时刻查询',
  search_transport_routes: '航线/车次检索',
  web_search: '联网搜索',
  run_data_script: '沙箱数据分析/制表',
  generate_chat_file: '生成下载文件',
  propose_change_request: '发起协同变更申请',
  record_field_report: '登记现场异动',
};

export function getToolLabel(toolName: string): string {
  return TOOL_LABELS[toolName] || toolName;
}

function parseDateValue(val?: string | number | null): Date | null {
  if (val === null || val === undefined || val === '') return null;
  if (typeof val === 'number' && Number.isFinite(val)) {
    const ms = val > 0 && val < 1e12 ? val * 1000 : val;
    const d = new Date(ms);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  const s = String(val).trim();
  if (!s) return null;
  if (/^\d+(\.\d+)?$/.test(s)) {
    const n = Number(s);
    if (Number.isFinite(n)) {
      const ms = n > 0 && n < 1e12 ? n * 1000 : n;
      const d = new Date(ms);
      return Number.isNaN(d.getTime()) ? null : d;
    }
  }
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatShortTime(iso?: string | number | null): string {
  if (iso === null || iso === undefined || iso === '') return '';
  const d = parseDateValue(iso);
  if (!d) return String(iso).slice(5, 16);
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  const hh = String(d.getHours()).padStart(2, '0');
  const mi = String(d.getMinutes()).padStart(2, '0');
  return `${mm}-${dd} ${hh}:${mi}`;
}

export function formatRelativeDate(iso?: string | number | null): string {
  const d = parseDateValue(iso);
  if (!d) return '';
  const now = new Date();
  const diffMs = now.getTime() - d.getTime();
  const diffMin = Math.floor(diffMs / 60000);
  if (diffMin >= 0 && diffMin < 1) return '刚刚';
  if (diffMin >= 1 && diffMin < 60) return `${diffMin} 分钟前`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr >= 1 && diffHr < 24) return `${diffHr} 小时前`;
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  return `${mm}/${dd}`;
}

export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fallback below
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

export function getEffortLabel(effort?: string): string {
  switch (effort) {
    case 'fast':
      return '极速';
    case 'deep':
      return '深度';
    default:
      return '均衡';
  }
}
