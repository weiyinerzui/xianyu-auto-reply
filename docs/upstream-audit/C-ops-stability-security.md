# 领域 C：运维 / 稳定性 / 安全 —— 上游能力审计

- 上游：`zhinianboke/xianyu-auto-reply`，`upstream/main` = `78c46e3928d8639514f228d519b4f1cca4b795d0`
- 本项目：HEAD = `ded4e8f`（单体 FastAPI + 手写 SQLite，单进程）
- 方法：`git show upstream/main:<path>` 字节级导出后逐行阅读；行号与上游一致。
- 可信度分级：高 = 读过实现；中 = 只读 commit/路由；低 = 仅凭命名推断。

## 总体判断

上游 C 域大量能力是**多服务 + MySQL + Redis 架构的产物**（分布式锁、跨服务内部 HTTP、在线 ALTER、会话恢复）。本项目是单机单进程 SQLite，直接照搬大多无收益。真正值得借鉴的只有 4 项：**登录审计、风控日志重启收尾、浏览器数据清理、SQLite 写锁重试**。

## 汇总

| 编号 | 能力 | 上游 | 本项目 | 建议 | 优先级 |
|---|---|---|---|---|---|
| C1 | 启动时索引自检 / 在线补索引 | 是 | 静态建索引 | 不适用 | 低 |
| C2 | DB 连接重试 | 是 | 无 | 移植"锁等待重试" | 中 |
| C3 | 日志保留运行时刷新 / 文件日志故障可见 | 是 | 静态保留 | 部分借鉴 | 低 |
| C4 | 风控/安全日志清理与重启收尾 | 是 | 有表无收尾 | 建议移植 | 中 |
| C5 | 认证限流 / 登录审计 / IP 黑名单 | 是 | 仅登录内存限流 | 建议部分移植 | 高 |
| C6 | Token 请求分布式锁 | 是 | asyncio 锁 | 不适用 | 低 |
| C7 | Token 续期缓存与批量续期 | 是 | 已有等价 | 不移植 | — |
| C8 | Token 变化后重连（#290） | 是 | 主路径已覆盖 | 不移植 | 低 |
| C9 | 健康检查 / 版本 / 公开状态 | 是 | 已有且更强 | 不移植 | — |
| C10 | 数据库备份 | 是（MySQL 逐表 SQL.gz） | SQLite 文件备份 | 仅借鉴备份日志 | 低 |
| C11 | 会话恢复 / 请求断开 / 幂等插入 | 是 | 不适用 | 不适用 | — |
| C12 | 禁用账号浏览器数据清理 | 是 | 无 | 建议移植 | 中 |
| C13 | 通知冷却（含发送中占位） | 是 | 时间冷却 | 可选借鉴 | 低 |
| C14 | #198 IPv6 / #370 镜像瘦身 / #376 前端 Suspense | 是 | — | 不适用 | — |

---

## C1 启动时查询索引自检

- **线索编号 / 名称**：C1 索引自检 / 在线补索引
- **上游是否存在**：是
- **上游实现要点**
  1. 自定义 DDL `_AddQueryIndexes`，MySQL 方言下生成 `ALTER TABLE ... ADD INDEX ..., ALGORITHM=INPLACE, LOCK=NONE` —— `common/db/query_indexes.py:13-33`
  2. `_find_missing_indexes` 逐个核对索引的字段、长度、可见性、排序；不兼容直接 `RuntimeError`，不静默重建 —— `:71-98`
  3. `ensure_query_indexes` 把同表缺失索引合并为一次 ALTER，失败重查 —— `:101-129`
  4. 启动时与商品/采集/风控日志索引一起补齐 —— `common/db/init_database.py:2381-2389`
  5. 商品索引清单 —— `common/db/item_query_indexes.py:7-17`
