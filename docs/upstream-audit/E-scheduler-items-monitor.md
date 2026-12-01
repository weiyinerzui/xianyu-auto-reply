# 域 E — 定时任务 / 商品管理 / 商品监控取证表

取证 agent:实施/取证 agent(E 域) | 基线:HEAD = `ded4e8f`,上游 = `upstream/main` = `78c46e3`

---

## E1 上游 scheduler 任务类型全清单

- **上游是否存在**:是。`scheduler/app/services/scheduler/` 下共 **26 个任务相关文件**(22 个 `*_task.py` + 2 个 queue 取数模块),整个 `scheduler/app/` 46 文件。调度配置存 `xy_scheduled_tasks` 表(task_code/interval_seconds/enabled,`common/services/scheduled_task_config_service.py:14`),间隔为整数秒、1~2147483647 校验(:30-31),改配置即时生效(实时查库)。
- **任务清单**(来源:各文件头部 docstring,均已读):
  | 任务文件 | 功能 | 周期(docstring) |
  |---|---|---|
  | api_cookie_renew_task | 接口方式续期 Cookie,差异覆盖更新 | 10 分钟 |
  | auto_order_queue / auto_order_task | 采集商品自动下单(队列取数+拍下) | 定时 |
  | auto_relist_task | 卖出自动重新上架(委托 common 服务) | 定时 |
  | cleanup_browser_data_task | 清理禁用账号浏览器数据(>10天) | 10 分钟 |
  | cleanup_unconfigured_browser_data_task | 清理未配密码账号浏览器数据 | 3 小时 |
  | close_notice_task | 关闭账号消息通知(默认禁用) | 10 分钟 |
  | cookies_refresh_task | 浏览器注入 Cookie 续期,失败10次跳过 | 定时 |
  | day_switch_task | 跨天重置商品擦亮标记(**依赖 Redis** 存平台日) | 60 秒 |
  | db_backup_task | 全库备份 .sql.gz,日志表仅结构 | 1 小时 |
  | delivery_timeout_task | 自动发货 unknown 状态超 5 分钟置 timeout | 定时 |
  | dm_send_task | 采集商品自动发私信 | 定时 |
  | fetch_items_task | 定时拉取商品列表 upsert | 定时 |
  | fetch_orders_task | 定时拉取订单(ALL/NOT_SHIP 两模式) | 定时 |
  | image_cleanup_task | 清理已删卡券/素材遗留图片 | 20 分钟 |
  | listing_monitor_task | 商品监控采集(见 E5) | 定时 |
  | login_renew_task | 登录状态检查+续期,Session 过期触发密码登录 | 10 分钟 |
  | polish_task | 商品自动擦亮 | 定时 |
  | rate_task | 定时补评价,10 分钟冷却 | 定时 |
  | red_flower_task | 定时求小红花 | 定时 |
  | redelivery_task | 定时补发货 | 定时 |
  | scheduled_publish_task | 商品定时发布(委托 common) | 定时 |
  | security_frequency_task / security_log_cleanup_task | 安全频率审计/安全日志清理 | 定时 |
  | seller_fill_queue / seller_fill_task | 采集商品卖家ID补全 | 定时 |
  | token_captcha_renewal + token_renewal_task | IM Token 续期(风控时调滑块) | 定时 |
- **上游依赖**:MySQL/SQLAlchemy 全家桶;`day_switch_task` 依赖 Redis;auto_order/seller_fill 有用户级公平配额模块;多任务依赖 websocket 服务 internal HTTP 接口(跨服务调用)。
- **本项目现状**:见 E2。
- **可信度**:高(26 个文件 docstring 全部读过)

---

## E2 上游有而本项目没有的任务类型

