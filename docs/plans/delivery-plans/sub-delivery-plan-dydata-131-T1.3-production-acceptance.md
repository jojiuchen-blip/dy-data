# T1.3 十一月上线与对平

### T1.3 十一月上线与对平

**PRD 双链·读**
- `docs/prd/mainprd-dy-data.md`
- `docs/prd/subprd/01-subprd-store-ranking.md`
- `docs/api/dashboard-publications.md`

**核心逻辑**
通过 CI 后执行受控发布。11 月逐券、卡片、门店排行、正式账单和门店确认权限分别读回。记录仍需按业务处理的条目。

**核心文件**
- `.github/workflows/tencent-lighthouse-deploy.yml`
- `docs/runbook.md`
- `docs/verification/`

**完成标准**
五模块完整、目标 SHA 与迁移明确。11 月直播和短视频费用与基数对平，其他渠道排除。选择 10 月或 11 月不串期，门店确认不越权。

**Verification Method**
生产只读凭据及授权页面核验。暂时缺少用户授权会话时明确记录实际验证边界。

**Evidence**
[DYDATA-131](https://linear.app/keith-lim/issue/DYDATA-131) · [生产发布与 11 月核对](../../verification/20261207-dydata-125-131-joint-release.md)。

**Failure Handling**
保留上一完整发布及对应账期、权限和真实原因。禁止将未知金额显示为正式零。

**完成收尾：状态同步**
把实际构建、验证、部署与业务差异回填工单。

**Owner**：本对话执行。

**前置**：T1.1、T1.2。

**状态**：进行中。生产技术核对已通过，待负责人验收。
