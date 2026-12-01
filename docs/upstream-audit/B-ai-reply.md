# 领域 B：AI / 关键词回复 —— 上游能力审计

- 上游：`zhinianboke/xianyu-auto-reply`，`upstream/main` = `78c46e3928d8639514f228d519b4f1cca4b795d0`
- 本项目：HEAD = `ded4e8f`
- 方法：`git show upstream/main:<path>` 字节级导出后逐行阅读；行号与上游一致。
- 可信度分级：高 = 读过实现；中 = 只读 commit/路由；低 = 仅凭命名推断。

## 汇总

| 编号 | 能力 | 上游 | 本项目 | 建议 | 优先级 |
|---|---|---|---|---|---|
| B1 | 人工回复后暂停 AI（买家+商品维度） | 是 | 仅会话级 | 建议补齐维度 | 高 |
| B2 | AI 启用时间段 | 是 | 无 | 建议移植 | 中 |
| B3 | 默认回复多类型（text / api / 定位） | 是 | 全局 API + 文本 | 部分借鉴 | 中 |
| B4 | 远程地址消息（位置卡） | 是 | 无 | 不适用 | 低 |
| B5 | AI 生成前确认消息 | 是 | 无 | 建议移植 | 中 |
| B6 | 关键词多规则优先级排序 | 是 | 行序先到先得 | 建议移植 | 中 |
| B7 | 已下单用户禁止 AI 回复 | 是 | 无 | 建议移植 | 高 |
| B8 | 禁止回复闲鱼官方机器人 | 是 | 无 | 建议移植 | 高 |
| B9 | 商品知识库 / 记忆 | 否 | **领先** | 不移植，反向输出 | — |
| B10 | 意图分类 | 是（本地关键词） | 本地关键词（更多词） | 无需移植 | — |
| B11 | AI 上下文条数 | 20 条 | 20 条 | 无差异 | — |

---

## B1 人工回复后暂停 AI（#288）

- **线索编号 / 名称**：B1 人工回复后暂停 AI 回复
- **上游是否存在**：是（commit `de36c79`，`feat: 支持人工回复后暂停AI回复 (#288)`）
- **上游实现要点**
  1. 暂停管理器同时维护两套状态：`paused_chats`（会话级）与 `paused_ai_contexts`（键为 `(cookie_id, buyer_id, item_id)` 三元组）—— `websocket/app/services/xianyu/resource_manager.py:19-38`
  2. 三元组暂停写入 `paused_ai_contexts[(cookie_id, buyer_id, item_id)] = pause_until` —— `:55-80`
  3. `is_ai_reply_paused(cookie_id, buyer_id, item_id)` 与剩余时间查询 —— `:103-118`
  4. 卖家发人工消息时触发暂停：先取内存中最近买家上下文，缺失则从自动回复日志表反查最近一条真实买家消息兜底 —— `websocket/app/services/xianyu/auto_reply_ai.py:179-226`、`:228-289`
  5. 开关与时长来自 AI 设置：`manual_reply_ai_pause_enabled`、`manual_reply_ai_pause_minutes`（默认 10 分钟）—— `:194-197`
  6. AI 生成前二次校验：暂停中直接返回 `None`，并写入 `decision_reason="manual_reply_ai_paused"` 类日志 —— `websocket/app/services/xianyu/ai_reply_engine.py:805-815`；`auto_reply_ai.py:76-93`
- **上游依赖**：自动回复日志表（用于兜底反查）、AI 设置字段、无 Redis。
- **本项目现状**：**部分等价，维度更粗**
  - `AutoReplyPauseManager` 存在，但只有会话级 `paused_chats` —— `XianyuAutoAsync.py:40-105`
  - 暂停时长路由 —— `reply_server.py:3786-3836`
  - 没有 `(cookie_id, buyer_id, item_id)` 维度，卖家在同会话换商品/换买家时无法精确恢复。
