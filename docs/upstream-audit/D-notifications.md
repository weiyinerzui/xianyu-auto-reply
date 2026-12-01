# 域 D — 通知系统取证表

取证 agent:实施/取证 agent(D 域) | 基线:HEAD = `ded4e8f`,上游 = `upstream/main` = `78c46e3`
方法:`git show upstream/main:<path>` 读上游实现,`grep`/`read` 核实本项目 HEAD。所有行号为对应文件真实行号。

---

## D1 按事件类型订阅(渠道 × 事件开关)

- **上游是否存在**:是(提交 `1e48313` 引入账号级订阅,`a258fbc` 完善为渠道级+账号级双层)
- **上游实现要点**:
  - 事件类型共 4 种:`chat / delivery / account / monitor`,定义于 `common/services/notification_types.py:15`(`DEFAULT_NOTIFICATION_TYPES`);`monitor`(上新监控)明确不属于账号绑定事件,按任务所属用户选渠道(`notification_types.py:16-17`)。
  - "渠道 × 事件"开关分两层表达:
    1. **渠道级**:开关存在渠道表的 `config_payload` JSON 内,键为 `notify_types`,创建/更新时严格校验(`backend-web/app/services/notification_channel_service.py:81` `_validate_notify_types`)。
    2. **账号绑定级**:`xy_message_notifications.notify_types` 列,`VARCHAR(64) NOT NULL DEFAULT 'chat,delivery,account,monitor'`,逗号分隔(`common/db/notification_schema.py:27-30`);配套索引 `idx_msg_notify_owner_account_channel_deleted`(`notification_schema.py:38-44`)。
  - 校验器 `normalize_notification_types` 拒绝未知值、按固定顺序去重返回(`notification_types.py:24-50`);历史脏数据回退为全类型并打警告,不静默中断(`notification_types.py:53-67`, `notification_dispatcher.py:75-81`)。
  - 发送侧按开关短路:`notification_dispatcher.py:82-84` —— `"monitor" not in notify_types` 直接跳过该渠道。
  - 表结构自检幂等补列,缺表/缺列/缺索引直接 `RuntimeError` 阻止带病启动(`notification_schema.py:47-125`)。
- **上游依赖**:MySQL + SQLAlchemy(多用户 `owner_id` 体系)、无 Redis、前端页面 `NotificationChannels.tsx`/`MessageNotifications.tsx` 增加开关 UI(`1e48313` stat:+72/+68 行)。
- **本项目现状**:**不支持事件类型订阅**。`db_manager.py:796-805` 的 `message_notifications` 表仅 `cookie_id × channel_id × enabled`(`UNIQUE(cookie_id, channel_id)`),无 `notify_types` 列;`frontend/src/pages/notifications/` 下 grep `notify_types` 零结果。即本项目是"账号 ↔ 渠道"绑定后**全类型发送**,无按事件开关。
- **轻量移植可行性**:**可行,价值高,代码量小**。
  - 方案:`message_notifications` 加一列 `notify_types TEXT DEFAULT 'chat,delivery,account,monitor'`(`db_manager.py` 的建表 + 一条 `ALTER TABLE` 迁移,可放 `db_manager.py` 的 upgrade 序列,参考其现有 `upgrade_notification_channels_types`,`db_manager.py:1297`);发送入口 `XianyuAutoAsync.send_notification`/`send_token_refresh_notification`/`send_delivery_failure_notification`(`XianyuAutoAsync.py:4089/4756/4962`)在遍历渠道时按类型过滤。
  - 事件类型可先只做 3 种(`chat/delivery/account`),`monitor` 上游是给商品监控用的(E5),本项目无监控可暂不引入。
  - 代码量:后端 ~40-60 行(DDL 迁移 + 过滤函数),前端 `MessageNotifications.tsx` ~50-80 行(checkbox 组)。
  - 风险点:历史行默认全开,需确认默认值语义与用户预期一致。
- **可信度**:高(读过上游校验器、schema、dispatcher 及 HEAD 表结构/发送代码)

---

## D2 可编辑通知模板

- **上游是否存在**:是(`2b95816` 引入,`565df70` 收敛)
- **上游实现要点**:
  - 模板按事件类型共 4 份,存于渠道 `config_payload` 的 `chat_template / delivery_template / account_template / monitor_template` 键(`common/utils/notification_template.py:11-16`)。
  - 占位符语法 `{{variable}}`,正则 `_PLACEHOLDER_RE`(`notification_template.py:74`);校验规则:非 `{{var}}` 形态的花括号报错、未知变量报错(`notification_template.py:77-93`)。
  - 模板变量白名单:`chat` 9 个(account/buyer_nick/message/item_id/chat_id/time 等)、`delivery` 13 个(+order_id/amount/quantity/result)、`account` 10 个(+title/detail/verification_url)、`monitor` 13 个(task_name/price/seller_credit 等),见 `notification_template.py:18-72`。
  - 渲染缺失变量填 `"未知"`,模板缺失/非法时回退系统默认正文并打警告(`notification_template.py:120-143`);渲染是纯字符串替换,无注入面。
  - 入库前校验:`notification_channel_service.py:80` `_validate_template_config` 在 create/update 时拒绝非法模板。
  - `2b95816` 同时带单元测试 `common/tests/test_notification_template.py`(72 行)与 dispatch 测试(194 行,后被 `565df70` 移除)。