- **上游依赖**：MySQL、SQLAlchemy DDL 编译扩展。
- **本项目现状**：没有自检，但 `db_manager._init_database` 里大量 `CREATE INDEX IF NOT EXISTS`（如 `:501-503`、`:540-541`、`:563`、`:578`、`:592`、`:629`、`:681`），本身幂等，重启即补。
- **轻量移植可行性**：SQLite 无 `ALGORITHM=INPLACE` 语义，收益低。**不适用**。
- **可信度**：高

---

## C2 数据库连接重试

- **线索编号 / 名称**：C2 `with_db_retry`
- **上游是否存在**：是
- **上游实现要点**
  1. 只把"连接断开类"异常视为可重试 —— `common/db/retry.py:72-99`
  2. 调用方可显式开启"锁等待/死锁"重试 —— `:100-117`
  3. 装饰器 `with_db_retry(max_retries, initial_delay, retry_on_lock_contention)`，指数退避，业务异常（完整性约束/语法错误）直接抛出 —— `:118-207`
  4. 文档明确 `pool_pre_ping=True` 会剔除死连接 —— `:23-28`
- **上游依赖**：SQLAlchemy 异常类型（`DBAPIError` / `OperationalError` 等）。
- **本项目现状**：无重试。`_execute_sql` 只是"记日志 + `cursor.execute`" —— `db_manager.py:1917-1923`；`_executemany_sql` 同理 `:1925-1928`。
- **轻量移植可行性**
  - SQLite 单文件下"连接断开"少见，但 `database is locked` 在多线程/定时任务并发时会发生。
  - 建议写一个 15～25 行的 `sqlite_retry` 包装：仅捕获 `sqlite3.OperationalError` 且消息含 `locked`/`busy`，退避 3 次。
  - 落地：`_execute_sql`、`_executemany_sql`，或统一在 `lock` 外层。
  - 风险：低；注意不要在事务中途重试导致半提交（当前代码是自动提交模式，需确认）。
- **可信度**：高（上游）/ 中（本项目的锁冲突频率未实测）

---

## C3 日志保留运行时刷新 + 文件日志故障可见

- **线索编号 / 名称**：C3 日志保留策略热更新
- **上游是否存在**：是
- **上游实现要点**
  1. 默认保留 7 天，模块级 `_current_retention_days` —— `common/utils/logging_utils.py:27-33`
  2. 文件 sink 用 `retention=f"{retention_days} days"` —— `:69-90`
  3. `update_log_retention` 运行时重建 handler —— `:165-207`
  4. `apply_db_log_retention` 从数据库读取并以 5 秒轮询同步 —— `:208-260`
  5. `ObservableFileSink` 捕获写盘失败，累计最多 64 条，供上层告警 —— `common/utils/file_log_sink.py:10-66`
  6. 跨服务刷新：backend-web 通过内部 HTTP 通知 websocket/scheduler —— `backend-web/app/services/log_retention_service.py:18-40`
- **上游依赖**：loguru、数据库设置、内部服务 HTTP。
- **本项目现状**：静态配置
  - `rotation='1 day'`、`retention='7 days'` —— `XianyuAutoAsync.py:144-145`
  - 另有 `_cleanup_old_logs(retention_days=7)` 手动清目录 —— `:759-811`
  - 无热更新、无写盘失败告警。
- **轻量移植可行性**
  - 值得借鉴的只有"文件日志写失败要能被感知"：在现有 handler 外加一个失败计数，超过阈值写一条系统通知即可，~30 行。
  - 保留天数热更新对单机价值低。
- **可信度**：高

---

## C4 风控 / 安全日志清理与重启收尾

- **线索编号 / 名称**：C4 日志表清理 + 进程重启中断标记
- **上游是否存在**：是
- **上游实现要点**
  1. 安全日志保留 20 天，每小时执行，每批 500 条 —— `scheduler/app/services/scheduler/security_log_cleanup_task.py:16-22`
  2. 以 `started_at` 或历史记录 `finished_at` 判断过期，兼容旧数据 —— `:21-60`
  3. 风控日志启动清理：把上次进程遗留的 `processing` 全部标记为失败，写入"服务重启导致中断"原因 —— `common/services/risk_control_log_cleanup_service.py:21-34`
  4. 常量：`WEBSOCKET_RESTART_RESULT` / `WEBSOCKET_RESTART_ERROR` —— `:21-22`
  5. 失败重试 3 次、间隔 1 秒 —— `:34-45`
