# 领域 A：订单 / 发货 / 卡券 —— 上游能力审计

- 上游：`zhinianboke/xianyu-auto-reply`，`upstream/main` = `78c46e3928d8639514f228d519b4f1cca4b795d0`
- 本项目：当前分支 HEAD = `ded4e8f`（单体 FastAPI + SQLite）
- 方法：`git show upstream/main:<path>` 字节级导出后逐行阅读；行号与上游一致。
- 可信度分级：高 = 读过实现；中 = 只读 commit/路由；低 = 仅凭命名推断。
- 筛选标准：单人单机、无新增常驻服务、无 Redis、无重依赖、代码量可控。

## 汇总

| 编号 | 能力 | 上游 | 本项目 | 建议 | 优先级 |
|---|---|---|---|---|---|
| A1 | 禁止发货规则引擎（多规则 + 首条命中） | 是 | 无 | 只移植单规则骨架 | 中 |
| A2 | 个人黑名单（商品/账户/用户三级） | 是 | 部分等价 | 补齐分级 | 高 |
| A3 | 发货前统一预检 + 关单 + 只发卡券 | 是 | 无 | 不建议整段移植 | 低 |
| A4 | 自动补发货 | 是 | 无（仅有超时检测） | 建议移植 | 高 |
| A5 | 自动评价 | 是 | 无 | 可选移植 | 中 |
| A6 | 同意发货 / 自提页 | 是 | 无 | 不适用单机 | 低 |
| A7 | 退款订单注销 | 是 | 无 | 建议移植 | 中 |
| A8 | 发货结果回写 | 是 | 无 | 建议移植 | 中 |
| A9 | 卡券 API 传买家昵称 | 是 | 无 | 建议移植 | 中 |
| A10 | 第三方 API 会话隔离 / Content-Type | 是 | **存在同类缺陷** | 强烈建议修 | 高 |
| A11 | 无物流发货 | 是 | 无 | 不适用 | 低 |

---

## A1 禁止发货规则引擎

- **线索编号 / 名称**：A1 禁止发货规则引擎（delivery block rules）
- **上游是否存在**：是
- **上游实现要点**
  1. 账号级规则表 `xy_delivery_block_rules`，字段含 `priority`、`block_reason`、`auto_close_order`、`only_card_after_close`、`excluded_item_ids`，`(account_id, rule_code)` 唯一 —— `common/models/xy_delivery_block_rule.py:19-37`
  2. 启动时按 `priority` 升序加载已启用规则，并解析排除商品列表；`strict=True` 时格式异常直接抛出，避免"静默放行" —— `websocket/app/services/xianyu/delivery_rules/rule_engine.py:24-70`
  3. 逐条执行，**首条命中即停**，返回 `hit/rule_code/rule_name/block_reason/auto_close_order/only_card_after_close/extra_data` —— `websocket/app/services/xianyu/delivery_rules/rule_engine.py:112-171`
  4. 5 条内置规则：买家信用为 0、买家已有订单、买家全局已有订单、买家未确认收货、个人黑名单 —— `websocket/app/services/xianyu/delivery_rules/rule_registry.py:23-29`
  5. 统一预检入口 `pre_delivery_check_and_close`，所有发货入口（手动 / 定时补发 / 消息触发 / 卡片更新 / 小刀 / 重发关键字）共用 —— `common/services/delivery_precheck.py:16-63`
  6. 拦截动作决策：`auto_close_order` 开启则调 `close_order_by_seller`；关单成功且 `only_card_after_close` 开启时 `action='card_only'`，否则 `action='block'` —— `common/services/delivery_precheck.py:181-220`
- **上游依赖**
  - MySQL + SQLAlchemy 异步会话（`async_session_maker`）
  - 新表 `xy_delivery_block_rules`、个人黑名单表、买家信用/订单查询服务
  - 前端规则配置页（多规则、优先级拖拽）
  - 关单 API `close_order_by_seller` 与 websocket 发消息通道