- **轻量移植可行性**
  - 在现有 `AutoReplyPauseManager` 增加 `paused_ai_contexts` 字典与 `is_ai_reply_paused`；在卖家人工发送路径写入三元组；在 `ai_reply_engine.generate_reply` 入口与 HEAD 的 `get_ai_reply` 前检查。
  - 兜底反查可复用 `auto_reply_message_logs`（`db_manager.py:545-563`），按 `chat_id` 取最近一条 `sender_user_id` 非卖家记录。
  - 代码量估算：90～130 行。
  - 风险：低；需注意"同一买家多商品"时不要误暂停全部会话。
- **可信度**：高

---

## B2 AI 启用时间段

- **线索编号 / 名称**：B2 AI 启用时间段（北京时间，支持跨天）
- **上游是否存在**：是
- **上游实现要点**
  1. 时间范围判断 `_is_time_in_range(start, end)`，支持 `HH:MM` / `HH:MM:SS` —— `websocket/app/services/xianyu/ai_reply_engine.py:325-355`
  2. 跨天处理：`start > end` 时按 `current >= start or current <= end` —— `:348-352`
  3. 配置缺失或解析异常时**放行**（返回 True），避免因配置错误完全停止 AI —— `:327-328`、`:353-355`
  4. `is_ai_enabled` 依次检查：账号存在 → `ai_enabled` → 必填项完整 → 时间段 —— `:357-384`
  5. 时区固定北京时间 `timezone(timedelta(hours=8))` —— `:332-334`
- **上游依赖**：AI 设置字段 `ai_time_range_start` / `ai_time_range_end`；后台保存校验（`backend-web/app/services/ai_reply_service.py:38-39,134-137`）。
- **本项目现状**：无。HEAD 全仓 grep `ai_time_range` / `启用时间段` 为 0；`ai_reply_settings` 表没有该字段。
- **轻量移植可行性**
  - 加 2 个设置字段 + 一个 15 行的时间判断函数；在 HEAD `get_ai_reply`（`XianyuAutoAsync.py:8394` 调用）入口判断。
  - 代码量估算：40～60 行（含前端输入框）。
  - 风险：低。注意 HEAD 是 SQLite 且时区可能跟随系统，需显式用 `UTC+8`。
- **可信度**：高

---

## B3 默认回复多类型（text / api / 定位）+ 降级链

- **线索编号 / 名称**：B3 默认回复类型化与降级
- **上游是否存在**：是
- **上游实现要点**
  1. 回复优先级链：关键词 → AI → 默认回复；每步失败落入下一步 —— `websocket/app/services/xianyu/auto_reply_service.py:140-198`
  2. 默认回复按 `reply_type` 分流：`external_contact` → 远程定位；`api` → 远程 API；其余 → 文本 —— `websocket/app/services/xianyu/auto_reply_defaults.py:72-100`
  3. API 默认回复带 Redis 分布式锁，防止同一 `(cookie, chat)` 并发重复调用；Redis 异常时降级直调 —— `:118-190`
  4. API 调用与解析：`call_reply_api` —— `websocket/app/services/xianyu/auto_reply_remote.py:43`
  5. URL 校验防 SSRF：仅 http/https，解析所有 A/AAAA 记录，拒绝 private/loopback/link-local/reserved/multicast/unspecified —— `common/utils/default_reply_api.py:26-73`
  6. 超时归一：默认 80s，范围 1～120s —— `:20-23`、`:76-88`
  7. 响应解析兼容 JSON（`success/reply/data/content/message`）与纯文本，非 200 直接失败 —— `:91-140`
