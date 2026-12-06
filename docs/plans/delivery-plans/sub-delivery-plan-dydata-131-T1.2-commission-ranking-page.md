# T1.2 月榜页面与旧链接

### T1.2 月榜页面与旧链接

**PRD 双链·读**
- `docs/prd/mainprd-dy-data.md`
- `docs/prd/subprd/01-subprd-store-ranking.md`
- `docs/api/dashboard-publications.md`

**核心逻辑**
复用现有月榜页面和规范组件，绑定 T1.1 响应。只显示分佣销售基数、分佣核销基数和当期推广服务费。保留门店明细跳转和切月。旧累计链接映射到对应的单月排序。部分结果与来源未齐分别提示。

**核心文件**
- `apps/web/src/pages/StoreRankingPage.tsx`
- `apps/web/src/api/client.ts`
- `apps/web/src/types/dashboard.ts`
- `docs/design-system/AI-UI-PLAYBOOK.md`

**完成标准**
三张金额卡与同版排行一致。正常、有部分结果、缺数、无权限和旧链接都能验证。维持原样式、表头、冻结和分页。页面只发所选月请求。

**Verification Method**
TypeScript／Vite 构建，设计系统治理测试，必要页面路由与抽样显示。

**Evidence**
[DYDATA-131](https://linear.app/keith-lim/issue/DYDATA-131) 与仓库发布记录。

**Failure Handling**
保留上一完整发布及对应账期、权限和真实原因。禁止将未知金额显示为正式零。

**完成收尾：状态同步**
把实际构建、验证、部署与业务差异回填工单。

**Owner**：本对话执行。

**前置**：T1.1 响应合同。

**状态**：待验收