- **上游依赖**：MySQL/SQLAlchemy、定时调度器。
- **本项目现状**：**有表、有状态、无收尾**
  - `risk_control_logs` 表，`processing_status TEXT DEFAULT 'processing'` —— `db_manager.py:826-832`
  - 写入与更新方法 —— `:7982-8050`
  - 仅在个别失败分支更新为 `failed`（`XianyuAutoAsync.py:1887`、`:1903`），**进程被杀/重启时遗留的 `processing` 永远不会被收尾**。
  - 无按天清理任务。
- **轻量移植可行性**
  - 高性价比。启动时执行一条 `UPDATE risk_control_logs SET processing_status='failed', error_message='服务重启中断' WHERE processing_status='processing'`；再加一个每日清理（如保留 30 天）。
  - 落地：`db_manager._init_database` 末尾或 `Start.py` 启动钩子；复用 `utils/scheduler`。
  - 代码量估算：40～60 行。
  - 风险：低。
- **可信度**：高

---

## C5 认证限流 / 登录审计 / IP 黑名单

- **线索编号 / 名称**：C5 认证安全
- **上游是否存在**：是
- **上游实现要点**
  1. 注册限流：同 IP 24h 最多 4 次、同邮箱 24h 最多 2 次 —— `common/services/auth_rate_limit_service.py:12-14`
  2. 登录限流：10 分钟窗口，IP 10 次、身份 10 次、连续失败 5 次后锁定 3 小时 —— `:15-19`
  3. 用 Redis Lua 脚本做原子滑动窗口，登录前"占位"防并发绕过 —— `:21-76`
  4. IP 黑名单：设置项 `auth.denied_ips`，规范化后逐条匹配 —— `common/services/auth_security_policy.py:23-30`、`:58-109`、`:139-156`
  5. 邮箱后缀白名单 `auth.common_email_suffixes` —— `:26`
  6. 登录日志服务：记录登录方式（账号密码/邮箱密码/邮箱验证码）、结果、IP 等 —— `common/services/user_login_log_service.py:27-104`
  7. 审计写入器：`AuditWriter.write` 带事务与"提交未知"处理 —— `common/services/audit_writer.py:17-43`
  8. 安全日志表 + 后台查询/任务执行路由 —— `backend-web/app/api/routes/security_management.py:22-49`
- **上游依赖**：Redis（限流）、MySQL（日志/策略）、后台管理页。
- **本项目现状**：仅登录有内存级 IP 限流
  - `LOGIN_MAX_ATTEMPTS=5`、`LOGIN_LOCKOUT_TIME=300`，`defaultdict(list)` 存时间戳 —— `reply_server.py:57-79`
  - 登录入口检查/记录 —— `:657`、`:702`
  - 注册要求邮箱验证码且可关闭 —— `:1227-1245`，但**无 IP/邮箱频率限制**
  - 无登录日志、无审计表、无 IP 黑名单（`login_log|登录日志|audit_log|审计` 全仓 grep 为 0）
- **轻量移植可行性**
  - 建议按"低成本三件套"移植，不引入 Redis：
    1. **登录日志表**（SQLite）：时间、用户名、IP、UA、方式、成功/失败、原因；在登录/注册成功与失败处写入。~80 行。
    2. **注册/验证码频率限制**：进程内滑动窗口（`dict[key] = deque[timestamp]`），按 IP + 邮箱双维度。~40 行。
    3. **IP 黑名单**：复用 `system_settings` 存逗号分隔 IP，在登录/注册入口校验。~30 行。
  - 风险：低；登录日志需注意不要记录密码/验证码明文。
  - 不建议移植：Redis Lua 原子限流、跨服务安全日志、后台安全任务管理页。
