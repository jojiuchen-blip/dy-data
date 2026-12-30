# 账号激活指南提醒

> **版本**：v1，2026-09-29；需求权威：Linear DYDATA-101。

## 使用指南
先读看板和当前子计划，保留其他任务修改。
### PRD 加载约束
主 PRD 仅作产品背景，增量以用户确认及 DYDATA-101 为准。
### 读前门禁
用户已确认弹窗开发及导出后的资格提示；不改变资格逻辑。
### 完成前验证门禁
前端规范、行为测试、构建、手机/桌面截图及指南 PDF 检查。
## 环境依赖声明
| 依赖项 | 版本要求 | 检测命令 |
|---|---|---|
| Node.js | >=18 | `node -v` |
| Python | >=3.12 | `python --version` |
## 差距基线
指南链接位于表单底部，导出步骤缺少资格检查提示。
## 分工与边界
Codex 实现与验证，用户业务验收；不改 API 或认证规则。
## 执行阶段
| Task | 子开发计划 | 状态 |
|---|---|---|
| T0.1 | [提醒与指南](sub-delivery-plan-activation-guide-reminder-T0.1-guide.md) | 已完成 2026-09-29 |
| T0.2 | [公开资源访问](sub-delivery-plan-activation-guide-reminder-T0.2-static.md) | 进行中 |
## 任务看板
[看板](task-kanban-activation-guide-reminder.md)。T0.1 已发布于 4662d6b2。当前任务 T0.2 跟踪 DYDATA-160 的公开静态资源访问修复。
## 发布闸门
独立于正在发布的 DYDATA-100；测试、用户验收及发布授权后再发布本增量。
## 风险与应对
用户点击才打开新标签页；提醒可跳过；导出历史与API证据可能不同，不把单条Excel作为最终判定。
## AI 执行示例
检查模式切换，复用 Dialog，测试关闭、重新进入及公开指南。
## PRD → 任务反向索引
`mainprd-dy-data.md` 产品背景与 DYDATA-101 → T0.1。
DYDATA-160 → T0.2。
