# T0.2 恢复激活指南的公开访问

主计划见[激活指南提醒](main-delivery-plan-activation-guide-reminder.md)。

#### T0.2 公开资源访问

**Requirement ID** DYDATA-160

**PRD 双链·读** `mainprd-dy-data.md` 及 T0.1 免登录阅读指南的要求。

**核心逻辑** 将公开构建产物的权限与部署源文件的权限分开。保持现有弹窗、路由和鉴权。

**核心文件** `apps/web/Dockerfile` 和 Web 镜像回归测试。

**完成标准** 限制性来源权限下，普通 Web 进程仍可读取指南正文、图例、脚本和 PDF。未登录用户可打开指南，关闭后可继续激活。

**Verification Method** 检查镜像权限、匿名响应和手机、桌面端激活流程。

**Evidence** 见 DYDATA-160 与开发日志。

**Failure Handling** 暂停发布并保留原版本，不扩大业务目录或接口的访问范围。

**完成收尾：状态同步** 按代码验证与生产验收结果分别更新。

**Owner** Codex

**前置** T0.1

**状态**：进行中