- **上游依赖**:无新依赖;纯 `re` + JSON 字段;前端 `NotificationChannels.tsx` 模板编辑(+167 行,`2b95816`)。
- **本项目现状**:**无模板能力**。`frontend/src/pages/notifications/NotificationChannels.tsx` grep `template` 零结果;`XianyuAutoAsync.py` 的 `_send_dingtalk_notification` 等 7 个发送函数(`XianyuAutoAsync.py:4310-4724`)接收已拼好的 `message` 字符串,正文硬编码在各调用点(如 `notification_msg` 拼接处)。
- **轻量移植可行性**:**可行,性价比高**。上游模板模块本体仅 143 行且零依赖,几乎可整文件移植:放到 `utils/notification_template.py`,渲染挂进 `XianyuAutoAsync.py` 各 `notification_msg` 拼接点,模板存 `notification_channels.config`(本项目该列本就是 TEXT/JSON,`db_manager.py:762`)。代码量:模板模块 ~150 行(可直接搬运改 import)+ 调用点改造 ~30-50 行 + 前端编辑框 ~80-120 行。风险点:本项目 `account` 事件的上下文变量(如 `verification_url`)与上游未必同名,需对齐变量白名单;老配置无模板键时回退默认正文,兼容无痛。
- **可信度**:高(通读 `notification_template.py` 全文及 HEAD 发送链路)

---

## D3 通知冷却 / 去重

- **上游是否存在**:是(`a258fbc` 重构为共享冷却组件)
- **上游实现要点**:
  - `common/utils/notification_cooldown.py:8-57` `NotificationCooldown`:`reserve(key, cooldown)` 返回唯一占位对象,发送中(`_pending`)或成功冷却未结束均返回 `None` 即跳过(:17-39);`finish(key, reservation, sent)` **仅 sent=True 才写入冷却**,失败只释放占位(:41-56)。
  - `chat:` 前缀的成功记录 1 小时后清理,账号类事件冷却可更长(`notification_cooldown.py:28-31`)。
  - 进程级注册表 `get_notification_cooldown(account_id)`(`notification_cooldown.py:59-68`),用 `threading.Lock`,为多线程/多事件循环共享设计。
  - 使用方 `websocket/app/services/xianyu/notification_manager.py:37-40`:聊天冷却 300s、token 刷新异常冷却 10800s(3 小时);:74 reserve → :127 finish 闭环。
- **上游依赖**:无(纯内存 + 标准库)。
- **本项目现状**:**有等价能力,单实现内有 3 处差异**:
  - 冷却状态在 `XianyuLive` 实例上:`XianyuAutoAsync.py:864-867` `last_notification_time` dict + `notification_lock`(asyncio.Lock);聊天冷却 300s(:865)、token 刷新冷却 `18000`(:866)。
  - 差异 1(**疑似 bug**):`XianyuAutoAsync.py:866` 注释写"Token刷新异常通知冷却时间:**3小时**",但值 `18000` 秒 = **5 小时**。上游同语义值为 `10800` 秒 = 3 小时(`notification_manager.py:40`)。
  - 差异 2:本项目在**发送前**就写入 `last_notification_time`(`XianyuAutoAsync.py:4125`),发送失败不回滚 → 失败也占冷却位;上游是成功才冷却(`finish(sent=True)`)。
  - 差异 3:上游用"占位对象"防并发重入,本项目用 asyncio.Lock 串行化检查+写入,单进程 asyncio 下等价。
- **轻量移植可行性**:**不需要移植组件,建议只修 1 行**——把 `XianyuAutoAsync.py:866` 的 `18000` 改 `10800`(或改注释),视 PM 对 3h/5h 的取舍。"失败也冷却"语义是否要改成上游的"成功才冷却",属产品决策,改动 ~10 行。
- **可信度**:高

---

## D4 支持的通知渠道及发送实现位置