- **上游依赖**：Redis（可降级）、aiohttp、账号/商品维度默认回复配置。
- **本项目现状**：**部分能力已有，但形态不同、少了安全校验**
  - 全局 API 回复：`get_api_reply` 固定 POST 到 `AUTO_REPLY['api']['url']`，期望 `{code:200, data:{send_msg}}` —— `XianyuAutoAsync.py:8045-8094`
  - 降级链：API → 关键词 → AI → 默认文本 —— `XianyuAutoAsync.py:8366-8401`
  - 默认文本支持图片 + 文本、`reply_once`、`default_reply_records` —— `db_manager.py:700-760`
  - 缺失：无 SSRF 校验、无超时归一、无按商品/账号配置 API、无 `external_contact` 类型；且 API 请求复用带 Cookie 的 session（见 A10）。
- **轻量移植可行性**
  - 不建议整体照搬三类型。建议只做两件事：① 给现有 `AUTO_REPLY['api']` 加 URL 校验 + 超时归一 + 多字段解析；② 允许按商品覆盖 API URL。
  - 代码量估算：80～120 行。
  - 风险：中（现有 API 返回格式 `{code, data.send_msg}` 已被用户使用，需兼容而不是替换）。
- **可信度**：高

---

## B4 远程地址消息（位置卡）

- **线索编号 / 名称**：B4 外联定位消息
- **上游是否存在**：是
- **上游实现要点**
  1. 协议常量 `xianyu-location-envelope-v1`、消息类型 `xianyu_location_message` —— `common/services/remote_location_message_api.py:22-23`
  2. 调用远程接口获取位置卡内容（标题/副标题/经纬度/链接）—— `:58-160`
  3. 响应结构强校验 `_validate_response_message`，并做密钥脱敏 `_redact_secret` —— `:241-288`
  4. 前端字段校验：远程 URL、定位名（≤255）、标题（≤128）、副标题（≤255）、经纬度范围 —— `common/utils/default_reply_location.py:9-43`
  5. 测试接口与地址解析（含 IPv4/IPv6 多地址尝试）—— `:202-240`、`:289-330`
- **上游依赖**：用户自建远程定位服务、公网 URL、个人设置中的 `location_chat.remote_url` / `remote_secret_key`。
- **本项目现状**：无（`location_message` / `xianyu_location` 全仓 grep 为 0）。
- **轻量移植可行性**：不适用单机轻量场景（需要额外远程服务）。不建议。
- **可信度**：高

---

## B5 AI 生成前确认消息

- **线索编号 / 名称**：B5 AI 生成前先回一句"收到，稍等一下"
- **上游是否存在**：是
- **上游实现要点**
  1. 配置规范化：默认文案「收到，稍等一下」、默认冷却 30 分钟、文案 ≤200 字、冷却 1～1440 分钟；异常配置自动停用 —— `common/utils/ai_pre_reply_settings.py:7-23`
  2. `send_ai_pre_reply` 在模型生成前发送确认消息，并跟踪买家是否已读/回复 —— `websocket/app/services/xianyu/ai_pre_reply.py:112-190`
  3. 冷却用 Redis 锁，key 为 `ai_pre_reply:cooldown:<sha256(scope)>` —— `:129-148`
  4. 引擎钩子：`before_generation` 且 `ai_pre_reply_enabled` 时才触发 —— `websocket/app/services/xianyu/ai_reply_engine.py:946-948`
  5. 接入点：`auto_reply_ai.py:146` 与 `auto_reply_chat.py:412`（回执处理）
- **上游依赖**：Redis（仅用于冷却；单进程可用内存字典替代）、消息回执机制。
- **本项目现状**：无（`ai_pre_reply` / `生成前确认` 全仓 grep 为 0）。
- **轻量移植可行性**
  - 建议简化移植：只发确认语 + 进程内冷却（`dict[(cookie, chat)] = ts`），不做回执跟踪。
  - 落地：`get_ai_reply` 实际调用 LLM 前发送。
  - 代码量估算：50～70 行。
  - 风险：低；注意与"关键词命中"分流，避免关键词回复也发确认语。
- **可信度**：高

---

## B6 关键词多规则优先级排序