- **可信度**：高

---

## C6 Token 请求分布式锁

- **线索编号 / 名称**：C6 账号级 Token 获取锁
- **上游是否存在**：是
- **上游实现要点**
  1. 常量：锁过期 600s、续期间隔 120s、等待超时 900s —— `common/services/token_request_lock.py:21-23`
  2. 独立 key 前缀 `lock:token_request:` —— `:30-33`
  3. 锁名对账号标识做哈希，避免明文进 Redis key —— `:36-44`
  4. Redis 不可用时**降级为无锁并发**，不阻断 Token 获取 —— 模块文档 `:7`
- **上游依赖**：Redis。
- **本项目现状**：已有等价保护
  - `self._token_refresh_lock`（asyncio 锁）—— `XianyuAutoAsync.py:222`
  - 刷新入口的去重窗口与"已有执行中任务则复用结果" —— `:1496-1520`
- **轻量移植可行性**：单进程下 asyncio 锁已足够。**不适用**。
- **可信度**：高

---

## C7 Token 续期缓存与批量续期

- **线索编号 / 名称**：C7 Token 缓存 / 提前续期
- **上游是否存在**：是
- **上游实现要点**
  1. 提前 1 小时续期窗口 `TOKEN_RENEWAL_LOOKAHEAD` —— `common/services/token_renewal_cache_service.py:26`
  2. 复用未过期缓存 `get_reusable_token_cache` —— `:79-151`
  3. 标记过期 / 删除 / upsert / 写入续期结果 —— `:152-343`
  4. 定时任务并发上限 5，逐个续期并落库 —— `scheduler/app/services/scheduler/token_renewal_task.py:58-95`、`:173-231`
- **上游依赖**：MySQL `xy_token_cache`、Redis 锁、远程 Token 接口。
- **本项目现状**：**已有等价能力**
  - `xy_token_cache` 表 —— `db_manager.py:842`
  - `get_cached_token` / `set_cached_token` / `delete_cached_token` —— `:3457-3540`
  - 刷新循环按间隔触发，成功后关闭 WS 重连 —— `XianyuAutoAsync.py:5989-6014`
- **结论**：无需移植。
- **可信度**：高

---

## C8 Token 变化后重连（#290）

- **线索编号 / 名称**：C8 Token 更新后触发 WS 重连
- **上游是否存在**：是（commit `41cc279`，`fix(xianyu): 修复Token更新后WebSocket连接问题 (#290)`）
- **上游实现要点**
  1. 在覆盖 `_cached_token_in_use` **之前**比较新旧 token —— `websocket/app/services/xianyu/cookie_token_manager.py:1227-1234`
  2. token 变化时调用 `_reconnect_websocket_for_renewed_token`，避免"心跳正常但收不到消息"的僵尸连接 —— 同上
  3. 改动仅 +6/-1。
- **上游依赖**：无。
- **本项目现状**：主路径已覆盖
  - Token 刷新成功后主动 `await self.ws.close()` 并退出刷新循环让主循环重连 —— `XianyuAutoAsync.py:5992-6014`
  - 其他刷新入口也可能只是更新 `self.current_token`（`:1735-1750`），是否重连取决于调用方。
- **轻量移植可行性**：可加一个"token 变化即重连"的统一函数，但收益有限。优先级低。
- **可信度**：高

---

## C9 健康检查 / 版本 / 公开状态

- **线索编号 / 名称**：C9 运维接口
- **上游是否存在**：是
- **上游实现要点**
  1. `/health/ping` 返回 `{success, message:"ok", data:{status:"ok"}}` —— `backend-web/app/api/routes/health.py:13-24`
  2. `/version/current` 与 `/version/check` —— `backend-web/app/api/routes/version.py:22-37`
  3. `/public/status` 公开状态：真实 IP 识别、IPv4-mapped 归一、Redis 滑动窗口限流（30s/15 次）、`X-RateLimit-*` 响应头 —— `backend-web/app/api/routes/public_status.py:16-63`
  4. 非 GET 方法也计入限流 —— `:92-106`