- **上游是否存在**:是
- **上游实现要点**:
  - 渠道分发注册表:`common/utils/notification_dispatch.py:39-51`,支持 `ding_talk/dingtalk`(别名)、`feishu/lark`(别名)、`bark`、`webhook`、`wechat/wechat_work/wecom`(企业微信,别名)、`telegram`、`pushplus`,及独立的 `email` 分支(:52-53)。共 **9 类渠道**。不支持的渠道抛 `ValueError`(:57),失败如实返回 False(:59-60)。
  - HTTP 类渠道实现集中在 `common/utils/notification_http.py`(302 行):钉钉加签 HMAC(:59-68)、Markdown 换行补两空格保排版(:70-75)、统一响应业务码校验 `_response_succeeded`(:18-37,无效 JSON/缺状态字段按失败)。
  - 邮件渠道在 `common/utils/notification_utils.py:97-`(278 行文件):465 端口走 SMTP_SSL、否则可选 STARTTLS(:54-67);`smtplib` 阻塞调用放线程池(`asyncio.to_thread`);收件人被拒时 `SMTPRecipientsRefused` 如实报失败(:76-78);瞬态断连重试一次(:108-110 注释);邮件日志落库(经 `email_log_service`)。
  - 渠道配置兼容读取 `common/utils/notification_config.py:9-44`:兼容旧版"纯 webhook 地址字符串"、JSON 字符串、对象三种形态。
- **上游依赖**:aiohttp、pydantic(TypeAdapter);MySQL(email_log 表);无 Redis、无第三方 SDK。
- **本项目现状**:**已支持 7 类渠道**,发送实现为 `XianyuLive` 实例方法:`XianyuAutoAsync.py:4310`(钉钉)/`4357`(飞书)/`4432`(Bark)/`4510`(邮件)/`4643`(webhook)/`4694`(微信)/`4724`(Telegram),分发 `match` 在 `XianyuAutoAsync.py:4173-4193`。
  - **缺 `pushplus`** 渠道(全仓 grep 零结果)。
  - **残留不一致**:表 CHECK 约束允许 `qq`(`db_manager.py:760`),但发送端 `match` 无 `qq` 分支,实际落入 `_` default 打日志"不支持的通知渠道类型"(`XianyuAutoAsync.py:4192`)——`qq` 是永远发不出去的死配置项。
  - 本项目消息通知只在 WS 在线时由 `XianyuLive` 发送;账号离线时 `reply_server.py:1831-1833` 承认"找到通知配置,但需要账号实例才能发送"(人脸验证场景),即**离线账号通知不可达**——上游因服务常驻无此问题。
- **轻量移植可行性**:
  - **pushplus:可行,~40-60 行**(一个 `_send_pushplus_notification` async 方法 + match 分支 + 前端类型枚举一项),纯 `aiohttp.post` 到 pushplus token 接口,上游 `notification_http.py` 有现成参照。
  - **qq 死分支:建议清理**(改 CHECK 约束或补实现,PM 决策),~10 行。
  - **离线通知**:依赖重构(通知发送须脱离 `XianyuLive` 实例),不建议在本项目轻量化定位下做。
- **可信度**:高(两侧实现代码均已读)

---

## D5 本项目通知体系现状总览(专项核实)

- 表:`notification_channels`(`db_manager.py:758-766`,type CHECK 含 qq/ding_talk/dingtalk/feishu/lark/bark/email/webhook/wechat/telegram)、`message_notifications`(`db_manager.py:796-805`)。
- 模型总结:**本项目 = 多渠道绑定(一个账号可绑多个渠道),但无事件订阅、无模板、无渠道级 cooldown 配置(冷却常数硬编码)**。PM 的"一个账号一个渠道"假设**不成立**:表结构 `UNIQUE(cookie_id, channel_id)` 表明多对多,`get_account_notifications`(`db_manager.py:3125`)返回列表,发送端 `send_notification` 遍历全部渠道(`XianyuAutoAsync.py:4160-4193` 的 for 循环)。
- 前端:`frontend/src/pages/notifications/` 仅 2 个页面(MessageNotifications.tsx 11.7K、NotificationChannels.tsx 17.9K),上游 7 个文件(含 channelList、config、typeOptions)。
- 冷却:见 D3。路由:reply_server.py 中通知相关路由存在但分散(人脸验证通知 `reply_server.py:1773-1848` 等)。
- **可信度**:高

---

## D 域与 PM 假设相矛盾 / 需注意的事实汇总

1. 本项目**已是多渠道**(账号↔渠道多对多),非"一个账号一个渠道"(D5)。
2. `XianyuAutoAsync.py:866` 注释"3小时"与值 18000s(5小时)矛盾;上游为 10800s(D3)。
3. 本项目通知是"发送前即占冷却位",失败也会吞掉后续重试,与上游"成功才冷却"语义不同(D3)。
4. `qq` 渠道在表约束中允许但发送端不支持,属死配置(D4)。
5. 离线账号的通知(如人脸验证)在本项目不可达,上游无此限制(D4)。
6. 上游通知事件第 4 类 `monitor` 与商品监控(E5)联动,若不移植监控则事件类型只需 3 种(D1)。

## 未能核实的内容

- `backend-web/app/api/routes/notifications.py`(285 行)与 `notification_channel_service.py` 后半部(90-215 行,update/软删除细节)只读了前 90 行,未逐行核对更新流程。
- 上游 `websocket/app/services/xianyu/auto_reply_logs.py` 中通知触发点只看了 `1e48313` diff stat,未读全文。
- 前端 `xianyu-mobile/`(RN 端)通知页未读(超出本项目参照价值)。