- **本项目现状**：无。`delivery_precheck` / `禁止发货` 在 HEAD 全仓 grep 为 0。发货侧只有两处保护：订单冷却 `can_auto_delivery`（`XianyuAutoAsync.py:1003-1013`）与发货后去重 `mark_delivery_sent`（`:1414`）。
- **轻量移植可行性**
  - 建议只移植"规则骨架 + 个人黑名单"这一条，`action` 只保留 `allow/block`，**暂不做关单与只发卡券**。
  - 落地位置：`XianyuAutoAsync._handle_auto_delivery`（`:1280`）进入发货前调用；规则存 SQLite（可复用 `message_filters` 扩字段）。
  - 代码量估算：150～220 行。
  - 风险：`auto_close_order` / `card_only` 语义重，误拦已付款订单会直接产生客诉，必须默认关闭。
- **可信度**：高（已读实现与规则注册表）

---

## A2 个人黑名单（商品级 / 账户级 / 用户级）

- **线索编号 / 名称**：A2 个人黑名单
- **上游是否存在**：是
- **上游实现要点**
  1. 表结构：`owner_id`、`account_id`、`buyer_id`、`buyer_nick`、`item_id`、`is_enabled`、原因字段；索引 `(owner_id, buyer_id)`、`(owner_id, account_id)` —— `common/models/xy_personal_blacklist.py:16-30`
  2. 匹配优先级：**商品级 > 账户级 > 用户级**，命中任一已启用记录即返回 —— `websocket/app/services/xianyu/delivery_rules/personal_blacklist_rule.py:95-139`
  3. 规则类实现 `check()`，输出统一 `RuleCheckResult` —— 同文件 `:24-43`
  4. 管理路由（增删改查 + 启用开关）—— `backend-web/app/api/routes/blacklist.py`
- **上游依赖**：MySQL + 新表 + 前端黑名单页；与 A1 规则引擎耦合（作为其中一条规则）。
- **本项目现状**：**部分等价，且比 PM 假设"没有黑名单"要强**。
  - `db_manager.check_message_filtered` 支持 `filter_type='buyer_id' | 'keyword' | 'item_id'`，命中买家 ID 时返回"在黑名单中" —— `db_manager.py:3787-3806`
  - 该检查在 `handle_message` 中位于自动发货之前并直接 `return`（`XianyuAutoAsync.py:8654-8658`），因此**同时拦截自动回复和自动发货**。
  - 差距：只有一个全局 `buyer_id` 维度，没有"商品级 / 账户级 / 用户级"分层，没有 `is_enabled`/原因/买家昵称，且无法只屏蔽某商品下的该买家。
- **轻量移植可行性**
  - 最小改法：给现有 `message_filters` 增加 `scope`（`user`/`account`/`item`）与 `enabled` 语义；或新增 `delivery_blacklist` 表只服务发货。
  - 落地位置：`db_manager.check_message_filtered`（`:3787`）+ 管理路由。
  - 代码量估算：80～120 行。
  - 风险：低。注意保留现有"买家 ID 全局拦截"行为，避免升级后老数据失效。
- **可信度**：高（上游实现 + HEAD 调用链均已读）

---

## A3 发货前统一预检 + 主动关单 + 只发卡券

- **线索编号 / 名称**：A3 统一预检与拦截动作
- **上游是否存在**：是
- **上游实现要点**
  1. 统一入口 `pre_delivery_check_and_close(websocket, order_no, buyer_id, chat_id, item_id, strict)` —— `common/services/delivery_precheck.py:16-25`
  2. 设计目标写明"所有发货入口调用此方法即可获得一致的拦截行为" —— `:26-29`
  3. 流程：无启用规则直接 `allow`；每条规则先看 `excluded_item_ids`；命中后按规则自身配置决定动作 —— `:31-39`
  4. `action='card_only'` 仅在"开启关单 + 关单成功 + 开启只发卡券"三者同时满足时出现 —— `:192-205`
- **上游依赖**：关单 API、websocket 发消息、A1 规则引擎、订单表 `delivery_fail_reason` 字段。
- **本项目现状**：无。HEAD 没有统一预检，发货入口分散在 `_handle_auto_delivery`（`:1280`）与消息触发的多处调用（`:8846`、`:8870`、`:9061`、`:9134`）。
- **轻量移植可行性**
  - 不建议整段移植：依赖平台关单接口，且"关单后继续只发卡券"是高风险业务动作。
  - 可借鉴点：把"是否允许发货"收口成一个函数，先只支持 `allow/block`，不做关单。
  - 代码量估算：收口函数 60～90 行；完整移植 300+ 行且跨多服务。
  - 风险：高。
- **可信度**：高

---

## A4 自动补发货（redelivery）

