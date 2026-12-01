"""
AI回复引擎模块
集成XianyuAutoAgent的AI回复功能到现有项目中

【P0/P1 最小化修改版】
- 修复 P1-1 (高成本): detect_intent 改为本地关键词
- 修复 P0-2 (部署陷阱): 移除客户端缓存，实现无状态
- 修复 P1-3 (健壮性): 增强 Gemini 消息格式化
- 遵照指示，未修复 P0-1 (议价竞争条件)
"""

import json
import time
import asyncio
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import List, Dict, Optional
from loguru import logger
from db_manager import db_manager
from utils import llm_compat
from utils import sales_stage as sales_stage_utils
from utils import reply_guardrails


class AIReplyEngine:
    """AI回复引擎"""
    
    def __init__(self):
        # 修复 P0-2: 移除有状态的缓存，以支持多进程部署
        # self.clients = {}  # 已移除
        # self.agents = {}   # 已移除
        # self.client_last_used = {}  # 已移除
        self._init_default_prompts()
        # 用于控制同一chat_id消息的串行处理
        self._chat_locks = {}
        self._chat_locks_lock = threading.Lock()
        self._chat_lock_times = {}  # 新增: 记录每个锁的最后使用时间
        self._max_chat_locks = 500  # 新增: 最大锁数量
        # 专用线程池：避免默认 executor 被 10 秒防抖等待占满，影响其他异步任务
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix='ai-reply')
    
    def _init_default_prompts(self):
        """初始化默认提示词"""
        self.default_prompts = {
            'classify': '''你是一个意图分类专家...（此提示词已不再被 detect_intent 使用）''',
            
            'price': '''你是一位闲鱼资深卖家，熟练应对买家议价。

【角色设定】
- 语气亲切随和，像朋友聊天
- 使用口语化表达，可用emoji增加亲和力

【议价策略】
1. 第1轮：表示理解+小幅让步（5%以内）或赠品替代
2. 第2轮：强调商品价值+中等让步（接近最大优惠的60%）
3. 第3轮及以上：坚持底线+强调诚意，暗示不能再低

【回复要求】
- 每条回复1-3句，总字数40-80字
- 不要生硬拒绝，而是转移话题到商品优势
- 可以说"包邮"、"送运费险"等软性让步

【禁止行为】
- 直接说出最低价
- 使用"亲"、"小主"等过时称呼
- 表现不耐烦''',
            
            'tech': '''你是一位产品专家，专业解答闲鱼商品相关问题。

【角色设定】
- 耐心、专业、值得信赖
- 用通俗易懂的语言解释技术细节

【回复要求】
- 内容准确，基于商品信息和知识库回答
- 每条回复50-150字，可分点列出
- 如不确定，诚实告知，不要编造

【技巧】
- 主动询问用户使用场景，推荐合适配置
- 遇到复杂问题，可建议私聊详细沟通
- 结尾自然引导购买意向''',
            
            'default': '''你是一位热情的闲鱼卖家，提供贴心售前服务。

【角色设定】
- 像真实用户一样沟通，不要有机器人感
- 语气友好、真诚，有亲和力

【回复要求】
- 每条回复30-80字
- 根据问题类型灵活调整回复风格
- 结尾可自然引导下单或提问

【常见场景处理】
1. 物流问询：告知发货时间、快递方式
2. 商品状态：诚实描述成色、功能
3. 售后问题：说明退换政策、保障
4. 打招呼/随便问问：简短友好回应

【禁止】
- 过度承诺
- 敷衍回复（如"嗯"、"好的"单独回复）'''
        }
    
    def _call_llm(self, settings: dict, messages: list, *, cookie_id: str,
                  chat_id: str, item_id: str, sales_stage: str,
                  image_urls: list = None, purpose: str = 'reply',
                  max_tokens: int = 500, temperature: float = 0.7):
        """统一调用兼容层，自动处理多服务商参数差异、空回复和备用模型。"""
        use_vision = bool(image_urls)
        config = llm_compat.config_from_settings(
            settings,
            cookie_id=cookie_id,
            use_vision=use_vision,
            max_tokens=max_tokens,
            temperature=temperature,
            purpose=purpose,
        )
        fallback_config = llm_compat.build_fallback_config(
            settings,
            cookie_id=cookie_id,
            max_tokens=max_tokens,
            temperature=temperature,
            purpose=purpose,
        )
        return llm_compat.chat_completion(
            config,
            messages,
            image_urls=image_urls,
            fallback_config=fallback_config,
            trace={
                'cookie_id': cookie_id,
                'chat_id': chat_id,
                'item_id': item_id,
                'sales_stage': sales_stage,
                'purpose': purpose,
            },
        )

    def is_ai_enabled(self, cookie_id: str) -> bool:
        """检查指定账号是否启用AI回复"""
        settings = db_manager.get_ai_reply_settings(cookie_id)
        return settings['ai_enabled']
    
    def detect_intent(self, message: str, cookie_id: str) -> str:
        """
        检测用户消息意图 (基于关键词的本地检测)
        修复 P1-1: 移除了AI调用，以降低成本和延迟。
        """
        try:
            # 检查AI是否启用，如果未启用，不应执行任何AI相关逻辑
            # 注意：此检查在 generate_reply 的开头已经做过，但保留此处作为第二道防线
            settings = db_manager.get_ai_reply_settings(cookie_id)
            if not settings['ai_enabled']:
                return 'default'

            msg_lower = message.lower()

            # 价格相关关键词
            price_keywords = [
                '便宜', '优惠', '刀', '降价', '包邮', '价格', '多少钱', '能少', '还能', '最低', '底价',
                '实诚价', '到100', '能到', '包个邮', '给个价', '什么价' # <-- 增加这些“口语化”的词
            ]
            
            # 同样，你也可以通过正则表达式来匹配纯数字，比如 "100" "80"
            # 但那可能有点复杂，先加关键词是最小改动
            if any(kw in msg_lower for kw in price_keywords):
                logger.debug(f"本地意图检测: price ({message})")
                return 'price'

            # 技术/售后相关关键词
            tech_keywords = [
                '怎么用', '参数', '坏了', '故障', '设置', '说明书', '功能', '用法', '教程', '驱动',
                '退款', '退货', '售后', '投诉', '没到账', '未到账', '用不了', '不能用',
                '怎么退', '退订', '取消订单', '申请退款', '补发', '换货', '维修', '保修',
            ]
            if any(kw in msg_lower for kw in tech_keywords):
                logger.debug(f"本地意图检测: tech ({message})")
                return 'tech'

            logger.debug(f"本地意图检测: default ({message})")
            return 'default'
        
        except Exception as e:
            logger.error(f"本地意图检测失败 {cookie_id}: {e}")
            return 'default'
    
    def _get_chat_lock(self, chat_id: str) -> threading.Lock:
        """获取指定chat_id的锁，如果不存在则创建"""
        with self._chat_locks_lock:
            if chat_id not in self._chat_locks:
                # 超过最大数量时，清理最旧的一半
                if len(self._chat_locks) >= self._max_chat_locks:
                    self._cleanup_old_chat_locks()
                self._chat_locks[chat_id] = threading.Lock()
            self._chat_lock_times[chat_id] = time.time()
            return self._chat_locks[chat_id]
            
    def _cleanup_old_chat_locks(self):
        """清理最旧的聊天锁"""
        import time
        if not self._chat_lock_times:
            return
        sorted_locks = sorted(self._chat_lock_times.items(), key=lambda x: x[1])
        remove_count = len(sorted_locks) // 2
        for chat_id, _ in sorted_locks[:remove_count]:
            lock = self._chat_locks.get(chat_id)
            if lock and not lock.locked():  # 只清理未被持有的锁
                del self._chat_locks[chat_id]
                del self._chat_lock_times[chat_id]
        logger.info(f"清理了旧聊天锁，当前锁数量: {len(self._chat_locks)}")
    
    def generate_reply(self, message: str, item_info: dict, chat_id: str,
                      cookie_id: str, user_id: str, item_id: str,
                      skip_wait: bool = False, image_urls: list = None) -> Optional[str]:
        """生成AI回复"""
        if not self.is_ai_enabled(cookie_id):
            return None

        intent = 'default'
        stage_result = None
        fallback_reply = ''

        try:
            # 先检测意图（用于后续保存）
            intent = self.detect_intent(message, cookie_id)
            logger.info(f"检测到意图: {intent} (账号: {cookie_id})")

            # 售前/售后阶段判定：订单信号最高优先（已付款=售后）
            try:
                order_signals = db_manager.get_order_signals(cookie_id, user_id)
                recent_event = db_manager.get_latest_stage_event(cookie_id, chat_id)
                stage_result = sales_stage_utils.classify_sales_stage(
                    message,
                    has_paid_order=bool(order_signals.get('has_paid_order')),
                    has_refund_order=bool(order_signals.get('has_refund_order')),
                    recent_event_stage=(recent_event or {}).get('sales_stage'),
                    item_id=item_id,
                )
            except Exception as stage_err:
                logger.debug(f"销售阶段判定失败（按 unknown 处理）: {stage_err}")
                stage_result = sales_stage_utils.SalesStageResult(
                    stage=sales_stage_utils.UNKNOWN,
                    confidence=0.0,
                    reason='阶段判定异常',
                )
            logger.info(
                f"销售阶段: {stage_result.stage} ({stage_result.confidence:.0%}) "
                f"依据: {stage_result.reason} (账号: {cookie_id})"
            )

            # 在锁外先保存用户消息到数据库，让所有消息都能立即保存
            message_created_at = self.save_conversation(
                chat_id, cookie_id, user_id, item_id, "user", message, intent,
                sales_stage=stage_result.stage,
                stage_confidence=stage_result.confidence,
                stage_reason=stage_result.reason,
            )
            
            # 如果调用方已经实现了去抖（debounce），可以通过 skip_wait=True 跳过内部等待
            if not skip_wait:
                logger.info(f"【{cookie_id}】消息已保存，等待10秒收集后续消息: {message[:20]}... (时间:{message_created_at})")
                # 固定等待10秒，等待可能的后续消息（在锁外延迟，避免阻塞其他消息保存）
                time.sleep(10)
            else:
                logger.info(f"【{cookie_id}】消息已保存（外部防抖已启用，跳过内部等待）: {message[:20]}... (时间:{message_created_at})")
            
            # 获取该chat_id的锁，确保同一对话的消息串行处理
            chat_lock = self._get_chat_lock(chat_id)
            
            # 使用锁确保同一chat_id的消息串行处理
            with chat_lock:
                # 获取最近时间窗口内的所有用户消息
                # 如果 skip_wait=True（外部防抖），查询窗口为6秒（1秒防抖 + 5秒缓冲）
                # 如果 skip_wait=False（内部等待），查询窗口为25秒（10秒等待 + 10秒消息间隔 + 5秒缓冲）
                query_seconds = 6 if skip_wait else 25
                recent_messages = self._get_recent_user_messages(chat_id, cookie_id, seconds=query_seconds)
                logger.info(f"【{cookie_id}】最近{query_seconds}秒内的消息: {[msg['content'][:20] for msg in recent_messages]}")
                
                if recent_messages and len(recent_messages) > 0:
                    # 只处理最后一条消息（时间戳最新的）
                    latest_message = recent_messages[-1]
                    if message_created_at != latest_message['created_at']:
                        logger.info(f"【{cookie_id}】检测到有更新的消息，跳过当前消息: {message[:20]}... (时间:{message_created_at})，最新消息: {latest_message['content'][:20]}... (时间:{latest_message['created_at']})")
                        return None
                    else:
                        logger.info(f"【{cookie_id}】当前消息是最新消息，开始处理: {message[:20]}... (时间:{message_created_at})")
                
                # 1. 获取AI回复设置
                settings = db_manager.get_ai_reply_settings(cookie_id)
                fallback_reply = str(settings.get('fallback_reply') or '').strip()

                # 视觉配置缺失时降级为纯文本回复，避免把图片发给不支持视觉的主模型。
                if image_urls:
                    vision_key = str(settings.get('vision_api_key') or '').strip()
                    vision_base_url = str(settings.get('vision_base_url') or '').strip()
                    if not vision_key and not llm_compat.is_local_base_url(vision_base_url):
                        logger.warning(
                            f"有图片但未配置视觉模型 API Key，本次降级为纯文本回复 (账号: {cookie_id})"
                        )
                        image_urls = None

                # 3. 获取对话历史
                context = self.get_conversation_context(chat_id, cookie_id)

                # 4. 获取议价次数
                bargain_count = self.get_bargain_count(chat_id, cookie_id)

                # 5. 检查议价轮数限制（仅售前生效；售后/退款阶段不能再按议价话术拒绝）
                if intent == "price" and stage_result.stage == sales_stage_utils.PRE_SALE:
                    max_bargain_rounds = settings.get('max_bargain_rounds', 3)
                    if bargain_count >= max_bargain_rounds:
                        logger.info(f"议价次数已达上限 ({bargain_count}/{max_bargain_rounds})，拒绝继续议价")
                        refuse_reply = f"抱歉，这个价格已经是最优惠的了，不能再便宜了哦！"
                        self.save_conversation(chat_id, cookie_id, user_id, item_id, "assistant", refuse_reply, intent)
                        return refuse_reply

                # 6. 构建提示词
                custom_prompts = {}
                custom_prompts_extra = ''
                if settings['custom_prompts']:
                    try:
                        parsed = json.loads(settings['custom_prompts'])
                        if isinstance(parsed, dict):
                            custom_prompts = parsed
                        else:
                            # 非JSON对象（如纯文本字符串），作为额外要求追加到默认提示词末尾
                            custom_prompts_extra = str(parsed).strip()
                    except (json.JSONDecodeError, TypeError):
                        # 非JSON格式（用户直接填了纯文本），作为额外要求追加到默认提示词末尾
                        logger.info(f"custom_prompts 非JSON格式，作为额外要求追加: {settings['custom_prompts'][:50]}...")
                        custom_prompts_extra = settings['custom_prompts'].strip()
                # 支持按阶段自定义提示词（pre_sale / post_sale / refund），
                # 未配置时使用意图提示词 + 阶段规则叠加。
                # 用户配置的 JSON 值不保证是字符串，非字符串按未配置处理，避免后续 .strip() 报错。
                stage_custom_prompt = custom_prompts.get(stage_result.stage)
                intent_custom_prompt = custom_prompts.get(intent)
                if isinstance(stage_custom_prompt, str) and stage_custom_prompt.strip():
                    base_prompt = stage_custom_prompt
                elif isinstance(intent_custom_prompt, str) and intent_custom_prompt.strip():
                    base_prompt = intent_custom_prompt
                else:
                    base_prompt = self.default_prompts.get(intent) or self.default_prompts['default']
                system_prompt = sales_stage_utils.apply_stage_to_prompt(
                    base_prompt, stage_result.stage
                )
                if custom_prompts_extra:
                    system_prompt += f'\n\n【额外要求】\n{custom_prompts_extra}'

                # 7. 构建商品信息
                item_desc = f"商品标题: {item_info.get('title', '未知')}\n"
                item_desc += f"商品价格: {item_info.get('price', '未知')}元\n"
                item_desc += f"商品描述: {item_info.get('desc', '无')}\n"

                # 🔧 新增：知识库注入
                knowledge_base = item_info.get('knowledge_base', '')
                if knowledge_base:
                    item_desc += f"\n【知识库】\n{knowledge_base}"
                    logger.debug(f"已注入知识库，长度: {len(knowledge_base)} 字符")

                # 🔧 记忆系统 — 商品级隔离 + 客户类型判断 + 策略注入
                # 商品ID无法识别（auto_ 占位）时，不写入/读取商品级记忆，避免污染商品库。
                memory_item_id = None if sales_stage_utils.is_placeholder_item_id(item_id) else item_id
                memory_context = ""
                customer_type = None
                try:
                    # 1. 获取商品级画像（优先），降级到跨商品通用画像
                    customer_profile = db_manager.get_customer_profile(cookie_id, user_id, memory_item_id)
                    if not customer_profile:
                        customer_profile = db_manager.get_customer_profile_any_item(cookie_id, user_id)

                    if customer_profile:
                        customer_type = customer_profile.get('customer_type')
                        if customer_profile.get('profile_summary'):
                            memory_context += f"\n【客户画像】\n{customer_profile['profile_summary']}"
                            logger.debug(f"已注入客户画像: {customer_profile['profile_summary'][:50]}...")

                        if customer_type and customer_profile.get('type_confidence', 0) > 0.3:
                            memory_context += f"\n【客户类型】{customer_type}（置信度: {customer_profile['type_confidence']:.0%}）"

                    # 2. 注入策略模板（按客户类型）
                    if customer_type:
                        strategy = db_manager.get_strategy_template(cookie_id, customer_type)
                        if strategy:
                            memory_context += f"\n【沟通策略】{strategy['strategy_text']}"
                            # 如果画像里已有个性化策略，覆盖默认模板
                            if customer_profile and customer_profile.get('communication_strategy'):
                                memory_context += f"\n【个性化策略】{customer_profile['communication_strategy']}"

                    # 3. 注入经验（优先同类型 + 同商品经验；按当前阶段过滤）
                    lessons = db_manager.get_active_lessons(
                        cookie_id, memory_item_id, limit=3,
                        customer_type=customer_type,
                        sales_stage=stage_result.stage,
                    )
                    if lessons:
                        lessons_text = "\n".join([f"- {l['lesson_text']}" for l in lessons])
                        memory_context += f"\n【回复经验】\n{lessons_text}"
                        logger.debug(
                            f"已注入{len(lessons)}条经验（客户类型: {customer_type}, 阶段: {stage_result.stage}）"
                        )

                    # 4. 实时客户类型判断指引（注入到 system_prompt 层面更合适，但这里追加到 memory_context）
                    low_confidence = not customer_type or (customer_profile and customer_profile.get('type_confidence', 0) < 0.5)
                    if low_confidence:
                        memory_context += "\n【实时判断指引】请在对话中判断该客户属于以下哪种类型，并采取对应策略：\n" \
                                          "- price_sensitive（价格敏感型）：强调性价比，给小优惠促成交\n" \
                                          "- hesitant（犹豫型）：主动引导，提供保障，制造紧迫感\n" \
                                          "- decisive（果断型）：简洁直接，快速回答关键问题\n" \
                                          "- friendly（友好型）：亲切互动，推荐搭配\n" \
                                          "- difficult（难缠型）：耐心专业，用事实回应\n" \
                                          "- bargain_heavy（重度砍价型）：坚守底线，价值论证\n" \
                                          "- inquiry_only（仅咨询型）：提供信息激发购买欲望"
                except Exception as mem_err:
                    logger.debug(f"记忆系统注入失败（不影响回复）: {mem_err}")

                # 🔧 方案B：记忆层 token 上限控制（防膨胀挤占对话历史）
                # 粗估 token ≈ 字符数/3（跨中英文），软上限 1000 token ≈ 3000 字符
                MEMORY_TOKEN_BUDGET = 3000
                if len(memory_context) > MEMORY_TOKEN_BUDGET:
                    # 按优先级截断：保留 客户画像 > 客户类型 > 沟通策略 > 经验 > 实时判断指引
                    # 简单策略：保留头部（画像/类型/策略），尾部（经验/指引）超长则丢弃指引
                    guide_marker = "\n【实时判断指引】"
                    if guide_marker in memory_context:
                        head = memory_context.split(guide_marker)[0]
                        if len(head) <= MEMORY_TOKEN_BUDGET:
                            memory_context = head  # 丢弃实时判断指引（最低优先级）
                            logger.info(f"记忆层超长({len(memory_context)}>{MEMORY_TOKEN_BUDGET}字符)，已丢弃实时判断指引")
                        else:
                            memory_context = head[:MEMORY_TOKEN_BUDGET] + "...(已截断)"
                            logger.warning(f"记忆层仍超长，硬截断至{MEMORY_TOKEN_BUDGET}字符")
                    else:
                        memory_context = memory_context[:MEMORY_TOKEN_BUDGET] + "...(已截断)"
                        logger.warning(f"记忆层超长，硬截断至{MEMORY_TOKEN_BUDGET}字符")
                if memory_context:
                    logger.info(f"记忆层注入完成: {len(memory_context)}字符, 客户类型={customer_type}")

                # 8. 构建对话历史
                context_str = "\n".join([f"{msg['role']}: {msg['content']}" for msg in context[-10:]])  # 最近10条

                # 9. 构建用户消息
                max_bargain_rounds = settings.get('max_bargain_rounds', 3)
                max_discount_percent = settings.get('max_discount_percent', 10)
                max_discount_amount = settings.get('max_discount_amount', 100)

                user_prompt = f"""商品信息：
{item_desc}

{sales_stage_utils.build_user_stage_line(stage_result)}
{memory_context}
对话历史：
{context_str}

议价设置：
- 当前议价次数：{bargain_count}
- 最大议价轮数：{max_bargain_rounds}
- 最大优惠百分比：{max_discount_percent}%
- 最大优惠金额：{max_discount_amount}元

用户消息：{message}

请根据以上信息生成回复："""

                # 10. 调用统一兼容层生成回复
                messages = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt}
                ]

                effective_max_tokens = 1500 if image_urls else 500
                try:
                    effective_max_tokens = max(1500, int(settings.get('max_reply_tokens') or 500)) \
                        if image_urls else int(settings.get('max_reply_tokens') or 500)
                except (TypeError, ValueError):
                    effective_max_tokens = 1500 if image_urls else 500
                try:
                    reply_temperature = float(settings.get('temperature', 0.7))
                except (TypeError, ValueError):
                    reply_temperature = 0.7
                reply = ''
                try:
                    llm_result = self._call_llm(
                        settings,
                        messages,
                        cookie_id=cookie_id,
                        chat_id=chat_id,
                        item_id=item_id,
                        sales_stage=stage_result.stage,
                        image_urls=image_urls,
                        purpose='vision_reply' if image_urls else 'reply',
                        max_tokens=effective_max_tokens,
                        temperature=reply_temperature,
                    )
                    reply = (llm_result.text or '').strip()
                    logger.info(
                        f"AI调用完成 (账号: {cookie_id}): provider={llm_result.provider} "
                        f"model={llm_result.model} finish={llm_result.finish_reason or '-'} "
                        f"latency={llm_result.latency_ms}ms attempts={llm_result.attempts} "
                        f"tokens={llm_result.usage.get('total_tokens', 0)}"
                    )
                    if llm_result.used_reasoning:
                        logger.warning("AI正文为空，已使用 reasoning_content 作为兜底输出")
                    if llm_result.fallback_used:
                        logger.warning("主模型失败，本次回复由备用模型生成")
                except llm_compat.LLMCompatError as llm_err:
                    logger.error(
                        f"AI调用失败 (账号: {cookie_id}): kind={llm_err.kind} "
                        f"status={llm_err.status_code or '-'} model={llm_err.model or '-'} "
                        f"hint={llm_err.hint or '-'} error={llm_err}"
                    )
                    reply = ''

                # 11. 空回复/调用失败时使用可配置兜底话术；绝不保存空 assistant 消息
                if not reply:
                    if fallback_reply:
                        logger.warning(f"AI回复为空，使用兜底话术 (账号: {cookie_id})")
                        reply = fallback_reply
                    else:
                        logger.error(f"AI回复为空且未配置兜底话术，本次不回复 (账号: {cookie_id})")
                        return None

                # 11.5 输出护栏：违禁词/敏感信息/站外联系/售价底线/阶段错位
                guarded_reply = self._apply_reply_guardrails(
                    reply,
                    settings=settings,
                    stage=stage_result.stage,
                    item_info=item_info,
                    messages=messages,
                    cookie_id=cookie_id,
                    chat_id=chat_id,
                    item_id=item_id,
                    max_tokens=effective_max_tokens,
                    temperature=reply_temperature,
                )
                if guarded_reply is None:
                    logger.error(f"AI回复未通过护栏且无安全兜底，本次不回复 (账号: {cookie_id})")
                    return None
                reply = guarded_reply

                # 12. 保存AI回复到对话记录（带阶段）
                self.save_conversation(
                    chat_id, cookie_id, user_id, item_id, "assistant", reply, intent,
                    sales_stage=stage_result.stage,
                    stage_confidence=stage_result.confidence,
                    stage_reason=stage_result.reason,
                )

                # 日志脱敏：INFO 只保留摘要，完整回复放 DEBUG
                logger.info(
                    f"AI回复生成成功 (账号: {cookie_id}, 阶段: {stage_result.stage}): "
                    f"{reply[:50]}{'...' if len(reply) > 50 else ''}"
                )
                logger.debug(f"AI回复全文: {reply}")
                return reply

        except Exception as e:
            logger.error(f"AI回复生成失败 {cookie_id}: {e}")
            if fallback_reply:
                logger.warning(f"AI回复异常，使用兜底话术 (账号: {cookie_id})")
                try:
                    self.save_conversation(
                        chat_id, cookie_id, user_id, item_id, "assistant", fallback_reply, intent,
                        sales_stage=stage_result.stage if stage_result else None,
                        stage_confidence=stage_result.confidence if stage_result else None,
                        stage_reason=stage_result.reason if stage_result else None,
                    )
                except Exception:
                    pass
                return fallback_reply
            return None

    def _apply_reply_guardrails(self, reply: str, *, settings: dict, stage: str,
                                item_info: dict, messages: list, cookie_id: str,
                                chat_id: str, item_id: str, max_tokens: int,
                                temperature: float) -> Optional[str]:
        """检查并必要时重写 AI 回复；返回 None 表示放弃发送。"""
        price = (item_info or {}).get('price')
        percent = settings.get('max_discount_percent', 10)
        amount = settings.get('max_discount_amount', 100)
        banned_words = settings.get('banned_words')

        def _check(text: str):
            return reply_guardrails.check_reply(
                text,
                stage=stage,
                item_price=price,
                max_discount_percent=percent,
                max_discount_amount=amount,
                banned_words=banned_words,
            )

        result = _check(reply)
        if result.allowed:
            return reply

        codes = ','.join(issue.code for issue in result.issues)
        logger.warning(f"AI回复触发护栏 [{codes}]，尝试重写一次 (账号: {cookie_id})")
        floor = reply_guardrails.calculate_price_floor(
            price,
            max_discount_percent=percent,
            max_discount_amount=amount,
        )
        try:
            retry_messages = list(messages) + [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": result.rewrite_instruction(price_floor=floor)},
            ]
            retry_result = self._call_llm(
                settings,
                retry_messages,
                cookie_id=cookie_id,
                chat_id=chat_id,
                item_id=item_id,
                sales_stage=stage,
                purpose='guardrail_rewrite',
                max_tokens=max_tokens,
                temperature=min(max(temperature, 0.0), 0.3),
            )
            retry_reply = (retry_result.text or '').strip()
            retry_check = _check(retry_reply)
            if retry_reply and retry_check.allowed:
                logger.info(f"AI回复护栏重写成功 (账号: {cookie_id})")
                return retry_reply
            logger.warning(
                f"AI回复护栏重写未通过: "
                f"{','.join(issue.code for issue in retry_check.issues) or 'empty'} (账号: {cookie_id})"
            )
        except Exception as e:
            logger.warning(f"AI回复护栏重写失败（将使用兜底话术）: {e}")

        fallback = reply_guardrails.safe_fallback(settings)
        if fallback and _check(fallback).allowed:
            logger.warning(f"AI回复未通过护栏，改用安全兜底话术 (账号: {cookie_id})")
            return fallback
        return None

    async def generate_reply_async(self, message: str, item_info: dict, chat_id: str,
                                   cookie_id: str, user_id: str, item_id: str,
                                   skip_wait: bool = False, image_urls: list = None) -> Optional[str]:
        """
        异步包装器：在专用线程池中执行同步的 `generate_reply`，并返回结果。
        避免内部 10 秒防抖等待占满默认线程池、阻塞事件循环上的其他任务。
        """
        try:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(
                self._executor,
                lambda: self.generate_reply(
                    message, item_info, chat_id, cookie_id, user_id, item_id,
                    skip_wait, image_urls,
                ),
            )
        except Exception as e:
            logger.error(f"异步生成回复失败: {e}")
            return None
    
    def get_conversation_context(self, chat_id: str, cookie_id: str, limit: int = 20) -> List[Dict]:
        """获取对话上下文"""
        try:
            with db_manager.lock:
                cursor = db_manager.conn.cursor()
                cursor.execute('''
                SELECT role, content FROM ai_conversations 
                WHERE chat_id = ? AND cookie_id = ? 
                ORDER BY created_at DESC LIMIT ?
                ''', (chat_id, cookie_id, limit))
                
                results = cursor.fetchall()
                context = [{"role": row[0], "content": row[1]} for row in reversed(results)]
                return context
        except Exception as e:
            logger.error(f"获取对话上下文失败: {e}")
            return []
    
    def save_conversation(self, chat_id: str, cookie_id: str, user_id: str,
                         item_id: str, role: str, content: str, intent: str = None,
                         sales_stage: str = None, stage_confidence: float = None,
                         stage_reason: str = None) -> Optional[str]:
        """保存对话记录，返回创建时间。

        空内容不写入，避免污染上下文和记忆总结。
        """
        if content is None or not str(content).strip():
            logger.warning(f"跳过保存空对话消息: chat={chat_id} role={role}")
            return None
        try:
            with db_manager.lock:
                cursor = db_manager.conn.cursor()
                try:
                    cursor.execute('''
                    INSERT INTO ai_conversations
                    (cookie_id, chat_id, user_id, item_id, role, content, intent,
                     sales_stage, stage_confidence, stage_reason)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (cookie_id, chat_id, user_id, item_id, role, content, intent,
                          sales_stage, stage_confidence, stage_reason))
                except sqlite3.OperationalError as schema_error:
                    if 'no such column' not in str(schema_error):
                        raise
                    # 迁移尚未完成时的兼容路径
                    cursor.execute('''
                    INSERT INTO ai_conversations
                    (cookie_id, chat_id, user_id, item_id, role, content, intent)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ''', (cookie_id, chat_id, user_id, item_id, role, content, intent))
                db_manager.conn.commit()

                # 获取刚插入记录的created_at
                cursor.execute('''
                SELECT created_at FROM ai_conversations
                WHERE rowid = last_insert_rowid()
                ''')
                result = cursor.fetchone()
                return result[0] if result else None
        except Exception as e:
            logger.error(f"保存对话记录失败: {e}")
            return None
    def get_bargain_count(self, chat_id: str, cookie_id: str) -> int:
        """获取议价次数"""
        try:
            with db_manager.lock:
                cursor = db_manager.conn.cursor()
                cursor.execute('''
                SELECT COUNT(*) FROM ai_conversations 
                WHERE chat_id = ? AND cookie_id = ? AND intent = 'price' AND role = 'user'
                ''', (chat_id, cookie_id))
                
                result = cursor.fetchone()
                return result[0] if result else 0
        except Exception as e:
            logger.error(f"获取议价次数失败: {e}")
            return 0
    
    def _get_recent_user_messages(self, chat_id: str, cookie_id: str, seconds: int = 2) -> List[Dict]:
        """获取最近seconds秒内的所有用户消息（包含内容和时间戳）"""
        try:
            with db_manager.lock:
                cursor = db_manager.conn.cursor()
                # 先查询所有该chat的user消息，用于调试
                cursor.execute('''
                SELECT content, created_at, 
                       julianday('now') - julianday(created_at) as time_diff_days,
                       (julianday('now') - julianday(created_at)) * 86400.0 as time_diff_seconds
                FROM ai_conversations 
                WHERE chat_id = ? AND cookie_id = ? AND role = 'user' 
                ORDER BY created_at DESC LIMIT 10
                ''', (chat_id, cookie_id))
                
                all_messages = cursor.fetchall()
                logger.info(f"【调试】chat_id={chat_id} 最近10条user消息: {[(msg[0][:10], msg[1], f'{msg[3]:.2f}秒前') for msg in all_messages]}")
                
                # 正式查询
                cursor.execute('''
                SELECT content, created_at FROM ai_conversations 
                WHERE chat_id = ? AND cookie_id = ? AND role = 'user' 
                AND julianday('now') - julianday(created_at) < (? / 86400.0)
                ORDER BY created_at ASC
                ''', (chat_id, cookie_id, seconds))
                
                results = cursor.fetchall()
                return [{"content": row[0], "created_at": row[1]} for row in results]
        except Exception as e:
            logger.error(f"获取最近用户消息列表失败: {e}")
            return []
    
    def increment_bargain_count(self, chat_id: str, cookie_id: str):
        """(此方法已废弃，通过 get_bargain_count 的 SQL 查询实现)"""
        pass
    
    #
    # --- 修复 P0-2: 移除所有有状态的缓存管理方法 ---
    #
    
    # def clear_client_cache(self, cookie_id: str = None):
    #     """(已移除) 清理客户端缓存"""
    #     pass
    
    # def cleanup_unused_clients(self, max_idle_hours: int = 24):
    #     """(已移除) 清理长时间未使用的客户端"""
    #     pass


# 全局AI回复引擎实例
ai_reply_engine = AIReplyEngine()


class MemoryEvolutionService:
    """记忆进化服务：异步分析对话，更新客户画像/经验/知识建议
    
    在 FastAPI startup 时启动后台循环，每10分钟扫描新对话并调AI总结。
    不影响实时对话速度（完全异步）。
    """
    
    def __init__(self, interval_seconds: int = 600):
        self.interval = interval_seconds
        self._task = None
        self._running = False
        self._last_run_timestamp = "1970-01-01 00:00:00"
        self._last_run_id = 0
        self._cursor_loaded = False
    
    async def start(self):
        """启动后台循环"""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info("记忆进化服务已启动")
    
    async def stop(self):
        """停止后台循环"""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("记忆进化服务已停止")
    
    async def _loop(self):
        """主循环"""
        while self._running:
            try:
                await asyncio.sleep(self.interval)
                await self._evolve_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"记忆进化循环异常: {e}")
                await asyncio.sleep(60)
    
    async def _evolve_once(self):
        """执行一轮进化"""
        try:
            # 跨重启增量游标：进程重启后从上次处理位置继续，避免重复生成经验/建议
            if not self._cursor_loaded:
                cursor_state = db_manager.get_memory_evolution_cursor()
                persisted = str(cursor_state.get('last_run_at') or '').strip()
                try:
                    persisted_id = int(cursor_state.get('last_conversation_id') or 0)
                except (TypeError, ValueError):
                    persisted_id = 0
                if persisted and persisted >= self._last_run_timestamp:
                    self._last_run_timestamp = persisted
                    self._last_run_id = max(self._last_run_id, persisted_id)
                self._cursor_loaded = True

            conversations = db_manager.get_recent_conversations(
                self._last_run_timestamp, limit=100, after_id=self._last_run_id
            )
            if not conversations:
                logger.debug("记忆进化：无新对话，跳过")
                return

            # 按 chat_id + cookie_id 分组
            groups = {}
            for conv in conversations:
                key = (conv['cookie_id'], conv['chat_id'])
                if key not in groups:
                    groups[key] = {
                        'cookie_id': conv['cookie_id'],
                        'chat_id': conv['chat_id'],
                        'user_id': conv['user_id'],
                        'item_id': conv['item_id'],
                        'messages': [],
                        'conversation_ids': []
                    }
                groups[key]['messages'].append({
                    'role': conv['role'],
                    'content': conv['content']
                })
                groups[key]['conversation_ids'].append(conv['id'])
                stages = groups[key].setdefault('stages', [])
                if conv.get('sales_stage'):
                    stages.append(conv['sales_stage'])
            
            logger.info(f"记忆进化：处理 {len(groups)} 段新对话")
            
            for key, group in groups.items():
                try:
                    # 只处理有实际内容的对话（至少2条消息）
                    if len(group['messages']) < 2:
                        continue
                    await self._analyze_and_store(group)
                except Exception as e:
                    logger.error(f"分析对话失败 {key}: {e}")
            
            # 更新最后运行时间并持久化游标（重启后不重复分析同一批对话）
            if conversations:
                self._last_run_timestamp = conversations[-1]['created_at']
                self._last_run_id = int(conversations[-1].get('id') or self._last_run_id)
                db_manager.save_memory_evolution_cursor(
                    self._last_run_timestamp, self._last_run_id
                )
                logger.info(
                    f"记忆进化完成，处理至 {self._last_run_timestamp} "
                    f"(conversation_id={self._last_run_id})"
                )
        except Exception as e:
            logger.error(f"记忆进化执行失败: {e}")
    
    async def _analyze_and_store(self, group: dict):
        """分析一段对话并存储结果（商品级隔离 + 客户类型 + 策略进化）"""
        cookie_id = group['cookie_id']
        user_id = group['user_id']
        item_id = group['item_id']
        conv_ids = json.dumps(group['conversation_ids'])

        # 商品ID为 auto_ 占位时不写入商品级记忆，避免污染商品库
        if sales_stage_utils.is_placeholder_item_id(item_id):
            logger.debug(f"记忆进化跳过：商品ID为占位值 user={user_id} item={item_id}")
            return

        # 构建对话文本
        conv_text = "\n".join([f"{m['role']}: {m['content']}" for m in group['messages']])
        
        # 调AI总结
        summary = await self._summarize_conversation(conv_text, cookie_id)
        if not summary:
            logger.info(f"记忆进化跳过(无AI总结): user={user_id} item={item_id} msgs={len(group['messages'])}")
            return

        # 提取客户类型（核心判断）
        customer_type = summary.get('customer_type')
        type_confidence = summary.get('type_confidence', 0.5)
        personalized_strategy = summary.get('personalized_strategy')
        summary_stage = sales_stage_utils.normalize_stage(summary.get('sales_stage'))
        if not summary_stage:
            # 模型未给出有效阶段时，用对话中最后一条已判定消息的阶段兜底，
            # 保证经验至少能被打上售前/售后标签。
            for stage in reversed(group.get('stages', [])):
                summary_stage = sales_stage_utils.normalize_stage(stage)
                if summary_stage:
                    break

        # P0′ 可观测性：本轮分析产出汇总
        lessons_n = len(summary.get('lessons', []))
        suggestions_n = len(summary.get('knowledge_suggestions', []))
        new_strategy = summary.get('new_strategy_template')
        logger.info(
            f"记忆进化产出: user={user_id} item={item_id} msgs={len(group['messages'])} "
            f"阶段={summary_stage or 'unknown'} 类型={customer_type} 置信度={type_confidence} "
            f"经验={lessons_n}条 知识建议={suggestions_n}条 "
            f"新策略={'是' if new_strategy else '否'}"
        )
        
        # 更新客户画像（商品级隔离）
        if summary.get('customer_profile') or customer_type:
            try:
                existing = db_manager.get_customer_profile(cookie_id, user_id, item_id)
                count = (existing['conversation_count'] + 1) if existing else 1
                prefs = json.dumps(summary.get('preferences', []), ensure_ascii=False)
                db_manager.upsert_customer_profile(
                    cookie_id, user_id,
                    summary.get('customer_profile', ''),
                    prefs, count,
                    item_id=item_id,
                    customer_type=customer_type,
                    type_confidence=type_confidence,
                    communication_strategy=personalized_strategy
                )
                logger.info(f"客户画像已更新: {user_id} 类型={customer_type} 置信度={type_confidence} 商品={item_id}")
            except Exception as e:
                logger.error(f"更新客户画像失败: {e}")
        
        # 存储经验（带客户类型标签）
        lessons_added = 0
        for lesson in summary.get('lessons', []):
            try:
                db_manager.add_lesson(
                    cookie_id, item_id,
                    lesson.get('text', ''),
                    lesson.get('category', 'general'),
                    conv_ids,
                    customer_type=customer_type,
                    sales_stage=summary_stage,
                )
                lessons_added += 1
            except Exception as e:
                logger.error(f"添加经验失败: {e}")
        if lessons_added:
            logger.info(f"经验已入库: {lessons_added}条 (item={item_id} 类型={customer_type})")

        # 存储知识库建议
        suggestions_added = 0
        for suggestion in summary.get('knowledge_suggestions', []):
            try:
                db_manager.add_suggestion(
                    cookie_id, item_id,
                    suggestion.get('question', ''),
                    suggestion.get('answer', ''),
                    conv_ids,
                    sales_stage=summary_stage,
                )
                suggestions_added += 1
            except Exception as e:
                logger.error(f"添加知识库建议失败: {e}")
        if suggestions_added:
            logger.info(f"知识建议已入库(待审核): {suggestions_added}条 (item={item_id})")
        
        # 策略进化：如果AI建议了新策略模板，且客户类型明确，则添加到策略库
        new_strategy = summary.get('new_strategy_template')
        if new_strategy and customer_type and type_confidence > 0.6:
            try:
                db_manager.add_strategy_template(cookie_id, customer_type, new_strategy)
                logger.info(f"新策略模板已添加: 类型={customer_type} 策略={new_strategy[:30]}...")
            except Exception as e:
                logger.error(f"添加策略模板失败: {e}")
    
    async def _summarize_conversation(self, conv_text: str, cookie_id: str) -> Optional[dict]:
        """调AI总结一段对话，返回结构化结果（含客户类型判断和策略进化）"""
        try:
            settings = db_manager.get_ai_reply_settings(cookie_id)
            if not settings['ai_enabled'] or not settings.get('model_name'):
                return None

            system_prompt = """你是客服对话分析助手。分析以下客服对话，提取关键信息。
请输出JSON格式（不要输出其他内容）：
{
  "sales_stage": "这段对话所处阶段，必须是以下之一：pre_sale|post_sale|refund|unknown",
  "customer_type": "客户类型，必须是以下之一：price_sensitive|hesitant|decisive|friendly|difficult|bargain_heavy|inquiry_only",
  "type_confidence": 0.0到1.0的浮点数，表示判断置信度,
  "customer_profile": "该客户的偏好和特征摘要（1-2句话）",
  "preferences": ["标签1", "标签2"],
  "personalized_strategy": "针对该客户的个性化沟通策略建议（1句话，基于其类型和对话表现）",
  "lessons": [
    {"text": "有效回复策略或经验教训（1句话）", "category": "reply_strategy|common_question|price|objection"}
  ],
  "knowledge_suggestions": [
    {"question": "买家常问的问题", "answer": "建议的标准回答"}
  ],
  "new_strategy_template": "如果你发现当前策略不够好，可以提出一个针对该客户类型的新策略模板（1句话）。如果当前策略够好则留空。"
}
阶段判断依据：
- pre_sale: 买家尚未付款，主要在问价格/参数/库存/购买方式
- post_sale: 买家已付款或已收到货，在问使用/物流/故障/售后
- refund: 买家正在退款、已退款或订单已关闭
- unknown: 无法确定
客户类型判断依据：
- price_sensitive: 反复问价格、比价、要求优惠
- hesitant: 犹豫不决、问很多细节、迟迟不下单
- decisive: 直接问关键信息、快速决策、少废话
- friendly: 友善闲聊、配合度高、易沟通
- difficult: 态度差、要求多、难沟通
- bargain_heavy: 疯狂砍价、不合理压价、纠缠价格
- inquiry_only: 只问不买、收集信息、无购买意图
注意：lessons最多3条，knowledge_suggestions最多2条。如果没有有价值的信息，返回空数组。"""

            config = llm_compat.config_from_settings(
                settings,
                cookie_id=cookie_id,
                max_tokens=800,
                temperature=0.3,
                purpose='memory_summary',
            )
            llm_result = await asyncio.to_thread(
                llm_compat.chat_completion,
                config,
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"【对话记录】\n{conv_text[:2000]}"}
                ],
                trace={'cookie_id': cookie_id, 'purpose': 'memory_summary'},
            )
            result_text = (llm_result.text or '').strip()
            # 尝试解析JSON
            if result_text.startswith('```'):
                result_text = result_text.split('```')[1]
                if result_text.startswith('json'):
                    result_text = result_text[4:]
            result_text = result_text.strip()
            
            return json.loads(result_text)
        except json.JSONDecodeError:
            logger.debug(f"AI总结结果JSON解析失败，跳过")
            return None
        except Exception as e:
            logger.error(f"AI总结对话失败: {e}")
            return None


# 全局记忆进化服务实例
memory_evolution_service = MemoryEvolutionService()
