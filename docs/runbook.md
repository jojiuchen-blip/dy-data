# dy-data 生产运行手册

## 虚拟桌面可靠性（DYDATA-95）

browser 启动先以真实 XOpenDisplay 验证显示器就绪，最多等待30秒；未就绪则启动失败。桌面、窗口管理器和WebSocket转发由独立监督器管理，退出后按1/2/4秒最多重试三次，稳定运行60秒重置重试预算。该恢复不会重启 Chromium 或更换 profile、密码。

连续恢复失败写入 `/tmp/browser-runtime.failed` 并保持不健康，避免无限快速重启。检查 `/tmp/x11vnc.log`、`/tmp/fluxbox.log`、`/tmp/websockify.log` 及容器监督器日志；经定位并排除活动导出后再受控重建容器。容器健康检查验证 CDP JSON、VNC RFB握手及WebSocket转发RFB；单纯端口监听不等于桌面可连接。

桌面连接与抖音登录态分别验收：VNC恢复不代表抖音已登录，采集仍需成功批次和源记录落库证据。桌面故障演练必须在无生产profile、无生产网络的隔离容器中进行。

本文档面向 Linux Docker Compose 部署，覆盖 PostgreSQL、FastAPI、worker、React 静态构建、受最高管理员保护的 noVNC Chromium 采集容器、反向代理、迁移和数据刷新任务。业务范围包括经营结算、线索运营和后台管理，产品定义以 `docs/项目产品介绍书.md` 为准。

## 1. 配置原则

- 生产配置只允许来自环境变量、Docker secret 或服务器上的未跟踪配置文件。
- 不提交真实业务数据、抖音账号、cookie、密钥、本地路径或导出文件。
- `config.local.json`、采集输出、浏览器 profile 和下载目录必须保持未跟踪状态。
- 开票、红冲、作废和厂家审核均在系统外完成；生产系统只登记发票事实、导入已完成的结果、计算结转投影并保留查询、导出和审计记录，不接 OCR 或外部验真。

## 2. 本地开发

复制示例配置后填入本机配置：

```powershell
Copy-Item config.example.json config.local.json
```

也可以用环境变量覆盖配置：

```powershell
$env:DOUYIN_APP_ID = "CHANGE_ME_APP_ID"
$env:DOUYIN_APP_SECRET = "CHANGE_ME_APP_SECRET"
$env:DOUYIN_ACCOUNT_ID = "CHANGE_ME_ACCOUNT_ID"
$env:DY_DATA_CONFIG = ".\config.local.json"
```

安装 Python 依赖：

```powershell
python -m pip install -r requirements.txt
```

PowerShell entrypoints read Python in this order:

1. `DY_DATA_PYTHON_EXE`
2. `paths.python_exe` in `DY_DATA_CONFIG`, `config.local.json`, or `config.json`
3. `.venv\Scripts\python.exe`
4. `python` on `PATH`

Python scripts under `scripts/` add the repository root before importing `src.dy_data`, so isolated embedded Python runtimes do not fail with `ModuleNotFoundError: No module named 'src'`.

## 3. 生产部署

部署文件位于 `deploy/`。

1. 复制环境变量模板，并在服务器上替换所有 `CHANGE_ME_*`：

```bash
cp deploy/.env.example deploy/.env
```

2. 校验 Compose 插值，并确认输出不包含任何 `CHANGE_ME_*` 占位符：

```bash
docker compose --env-file deploy/.env -f deploy/compose.yaml config
```

3. 标准发布使用受控脚本并传入已经通过 CI 的目标提交：

```bash
APP_DIR=/opt/dy-dashboard/repo \
ENV_FILE=/opt/dy-dashboard/env/production.env \
bash deploy/tencent/deploy.sh <verified-commit-sha>
```

脚本会在构建前展开并校验 Compose 配置，发现 `CHANGE_ME_*` 立即终止；启动 PostgreSQL 后、执行 migration 前使用 `pg_dump --format=custom` 生成非空备份，默认写入 `/opt/dy-dashboard/logs/backups/pre-migrate-<UTC时间>.dump` 并设置为 `0600`。随后执行 `alembic upgrade head`、启动运行服务并校验首页、未登录鉴权和 CLI 登录入口。任何步骤失败都会退出非零并输出受限尾部日志。

部署在切换 API 前逐一预热五个发布模块，默认每个模块 600 秒。可用 `PUBLICATION_WARM_TIMEOUT_SECONDS` 指定 30 至 900 秒的单步预算，预热和发布进程的就绪检查使用同一配置。预热遇到源写入或共享锁短时占用时，每隔约 5 秒通过原有门禁重试。其他构建错误或超时会停止切换。腾讯云部署作业总预算为 90 分钟。