- **线索编号 / 名称**：A4 定时补发货
- **上游是否存在**：是
- **上游实现要点**
  1. 定时任务主体 `RedeliveryTask.execute` —— `scheduler/app/services/scheduler/redelivery_task.py:160-208`
  2. 订单级 10 分钟冷却，防止同一订单反复补发 —— `:40-90`
  3. 扫描"应发货但未成功"的订单 —— `:230-260`
  4. 卡券匹配 `_get_matching_card` —— `:832-873`
  5. Redis 分布式锁防并发，Redis 不可用时**降级为无锁执行**并记录告警 —— `:382-417`
  6. 补发日志保留 10 天后清理 —— `:167`、`:874-898`
- **上游依赖**：Redis（可降级）、MySQL/`XYOrder`、卡券匹配服务、websocket 发货能力。
- **本项目现状**：无自动补发。只有"发货超时检测"：
  - `execute_delivery_timeout` 检查 `auto_reply_message_log` 是否存在，存在则标记 `unknown → timeout`，否则统计 `orders` 中 `unknown` 超时数量 —— `utils/scheduler/task_executors.py:88-109`
  - 标记逻辑 `_mark_timeout_logs` —— `:112-139`
  - 订单超时统计 `_check_orders_timeout` —— `:142-167`
  - 即：**只发现、不补发**。
- **轻量移植可行性**
  - 高价值。基于 SQLite 重建：新增 `redelivery_attempts` 或直接复用 `auto_reply_message_logs.send_status`（`db_manager.py:545-563`）。
  - 流程：定时（如 5 分钟）扫描 `send_status in ('failed','unknown')` 且 `created_at` 在阈值内的订单 → 重新走 `_auto_delivery` → 用现有 `can_auto_delivery` 冷却（`XianyuAutoAsync.py:1003`）替代 Redis 锁。
  - 必须有：重试次数上限、冷却、成功即停、失败原因落库。否则会重复发货。
  - 代码量估算：250～350 行（含表结构与任务注册）。
  - 风险：中高（重复发货是直接资损）。
- **可信度**：高（代码路径完整）

---

## A5 自动评价

- **线索编号 / 名称**：A5 自动评价（含好评后致谢）
- **上游是否存在**：是
- **上游实现要点**
  1. 配置表 `xy_auto_rate_configs`：`enabled`、`rate_type`（`text`/`api`）、`text_content`、`api_url`、`thanks_enabled` —— `common/models/auto_rate_config.py:16-28`
  2. 定时任务 `RateTask.execute` —— `scheduler/app/services/scheduler/rate_task.py:87-135`
  3. 待评价订单查询 —— `:160-190`
  4. 单订单处理：商品归属校验 → `check_can_rate` → 取评价内容 → 执行评价 —— `:328-425`
  5. 好评后私聊致谢，带去重 `is_order_thanks_sent` / `mark_order_thanks_sent` —— `:408`、`:426-492`
  6. 订单级 10 分钟冷却 —— `:36-85`
- **上游依赖**：闲鱼评价 API、MySQL、账号配置页。
- **本项目现状**：无。`auto_rate` / 自动评价在 HEAD 全仓 grep 为 0。
- **轻量移植可行性**
  - 需要平台评价 API（HEAD 已有 aiohttp + cookie 会话基础设施）。
  - 新增 SQLite 表 + 定时任务 + 配置路由；代码量估算 280～350 行。
  - 风险：评价 API 可能变更；自动评价属于平台敏感操作，建议默认关闭并限频。
  - API 是否仍可用：**未核实**。
- **可信度**：高（上游实现）/ API 可用性未核实

---

## A6 同意发货 / 自提（agree deliver / pickup）

- **线索编号 / 名称**：A6 同意发货与自提页
- **上游是否存在**：是
- **上游实现要点**
  1. 自提链接参数与页面路径常量：`orderNo`、`orderId`、`/agree-pickup`、`FRONTEND_PUBLIC_URL` —— `common/services/agree_deliver_util.py:14-18`
  2. 本地地址识别与公网地址解析 `resolve_pickup_page_url` —— `:36-105`
  3. 构造自提 URL `build_pickup_url` —— `:106-142`
  4. 构造同意发货消息 `build_agree_deliver_message` —— `:143+`
  5. 自提发货：读取订单快照、挑一张自己的卡券、**单事务消费卡券并记录** —— `websocket/app/services/xianyu/agree_pickup_delivery.py:37-66`、`:68-94`、`:95+`
