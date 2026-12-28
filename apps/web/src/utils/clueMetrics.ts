import type { ClueProductScope } from "../types/dashboard";

export const CLUE_PRODUCT_SCOPE_OPTIONS: Array<{ value: ClueProductScope; label: string }> = [
  { value: "all", label: "全部商品" },
  { value: "jingcheng", label: "精诚养车" },
  { value: "byd", label: "比亚迪本品" },
];

export const FOLLOW_24H_DESCRIPTION = "门店从本轮分配起算，管理层从线索首次正式分配起算，转派不重新计时。固定24小时内有有效提交的样本数 ÷ 跟进样本数。门店按轮次，管理层在本辖区按订单去重。接收24小时内全额退款或订单失效且结束前无有效提交的任务剔除。提前核销仍保留分母，核销本身不算跟进。";
export const FOLLOW_ANY_DESCRIPTION = "有过有效提交的样本数 ÷ 跟进样本数，与24小时跟进率共用分母。门店按轮次，管理层在本辖区按订单去重。超过24小时的有效提交只计入累计。含符合条件的核销同步前提交。核销本身不算跟进。";
export const VERIFICATION_RATE_DESCRIPTION = "归属本店的有效核销数 ÷ 实际接收数。门店按轮次，管理层在本辖区按订单去重。按核销实际发生时间匹配承接店，跨店核销不回补前轮。整条线索关单后在原承接店核销可补计其原轮次，每单最多计一次。";
export const ORDER_VERIFICATION_DESCRIPTION = "按下单日期和订单归属人所属门店统计。售出且已有效核销的订单数 ÷ 售出订单总数。含未生成线索的订单，允许跨店、跨期核销，结果截至数据更新时间。";
export const SELF_STORE_VERIFICATION_DESCRIPTION = "这里只显示抖音渠道的核销量，供经营参考。二期打榜合并计算抖音、小程序、线下直接开单等渠道的核销量，本项不单独考核。按实际核销门店统计订单数，包含未生成或未分配线索的订单。同店同订单全期只计一次，归入该店首次有效核销的北京时间日期。";

export function normalizeClueProductScope(value: string | null): ClueProductScope {
  return value === "jingcheng" || value === "byd" ? value : "all";
}