- **本项目现状**(已核实):`utils/scheduler/global_runner.py:21-22` 的 `_TASK_EXECUTORS` 只注册 **2 个任务**:`db_backup`、`delivery_timeout`(`task_executors.py:24/88`),runner 每 60s 轮询配置(`global_runner.py:65-82`)。
  - **孤儿配置**:`scheduled_task_service.py:23-29` `DEFAULT_CONFIGS` 声明了 5 个 task_code,其中 `token_renewal`、`cookie_refresh`、`cleanup` **没有对应 executor**,配置可见但永不执行;`token_renewal/cookie_refresh` 实际由 `XianyuLive` 每账号自管(`XianyuAutoAsync.py:887` `cookie_refresh_interval = 1200`,注释"1小时=3600秒"**亦与值 1200s=20分钟 矛盾**)。
  - **上游有而本项目没有**(按单人轻量标准分层):
    - *可能对单人有价值*:**fetch_orders**(订单定时拉取)、**polish_task**(擦亮)、**redelivery**(补发货)、**rate**(补评价)、**red_flower**(求小红花)、**listing_monitor**(E5)、**fetch_items**(E6)、**image_cleanup**(本地 static/uploads 图片孤儿清理)。
    - *对单人无价值/不移植*:auto_order、dm_send、seller_fill(采集-下单-私信商业链路)、cookies_refresh/login_renew/api_cookie_renew(依赖浏览器/密码登录体系)、day_switch(依赖 Redis)、cleanup_browser_data×2(依赖上游 browser_data 目录结构)、security_*、scheduled_publish、token_captcha_renewal(依赖 internal 滑块接口)。
  - 注意:polish/rate/red_flower/redelivery 这几个任务的业务 API(擦亮、评价、小红花)在本项目 `XianyuAutoAsync.py` 里**不是完全没有**——确认结果:grep "擦亮/red_flower/小红花" 仅命中 `XianyuAutoAsync.py:9045-9046`(小红花消息"不处理"),即本项目确实无这些自动化任务。
- **轻量移植可行性**:单任务移植成本低(HEAD 的 global_runner 注册制就是为此设计的,加 executor + DEFAULT_CONFIGS 一行即可);每个任务预估 80-200 行。**但每个任务都依赖对应的闲鱼 API 封装**,本项目需先补 API 调用(如擦亮接口),实际工作量在 API 层而非调度层。建议 PM 按需求优先级挑 1-2 个(候选:polish、redelivery)。
- **可信度**:高(HEAD executor/配置/global_runner 全文读过)

---

## E3 卖出后自动重新上架(auto_relist)

- **上游是否存在**:是(提交 `6601180`"非鱼小铺用户卖出自动上架"引入)
- **上游实现要点**:
  - 两张表:`xy_auto_relist_rules`(规则:素材、账号、价格策略)+ `xy_auto_relist_events`(事件状态机),另有迁移辅助表,`common/db/auto_relist_schema.py:11-70`,唯一键 `uk_auto_relist_material`/`uk_auto_relist_rule_order`(:168-170)。
  - 事件状态机:`pending/claimed/checking/publishing/retry/migration_retry/unknown/reconciling/manual_review`(`common/services/auto_relist_discovery.py:40-51`);发现器扫描已交付订单,幂等创建事件(:21-60)。
  - 执行器 `common/services/auto_relist_task.py`(509 行):**强依赖 Redis** `distributed_lock` 做调度锁与事件租约,:59、:196;lease 续租防多实例抢占(:45-46, :254)。
  - 发布动作复用商品发布服务链(`xianyu_publish_service` 等,F 域),即"卖出→用素材库自动再发一单新品"。
- **上游依赖**:Redis 分布式锁、3 张新表、商品发布全链路、前端规则管理页。
- **本项目现状**:**无**。全仓 grep `auto_relist|relist` 零结果。
- **轻量移植可行性**:**不建议移植**。理由:① 核心"再发布"依赖上游商品发布 payload 构建/媒体上传链路(数百行,F 域),本项目无此基础;② 事件状态机+租约是为多实例 SaaS 设计,单机单人用不上;③ 触发场景(商业铺货)与本项目"个人测试学习"定位不符。若 PM 只想要"卖出后提醒我重新上架",用 D1 的 delivery 事件通知即可覆盖,无需搬运。
- **可信度**:高(读过 discovery 全文前 60 行 + task 结构;rule/lifecycle 服务只读了结构)

---

## E4 商品删除/下架 API 与商品查询性能