- **上游依赖**：前端公开页 `/agree-pickup`、公网 `FRONTEND_PUBLIC_URL`、卡券消费事务、MySQL。
- **本项目现状**：无。`agree_deliver` / `agree_pickup` 在 HEAD 全仓 grep 为 0。
- **轻量移植可行性**：不推荐。需要新增公网前端页与地址配置，超出"单机轻量"边界。
- **可信度**：高

---

## A7 退款订单注销

- **线索编号 / 名称**：A7 退款订单注销（调用外部注销接口）
- **上游是否存在**：是
- **上游实现要点**
  1. 统一入口 `process_order_unregister(account_id, order_no)`，消息接收与定时任务共用 —— `common/services/refund_cancel_service.py:28-35`
  2. 账号开关/URL/超时：`refund_cancel_enabled`、`refund_cancel_url`、`refund_cancel_timeout`（默认 60s） —— `:45-50`
  3. 幂等：订单不存在或 `is_unregistered` 已为真则跳过 —— `:58-59`
  4. 按 `\n---\n` 拆分发货内容，每块取首个 `http(s)` 链接 —— `:64`、`:80-81`
  5. 以 form-data 逐块 POST，全部 200 才标记成功 —— `:74-99`、`:111-116`
  6. 发货内容为空时直接标记已请求并写错误原因 —— `:67-72`
- **上游依赖**：外部注销接口、订单表新增 `is_unregistered` / `unregister_error_reason`。
- **本项目现状**：无。`refund` 仅出现在 AI 销售阶段关键词 `ai_reply_engine.py:176-177`，与订单退款无关。
- **轻量移植可行性**
  - 建议移植：小、独立、无新常驻服务。
  - 落地：`orders` 加 2 列 + 账号设置 3 项 + 一个 `refund_cancel_service.py`。
  - 代码量估算：100～130 行。
  - 风险：低；需与外部接口约定 form 字段（`delivery_content`、`link_url`）。
- **可信度**：高

---

## A8 发货结果回写（delivery_result）

- **线索编号 / 名称**：A8 发货结果结构化回写
- **上游是否存在**：是
- **上游实现要点**
  1. `delivery_result` 作为 key 写入订单 `metadata_json` —— `common/services/order_delivery_result.py:15-17`
  2. `read_delivery_result` 兼容订单对象与 metadata —— `:18-38`
  3. `has_incomplete_delivery` 判断是否存在未完成发货 —— `:39-47`
  4. SQL 条件构造 `completed_delivery_condition` —— `:48-61`
  5. `merge_delivery_result` / `attach_delivery_result` 合并并落库 —— `:62-90`
- **上游依赖**：`XYOrder.metadata_json`（JSON 列）。
- **本项目现状**：无。`orders` 表只有 `order_status`、`is_bargain` 等字段（`db_manager.py:596-611`），没有发货结果字段；但 `auto_reply_message_logs` 有 `send_status` / `error_message`（`:545-563`）可借鉴。
- **轻量移植可行性**：给 `orders` 加 `delivery_status`、`delivery_error`、`delivery_attempts` 三列即可，无需 JSON。代码量 30～50 行。风险低。
- **可信度**：高

---

## A9 卡券 API 传买家昵称（#286）

- **线索编号 / 名称**：A9 卡券 API 变量 `{buyer_name}`
- **上游是否存在**：是（commit `1694b07`，`feat: 卡券 API 请求支持买家昵称 (#286)`）
- **上游实现要点**
  1. `_resolve_buyer_name_for_variable`：仅当备注或参数确实包含 `{buyer_name}` 时才去解析昵称，避免无谓调用 —— `websocket/app/services/xianyu/auto_delivery_handler.py:2295-2360`
  2. 备注替换时注入 `buyer_name` —— `:2819-2829`
  3. API 参数替换时，`params_text` 含 `{buyer_name}` 才注入 —— `:3516-3521`
  4. commit 本体只改前端提示（`frontend/src/pages/cards/CardFormModal.tsx`），后端能力此前已存在。