- **上游依赖**：Redis（公开状态限流）、多服务聚合。
- **本项目现状**：不落后
  - `/health` 同时检查 Cookie 管理器、数据库，并返回 CPU/内存 —— `reply_server.py:489-514`（比上游更丰富）
  - `/api/version/check`、`/api/version/changelog` 代理外部接口 —— `:539-565`
- **结论**：无需移植。公开状态接口属多服务场景，不适用。
- **可信度**：高

---

## C10 数据库备份

- **线索编号 / 名称**：C10 数据库备份
- **上游是否存在**：是
- **上游实现要点**
  1. 默认每小时，纯 Python 异步导出，不依赖 `mysqldump` —— `scheduler/app/services/scheduler/db_backup_task.py:1-16`
  2. 日志表（`_log` / `_logs` 结尾）只备份结构、跳过数据 —— `:43-51`
  3. 每批 1000 行，避免大表占内存 —— `:37`
  4. 输出 `.sql.gz` 到 `BACKUP_DIR`，保留 10 天 —— `:40`、`:60-161`
  5. 每次写一条备份日志（成功/失败、文件名、大小、表数、行数、耗时）—— `:272+`
  6. 备份日志查询 / 下载 / 删除 / 批量删除路由 —— `backend-web/app/api/routes/db_backup_logs.py:25-176`
- **上游依赖**：MySQL、`DbBackupLog` 表、共享备份目录。
- **本项目现状**：**SQLite 方案更合适**
  - `execute_db_backup` 用 SQLite backup API 保证一致性，输出 `data/backups/backup_YYYYmmdd_HHMMSS.db` —— `utils/scheduler/task_executors.py:24-58`
  - `_cleanup_old_backups`，保留 10 天 —— `:60-84`
  - 定时任务注册（默认 86400 秒）—— `utils/scheduler/scheduled_task_service.py:27`
  - 缺少：备份日志表、列表/下载/删除路由。
- **轻量移植可行性**：仅"备份记录 + 下载"有体验价值，~80 行；逐表 SQL 导出不适用。优先级低。
- **可信度**：高

---

## C11 会话恢复 / 请求断开 / 幂等插入

- **线索编号 / 名称**：C11 SQLAlchemy 会话与请求生命周期工具
- **上游是否存在**：是
- **上游实现要点**
  1. `rollback_session`：回滚失败则 `invalidate()` 丢弃连接，返回会话是否可复用 —— `common/db/session_recovery.py:8-27`
  2. `run_until_disconnected`：HTTP 客户端断开时取消操作并等待收尾 —— `common/utils/request_disconnect.py:21-41`
  3. `complete_before_cancellation`：在取消传播前完成清理 —— `common/utils/async_cleanup.py:14-50`
  4. `insert_defaults`：MySQL/SQLite 原子唯一键冲突处理，不覆盖原值 —— `common/db/idempotent_insert.py:8-19`
- **上游依赖**：SQLAlchemy AsyncSession、AnyIO。
- **本项目现状**：手写 `sqlite3` + `threading.Lock`，无会话对象；这些工具**不适用**。
- **可信度**：高

---

## C12 禁用账号浏览器数据清理

- **线索编号 / 名称**：C12 清理 `browser_data/user_{id}`
- **上游是否存在**：是
- **上游实现要点**
  1. 每 10 分钟执行，清理 `status='disabled'` 且更新时间超过 10 天的账号 —— `scheduler/app/services/scheduler/cleanup_browser_data_task.py:1-9`、`:22`
  2. 目录 `websocket/browser_data` —— `:30-34`
  3. 统计清理/跳过/失败数量与释放空间 —— `:59-90`