- **上游是否存在**:是
- **上游实现要点**:
  - 删除:`common/services/item_delete_service.py` 调 `mtop.alibaba.idle.seller.pc.item.delete`,合并响应 Set-Cookie,令牌过期自动重签重试,支持 HTTP 会话批量删除(文件头 docstring :1-6)。
  - 下架:`common/services/item_offline_service.py` 调 `mtop.alibaba.idle.seller.pc.item.batch.offline`,批量下架(下架≠删除,商品留在卖家后台)(docstring :1-3)。
  - 查询性能(提交 `b4222ff`):`common/db/item_query_indexes.py:7-12` 为商品表补 4 个索引:`idx_cat_created_id`、`idx_cat_account_created_id`、`idx_cat_owner_created`、`idx_item_id`;配套 `common/services/item_query_service.py`(139 行)与卡券选商品页改造(`b4222ff` stat,前端 `useSelectableItems.ts` +122 行)。
- **上游依赖**:mtop API(Cookie 鉴权)+ MySQL 索引;无新外部依赖。
- **本项目现状**:
  - "删除商品"仅删**本地库记录**:`reply_server.py:5078` `delete_item_info`、`:5357` 批量删除,均无平台 API 调用(全仓 grep `mtop.alibaba.idle.seller` 零结果)→ **本项目无平台侧删除/下架能力**。
  - 商品列表拉取:已有 `XianyuAutoAsync.get_item_list_info`(`XianyuAutoAsync.py:9526`,`mtop.idle.web.xyh.item.list`,含重试 :9684/:9692),由 `reply_server.py:5960` 手动调用,无定时任务(见 E6)。
  - 索引:本项目商品表(`item_info`)索引情况未逐一核对(见"未核实")。
- **轻量移植可行性**:
  - 平台侧删除/下架:**可行**,单文件 ~100-150 行(mtop 签名本项目已有 `utils/xianyu_utils.py` 的 generate_sign),挂到现有 items 路由加 DELETE 动作。风险:删除是不可逆操作,误触风险高,建议只做"下架"(可逆)。
  - 索引:价值取决于本项目数据量(单人通常几百商品),SQLite 下收益有限;若做,~20 行迁移。
- **可信度**:高(删除/下架服务读过 docstring+头部;索引文件读过全文;HEAD 侧 grep 已确认)

---

## E5 商品上新/降价监控(listing_monitor)

- **上游是否存在**:是(提交 `b2da458` "#366" 增强,引入 monitor 通知类型)
- **上游实现要点**:
  - **数据来源 = 闲鱼官方 PC 搜索接口,非爬虫、非第三方**:`common/services/xianyu_search_client.py:5-11` —— `mtop.taobao.idlemtopsearch.pc.search`,实测**仅需 sign + 登录 Cookie,无需 bx-ua/bx-umidtoken 风控参数**;token 失效自动重试(:11)。文件 320 行,支持个人卖家/包邮/地区/排序/发布时间/价格筛选(:7, `_build_search_filter` :37-)。
  - 调度:`scheduler/app/services/scheduler/listing_monitor_task.py` docstring —— 读取启用的监控任务(`xy_listing_monitor_tasks`);上新=`create/desc`、降价=`reduce/desc` 排序;按采集页数从第 1 页采集;**账号 Cookie 失败自动切换下一个账号**;采集结果 upsert 到 `xy_listing_monitor_items`(与任务关联);每任务写监控日志 `xy_listing_monitor_logs`(获取/新增/更新数)。
  - 表:models 有 `listing_monitor_task/item/log/category` 4 个模型(git ls-tree);过滤增强 `listing_monitor_filters.py` 102 行(`b2da458`);地区代理校验 `listing_monitor_service.py:307-308`。
  - 通知:命中后走 D1 的 `monitor` 事件类型 + `monitor` 模板(`notification_dispatcher.py:45-120`,变量表见 D2),支持邮件日志记录。