- **线索编号 / 名称**：B6 关键词命中排序
- **上游是否存在**：是
- **上游实现要点**
  1. 同一范围内显式排序，避免依赖数据库顺序/排序规则 —— `websocket/app/services/xianyu/auto_reply_keywords.py:286-330`
  2. 类型优先级：图片 30 > 站外联系方式 20 > API 15 > 文本 10 —— `websocket/app/services/xianyu/auto_reply_service.py:84-89`
  3. 同类型内"命中的关键词行更长者优先"（更具体）—— `auto_reply_keywords.py:298-330`
  4. 最终以原始列表下标兜底，保证确定性 —— 同文件 `:294`、`:330`
  5. 商品级规则始终先于通用规则（分两个循环）—— `:75-90`、`:158-168`
- **上游依赖**：无新依赖。
- **本项目现状**：商品级优先已有，但**无类型优先级、无最长匹配**
  - 商品级循环 → 通用循环 —— `XianyuAutoAsync.py:3706-3776`
  - 命中即返回，顺序完全取决于 `get_keywords_with_type` 的 SELECT 行序（无 ORDER BY）—— `db_manager.py:2396-2417`
  - 结果：同一句话命中"图片关键词"和"文本关键词"时，谁先入库谁生效，行为不可预期。
- **轻量移植可行性**
  - 在 `get_keyword_reply` 取到列表后加一个排序函数（类型权重 + 命中长度 + 原下标），~40 行。
  - 风险：低；可能改变用户既有"先配先生效"的预期，需要发布说明。
- **可信度**：高

---

## B7 已下单用户禁止 AI 回复

- **线索编号 / 名称**：B7 `ai_reply_block_ordered_users`
- **上游是否存在**：是
- **上游实现要点**
  1. 账号开关 `ai_reply_block_ordered_users`（默认 False）—— `common/models/xy_account.py:118-121`
  2. AI 回复前检查：开关开启则查该买家在当前账号下是否有订单，有则跳过 AI —— `websocket/app/services/xianyu/auto_reply_ai.py:60-69`
  3. 订单存在性查询显式排除 `account_id` / `buyer_id` 为空的脏数据 —— `:291-320`
  4. 跳过 AI 后**不 return 整条消息**，而是返回 `None` 让流程落到默认回复（售后场景仍有人工兜底话术）—— `:69`
  5. 后台开关路由 —— `backend-web/app/api/routes/cookies.py:853-856`、`backend-web/app/services/account_service.py:653-659`
- **上游依赖**：订单表 `XYOrder`、账号字段。
- **本项目现状**：无（`block_ordered` / `已下单用户禁止` 全仓 grep 为 0）。HEAD 的 `orders` 表有 `buyer_id` + `cookie_id`（`db_manager.py:596-611`），具备实现条件。
- **轻量移植可行性**
  - `ai_reply_settings` 或 `cookies` 加一个布尔字段；`get_ai_reply` 入口前执行 `SELECT 1 FROM orders WHERE cookie_id=? AND buyer_id=? LIMIT 1`。
  - 代码量估算：25～40 行。
  - 风险：低。注意 HEAD 的 `orders` 可能只在收到订单消息时写入，历史订单缺失会导致判断不准（需说明）。
- **可信度**：高

---

## B8 禁止回复闲鱼官方机器人 / 系统通知

- **线索编号 / 名称**：B8 官方机器人识别
- **上游是否存在**：是
- **上游实现要点**
  1. 官方机器人 ID 集合 `{"2223046249624"}`、系统通知 ID 集合 `{"2222880673631"}` —— `common/utils/xianyu_official_accounts.py:13-14`
  2. ID 标准化：去空白、去 `@goofish` 后缀 —— `:17-26`
  3. 发送前校验 `ensure_xianyu_message_recipient`，命中直接抛中文错误 —— `:46-57`
  4. 报文级校验 `message_targets_official_robot`：遍历 `body[].actualReceivers` —— `:60-84`
  5. 用途：避免把自动回复发给平台机器人，触发风控或无效消息。