- **上游依赖**：账号表 `status` / `updated_at`、文件系统。
- **本项目现状**：**目录在增长，但没有清理**
  - 滑块/浏览器持久化目录 `browser_data/user_{pure_user_id}` —— `utils/captcha/slider_stealth.py:167-168`、`utils/captcha/drissionpage_slider.py:83-86`
  - 真实鼠标共享目录 `browser_data/real_mouse_shared` —— `utils/captcha/real_mouse_slider.py:91`
  - 无清理任务（`browser_data` 相关 grep 只有创建与使用）。
- **轻量移植可行性**
  - 单机长期运行会持续占盘，值得做。逻辑：遍历 `browser_data/user_*`，若对应 cookie 已被禁用/删除且目录 `mtime` 超过 N 天，则删除。
  - 落地：`utils/scheduler/task_executors.py` 新增一个执行器 + `scheduled_task_service` 注册。
  - 代码量估算：50～70 行。
  - 风险：中低；**必须确认账号确实已删除/禁用**，避免误删正在使用的浏览器目录（删除前检查无进程占用）。
- **可信度**：高

---

## C13 通知冷却（含发送中占位）

- **线索编号 / 名称**：C13 `NotificationCooldown`
- **上游是否存在**：是
- **上游实现要点**
  1. `reserve(key, cooldown)`：发送中或成功冷却未结束返回 `None`；返回唯一占位对象 —— `common/utils/notification_cooldown.py:17-39`
  2. `finish(key, reservation, sent)`：只有成功才进入冷却，失败/取消只释放占位 —— `:41-56`
  3. 按账号返回进程内唯一实例，带线程锁 —— `:59-68`
  4. 聊天记录 1 小时后清理，账号通知可更长 —— `:28-31`
- **上游依赖**：无。
- **本项目现状**：只有"成功后时间冷却"
  - `last_notification_time` + `notification_cooldown=300` —— `XianyuAutoAsync.py:864-866`
  - 发送前比对时间戳 —— `:4115-4118`
  - 没有"正在发送"占位，多线程/多任务并发时仍可能重复发。
- **轻量移植可行性**：30～40 行；若当前通知都是单协程串行，收益低。
- **可信度**：高

---

## C14 已过滤的上游提交

| 提交 | 内容 | 结论 |
|---|---|---|
| `ce94cd8` #198 | IPv6 双栈（`_bootstrap.py` + `.env.example` 共 9 文件，+28/-9） | 单机不需要；若未来部署 IPv6 可参考 |
| `694c22f` #370 | 精简三个 Python 服务镜像（去掉编译工具） | 本项目镜像结构不同，不适用 |
| `47a4e1e` #376 | 前端路由 `Suspense` 避免懒加载首屏闪烁 | 前端小改动，可选；与本项目 React 结构兼容 |

---

## 与 PM 假设的冲突（本领域）

1. **"上游运维能力更强"需要限定范围**：索引自检、分布式 Token 锁、会话恢复都是 MySQL/Redis/多服务架构的配套，单机 SQLite 照搬无收益；HEAD 的 `/health` 与 SQLite 备份反而更贴合。
2. **HEAD 有 `risk_control_logs.processing_status`，但缺"重启收尾"**：这不是"没有该功能"，而是"有状态机、没兜底"，属于线上会真实积累脏数据的问题。
3. **HEAD 的登录限流只覆盖登录**：注册有邮箱验证码但没有频率限制（`reply_server.py:1227-1245`），与上游的 IP/邮箱双维度限流差距明显。
4. **`browser_data` 只增不减**：HEAD 多个滑块实现都在写 `browser_data/user_*`，但没有清理任务，长期运行会占满磁盘。

## 未核实

- HEAD 的 SQLite 写锁冲突在真实负载下的频率（未压测），因此 C2 的收益为估计值。
- `browser_data/user_*` 是否会被 Playwright/DrissionPage 在运行中持续占用（删除安全性未实测）。
- 上游安全日志表结构与保留策略的完整字段（只读了清理任务，未读模型）。