Compose 的 `migrate` 服务执行 `alembic upgrade head`，API 和 worker 会等迁移成功后启动。排障时可以单独运行：

```bash
docker compose --env-file deploy/.env -f deploy/compose.yaml run --rm migrate
```

发布后必须保存目标提交、CI/部署日志、备份文件路径和 smoke 结果。若 migration 或 smoke 失败，不得删除历史迁移或直接修改生产数据掩盖问题：先停止新流量/worker，保留故障日志，使用最近一次验证通过的提交前滚修复；确需数据库恢复时，在确认会丢弃故障发布后的写入后，使用本次 `pre-migrate-*.dump` 在隔离环境验证恢复，再按事故流程执行生产恢复。应用层可回退到上一个已验证提交，但只有 migration 明确支持 downgrade 且已评估数据影响时才允许数据库降级。

只有 `proxy` 服务发布宿主机端口。`postgres`、`api`、`worker`、`web`、noVNC 和 Chromium CDP 只暴露在 Docker 网络中。公网部署时，在 proxy 或上游负载均衡终止 TLS，并确保容器原始端口不对宿主机开放。

## 4. 最高管理员登录

生产必须配置：

- `DY_SUPER_ADMIN_USERNAME`
- `DY_SUPER_ADMIN_PASSWORD_HASH`
- `DY_SESSION_SECRET`

`DY_SUPER_ADMIN_USERNAME` 是系统最高管理员账号名，不再提供默认账号。`DY_SUPER_ADMIN_PASSWORD_HASH` 支持 PBKDF2 或 bcrypt。开发测试可以启用 `DY_API_TEST_MODE=true` 并显式配置 `DY_TEST_ADMIN_PASSWORD`，生产不得启用测试模式。

业务页面和明细导出都要求登录；后台管理类接口和 `/browser/` noVNC 入口只允许最高管理员访问，避免把数据采集行为暴露给普通门店账号。

## 5. 数据任务

后端 worker 负责：

- 从 `2026-01-01 00:00:00 Asia/Shanghai` 起补数。
- 每日按重叠窗口刷新订单、券、核销、职人/抖音号、POI 和 SKU 规则。
- 物化一行一券的 `settlement_order_details`。
- 刷新门店销售排名和门店月度分账汇总。
- 将未匹配销售归属、POI、SKU、异常退款/撤销核销等问题写入 `data_quality_issues`。
- 将每次任务状态写入 `job_runs`。

采集是后端服务行为，不在前端看板展示触发按钮。生产默认 worker 命令是：

```bash
python -m apps.worker.scheduler
```

默认 `WORKER_MODE=collect_and_settle`，每次运行会按 `DOUYIN_COLLECT_OVERLAP_DAYS` 重叠窗口拉取抖音开放平台数据，写入 raw/dimension 表，再刷新结算明细和汇总表。应急排障时可以临时设置 `WORKER_MODE=settlement_only`，只基于数据库现有 raw 数据重算看板。

首次全量回填可以单独运行一次：

```bash
docker compose --env-file deploy/.env -f deploy/compose.yaml run --rm worker \
  python -m apps.worker.collect_once --start 2026-01-01 --end 2026-06-12 --skip-browser-export
```

日常重叠窗口刷新可以使用：

```bash
docker compose --env-file deploy/.env -f deploy/compose.yaml run --rm worker \
  python -m apps.worker.collect_once --overlap-days 7 --skip-browser-export
```

生产至少需要配置以下采集变量：

- `DOUYIN_APP_ID`
- `DOUYIN_APP_SECRET`
- `DOUYIN_ACCOUNT_ID`
- `WORKER_MODE`
- `DOUYIN_COLLECT_START`
- `DOUYIN_COLLECT_OVERLAP_DAYS`
- `DOUYIN_VERIFY_CHUNK_DAYS`
- `BROWSER_CDP_URL`
- `BROWSER_EXPORT_COMMAND`
- `BACKEND_AWEME_EXPORT_URL`

检查任务状态：

```bash
docker compose --env-file deploy/.env -f deploy/compose.yaml exec postgres \
  psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -c "select job_id, job_name, status, started_at, finished_at, success_count, failed_count, error_message from job_runs order by started_at desc limit 20;"
```

