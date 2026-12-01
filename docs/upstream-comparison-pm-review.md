# 上游差异对比与借鉴决策报告（PM 审核）

- 项目经理：Claude Code（分析、规划、架构裁决、最终审核）
- 实施/取证：opencode（域 A/B/C）、pi agent（域 D/E/F）
- 基线：本项目 `ded4e8f` ↔ 上游 `zhinianboke/xianyu-auto-reply` `upstream/main` = `78c46e3`（2026-11-30）
- 共同祖先：`e0abe8f`（2026-01-05）。此后本项目 +93 提交，上游 +374 提交
- 前提：**本项目保持轻量，仅供个人测试学习，不扩展为商业化运营平台**
- 日期：2026-12-01

> 取证明细见 `docs/upstream-audit/`（6 份，按域拆分，每条带 `路径:行号`）。
> 注意：`.gitignore:783` 忽略整个 `docs/`。`:296` 的 `!docs/*.md` 豁免因写在它之前而**不生效**（git 规则后者优先，已用 `git check-ignore` 确认），所以**本报告与取证明细默认都不入库**，当前只存在于工作区（待决策，见第 9 节第 6 项）。

---

## 1. 结论

1. **架构层面不借鉴。** 上游已从单体重构为微服务 + 商业 SaaS（`backend-web` / `websocket` / `scheduler` / `common` / `xianyu-mobile` / `promotion` / `launcher`，1459 个文件）。本项目是单体（240 个文件）。拆服务、引入 Redis、移动端都与轻量定位冲突。
2. **审计发现 1 个现网安全缺陷（P0），优先于所有"借鉴"项。** 本项目把卖家闲鱼 Cookie 发送给用户配置的卡券 API / 回复 API。这是分叉前就从上游继承的问题，上游已在 2026-06-05 修复（`6be727a`），本项目未合入。已实测确认。
3. **本项目有 6 处自身缺陷**（注释与代码不一致、孤儿配置、死配置等），与上游对比时顺带暴露，修复成本都极低。
4. **值得借鉴的功能约 12 项**，都是自包含、无新服务、无 Redis 的小改动。其中性价比最高的是：通知事件订阅 + 可编辑模板、AI 回复的 3 个小护栏、登录日志 + 注册限流。
5. **本项目并非单向落后。** AI 回复域（商品知识库、记忆库、护栏、售前售后阶段识别）领先上游；滑块验证核心与上游同源；`/health` 与 SQLite 备份比上游更贴合单机。

---

## 2. P0：第三方 API 请求泄露卖家 Cookie（已实测确认）

**问题**：`XianyuLive.create_session`（`XianyuAutoAsync.py:8027-8037`）把卖家完整 Cookie 写进 aiohttp session 的默认请求头。以下两处直接复用该 session 请求**用户自行配置的任意 URL**：

- 卡券 API：`_get_api_card_content` → `self.session.get/post(url, ...)`（`XianyuAutoAsync.py:5797`、`:5801`）
- 回复 API：`get_api_reply` → `self.session.post(api_config.get('url', ...))`（`XianyuAutoAsync.py:8065`）

**验证**：本机回环实测（aiohttp 3.14.3，未使用任何真实 Cookie）。无论调用方是否传入自定义 `headers`，session 默认的 `cookie` 头都会随请求发出——aiohttp 对 per-request headers 与 session 默认 headers 是合并关系。只有调用方显式传 `Cookie` 头才会覆盖。

| 情形 | 对端收到的 Cookie |
|---|---|
| POST + 自定义 headers（卡券 API 的实际写法） | 卖家 Cookie |
| POST + 空 headers | 卖家 Cookie |
| POST + 无 headers（`get_api_reply` 的写法） | 卖家 Cookie |
| GET + 自定义 headers | 卖家 Cookie |

**影响范围**：仅当用户配置了"API 类型卡券"或在 `AUTO_REPLY['api']` 配置了外部回复接口时触发。未配置这两项的部署不受影响。

**来源**：分叉点 `e0abe8f` 即存在（当时位于 `:4860`、`:4864`、`:6828`），非本项目引入。上游 `6be727a`（jutaotao，2026-06-05）修复，提交说明原文："敏感 Cookie 泄露风险"。