- **上游依赖**:无需浏览器、无需第三方服务(官方搜索接口);表 4 张;前端 `product-monitor/` 组件 + `listingMonitor.ts` API;多账号容错为多用户设计。
- **本项目现状**:**无**。全仓 grep `listing_monitor|monitor`(业务含义)零结果。本项目已有搜索基础设施 `utils/item_search.py`(1600+ 行 `XianyuSearcher`,1542 行 `search_xianyu_items` 函数)可复用其 mtop 签名/请求方式。
- **轻量移植可行性**:**可行,且是 D/E 两域中对单人价值最高的候选之一**(上新/降价提醒)。
  - 最小方案(MVP):1 张表 `listing_monitor_tasks`(keyword、排序类型、采集账号 cookie_id、enabled、价格/地区过滤)+ 1 个定时任务挂进 `utils/scheduler/global_runner`(E2 注册制现成)+ 复用 `item_search.py` 搜索 + 与 D1/D2 通知打通(去重可用内存 dict 记 item_id 首见时间)。先不做 items/logs 明细表、不做分类、不做前端管理页(配置可暂用 reply_server 加一条简单路由)。
  - 代码量:MVP 后端 ~250-400 行 + 前端极简表单 ~100 行;对齐上游完整功能则 1000+ 行。
  - 风险点:① 搜索接口有风控风险(尽管实测无需 bx-ua,频率要克制,建议 ≥10 分钟/次);② "降价"判定需要保存上次价格快照,需要一张 items 明细表或至少 price 缓存(会增加 ~80 行);③ 账号 Cookie 失效时任务静默失败,需接 D 域 account 通知。
- **可信度**:高(search_client 全文读过头部 50 行+行数;task/service 读过结构;通知链路 D 域已核实)

---

## E6 自动获取商品列表(fetch_items)

- **上游是否存在**:是(提交 `909f5ae`)
- **上游实现要点**:
  - `scheduler/app/services/scheduler/fetch_items_task.py`(153 行):遍历启用账号 → 调 `ItemService.fetch_all_items_from_account` upsert;单账号失败不影响其他账号。
  - 并发防护三级:Redis 互斥锁 `item_sync:{account_id}`(与手动同步互斥)→ 不可用时降级无锁 → `(account_id, item_id)` 唯一约束 + 冲突重试兜底(docstring :9-15)。
- **上游依赖**:MySQL、Redis(可降级)、`xy_catalog_items` 表。
- **本项目现状**:**有拉取、无定时**。`XianyuAutoAsync.py:9526` `get_item_list_info`(翻页拉商品,重试完备),`reply_server.py:5960` 手动触发;商品落本地 `item_info` 表。无自动定时 upsert 任务。
- **轻量移植可行性**:**可行且极简**——本质是把已有 `get_item_list_info` 包成 `utils/scheduler/task_executors.py` 里一个 `execute_fetch_items`(遍历在线账号调用,~60-100 行)+ `DEFAULT_CONFIGS` 加一行。风险点:WS 离线账号拉不到(实例不在);写入需走 `db_manager` 现有 upsert(`save_item_info` 类方法,需确认其存在性,见"未核实")。
- **可信度**:高

---

## E 域与 PM 假设相矛盾 / 需注意的事实

1. `scheduled_task_service.py:23-29` 中 `token_renewal/cookie_refresh/cleanup` 三个 task_code **配置存在但无 executor,永不执行**(孤儿配置);token/cookie 刷新实际由 `XianyuLive` 自管,且 `XianyuAutoAsync.py:887` 注释"1小时=3600秒"与值 `1200`(20分钟)矛盾。
2. 本项目商品"删除"只是删本地记录,**无平台侧删除/下架**;上游有完整 API 服务(E4)。
3. E5 商品监控**不依赖爬虫或第三方服务**,数据来自闲鱼官方 PC 搜索接口且实测无需 bx-ua 风控参数——"单人本地能否跑"的答案是**能**,主要约束是调用频率风控。
4. 本项目 `utils/item_search.py`(1600+ 行)与上游 `xianyu_search_client.py`(320 行)是两套独立搜索实现,移植监控时可复用本项目现成的。
5. 上游 `day_switch_task` 等任务依赖 Redis,不是所有 scheduler 任务都能无 Redis 移植。

## 未能核实的内容

- `common/services/item_query_service.py`、`selectable_items.py` 路由未读(b4222ff 只看了 stat 与索引文件)。
- `auto_relist_lifecycle.py` / `auto_relist_utils.py` / `backend-web/app/services/auto_relist_rule_service.py`(551 行)未读,auto_relist 结论基于 discovery/task/schema。
- 本项目 `item_info` 表现有索引与 upsert 方法名(`save_item_info` 等)未逐一核对;E6 落地前需 PM 或下一轮确认。
- `listing_monitor_category` 两文件未读(判断对单人无价值,未展开)。