采集完成后，使用有权限的测试账号访问销售、排名、结算、订单明细和线索页面，确认 API 数据可读、筛选口径一致且汇总可下钻到明细。所有业务页面和导出都要求登录；任务状态、管理接口、采集入口和 `/browser/` 还需满足对应管理员权限。

轮换抖音开放平台凭据时，只更新服务器环境变量或未跟踪 `.env`，然后重启 worker/API 容器；不要改前端代码，不要把新凭据写入仓库。轮换 noVNC/抖音后台登录态时，通过受保护 `/browser/` 入口重新登录，浏览器 profile 保存在 Docker volume 中。

绑定采集检测到抖音登录页时，任务失败原因记录为 `douyin_backend_login_required`。后台“数据同步”的任务列表和最近失败提示显示“抖音后台登录已失效，请在受保护的浏览器中重新登录后重试”。管理员应进入受保护浏览器，完成抖音后台登录，再重试绑定同步并确认任务成功和数据更新时间；无需清空浏览器资料或重新配置开放平台密钥。该提示只用于明确检测到的登录失效，不把普通超时、接口地址未发现或 HTTP 错误统一归为登录问题。历史模糊错误不自动改写。

后台账号绑定每半小时由 worker 调度。确需单次恢复账号名单时，先核对原任务的阶段、租约、上游冷却和采集标记。在持有共享 heavy 领取锁的维护会话中，重新确认没有在途写入、worker 的资源心跳允许日常采集，再限时运行以下适配器。适配器自身只持有浏览器采集标记。为单次恢复使用新的审计编号，复用原任务编号会覆盖其运行记录。

```bash
python scripts/exports/auto_export_backend_aweme_chromium.py \
  --job-name backend_aweme_chromium_export \
  --cdp-url "$BROWSER_CDP_URL" \
  --download-dir "$BROWSER_EXPORT_DOWNLOAD_DIR" \
  --artifact-dir "$BROWSER_EXPORT_ARTIFACT_DIR" \
  --command 'python -m apps.worker.browser_exports.backend_aweme'
```

适配器会写入 `running` 状态，校验 Chromium CDP 可达，执行具体采集命令；失败时记录 `failed`，成功后清理单次临时下载目录。具体采集命令会收到 `JOB_RUN_ID`、`BROWSER_CDP_URL`、`BROWSER_EXPORT_RUN_DIR`、`BROWSER_EXPORT_DOWNLOAD_DIR` 和 `BROWSER_EXPORT_ARTIFACT_DIR`。

核对本批次 `fetched`、失败数，以及 `raw_aweme_bindings` 按 `source_run_id` 回读的行数和更新时间。`upserted` 包含账号、门店等多张表的写入。定时同步是否恢复，另以原任务的重试结果及后续半小时任务的提交记录判定。

### 5.1 线索分配 M1 数据基础

`alembic upgrade head` 会创建线索主池、状态事件、评分快照运行批次和门店评分快照表，并扩展原始线索与门店主数据。M1 保留既有 `clue_center_orders` / `clue_assignment_rounds` 作为旧投影；新主池不会把抖音 `follow_life_account_id/name` 当作我方实际分配结果。

业务提供的适用门店坐标文件只能作为一次性导入输入，不能提交到仓库或在 worker 运行时直接读取。先在受控数据库执行 dry run：

```bash
python scripts/import_store_locations.py \
  --input /secure/input/store-locations.xlsx \
  --dry-run
```

核对未映射 POI、无效坐标和关闭门店后，再显式开启有效门店的分配参与资格：

```bash
python scripts/import_store_locations.py \
  --input /secure/input/store-locations.xlsx \
  --enable-participation
```

坐标文件中的“门店ID”按 POI 处理，必须先通过 `dim_store_poi_mappings` 映射到内部 `dim_stores.store_id`；脚本不会直接用它创建内部门店。文件可选提供“门店所在省份”；若省份缺失，worker 只会在同一 `follow_poi_id` 的原始 `auto_province_name/auto_city_name` 证据唯一且城市一致时补齐。省、市、规范城市键或坐标不完整的门店不会成为候选门店。

缺失 `follow_poi_id`、映射失败或锚点的省市/坐标不完整时，线索会在主池记录原因并进入总部池；不会回退到 `intention_poi_id`。锚点有效但尚未由 M2 策略分配的线索不会伪装成总部或门店任务：`pool_location` 为空，`allocation_state=pending_allocation`。`pool_location` 只保存 `store_follow_up_pool`、`headquarters_pool`、`closed` 三种业务池语义。