- **上游依赖**：无。
- **本项目现状**：无（`官方机器人` / `official_account` 全仓 grep 为 0）。HEAD 收到系统通知时可能进入通用消息处理。
- **轻量移植可行性**
  - 加一个常量集合 + 两个判断函数，在 `handle_message` 早期与 `send_msg` 前各校验一次。
  - 代码量估算：40～60 行。
  - 风险：低；需允许配置追加 ID。
- **可信度**：高

---

## B9 商品知识库 / 记忆（本项目领先）

- **线索编号 / 名称**：B9 商品知识库
- **上游是否存在**：**否**。`git grep -lni "knowledge_base|知识库|FAQ" upstream/main -- "*.py"` 无结果。
- **上游现状**：上游 AI 回复主要依赖商品标题/详情 + 平台话术，没有"商品知识库"概念；`common/models/` 下只有 `ai_chat_message`、`ai_listing_config`、`ai_listing_task`、`auto_reply_message_log` 等。
- **本项目现状（领先）**
  1. `item_info.knowledge_base` 字段 + `kb_version` / `kb_source` —— `db_manager.py:662`、`:5171-5179`
  2. 知识库读写：`get_item_knowledge_base` / `save_item_knowledge_base` / `get_item_info_with_kb` / 导入导出 —— `db_methods_kb.py:4-130`
  3. 知识库构建器：草稿结构、去内部文本、版本号、合并人工知识 —— `utils/knowledge_base_builder.py:52-236`
  4. 另有 `customer_profiles`、`agent_lessons`、`strategy_templates` 等记忆/策略表 —— `db_manager.py:501-503`
- **结论**：无需从上游移植；反而应作为"本项目独有能力"向上游/PM 汇报。
- **可信度**：高

---

## B10 意图分类

- **线索编号 / 名称**：B10 本地关键词意图分类
- **上游是否存在**：是（本地关键词，非 LLM）
- **上游实现要点**：`detect_intent` 价格词 → `price`，技术词 → `tech`，否则 `default` —— `websocket/app/services/xianyu/ai_reply_engine.py:280-317`
- **本项目现状**：同为本地关键词，且词表更全（增加 `退款/退货/售后/投诉/没到账/用不了` 等）—— `ai_reply_engine.py:147-176`
- **结论**：本项目略强，无需移植。
- **可信度**：高

---

## B11 AI 上下文条数

- **上游**：取最近 20 条 `AIChatMessage` —— `websocket/app/services/xianyu/ai_reply_engine.py:818-826`
- **本项目**：`get_conversation_context(..., limit=20)` —— `ai_reply_engine.py:659`
- **结论**：无差异，无需处理。
- **可信度**：高

---

## 与 PM 假设的冲突（本领域）

1. **"HEAD 有 AutoReplyPauseManager"成立，但只到会话级**：上游 #288 的价值在 `(cookie_id, buyer_id, item_id)` 三元组与"从日志兜底反查上下文"，HEAD 两样都没有（`resource_manager.py:38,55-118` vs `XianyuAutoAsync.py:40-105`）。
2. **"时间段外会降级回复"不是独立配置**：上游只是 `is_ai_enabled()` 返回 False 后自然落到默认回复（`auto_reply_service.py:178-198`），没有专门的"时段外话术"。
3. **"默认回复 API"不是简单 HTTP**：上游有 SSRF 防护、超时归一、多格式解析（`default_reply_api.py:26-140`）；HEAD 只是裸 POST 且复用带 Cookie 的 session。
4. **本项目并非全面落后**：商品知识库（B9）与意图词表（B10）领先上游。

## 未核实

- 上游 `ai_pre_reply` 的"回执/已读"机制在单机无 Redis 时是否可裁剪而不影响主流程（只读代码，未运行）。
- 上游 `external_contact` 定位消息的实际平台兼容性（依赖用户自建服务，未联调）。
- HEAD `orders` 表的历史完整性（决定 B7 判断准确率），未做数据抽样。