**修复方案**（参照上游，约 20-30 行，风险低）：
1. 两处改为独立的 `async with aiohttp.ClientSession() as http_session:`，不复用 `self.session`
2. 补上游同提交的"卡券内容为空则不发送"拦截，避免把带占位符的残缺备注发给买家
3. 建议补测：`tests/` 下加一条断言"卡券 API 请求不含卖家 Cookie"

**待决策**：是否立即修复。这会改变生产行为（第三方不再收到 Cookie——若某用户的第三方接口依赖该 Cookie 鉴权会中断），所以我没有动手，等您确认。

---

## 3. 本项目自身缺陷（与上游对比时暴露，均为低成本修复）

| # | 缺陷 | 位置 | 修复 |
|---|---|---|---|
| S1 | Token 异常通知冷却注释写 3 小时，实际值 18000 秒 = 5 小时 | `XianyuAutoAsync.py:866` | 改值或改注释，1 行 |
| S2 | Cookie 刷新间隔注释写 1 小时，实际值 1200 秒 = 20 分钟 | `XianyuAutoAsync.py:887` | 改注释，1 行 |
| S3 | 通知冷却时间戳在**发送前**写入，发送失败也占冷却位 | `XianyuAutoAsync.py:4123` | 改为成功后才记，约 10 行 |
| S4 | 定时任务声明 5 个，只注册 2 个执行器；`token_renewal` / `cookie_refresh` / `cleanup` 永不执行 | `scheduled_task_service.py:23`、`global_runner.py:21` | 删除 3 个孤儿配置（实际刷新由 `XianyuLive` 每账号自管） |
| S5 | `qq` 通知渠道建表允许，发送端无对应分支，永远发不出 | `db_manager.py:760`、`XianyuAutoAsync.py:4192` | 从 CHECK 约束移除或补实现 |
| S6 | 风控日志有 `processing` 状态，但进程重启后遗留记录永不收尾 | `db_manager.py:832`、`XianyuAutoAsync.py:1774` | 启动时一条 `UPDATE` 置为 `failed` |

S1/S2 需要您确认哪个是本意（注释还是数值）。S4 需要确认：这三个任务是有计划实现，还是从上游移植配置时的残留。

---

## 4. 值得借鉴清单

筛选标准：不新增常驻服务、不引入 Redis、不引入重型依赖、单人单机可用、代码量可控。代码量为 agent 估算、PM 复核量级，非精确值。

### 第一梯队（建议优先做）