每次完成 `collect_and_settle` 后，worker 会刷新全量线索主池；上海时区 `03:00` 后首次成功任务会尝试生成当日门店评分快照。评分只读取 `execution_mode=formal` 的成熟轮次，旧抖音分配轮次默认标记为 `legacy`，不污染正式评分。手动导入或评分刷新前后应检查 `data_quality_issues` 与 `job_runs`，不要从日志、导出或截图中传播完整联系方式。

需要在受控环境手动重算时，可生成一个新的不可变评分批次；此命令不输出数据库连接串或联系方式：

```bash
python scripts/refresh_store_scores.py --lookback-days 30 --min-samples 20 --dry-run
```

最高管理员还可调用以下 API 查看不含联系方式的主池/评分数据，或手动创建新的不可变评分批次：

- `GET /api/v1/admin/clue-allocation/master-leads`
- `GET /api/v1/admin/clue-allocation/store-scores`
- `POST /api/v1/admin/clue-allocation/store-scores/refresh`

## 6. 来客登录、应急入口与监控

使用环境配置的最高管理员登录看板，在[数据同步管理](https://dy-business-engine.com/admin/sync)的「组件机房」点击「登录抖音来客」。只在来客页面按提示扫码，关闭弹窗即断开。授权限同源的当前网页会话，票据 30 秒内单次使用，连接最长 5 分钟。退出看板、会话过期或正式导出占用浏览器时会断开。普通全店管理员和门店账号没有桌面权限。

应急入口 `/browser/` 和 `/websockify` 由外层网关独立验证。桌面仍需原 VNC 口令。不得将凭据写入前端、URL、告警、代码或日志。保留采集用 Chromium 的配置卷、下载卷和活动标记卷，禁止将其复制进仓库或通过静态服务公开。

### 发布与防回退

- 默认 `DY_DESKTOP_ACCESS=0`。在已授权的单进程 API、HTTPS 同源看板且 `DY_SESSION_COOKIE_SECURE=true` 的环境中，使用生产环境文件持久设置 `DY_DESKTOP_ACCESS=1`。主 Compose 同时配置 API 和浏览器。独立卷只由浏览器写入、API 只读挂载，不发布新端口。
- 以渲染后的 Compose 配置验证开关、HTTPS、专卷读写和挂载范围。替换服务前确认空闲、导出未占用且桌面连接已断开。发布须保留 Worker 登录检查、发布进程的日批查询以及 Ops Agent 浏览器时间解析。部署脚本在写入成功回执前核对依赖、私有套接字，并沿当前首页实际加载的脚本验证同步页与 noVNC，匿名申请和 WebSocket 升级分别应返回 401、403。
- 在生产主机用 `python3 scripts/ops/verify_laike_access.py --url http://127.0.0.1:8080` 单独复核门户。此检查不使用登录凭据，不申请有效桌面票据。仅当业务域名和代理口径与生产一致时启用下方通知。若前端仍无按钮，先看接口返回的 `can_open_desktop`，再查网页身份、配置开关、版本及实际静态入口。
- 紧急停用时将环境文件开关改为 0，按同一变更范围重建 API 和浏览器，停掉监控服务的桌面专项检查。保留应急网关和 VNC 认证。如需整组退回，使用发布前保存的镜像、环境、代理和监控配置，先核对没有后续发布、导出或用户连接。无需数据库回退。

### 业务健康检查与可选的群通知

在生产 Compose 主机以可读取备份目录并能运行 Docker 的运维身份执行 `python3 scripts/ops/health_watch.py`。默认仅检查，输出中的 `true` 表示风险。程序将只读探测代码通过标准输入交给看板发布服务，要求该镜像已包含 `priority_day_states`。它不会创建任务、续租、重启服务或接触业务密码。备份检查只看非空文件和时效，恢复能力仍须独立验证。退出码 0 表示本轮没有检测到风险，1 表示发现异常，2 表示执行或投递失败。本机离线时需外部存活探针。

采集心跳只读取运行中 `dy-dashboard-worker-1` 的主机名所对应的 PID 1 资源监视器，排除一次性维护容器和任务子进程。该部署使用默认容器主机名、调度器作为 PID 1 且资源保护已开启。重启后资源保护要先连续观察，默认先观察 180 秒，再观察 600 秒，期间可能显示 `draining`。此时先跟踪资源状态和心跳时间，避免重复重启。若修改容器名、启动器或监视器策略，需同步调整探针并验证。

调度器重启后默认经历 3 分钟资源观察及 10 分钟稳定期。仅当启动不足 15 分钟、心跳新鲜、资源采样明确处于正常恢复等待时，`worker=null` 表示暂不改变原告警。过期、采样缺失、再次承压或超时仍按异常处理。

名册分三项检查。`roster` 观察最近两小时的采集任务。`daily_roster` 检查每日成功且完整的身份观测是否关联非空快照。`month_roster` 检查上月冻结版本、观测、快照及策略是否对应。按北京时间零点后预留两小时，期间按上一天检查。完整内容摘要由结算逻辑验证，探针只读元数据。近 35 天内失败的日批都会告警，前天或更早的日期缺失、等待恢复、恢复未结束也保留告警。昨天尚在等待时不提前报警。

通知默认关闭。确认开发群机器人后，将完整 Webhook 存在主机专用、仅运维账号可读的环境文件内，键名 `DYDATA_WECOM_WEBHOOK`。不得放入仓库、共享 Compose 环境或命令参数。以主机定时服务注入变量，使用权限 0700 的私有状态目录，运行 `python3 scripts/ops/health_watch.py --notify --state /var/lib/dydata-health/state.json`。建议每 5 分钟一次，定时服务把 0 和 1 视为正常执行。只接受企业微信官方 HTTPS 群机器人地址，禁止跳转。首次异常、持续 6 小时和恢复时合并发一条。接口确认成功才写状态，探测失败保留未知项。下次执行会重试未确认的事件。

#### 主动检查采集浏览器的来客登录

加上 `--check-login` 后，主机通过 `dy-dashboard-worker-1` 在采集浏览器的原会话内打开临时后台页。需要配套发布 [检查模块](../apps/worker/browser_exports/login_probe.py) 和导出选页逻辑。若浏览器把隐藏目标识别为 `other`，检测先关闭自建的空白目标，再创建普通后台标签页。该页可能短暂出现在标签栏，管理员应在自己的页面扫码。检查结束只关闭本轮目标。页面会正常加载管理页及绑定列表，不点击导出，不复制登录态，不写业务库。已打开的本机网页、远程桌面连接和浏览器心跳均不能证明采集端已登录。

先运行 `python3 scripts/ops/health_watch.py --check-login` 查看脱敏结果。两个字段分别表示登录风险和检测本身的风险。

| `laike_login` | `laike_probe` | 处置 |
| --- | --- | --- |
| `true` | `false` | P1。确认登录页或持续出现登录失效提示。最高管理员从「数据同步管理 → 组件机房 → 登录抖音来客」扫码，按提示选择商家。应急时使用 `/browser/`。 |
| `false` | `false` | 管理页已加载有效的绑定列表且导出控件可见。核对下一轮正式采集与每日名册，不能据此认定名册已补齐。 |
| `null` | `true` | P2。检查浏览器连接、网络、安全验证、页面变更和 Worker 版本。保留既有掉线告警。 |
| `null` | `null` | 正式导出或另一次检测占用，本轮跳过。连续跳过需核实任务和活动标记，不手工删除标记。 |

[systemd 服务](../deploy/tencent/dydata-health.service)和[定时器](../deploy/tencent/dydata-health.timer)仅为可选配置，常规部署不会启用。确认主机路径、Docker 权限、同名定时任务及发布范围后，将二者按 0644 安装到 `/etc/systemd/system/`，执行 `systemctl daemon-reload` 和 `systemctl enable --now dydata-health.timer`。每 5 分钟检查一次。通过 `journalctl -u dydata-health.service` 查看结果，默认不发消息。停用时执行 `systemctl disable --now dydata-health.timer`，保留通知状态文件。

获准启用群通知后，为该服务设置下列 systemd 覆盖项。环境文件权限为 0600。覆盖项对所有健康项生效，沿用原有去重和投递确认机制，避免另起一套重复通知。

```ini
[Service]
EnvironmentFile=/opt/dy-dashboard/env/health-watch.env
# 仅在已启用私有桌面的主机上添加以下两行
Environment=DY_DESKTOP_ACCESS=1
TimeoutStartSec=155
ExecStart=
ExecStart=/usr/bin/python3 scripts/ops/health_watch.py --check-login --notify --state /var/lib/dydata-health/state.json
```

12 月 14 日生产已启用上述全部健康通知。检查当前脚本位置用 `systemctl show dydata-health.service -p WorkingDirectory`，检查下一轮时间用 `systemctl list-timers dydata-health.timer`。正式通知状态只有企业微信响应成功后才会更新。检测异常期间保留掉线告警。检测能力恢复但页面仍需登录时，会提示“仍需重新登录”。

主机独立发布目录内必须配对保留 `scripts/ops/health_watch.py` 与 `apps/worker/browser_exports/login_probe.py`。主机将探针源码通过标准输入送入业务 Worker，Worker 保留浏览器连接配置、共享活动标记和导出选页保护。不要只拷贝主机脚本或在旧 Worker 上跳过配套校验。管理页最长观察 20 秒。若首次返回未知且耗时在 10 至 16 秒之间，剩余预算允许再检查一次。用尽完整观察窗口、导出占用、容器故障时不会本轮重复导航。

下次整包发布先确认新 Worker 保留后台页兼容及选页保护。若切回仓库路径，先核对脚本和镜像版本，再更新工作目录覆盖项。仅停发消息时撤下通知覆盖项并执行 `systemctl daemon-reload`，保留计时器、私有配置和去重状态。若要回退到缺少选页保护的 Worker，先停用定时器并等正在运行的检查退出，详见[来客登录发布边界](devlog/20261225_laike_desktop_restore.md)。

启用登录检查且在监控服务设置 `DY_DESKTOP_ACCESS=1` 后，每轮同时检查 API 私有通道和线上入口。主机目录需同版保留 `scripts/ops/verify_laike_access.py`。可用 `DY_DESKTOP_HEALTH_URL` 覆盖默认回环地址。告警中 `desktop` 表示登录入口异常，`laike_probe` 表示当前无法判断登录态，只有 `laike_login=true` 表示确认需要登录。若入口也异常，通知引导至应急入口。发版验收使用不带 `--notify` 的命令，保留正常定时器的去重状态。

## 7. v2 / 诊断脚本

旧退款导出脚本和发票/财务确认流程不属于 v1 上线门禁。只有在产品明确需要 v2 售后明细或财务确认时，才重新评估退款接口、发票字段、OCR 和正式应收确认规则。

诊断脚本可以在本地人工执行，但输出文件必须保持未跟踪，不得提交真实 CSV/JSON。

## 8. 受限 Ops Agent 与 8GB 资源护栏

候选增量（DYDATA-104，尚待部署）：Ops Agent 对唯一 browser 的 Compose label lookup 后增加固定只读 inspect，并核对ID/labels及真实启动和近期同次健康检查。空闲最多每30秒观察一次；只记录 `observer=ops_agent/source=docker_inspect` 的真实组件心跳，未知CPU/RSS/队列/活动不补零。browser不增加DB凭据或socket，Docker写动作仍只有原固定重启。固定内部子进程统一限制观察、连接及提交的墙钟时间，超时终止并回收；所有实例的导出活动仍保护，不被新观察掩盖。只有新启动且真实healthy的browser可确认恢复；原失败审计不覆盖。详见[观察验证](verification/dydata-104-oct31-browser-observation.md)。

Ops Agent 是独立的、无 HTTP 端口的运维进程。它只接受数据库中已确认的两类固定命令：`restart(worker)` 和 `restart(browser)`；不提供 shell、exec、stop、remove、scale、镜像或任意参数入口。Docker socket 只挂载到 Ops Agent，API 服务不挂载 Docker socket。目标容器必须通过当前 Compose project/service label 唯一匹配；零个或多个匹配均 fail closed。

命令 claim 使用短 TTL（pending 默认 120 秒）和单目标活动唯一约束。运行中的过期 claim 会回收为 pending，并递增 `lease_epoch`；完成更新必须同时匹配 command、owner、epoch 且仍未过期，因此旧执行者不能完成已被回收的命令。已领取 lease 的有限预算按串行链路相加：pending TTL 余量、两次 Docker label 查询、restart grace/响应余量和 replacement heartbeat 等待；restart 副作用前还会原子校验 owner/epoch/lease 并按剩余链路续租。每次命令成功、失败或拒绝完成时，`cooldown_until` 都从完成时间重新起算固定 300 秒。

重启 browser 前，Ops Agent 会拒绝活动导出：检查共享的 `/run/browser/browser-export.active` 标记、browser heartbeat 活动字段，以及 `job_runs` 中 `backend_aweme_export` 的 queued/running 状态。worker 是 backend aweme 导出的唯一调度来源；browser 容器只提供 Chromium/CDP，不读取数据库，也不包含可启用的内置导出 scheduler。公共 Python 导出层在未设置环境变量时仍默认使用固定 marker 路径，非固定覆盖会 fail closed。

worker 重启使用 300 秒 Docker grace period；Compose 的 `exec` 命令保证 SIGTERM 传递到 scheduler，scheduler 应先停止领取新任务。命令完成后，同一目标在 `cooldown_until` 前不会被领取；不同目标不共享冷却窗口。重启后必须看到 `started_at` 和 heartbeat 观测时间都严格晚于实际 restart 请求基准的新实例或重启实例，才会把命令记为成功。

资源采样读取进程树 RSS、Linux cgroup current/limit、`MemAvailable` 和 swap。默认阈值是主机已用内存告警 6.0 GiB、停止 6.4 GiB、进程树 RSS 2 GiB、cgroup current 3 GiB、swap 使用 0；这些值只是可配置的 benchmark 初值，不代表已通过生产验证。worker 在领取重型子进程前遇到 drain/stop 决策会返回 control error，已有子进程 RSS 护栏仍按自身配置工作。

首次启用或数据库迁移新增表后，由 PostgreSQL 角色管理员重复执行最小权限脚本。脚本不会设置或保存密码，也不会自动修改 PUBLIC ACL。PostgreSQL 数据库通常默认向 PUBLIC 提供 `TEMPORARY`，旧数据库的 `public` schema 也可能仍向 PUBLIC 提供 `CREATE`；这两类有效权限不能通过只对 `dy_ops_agent` 执行 `REVOKE` 来抵消。

因此，执行 bootstrap 前必须由管理员完成一次显式前置门禁。先盘点 PUBLIC ACL 和所有登录角色的现有效权限，不得直接假设其他业务角色不需要临时表或迁移建表能力：

```sql
SELECT database_acl.privilege_type, database_acl.is_grantable
FROM pg_database AS database
CROSS JOIN LATERAL aclexplode(
    COALESCE(database.datacl, acldefault('d', database.datdba))
) AS database_acl
WHERE database.datname = current_database()
  AND database_acl.grantee = 0;

SELECT schema_acl.privilege_type, schema_acl.is_grantable
FROM pg_namespace AS namespace
CROSS JOIN LATERAL aclexplode(
    COALESCE(namespace.nspacl, acldefault('n', namespace.nspowner))
) AS schema_acl
WHERE namespace.nspname = 'public'
  AND schema_acl.grantee = 0;

SELECT rolname,
       has_database_privilege(oid, current_database(), 'CREATE') AS database_create,
       has_database_privilege(oid, current_database(), 'TEMP') AS database_temp,
       has_schema_privilege(oid, 'public', 'CREATE') AS public_schema_create
FROM pg_roles
WHERE rolcanlogin
ORDER BY rolname;
```

只对盘点后确认仍需这些能力、且收紧前已经拥有相同有效权限的业务或迁移角色补直接授权，然后再收紧 PUBLIC。下面的角色变量必须替换为实际审计确认的角色；不要把未知角色批量授权，也不要在 bootstrap 脚本中自动执行这组全局变更：

```sql
\set required_temp_role 'replace_after_audit'
\set required_migration_role 'replace_after_audit'
GRANT TEMPORARY ON DATABASE :"DBNAME" TO :"required_temp_role";
GRANT CREATE ON DATABASE :"DBNAME" TO :"required_migration_role";
GRANT CREATE ON SCHEMA public TO :"required_migration_role";

REVOKE CREATE, TEMPORARY ON DATABASE :"DBNAME" FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
```

若未完成该前置，或 `dy_ops_agent` 是数据库/schema owner，bootstrap 会在事务内 fail closed 并回滚。前置校验通过后再执行最小权限脚本，随后在交互式 `psql` 中用 `\password` 设置部署环境密钥，且不要把密钥放进命令行、仓库或日志：

```bash
docker compose --env-file deploy/.env -f deploy/compose.yaml exec -T postgres \
  sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  < scripts/ops/bootstrap_ops_agent_role.sql

docker compose --env-file deploy/.env -f deploy/compose.yaml exec postgres \
  sh -c 'exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
# 在 psql 内执行：\password dy_ops_agent
```

`dy_ops_agent` 的业务表权限固定为：`ops_commands` 仅 `SELECT/UPDATE`，`component_heartbeats` 仅 `SELECT/INSERT/UPDATE`，`job_runs` 仅 `SELECT`。脚本先撤销该角色在所有非系统 schema 的既有表、序列和 schema 权限及角色成员关系，再验证其不具有数据库 `CREATE/TEMP` 和 `public` schema `CREATE`，最后授予固定集合；任何额外有效业务表权限或对象所有权带来的越权都会 fail closed。执行完成后再把独立凭据写入未跟踪的 `OPS_AGENT_DATABASE_URL`。

本地只做配置与专项验证，不执行生产 Docker 操作：

```bash
python -m pytest -q tests/test_ops_agent.py tests/test_worker_resource_metrics.py tests/test_deploy_compose_config.py
DY_WEB_BASE_URL=https://dy-business-engine.com \
OPS_AGENT_DATABASE_URL=postgresql+psycopg://dy_ops_agent:CHANGE_ME@postgres:5432/dy_dashboard \
docker compose -f deploy/compose.yaml -f deploy/compose.acceptance.yaml config
```

4C/8GB Linux 主机上的三轮 acceptance、Docker socket 的宿主机权限隔离、目标 PostgreSQL 上执行并核验最小权限脚本、生产 canary、回滚和真实 worker/browser replacement heartbeat 均是未验证门禁；未完成这些门禁前，不得把阈值或 Ops Agent 标记为生产验证结论。
# DYDATA-96：分级资源保护与自动恢复

本节实现已随1de306c6于2026-09-14部署；首轮生产恢复验收见[开发日志](devlog/20260914_refactor_log_Keith_Chen.md)。日常验收仍须同时核对采集、最终发布和资源状态，不能仅凭容器 healthy 判断同步恢复。

资源监控线程每 5 秒采样一次，独立于重任务执行，写入 `component_heartbeats` 中 `worker-resource-monitor-*` 的 `activity_json.resource_guard`。子进程只读取其父调度器的监控实例，不各自重新计时。超过 30 秒没有新心跳时禁止启动或继续新的分页；采样间隔超过 15 秒不计作连续健康观察。

| 状态 | 初始条件 | 行为 |
|---|---|---|
| 正常 | 已通过恢复观察，未发生持续压力 | 日批、必要采集正常；空闲时按日补历史 |
| 收紧 | 可用内存 < 2 GiB 或 worker 容器使用率 > 80%，连续 60 秒 | 不启动新历史任务，运行中历史在安全检查点让出；日批可继续 |
| 保护 | 可用内存 < 1 GiB 或 worker 容器使用率 > 90%，连续 30 秒 | 不启动新重任务；已有任务在页、阶段或发布事务边界让出 |
| 恢复观察 | 可用内存 > 2.5 GiB 且 worker 容器使用率 < 75%，连续 180 秒 | 先放行日批和必要采集，再连续健康 600 秒放行历史 |

静态 swap 占用不再单独触发暂停，也不要求 swap 清零。监控 `/proc/vmstat` 的实际换入换出速率；初始以 > 32 MiB/s 且可用内存 < 2 GiB、连续 30 秒升级保护。该阈值需生产负载观察校准。主机可用内存反映共享主机压力，容器比例专指 worker，不能解释为已经独立监控所有服务容器。

进程启动先进入保护并重新建立 180 秒健康观察，避免重启绕过滞回。原有进程 RSS 和容器绝对硬上限保留；硬 RSS 强制终止仍按真实失败处理。新分级阈值使用 `WORKER_RESOURCE_PRESSURE_*` 变量；旧 host-used / max-swap 设置不控制新状态机。配置错误和缺失关键采样不得当作资源安全。

软暂停错误码为 `worker_resource_pause`，60 秒后重新具备调度资格，但必须再次通过资源准入。已提交页和阶段不回滚、不重复计数。为保持现有数据库结构，`quota_pause_count` 现在统计预算和资源两种调度让出；对应 attempt 必须带各自的错误码并通过历史一致性审计，两类让出均不消耗三次真实失败预算。

后台展示资源状态、原因、持续时长、恢复条件及同步时效。资源心跳和具体任务心跳分开读取；独立监控的空闲字段不能掩盖执行中的重任务。恢复验收必须同时检查：资源状态已放行、原排队任务真正开始、日批采集及最终发布完成、绑定数据重新更新。不得通过手动清空任务状态、删除检查点或日常执行 swapoff 来代替策略修复。

常驻 `priority_daily` Worker 优先处理当期日批、维度同步和到期商品任务。月结预检从独立线程运行，资源允许且没有待领当期任务或运行中的重任务时才开始，两次扫描间隔至少 30 分钟。02:00 前和当期日批发布完成前，暂缓领取自动月结重算。已经领取的重算沿用共享重任务互斥和既有输入校验。常驻看板发布遇到可领取的当期同步任务会推迟构建，期间继续读取上一完整版本。排障时分别核对日批原任务领取、`month_close_discovery` 日志和看板最近成功时间。