- **上游依赖**：无新依赖。
- **本项目现状**：无。HEAD 全仓 grep `buyer_name` / `买家昵称` / `buyer_nick` 均为 0；`_replace_api_dynamic_params`（`XianyuAutoAsync.py:5852+`）只替换 `order_id` / `item_id` / `spec` 等。
- **轻量移植可行性**：在 `_replace_api_dynamic_params` 与备注格式化处增加 `{buyer_name}`，昵称可取消息里的 `send_user_name`。代码量 40～70 行。风险低（注意昵称缺失时回退空串，避免模板残留）。
- **可信度**：高

---

## A10 第三方 API 会话隔离 / Content-Type（重要安全项）

- **线索编号 / 名称**：A10 卡券/回复 API 使用独立 HTTP 会话
- **上游是否存在**：是（commit `6be727a`，`fix(delivery): 修复 API 卡券在 POST 请求时默认 Content-Type 被污染为 urlencoded`）
- **上游实现要点**
  1. 根因：自动发货复用长连接共享 session，导致 headers 污染与**敏感 Cookie 泄露**；改为独立临时 `ClientSession` —— commit 6be727a 提交说明
  2. POST 未显式声明时补 `Content-Type: application/json`，修复第三方 415 —— 同上
  3. 发货核心内容提取失败时增加空值拦截，避免发送带占位符的残缺备注 —— 同上
  4. 改动文件：`common/services/card_delivery_content.py`（+6）、`websocket/app/services/xianyu/auto_delivery_handler.py`（+46/-15）
- **上游依赖**：无。
- **本项目现状**：**存在同类缺陷（已读实现确认）**
  - `_get_api_card_content` 复用 `self.session` 发起第三方请求 —— `XianyuAutoAsync.py:5789-5801`
  - `self.session` 在创建时把卖家 `cookie` 放进默认头 —— `XianyuAutoAsync.py:8027-8037`（`headers['cookie'] = self.cookies_str`）
  - `get_api_reply` 同样复用 `self.session` 请求用户配置的第三方 URL —— `:8048-8069`
  - 结果：任何用户填写的卡券 API / 回复 API 地址都会收到本账号的闲鱼 Cookie（会话劫持风险），且第三方返回 415 的概率高。
- **轻量移植可行性**：极高性价比。把两处改为 `async with aiohttp.ClientSession() as session:`，并显式设置 `Content-Type: application/json`；再加"核心内容为空不发送"的保护。代码量约 20～30 行。风险低。
- **可信度**：高（上游 commit + HEAD 实现均已读）

---

## A11 无物流发货

- **线索编号 / 名称**：A11 无物流发货（只在平台确认，不发内容）
- **上游是否存在**：是
- **上游实现要点**
  1. 路由 `POST /orders/no-logistics-delivery`，注释明确"仅在闲鱼确认发货，不发送任何卡券或聊天内容" —— `backend-web/app/api/routes/orders.py:370-406`
  2. 经由内部 websocket 客户端 `confirm_no_logistics` 执行 —— `:397`
  3. 卡券层开关 `use_no_logistics_form` —— `backend-web/app/schemas/cards.py:15`、`backend-web/app/services/card_mutation_service.py:92`
- **上游依赖**：内部服务调用 `websocket_client.confirm_no_logistics`（多服务架构）。
- **本项目现状**：无。HEAD 自动发货总是"确认发货 + 发送内容"。
- **轻量移植可行性**：单机需直接调用闲鱼确认发货 API；价值有限。不建议。
- **可信度**：高

---

## 与 PM 假设的冲突（本领域）

1. **"HEAD 没有黑名单"不完全成立**：HEAD 有买家级全局黑名单，且因过滤点在自动发货之前（`XianyuAutoAsync.py:8654` → `:8846`），它同时拦截自动回复与自动发货；缺的是商品级/账户级分层与开关语义。
2. **"发货链路只缺补发"低估了安全面**：HEAD 的第三方 API 复用带卖家 Cookie 的 session（A10），属于现网风险，不是"缺功能"。
3. **上游"自动发货"并非单点能力**：它是规则引擎 + 预检 + 关单 + 只发卡券 + 补发 + 结果回写的一整套，逐项移植时必须明确取舍，不能按"移植自动发货"整体估算。

## 未核实

- 上游自动评价所调用的闲鱼评价 API 当前是否仍可用（仅读代码，未联调）。
- `close_order_by_seller` 在 2026 年是否仍被平台接受（未联调）。
- 上游 `delivery_result` 的完整字段集合（只读了读写函数，未追全部写入点）。