| # | 能力 | 上游参照 | 本项目现状 | 预估 |
|---|---|---|---|---|
| 1 | **通知按事件类型订阅** | `notification_types.py`、`notification_dispatcher.py:82-84`；`1e48313` | 账号↔渠道多对多，但绑定后全类型发送 | 后端 40-60 行 + 前端 50-80 行 |
| 2 | **可编辑通知模板** | `common/utils/notification_template.py`（143 行，纯标准库）；`2b95816` | 正文硬编码在各调用点 | 模块 ~150 行可近乎整文件移植 + 调用点 30-50 行 |
| 3 | **AI 生成前确认消息** | `ai_pre_reply.py:112-190` | 无 | 50-70 行（去掉上游的 Redis 冷却与回执跟踪，只发一句 + 进程内冷却） |
| 4 | **已下单用户不走 AI 回复** | `auto_reply_ai.py:60-69`；开关默认关闭 | 无 | 25-40 行（`orders` 表已有 `cookie_id` + `buyer_id`） |
| 5 | **不回复闲鱼官方机器人** | `xianyu_official_accounts.py:13-84` | 无 | 40-60 行（降低风控风险） |
| 6 | **登录日志 + 注册/验证码限流** | `user_login_log_service.py`、`auth_rate_limit_service.py` | 仅登录有进程内 IP 限流；注册无频率限制 | 150 行（SQLite 表 + 进程内滑窗，不需要 Redis） |
| 7 | **人工回复后暂停 AI，细化到买家+商品** | `resource_manager.py:19-118`；`de36c79` (#288) | 仅有会话级暂停 | 90-130 行 |

### 第二梯队（有价值，按需）

| # | 能力 | 上游参照 | 说明 | 预估 |
|---|---|---|---|---|
| 8 | AI 回复启用时间段 | `ai_reply_engine.py:325-384` | 时段外自然落到默认回复，无独立"时段外话术" | 40-60 行 |
| 9 | 关键词命中优先级排序 | `auto_reply_keywords.py:286-330` | 本项目 `get_keywords_with_type` 无 `ORDER BY`（`db_manager.py:2396`），谁先入库谁生效 | ~40 行；会改变"先配先生效"的既有预期 |
| 10 | 发货结果回写订单 | `order_delivery_result.py` | `orders` 表加 3 列，便于排查"到底发没发出去" | 30-50 行 |
| 11 | 卡券 API 传买家昵称 `{buyer_name}` | `auto_delivery_handler.py:2295-2360`、`:3516-3521`；`1694b07` (#286) | 上游 #286 只是前端提示，后端能力早已存在；本项目后端也没有 | 40-70 行 |
| 12 | 商品定时同步 | `fetch_items_task.py` | 本项目有拉取（`get_item_list_info`）但只能手动触发 | 60-100 行，挂进现有 `global_runner` |

### 第三梯队（可选，锦上添花）

| # | 能力 | 说明 |
|---|---|---|
| 13 | pushplus 通知渠道 | 40-60 行，上游有现成参照。本项目 7 类渠道，加它是第 8 类 |
| 14 | 前端路由级 Suspense（`47a4e1e` #376） | 5 行，避免懒加载页面首载时侧边栏整体闪烁；本项目 `MainLayout.tsx:34` 是裸 `<Outlet />` |
| 15 | 侧边栏显示版本号 | 本项目已有 `/api/version/check`（`reply_server.py:539`），只缺展示，~90 行 |
| 16 | 浏览器数据清理 | `browser_data/user_*` 只增不减；上游每 10 分钟清理禁用超 10 天的账号目录。50-70 行，但需先确认目录是否被运行中的浏览器占用 |
| 17 | 平台侧商品下架 | 本项目"删除商品"只删本地库记录（`reply_server.py:5078`）。只建议做可逆的"下架"，100-150 行 |

### 需要单独立项评估（价值高但涉及资损或风控）

| 能力 | 价值 | 风险 | PM 意见 |
|---|---|---|---|
| **自动补发货**（`redelivery_task.py`） | 本项目只检测发货超时、不补发 | **重复发货 = 直接资损**。上游有订单级 10 分钟冷却、重试上限、Redis 锁（可降级） | 建议先只做"发现 + 告警"，自动重发需您单独决策 |
| **商品上新/降价监控**（`listing_monitor`） | 对盯货型卖家实用；上游用官方搜索接口 `mtop.taobao.idlemtopsearch.pc.search` 直调，**不依赖浏览器或第三方** | 搜索接口有风控风险，频率需克制（建议 ≥10 分钟/次） | 可做最小版（1 张表 + 1 个定时任务 + 复用通知）。**注意**：不能复用本项目 `utils/item_search.py`——它是 Playwright 起浏览器截获响应（`:828`），应借鉴上游的直调方式，本项目已有 `generate_sign` / `trans_cookies` 作为前提 |

---

## 5. 明确不借鉴

| 类别 | 内容 | 理由 |
|---|---|---|
| 架构 | 微服务拆分（`backend-web` / `websocket` / `scheduler` / `common`）、Redis、MySQL + SQLAlchemy | 违背轻量原则；本项目 SQLite 单文件更合适 |
| 商业化 | 分销结算、广告、支付/码支付、授权激活、在线安装、launcher、`promotion` | 与"个人测试学习"定位直接冲突 |
| 移动端 | `xianyu-mobile`（React Native / Expo） | 独立工程，体量 5.6MB / 223 文件 |
| 平台级 | 平台黑名单、买家信用规则、卖家主动关单、"只发卡券" | 依赖公网页或多租户体系；误拦已付款订单会直接产生客诉 |
| 多服务配套 | Token 分布式锁、索引自检、会话恢复、Token 批量续期缓存、日志保留热更新 | 本项目单进程下 asyncio 锁、`CREATE INDEX IF NOT EXISTS`、`xy_token_cache` 已等价 |
| SaaS 配套 | remote token 模式、密码登录协议、定位消息卡、同意发货自提页、无物流发货、卖出自动上架 | 依赖外部服务或公网页面 |
| AI 铺货链路 | AI 批量生成上架文案 | 单人自用商品是自己的，无批量需求 |
| 部署 | `update.sh`、镜像精简（`694c22f` #370） | 本项目单镜像、Dockerfile 无编译工具残留层，增量价值很小 |
| 滑块验证 | — | 核心与上游同源（20 个共有文件行数完全一致）；上游增量集中在远程 token 与密码登录两块 SaaS 特性 |

---

## 6. 本项目已具备或领先（避免重复劳动）

**领先上游**：
- 商品知识库 / 记忆库（`db_methods_kb.py`、`knowledge_base_builder.py`、`customer_profiles`、`agent_lessons`、`strategy_templates`）——上游全仓无 `knowledge_base` / `知识库`
- 意图词表比上游多退款 / 售后 / 投诉类（`ai_reply_engine.py:147-176` vs 上游 `ai_reply_engine.py:280-317`）
- 回复护栏与售前售后阶段识别（`utils/reply_guardrails.py`、`utils/sales_stage.py`）

**已有等价能力**：
- 通知渠道 7 类（钉钉、飞书、Bark、邮件、webhook、企业微信、Telegram）；上游 8 类，只差 `pushplus`。账号↔渠道多对多
- 定时任务框架、SQLite 备份（保留 10 天）、`/health`（比上游多返回 CPU / 内存）
- Token 缓存 `xy_token_cache`、Token 刷新后主动断开重连（`XianyuAutoAsync.py:5992-6014`，上游 #290 的主路径已覆盖）
- bcrypt 密码、Cookie 加密、默认密码阻断、时序攻击防护、登录 IP 限流
- 买家级全局黑名单（`message_filters` 的 `buyer_id` 类型，`db_manager.py:3787`）——因过滤点在自动发货之前（`XianyuAutoAsync.py:8654`），**同时拦截自动回复与自动发货**
- 订单详情 API 优先 + 冷却

---

## 7. 对旧报告的更正

此前一份对比报告（`upstream-comparison-and-recommendations.md`）有以下结论与本轮取证不符，以本报告为准：

| 旧结论 | 实际情况 |
|---|---|
| 本项目前端是"Bootstrap 5 + 原生 JS" | React + TypeScript + Tailwind + Vite |
| 通知是"一个账号一个渠道" | 多对多，已是多渠道；缺的是事件粒度与模板 |
| 个人黑名单是"低复杂度新功能" | 已有买家级全局黑名单；缺的是商品级/账户级分层 |
| "好评后自动发送消息 auto_rate"列为第一梯队 | 依赖闲鱼评价 API，**当前是否可用未联调验证**；且属平台敏感操作，下调为可选 |
| "同意后发货/提货"列为第一梯队 | 需要公网前端页与地址配置，不适合单机，改列不借鉴 |
| "日志保留期自动清理"列为工程实践借鉴 | 本项目已有 `retention='7 days'`（`XianyuAutoAsync.py:145`）；真正缺的是**风控日志表**的重启收尾与按天清理 |
| "本项目缺商品上新监控是因依赖爬虫" | 上游用的是官方搜索接口直调，不依赖爬虫 |
| 未提及 | 卖家 Cookie 泄露（P0） |

---

## 8. 建议的执行顺序

1. **P0 安全修复**（第 2 节）——等您确认后立即做
2. **自身缺陷 S1-S6**（第 3 节）——与第 1 步同一批，都是几行的改动
3. **第一梯队 7 项**——每项独立可交付，建议按 5 → 4 → 3 → 6 → 1 → 2 → 7 的顺序（先做零依赖的小护栏，通知两项放一起）
4. **第二梯队**——按您的实际需求挑
5. 补发货、商品监控——单独立项

每一步都按 PM 流程：我拆任务 → opencode / pi 实施 → 我审核。

---

## 9. 决策与执行结果（2026-12-01 更新）

用户决策已全部落地，实施分支 `t3/compare-upstream-xianyu-diffs`（基线 `ded4e8f` → HEAD）：

| 决策 | 结果 | 提交 |
|---|---|---|
| 1. 修复 Cookie 泄露 | ✅ 已修 + 回归测试（泄露版必红验证过） | `d0ed0e3` |
| 2. 注释与数值 | 冷却改值 10800（对齐注释本意与上游）；刷新间隔只改注释 | `d0ed0e3` |
| 3. 三个定时任务 | **撤销"删除"建议**——它们由账号实例自管且配置真实生效，不是孤儿；真实问题是"立即执行"报错与 last_run 不刷新 | 未动 |
| 4. 自动补发货 | ✅ 已实施，允许自动重发；护栏：每单 10 分钟冷却、上限 3 次、成功即停、数据落 orders 表 | `82c9e2b`+`ab2881b`，合并于 `72b6fb8` |
| 5. 商品监控 | ✅ 已实施最小版：直调官方搜索接口、不起浏览器、默认 10 分钟、价格快照 + 降价判定、前端管理页 | `a7491dd`，合并于 `24d06f3` |
| 6. 报告入库 | ✅ .gitignore 修正（docs/* + 豁免），本文件与 6 份取证表入库 | `7c3f484` |
| 7. 第一梯队配前端 | ✅ 通知事件订阅+模板（含前端 UI）、已下单不走 AI（开关）、机器人拦截、登录日志页均已实施 | `aa8bfd5`、`2a39a1b`、`52aa279`、`c8e469f` |

**另一线程 PR-A 的处置**：暂停键账号隔离（真 bug 修复）与人工接管只停 AI 合入（`660b544`）；SQLite 语句级重试实测有害（事务内 BUSY_SNAPSHOT 重试必败 + 最坏阻塞 22 秒）已移除，仅保留 WAL+busy_timeout；"发货携带凭证"被 PM 否决剔除（会把卡券文字写入平台发货凭证，向平台自证自动发卡）。

**测试**：基线 74 → 193 全绿；tsc 0 error。

**审核中记录、留待下一批的事项**：
- 监控命中通知与聊天通知共用冷却键，相同命中列表 5 分钟内只推一次（概率低）
- 搜索接口 payload 参照上游但未实测真实接口（无有效 Cookie 环境），首采或需现场调
- `task_executors.py` 用单数表名 `auto_reply_message_log`（表不存在），超时检查实际一直走订单分支——agent 发现未修
- `orders` 只覆盖收到订单消息的买家，B7 对历史订单判断不准（UI 已加提示）
- 限流器为进程内内存，多 worker 部署阈值会放大（当前单进程成立）

**尚未实施的第一梯队项**：AI 生成前确认消息（B5，PM 主动留待下一批）。

---

## 附：审核记录

- 两个 agent 的"与 PM 假设矛盾"事实共 17 条，**全部由 PM 在代码中逐条复核属实**。
- **agent 之间的分歧 1 处**：本项目通知冷却是"发送前占位"还是"成功后冷却"。pi 说前者、opencode 说后者。PM 核对 `XianyuAutoAsync.py:4123`，**pi 正确**。
- **PM 对 agent 结论的修正 3 处**：
  1. pi 认为商品监控"可复用本项目现成搜索"——不准确，本项目搜索依赖浏览器，应借鉴上游直调方式
  2. opencode 把 A10 的 Content-Type 415 问题与 Cookie 泄露并列——实测当前 aiohttp 下 `json=` 自动带 `application/json`，415 不一定复现，A10 的核心是 Cookie 泄露
  3. pi 把"侧边栏版本号"列为有价值的改进——本项目已有版本接口，价值下调
  4. pi 称上游有 9 类通知渠道——实为 8 类（`email` 分支被重复计数），本项目 7 类，只差 `pushplus`
- **PM 自身更正 1 处**：起初判断"`docs/*.md` 顶层豁免可入库"是错的，`git check-ignore` 确认整个 `docs/` 都被忽略
- **agent 标注"未核实"且影响决策的项，PM 已补核**：上游模板模块全文、上游 mtop 签名调用方式、本项目 `item_info` 索引与 `save_item_info` 的存在性、`/health` 路由内容。
- **仍未核实**（不阻塞决策）：闲鱼评价 API 当前是否可用；`browser_data/user_*` 删除时是否被浏览器进程占用；SQLite 写锁冲突在真实负载下的频率；本项目 `orders` 表历史数据完整性。
- 两个 agent 均未越界：无代码改动、无提交，只写入了 `docs/`。
