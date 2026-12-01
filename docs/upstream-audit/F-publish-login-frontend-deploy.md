# 域 F — 商品发布 / 登录与账号 / 前端体验 / 部署取证表

取证 agent:实施/取证 agent(F 域) | 基线:HEAD = `ded4e8f`,上游 = `upstream/main` = `78c46e3`

---

## F1 AI 生成上架文案(ai_listing_text_generator)

- **上游是否存在**:是(`backend-web/app/services/ai_listing_text_generator.py` 149 行)
- **上游实现要点**:
  - 调用 **OpenAI 兼容 `/chat/completions`** 接口(经 `common/services/ai_text_client.py`,306 行):httpx 调用,区分可重试(408/425/429/5xx,最多重试 2 次,退避 1s)与不可重试(401/403/参数)错误(:31-32);部分模型 content 形态/思考模式不兼容时收到 400 自动降级重试(:6-7);密钥只记长度不记明文(:12)。
  - 内置提示词模板(可被配置 `prompt_template` 覆盖,占位符非法回退内置):生成 N 条 title(≤30 字)/description(≤300 字)/price 的 JSON(`ai_listing_text_generator.py:30-39`);支持分类/成色/固定价或价格区间提示(`_build_hints` :42-54)。
  - 解析:剥 ```json 代码围栏(`_strip_code_fence` :57-64)、解析 `items` 数组、title 截 200/description 截 1500 与素材库字段上限对齐(:25-27, :91-95);单批最多 10 条防截断(:23)。
  - 上层:`ai_listing_runner.py`(批量任务)、`ai_listing_config_service.py`、`ai_listing_task_service.py` + 2 张表(`ai_listing_config/ai_listing_task`)+ 路由 `ai_listing.py`。
- **上游依赖**:httpx;`ai_provider_service`(build_openai_url)读供应商配置表;2 张新表 + 前端页面。
- **本项目现状**:**通用 LLM 调用能力已存在,无"批量商品文案"场景封装**。`utils/llm_compat.py`(50.7K,39 个函数/类)已有 OpenAI/Azure/Gemini URL 构建与兼容层(`build_openai_chat_url` :182 等),`ai_reply_engine.py` 用于聊天回复。grep 无 ai_listing 相关代码。
- **轻量移植可行性**:**技术上可行但价值存疑,建议不移植或仅留档**。理由:① 生成器本体可脱离表/路由单独抽出(~150-250 行:prompt + 调用 + JSON 解析,LLM 调用层换用本项目 `llm_compat` 即可);② 但它是"AI 铺货"商业链路的一环(配合素材库+发布服务),单人自用商品是自己的,无批量生成文案需求;③ 若 PM 认为有价值,最小形态是 `reply_server.py` 加一条 `/ai/generate_listing_text` 路由直接调 ai_reply_engine 的 LLM 通道,~80-120 行。
- **可信度**:高(generator 与 client 前 50 行读过)

---

## F2 Token 获取方式可配置(web / remote)

- **上游是否存在**:是(`7a9cbdd` 个人配置、`5c06cbc` 普通用户配置、`c73ff35`/`7ae9be5` 刷新优化)
- **上游实现要点**:
  - 两种模式:`web`(网页接口 `mtop.taobao.idlemessage.pc.login.token`)/ `remote`(远程接口直接调用),`common/services/token_api_mode.py:27-49`;设置键 `token.api_mode` 存 `system_setting` 表,:27;**每次使用实时查库**,改配置无需重启(:9-11);个人配置优先于系统配置(:5-6)。
  - 远程接口客户端 `common/services/remote_token_api.py`(466 行):`X-API-Key` 请求头(:6);校验返回 `token/device_id`(:7);连通性测试技巧——故意传空 Cookie,若远程只报"Cookie 长度不足"则地址+秘钥已验证通过(:36-60);提供 async/sync 双入口供主流程与滑块线程复用(:8);远程风控结果落 `remote_token_risk_log_service`。
  - 滑块链接刷新 `common/services/captcha/token_refetch.py` 上游 444 行(HEAD 134 行),增量即 api_mode 感知 + 远程风控日志(diff 已核对)。
- **上游依赖**:MySQL(system_setting/user_setting)、aiohttp/requests;远程接口本身是**外部部署的 token 服务**(商业配套)。
- **本项目现状**:**仅 web 模式**。token 刷新:`utils/refresh_util.py:2068` `refresh_token`(网页接口);Cookie HTTP 刷新 `utils/http_cookie_refresher.py:56` `refresh_cookies_via_http`。全仓 grep `api_mode|token.api|remote_url`(token 语义)零结果(仅 captcha orchestrator 有无关的 remote_url 滑块参数)。
- **轻量移植可行性**:**不建议移植 remote 模式**。远程 token 接口是上游 SaaS 的配套服务,单人单机没有"远程 token 源";且本项目滑块/cookie 体系自洽。若 PM 有自建 token 服务的需求再议(届时 ~150-200 行:配置项 + requests 客户端 + 刷新点分支)。
- **可信度**:高

---

## F3 密码登录 / 扫码登录 / 人脸验证成熟度

- **上游是否存在**:是(现状记录,不评估是否移植)
- **上游实现要点**:
  - 密码登录:`backend-web/app/services/password_login/flow.py`(342 行)+ `manager.py`,路由 `password_login.py`(192 行);`common/services/remote_password_login_api.py` 提供远程密码登录 API;滑块侧配合 `websocket/app/services/captcha/password_login_state.py`(106 行)。
  - 扫码登录:`backend-web/app/services/qr_login/manager.py`(445 行)+ 路由 `qr_login.py`(288 行)。
  - 人脸验证:`backend-web/app/services/qr_login/face_verification.py`(176 行):**参照抓包还原的浏览器端流程,纯 API 复现人脸验证链路**——从中转页服务端渲染 HTML 提取 htoken/下一跳/人脸验证二维码,轮询验证结果收集 Cookie 与 unb(文件头 docstring :1-6);另有 `common/services/xianyu_login/face_verification.py` 与路由 `face_verification.py`(472 行)。
- **上游依赖**:浏览器体系(patchright/playwright,cookies_refresh 闭环)、mtop API、滑块服务。
- **本项目现状**:有 `utils/qr_login.py`(17.2K)扫码登录;人脸验证通知链路存在(`reply_server.py:1796-1848`,发送人脸验证通知,`XianyuAutoAsync.py:4756` `send_token_refresh_notification` 带 `notification_type="face_verification"`);**无密码登录**(grep password_login 零结果)。
- **轻量移植可行性**:**本轮不评估**(PM 指示仅记录现状)。备注:人脸验证纯 API 复现的实现思路(从服务端渲染 HTML 提取 token 并轮询)若本项目未来遇到同类中转页可参考。
- **可信度**:中(读了文件行数、路由规模与 face_verification 头部 docstring;flow/manager 未逐行读)

---

## F4 captcha 目录差异对比(上游 vs 本项目)

- **上游是否存在**:是。上游滑块核心在 `common/services/captcha/`(28 个 .py,约 8700 行);`websocket/app/services/captcha/` 下同名文件**只是兼容 re-export 层**(如 `xianyu_slider_stealth.py` 18 行全部是 `from common.services.captcha... import ...`,`websocket/.../captcha/xianyu_slider_stealth.py:6-11`)。
- **清单与体量对比**(逐文件行数核对):
  - **两边都有且行数完全一致(20 个文件)**:`_exports.py`、`browser_features.py`、`concurrency.py`(554)、`drissionpage_motion/slider/tracks.py`、`history_manager.py`、`playwright_touch.py`、`real_mouse_coordinates.py`(240)、`real_mouse_slider.py`(1280)、`remote_timeout.py`、`slider_elements.py`、`slider_stealth.py`(1621)、`strategy_stats.py`、`trajectory.py`、`verification_checker.py`、`weighted_runner.py`、`weighted_scheduler.py`、`win_input.py`、`windows_foreground.py` 等。
  - **上游改动的文件(7 个,行数差)**:
    - `token_refetch.py`:上游 **444** vs HEAD 134 —— 增量 = token.api_mode(web/remote)跟随系统设置实时查库 + 远程 token 风控日志(文件头 diff 核对)。
    - `token_response.py`:上游 88 vs HEAD 61;`websocket_solver.py`:130 vs 112;`remote_solver.py`:101 vs 85;`orchestrator.py`:上游 274 vs **HEAD 320(HEAD 更大)**;`slider_mode.py`:73 vs 65。
  - **上游独有(2 个)**:`token_account_context.py`(49 行,多用户账号上下文,与多租户绑定);`xianyu_slider_stealth.py`(1455 行,"扩展版:在 PlaywrightSliderService 基础上添加密码登录功能",文件头 :1-5)。
  - **本项目独有**:外层 `utils/xianyu_slider_stealth.py`(**4496 行**,比上游 1455 行大得多,HEAD 版本历史独立演化)+ `utils/captcha/` 下 4 个 compat 适配文件(`browser_compat/compat/time_compat/xianyu_compat`)。
  - **上游 `websocket/app/services/browser_search/`(7 文件 1497 行)**:启动搜索专用 Chromium、Playwright 页面搜索(9f988f5"统一浏览器入口"把 backend-web 的搜索统一到 websocket 浏览器入口),本项目无此模块。
- **结论**:滑块核心(轨迹/并发/加权调度等)**两边代码基本同源同版**;上游增量集中在**远程 token 模式(F2)**与**密码登录滑块扩展**两块,均与多用户 SaaS 绑定。
- **轻量移植可行性**:**无需移植**。本项目滑块体系(233K 的 stealth + 31 个 captcha 文件)不落后;上游有意义的增量都依赖本项目没有的远程服务/密码登录体系。
- **可信度**:高(逐文件行数清单化对比 + 关键差异文件头部核对)

---

## F5 前端体验改进点(挑对单人有价值的小改进)

- **上游是否存在**:是。共挑 4 个:
  1. **路由级 Suspense 防整页闪烁(#376,提交 `47a4e1e`)**:`frontend/src/components/layout/MainLayout.tsx` 给 `<Outlet />` 包一层 `<Suspense fallback={<PageLoading />}>`,懒加载页面首载只替换内容区,避免顶层 Suspense 把侧边栏/顶栏整体卸载重建。**改动仅 +5 -1 行**。本项目 `frontend/src/components/layout/MainLayout.tsx:34` 是裸 `<Outlet />`,同样存在此问题。
  2. **侧边栏显示版本号(提交 `dba012b`)**:新增 `frontend/src/store/versionStore.ts`(56 行,zustand):统一缓存 `GET /api/v1/version/current`,**并发请求去重**(inflightRequest 单飞)、失败静默不打扰、`setCurrentVersion` 供检查更新回写;侧边栏与关于页共用。对单人价值:一眼确认部署版本。本项目无 versionStore(`frontend/src/store/` 仅 authStore/uiStore)。
  3. **卡券 API 请求支持买家昵称(#286,提交 `1694b07`)**:仅 `CardFormModal.tsx` **1 行**——卡券请求配置加买家昵称参数。低成本高实用。
  4. **仪表盘/查询优化(`ca31e7a` + `cdfdb36`)**:dashboard 统计查询重构与 `OrderAmountChart` 瘦身;但主体在 MySQL 统计服务层(`dashboard_stats_service.py` 296 行改动),前端只是消费端,对单人 SQLite 场景**参考价值有限**,不列为主要借鉴项。
- **上游依赖**:1/2/3 均为纯前端小改(2 需后端版本号接口,本项目可从 `global_config.yml`/构建号出)。
- **本项目现状**:MainLayout 无 Suspense(F5.1 已核);无版本号 store;卡券表单无买家昵称(grep 结合 1694b07 diff 判断,见"未核实")。
- **轻量移植可行性**:① 5 行,直接搬;② ~80-100 行(含一个简单版本接口);③ ~5-10 行。三者均低风险。
- **可信度**:高(47a4e1e/dba012b diff 全文读过;1694b07 diff 1 行读过)

---

## F6 部署(镜像精简 / update.sh / deploy.sh)

- **上游是否存在**:是
- **上游实现要点**:
  - **#370 镜像精简(提交 `694c22f`)**,可借鉴的三招(diff 全文读过):
    1. 三个服务镜像的**系统基础包层命令保持完全一致**,使该层跨镜像复用(backend-web/Dockerfile diff 注释"这层才能跨镜像复用");
    2. **gcc/libc6-dev 与 pip 安装放同一层,装完立即 `apt-get purge --auto-remove`**,镜像内不留编译工具;
    3. **playwright `--with-deps` 装系统依赖后,patchright 只装浏览器本体**,复用同一套 apt 依赖,避免第二次 apt;每层末尾清 apt lists 与 `~/.cache`。
  - **update.sh(794 行)**:拉最新镜像并只重建 4 个应用容器、**不动数据卷**(MySQL/Redis 保留);自动清理加密版(enc)旧容器/镜像;子命令 `update|logs|status|clean-enc|help`(`update.sh:1-13`)。上游是 4 容器 + MySQL + Redis 架构,整体不适用本项目。
- **本项目现状**:`Dockerfile`(多阶段:node builder + python slim + playwright,`PLAYWRIGHT_BROWSERS_PATH=/ms-playwright` :9)、`Dockerfile-cn`、3 个 compose 变体、`entrypoint.sh`(Xvfb 有头浏览器等)、`scripts/deploy.sh`(1.1K)。HEAD Dockerfile 是否存在 gcc 残留层:builder 阶段只装 curl/ca-certificates(`Dockerfile:33-37`),未见编译工具常驻——**HEAD 已基本符合 #370 的做法**,无 pip 编译依赖层(需按 requirements.txt 内容最终确认,见"未核实")。
- **轻量移植可行性**:#370 对本项目**增量价值很小**(单镜像且无编译层残留问题);update.sh 的"只重建应用容器保留数据卷"思想本项目单容器天然满足。**结论:无可显著借鉴项**,若要优化仅剩 `.dockerignore` 微调(上游有 `.dockerignore`,HEAD 未见,可加 ~20 行排除 frontend/node_modules、tests 等)。
- **可信度**:高(694c22f diff、update.sh 头 60 行、HEAD Dockerfile 前 40 行读过;HEAD requirements.txt 各依赖是否需编译未逐一验证)

---

## F 域与 PM 假设相矛盾 / 需注意的事实

1. **上游滑块核心与本项目基本同源**:27 个共有文件中 20 个行数完全一致,说明本项目 captcha 代码并非"旧版",差异集中在远程 token 与密码登录两个 SaaS 特性(F4)。
2. 本项目 `utils/xianyu_slider_stealth.py`(4496 行)**比上游对应文件(1455 行)大**——上游做了拆分精简,不存在"上游更先进"的单向结论(F4)。
3. HEAD Dockerfile 无明显 gcc 残留问题,#370 的主要优化点本项目已天然满足或场景不同(F6)。
4. F5.4 仪表盘优化主体在后端统计服务(MySQL),不是前端交互改进,与 PM 给出的"前端交互改进点"预期不符(F5)。

## 未能核实的内容

- `xianyu_publish_service.py`、`xianyu_item_payload_builder.py`、`xianyu_direct/personal_publisher.py`、`xianyu_publish_media/video.py`(发布链路本体)未读——因 F 域线索中无"发布链路移植"问题,且 E3 已判 auto_relist 不移植,发布链路暂无决策依赖;如 PM 决定评估"定时发布"再补。
- `product_publish*.py`、`publish_addresses.py`、`amap_inputtips_service` 等路由/服务未读。
- `feature/vision-image-support`、`feature/vision-image-v3` 分支仅确认存在(remote-only),未读提交标题清单(PM 指示"只看提交标题",因与 6 条线索均弱相关未展开)。
- HEAD `requirements.txt` 中是否存在需要 gcc 编译的包(影响 F6 最终结论)未逐一验证。
- HEAD 卡券表单是否已有买家昵称字段未打开 `frontend/src/pages/cards/` 核对(依据仅为上游 diff 的方向)。
- `qr_login/manager.py`、`password_login/flow.py` 内部实现未逐行读(F3 定位为现状记录)。
