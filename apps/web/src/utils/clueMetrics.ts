import type { ClueProductScope } from "../types/dashboard";

export const CLUE_PRODUCT_SCOPE_OPTIONS: Array<{ value: ClueProductScope; label: string }> = [
  { value: "all", label: "全部商品" },
  { value: "jingcheng", label: "精诚养车" },
  { value: "byd", label: "比亚迪本品" },
];

export const FOLLOW_24H_DESCRIPTION = "门店从本轮分配起算，管理层从线索首次正式分配起算，转派不重新计时。固定24小时内有有效提交的样本数 ÷ 跟进样本数。门店按轮次，管理层在本辖区按订单去重。接收24小时内全额退款或订单失效且结束前无有效提交的任务剔除。提前核销仍保留分母，核销本身不算跟进。";
export const FOLLOW_ANY_DESCRIPTION = "有过有效提交的样本数 ÷ 跟进样本数，与24小时跟进率共用分母。门店按轮次，管理层在本辖区按订单去重。超过24小时的有效提交只计入累计。含符合条件的核销同步前提交。核销本身不算跟进。";
export const VERIFICATION_RATE_DESCRIPTION = "门店按接收轮次考核自店核销，整条线索关单后回原承接店可补计。管理层按辖区接收订单去重，在本辖区首次接收后由辖区内任一门店有效核销即计一次。核销后退款仍计，已撤销的核销记录不计。";
export const LINKED_VERIFICATION_DESCRIPTION = "与线索自店核销率使用相同接收样本。只看关联订单截至快照是否有效核销，不限核销门店或辖区。核销后退款仍计，撤核不计。仅供参考。";
export const ORDER_VERIFICATION_DESCRIPTION = "按下单日期和订单归属人所属门店统计。售出且已有效核销的订单数 ÷ 售出订单总数。含未生成线索的订单，允许跨店、跨期核销，结果截至数据更新时间。";
export const SELF_STORE_VERIFICATION_DESCRIPTION = "这里只显示抖音渠道的核销量，供经营参考。二期打榜合并计算抖音、小程序、线下直接开单等渠道的核销量，本项不单独考核。按实际核销门店统计订单数，包含未生成或未分配线索的订单。同店同订单全期只计一次，归入该店首次有效核销的北京时间日期。";

export function normalizeClueProductScope(value: string | null): ClueProductScope {
  return value === "jingcheng" || value === "byd" ? value : "all";
}
