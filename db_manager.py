import sqlite3
import os
import threading
import hashlib
import hmac
import time
import json
import random

# bcrypt 密码哈希（依赖已声明于 requirements.txt: passlib[bcrypt]）
# 若环境缺失则回退 SHA256，保证系统可用性
try:
    import bcrypt
    BCRYPT_AVAILABLE = True
except ImportError:
    bcrypt = None
    BCRYPT_AVAILABLE = False

# 内置默认管理员密码（仅当未设置 ADMIN_PASSWORD 环境变量时使用）
BUILTIN_DEFAULT_ADMIN_PASSWORD = "admin123"


def _legacy_sha256(password: str) -> str:
    """旧版无盐 SHA256 哈希（仅用于存量数据兼容验证）"""
    return hashlib.sha256(password.encode()).hexdigest()


def _is_bcrypt_hash(stored: str) -> bool:
    """判断存储的哈希是否为 bcrypt 格式"""
    return bool(stored) and stored.startswith(('$2a$', '$2b$', '$2y$'))


def _earlier_ts(left, right):
    """取两个时间戳中较早的一个（None 安全，SQLite 时间字符串可直接比较）"""
    values = [value for value in (left, right) if value]
    return min(values) if values else None


def _later_ts(left, right):
    """取两个时间戳中较晚的一个（None 安全）"""
    values = [value for value in (left, right) if value]
    return max(values) if values else None


def _percentile(sorted_values: list, percentile: float) -> int:
    """按最近秩法计算百分位（输入需已升序排序）。"""
    if not sorted_values:
        return 0
    index = int(round((percentile / 100.0) * (len(sorted_values) - 1)))
    index = min(max(index, 0), len(sorted_values) - 1)
    return int(sorted_values[index])


def hash_password(password: str) -> str:
    """生成密码哈希：bcrypt 优先，依赖缺失时回退 SHA256"""
    if BCRYPT_AVAILABLE:
        return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('ascii')
    return _legacy_sha256(password)


def verify_password_hash(stored: str, password: str) -> bool:
    """验证密码：兼容 bcrypt 与存量 SHA256"""
    if not stored:
        return False
    if _is_bcrypt_hash(stored):
        if not BCRYPT_AVAILABLE:
            logger.error("存储的密码哈希为 bcrypt 格式，但 bcrypt 库不可用，无法验证")
            return False
        try:
            return bcrypt.checkpw(password.encode('utf-8'), stored.encode('ascii'))
        except (ValueError, TypeError):
            return False
    # 存量 SHA256：常量时间比较，防止时序攻击
    return hmac.compare_digest(stored, _legacy_sha256(password))


# ==================== Cookie 密码字段加密（Fernet） ====================
# 格式: enc:v1:<fernet token>；无前缀的存量明文读时原样返回，下次写入自动加密

try:
    from cryptography.fernet import Fernet, InvalidToken
    _CRYPTOGRAPHY_AVAILABLE = True
except ImportError:
    Fernet = None
    InvalidToken = Exception
    _CRYPTOGRAPHY_AVAILABLE = False

_COOKIE_SECRET_PREFIX = "enc:v1:"


def _load_or_create_secret_key(db_path: str):
    """加载或生成 Cookie 密码加密密钥

    优先级: 环境变量 COOKIE_ENC_KEY > <db目录>/.cookie_secret_key
    首次自动生成密钥文件并落盘（跨重启稳定）。
    """
    if not _CRYPTOGRAPHY_AVAILABLE:
        return None

    env_key = os.getenv('COOKIE_ENC_KEY')
    if env_key:
        try:
            return Fernet(env_key.encode('ascii'))
        except Exception as e:
            logger.error(f"环境变量 COOKIE_ENC_KEY 不是合法的 Fernet 密钥: {e}")
            return None

    key_file = os.path.join(os.path.dirname(db_path) or '.', '.cookie_secret_key')
    try:
        if os.path.exists(key_file):
            with open(key_file, 'rb') as f:
                key = f.read().strip()
            if key:
                return Fernet(key)
        # 首次生成
        key = Fernet.generate_key()
        with open(key_file, 'wb') as f:
            f.write(key)
        try:
            os.chmod(key_file, 0o600)
        except (OSError, NotImplementedError):
            pass  # Windows 上 chmod 限制，忽略
        logger.info(f"已生成 Cookie 密码加密密钥文件: {key_file}")
        return Fernet(key)
    except Exception as e:
        logger.error(f"加载/生成 Cookie 加密密钥失败（Cookie 密码将以明文存储）: {e}")
        return None


_cookie_secret_fernet = None
_cookie_secret_loaded = False


def _get_cookie_fernet(db_path: str = 'data/xianyu_data.db'):
    """惰性获取全局 Cookie 加密器（单例）"""
    global _cookie_secret_fernet, _cookie_secret_loaded
    if not _cookie_secret_loaded:
        _cookie_secret_loaded = True
        _cookie_secret_fernet = _load_or_create_secret_key(db_path)
    return _cookie_secret_fernet


def encrypt_cookie_password(plain: str, db_path: str = 'data/xianyu_data.db') -> str:
    """加密 Cookie 登录密码；空值原样返回；加密器不可用时降级明文并告警"""
    if not plain:
        return plain
    fernet = _get_cookie_fernet(db_path)
    if fernet is None:
        logger.warning("Cookie 密码加密不可用，将以明文存储")
        return plain
    try:
        token = fernet.encrypt(plain.encode('utf-8')).decode('ascii')
        return _COOKIE_SECRET_PREFIX + token
    except Exception as e:
        logger.error(f"Cookie 密码加密失败（将以明文存储）: {e}")
        return plain


def decrypt_cookie_password(stored: str) -> str:
    """解密 Cookie 登录密码；存量明文（无前缀）原样返回"""
    if not stored or not stored.startswith(_COOKIE_SECRET_PREFIX):
        return stored
    fernet = _get_cookie_fernet()
    if fernet is None:
        logger.error("存储了加密的 Cookie 密码但解密器不可用")
        return ''
    try:
        token = stored[len(_COOKIE_SECRET_PREFIX):].encode('ascii')
        return fernet.decrypt(token).decode('utf-8')
    except Exception as e:
        logger.error(f"Cookie 密码解密失败（密钥不匹配或数据损坏）: {e}")
        return ''
import string
import aiohttp
import io
import base64
from PIL import Image, ImageDraw, ImageFont
from typing import List, Tuple, Dict, Optional, Any
from loguru import logger

# SQLite 连接加固（WAL + busy_timeout）；说明见 utils/sqlite_tuning.py
from utils.sqlite_tuning import configure as _configure_sqlite

# 允许的表名白名单（SQL注入防护）
ALLOWED_TABLES = frozenset([
    'cookies', 'keywords', 'cards', 'delivery_rules',
    'notification_channels', 'default_replies', 'item_info',
    'orders', 'chat_logs', 'users', 'system_settings',
    'email_verifications', 'captcha_codes', 'message_notifications',
    'user_settings', 'risk_control_logs', 'default_reply_records', 'card_item_relations',
    'message_filters', 'quick_phrases', 'auto_reply_message_logs',
    'ai_call_logs', 'llm_capability_cache', 'sales_stage_events',
    'item_replay', 'old_notification_channels', 'legacy_delivery_rules',
    'old_keywords', 'backup_cookies', 'login_logs',
    'selection_scans', 'selection_scan_items'
])

# 已付款订单状态（含退款中：退款中也属于已付款后的售后阶段）
PAID_ORDER_STATUSES = frozenset({
    'pending_ship', 'shipped', 'completed', 'refunding',
    '已付款', '待发货', '待收货', '交易成功', '2',
})

# 退款/关闭订单状态（比普通售后更具体）
REFUND_ORDER_STATUSES = frozenset({
    'refunding', 'cancelled', 'refund_success', 'refunded',
    '退款中', '退款成功', '已退款', '交易关闭',
})

# 只有最近一段时间内的退款/关闭订单才作为强退款信号，
# 避免买家很久以前关闭的订单让当前咨询永久停留在退款阶段。
REFUND_ORDER_SIGNAL_DAYS = 30

# 自动补发货只扫「已付款待发货 / 处理中」的订单：
# unknown（无付款证据）、shipped/completed（已发）、cancelled/refunding（已关/退款）
# 一律不补发，避免重复发货造成资损。
REDELIVERY_ORDER_STATUSES = frozenset({'pending_ship', 'processing', '待发货'})


class DBManager:
    """SQLite数据库管理，持久化存储Cookie和关键字"""
    
    def __init__(self, db_path: str = None):
        """初始化数据库连接和表结构"""
        # 支持环境变量配置数据库路径
        if db_path is None:
            db_path = os.getenv('DB_PATH', 'data/xianyu_data.db')

        # 确保数据目录存在并有正确权限
        db_dir = os.path.dirname(db_path)
        if db_dir and not os.path.exists(db_dir):
            try:
                os.makedirs(db_dir, mode=0o755, exist_ok=True)
                logger.info(f"创建数据目录: {db_dir}")
            except PermissionError as e:
                logger.error(f"创建数据目录失败，权限不足: {e}")
                # 尝试使用当前目录
                db_path = os.path.basename(db_path)
                logger.warning(f"使用当前目录作为数据库路径: {db_path}")
            except Exception as e:
                logger.error(f"创建数据目录失败: {e}")
                raise

        # 检查目录权限
        if db_dir and os.path.exists(db_dir):
            if not os.access(db_dir, os.W_OK):
                logger.error(f"数据目录没有写权限: {db_dir}")
                # 尝试使用当前目录
                db_path = os.path.basename(db_path)
                logger.warning(f"使用当前目录作为数据库路径: {db_path}")

        self.db_path = db_path
        logger.info(f"数据库路径: {self.db_path}")
        self.conn = None
        self.lock = threading.RLock()  # 使用可重入锁保护数据库操作

        # SQL日志配置 - 默认启用
        self.sql_log_enabled = True  # 默认启用SQL日志
        self.sql_log_level = 'INFO'  # 默认使用INFO级别

        # 允许通过环境变量覆盖默认设置
        if os.getenv('SQL_LOG_ENABLED'):
            self.sql_log_enabled = os.getenv('SQL_LOG_ENABLED', 'true').lower() == 'true'
        if os.getenv('SQL_LOG_LEVEL'):
            self.sql_log_level = os.getenv('SQL_LOG_LEVEL', 'INFO').upper()

        logger.info(f"SQL日志已启用，日志级别: {self.sql_log_level}")

        self.init_db()
    
    def init_db(self):
        """初始化数据库表结构"""
        try:
            self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
            # WAL + busy_timeout：本连接同时被 asyncio 任务与 uvicorn 线程使用，
            # 未加固时并发读写会直接抛 "database is locked"（见 utils/sqlite_tuning.py）。
            _configure_sqlite(self.conn, "db_manager:init")
            cursor = self.conn.cursor()
            
            # 创建用户表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                is_active BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')

            # 创建邮箱验证码表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS email_verifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                code TEXT NOT NULL,
                expires_at TIMESTAMP NOT NULL,
                used BOOLEAN DEFAULT FALSE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')

            # 创建图形验证码表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS captcha_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                code TEXT NOT NULL,
                expires_at TIMESTAMP NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')

            # 创建cookies表（添加user_id字段和auto_confirm字段）
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS cookies (
                id TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                auto_confirm INTEGER DEFAULT 1,
                remark TEXT DEFAULT '',
                pause_duration INTEGER DEFAULT 10,
                username TEXT DEFAULT '',
                password TEXT DEFAULT '',
                show_browser INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
            ''')

            
            # 创建keywords表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS keywords (
                cookie_id TEXT,
                keyword TEXT,
                reply TEXT,
                item_id TEXT,
                type TEXT DEFAULT 'text',
                image_url TEXT,
                fuzzy_match INTEGER DEFAULT 0,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 创建cookie_status表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS cookie_status (
                cookie_id TEXT PRIMARY KEY,
                enabled BOOLEAN DEFAULT TRUE,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 创建AI回复配置表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS ai_reply_settings (
                cookie_id TEXT PRIMARY KEY,
                ai_enabled BOOLEAN DEFAULT FALSE,
                model_name TEXT DEFAULT 'qwen-plus',
                api_key TEXT,
                base_url TEXT DEFAULT 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                vision_model_name TEXT,
                vision_api_key TEXT,
                vision_base_url TEXT,
                max_discount_percent INTEGER DEFAULT 10,
                max_discount_amount INTEGER DEFAULT 100,
                max_bargain_rounds INTEGER DEFAULT 3,
                custom_prompts TEXT,
                manual_reply_ai_pause_enabled INTEGER DEFAULT 0,
                manual_reply_ai_pause_minutes INTEGER DEFAULT 10,
                ai_reply_block_ordered_users INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 迁移：为 ai_reply_settings 表添加视觉模型字段（如果缺失）
            try:
                cursor.execute("PRAGMA table_info(ai_reply_settings)")
                existing_columns = {row[1] for row in cursor.fetchall()}
                if 'vision_model_name' not in existing_columns:
                    cursor.execute("ALTER TABLE ai_reply_settings ADD COLUMN vision_model_name TEXT")
                if 'vision_api_key' not in existing_columns:
                    cursor.execute("ALTER TABLE ai_reply_settings ADD COLUMN vision_api_key TEXT")
                if 'vision_base_url' not in existing_columns:
                    cursor.execute("ALTER TABLE ai_reply_settings ADD COLUMN vision_base_url TEXT")
                self.conn.commit()
                logger.info("ai_reply_settings 视觉模型字段迁移完成")
            except Exception as migration_e:
                logger.warning(f"ai_reply_settings 视觉模型字段迁移失败（可能已存在）: {migration_e}")

            # 迁移：人工回复后「只暂停 AI」的开关与时长（默认关闭、10 分钟）
            try:
                cursor.execute("PRAGMA table_info(ai_reply_settings)")
                existing_columns = {row[1] for row in cursor.fetchall()}
                if 'manual_reply_ai_pause_enabled' not in existing_columns:
                    cursor.execute(
                        "ALTER TABLE ai_reply_settings "
                        "ADD COLUMN manual_reply_ai_pause_enabled INTEGER DEFAULT 0"
                    )
                if 'manual_reply_ai_pause_minutes' not in existing_columns:
                    cursor.execute(
                        "ALTER TABLE ai_reply_settings "
                        "ADD COLUMN manual_reply_ai_pause_minutes INTEGER DEFAULT 10"
                    )
                self.conn.commit()
            except Exception as migration_e:
                logger.warning(f"ai_reply_settings 人工接管暂停字段迁移失败: {migration_e}")

            # 创建AI对话历史表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS ai_conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                intent TEXT,
                bargain_count INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies (id) ON DELETE CASCADE
            )
            ''')

            # 创建AI商品信息缓存表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS ai_item_cache (
                item_id TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                price REAL,
                description TEXT,
                last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')

            # 创建客户画像表（记忆系统 — 商品级隔离 + 客户类型 + 沟通策略）
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS customer_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                customer_id TEXT NOT NULL,
                item_id TEXT,
                customer_type TEXT,
                type_confidence REAL DEFAULT 0.0,
                profile_summary TEXT,
                preferences TEXT,
                communication_strategy TEXT,
                conversation_count INTEGER DEFAULT 0,
                last_interaction TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(cookie_id, customer_id, item_id),
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 创建策略模板表（按客户类型存储进化中的策略模板）
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS strategy_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                customer_type TEXT NOT NULL,
                strategy_text TEXT NOT NULL,
                success_count INTEGER DEFAULT 0,
                fail_count INTEGER DEFAULT 0,
                effectiveness_score REAL DEFAULT 0.5,
                is_active BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 插入默认策略模板（首次启动时填充）
            default_strategies = [
                ('price_sensitive', '强调性价比和限时优惠，先报略高价格留议价空间，让买家感到占了便宜'),
                ('hesitant', '主动引导，提供明确推荐和保障，减少选择焦虑，限时制造紧迫感'),
                ('decisive', '简洁直接，快速回答关键问题，不啰嗦，促进快速成交'),
                ('friendly', '亲切互动，适当闲聊拉近距离，推荐搭配或追加销售'),
                ('difficult', '保持耐心和专业，用事实和数据回应，避免情绪化，逐步建立信任'),
                ('bargain_heavy', '坚守价格底线，用价值论证代替直接拒绝，提供替代方案（如赠品/小优惠）'),
                ('inquiry_only', '提供完整信息激发购买欲望，主动询问顾虑，引导从咨询转向购买')
            ]
            for type_code, strategy_text in default_strategies:
                cursor.execute('''
                INSERT OR IGNORE INTO strategy_templates (cookie_id, customer_type, strategy_text)
                SELECT '__default__', ?, ?
                WHERE NOT EXISTS (
                    SELECT 1 FROM strategy_templates WHERE cookie_id = '__default__' AND customer_type = ?
                )
                ''', (type_code, strategy_text, type_code))

            # 创建经验库表（自我进化系统 — 带客户类型标签）
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS agent_lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                item_id TEXT,
                lesson_text TEXT NOT NULL,
                category TEXT,
                customer_type TEXT,
                source_conversation_ids TEXT,
                effectiveness_score REAL DEFAULT 0.5,
                is_active BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 创建知识库建议表（需人工审核）
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS knowledge_suggestions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                item_id TEXT,
                question TEXT NOT NULL,
                suggested_answer TEXT NOT NULL,
                source_conversation_ids TEXT,
                status TEXT DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 创建索引：加速记忆系统查询
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_customer_profiles_lookup ON customer_profiles(cookie_id, customer_id, item_id)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_agent_lessons_lookup ON agent_lessons(cookie_id, item_id, is_active)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_strategy_templates_lookup ON strategy_templates(cookie_id, customer_type, is_active)')

            # 创建卡券表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                type TEXT NOT NULL CHECK (type IN ('api', 'text', 'data', 'image')),
                api_config TEXT,
                text_content TEXT,
                data_content TEXT,
                image_url TEXT,
                description TEXT,
                enabled BOOLEAN DEFAULT TRUE,
                delay_seconds INTEGER DEFAULT 0,
                is_multi_spec BOOLEAN DEFAULT FALSE,
                spec_name TEXT,
                spec_value TEXT,
                user_id INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users (id)
            )
            ''')

            # 创建卡券-商品关联表（多对多）
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS card_item_relations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                card_id INTEGER NOT NULL,
                item_id TEXT NOT NULL,
                user_id INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(card_id, item_id),
                FOREIGN KEY (card_id) REFERENCES cards(id) ON DELETE CASCADE
            )
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_cir_item_id ON card_item_relations(item_id)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_cir_card_id ON card_item_relations(card_id)')

            # 创建自动回复消息日志表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS auto_reply_message_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                user_id INTEGER DEFAULT 1,
                chat_id TEXT,
                item_id TEXT,
                sender_user_id TEXT,
                sender_user_name TEXT,
                message_text TEXT,
                reply_strategy TEXT DEFAULT 'none',
                matched_keyword TEXT,
                reply_text TEXT,
                reply_image_url TEXT,
                send_status TEXT DEFAULT 'unknown',
                error_message TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_arml_cookie_created ON auto_reply_message_logs(cookie_id, created_at)')

            # 创建消息过滤规则表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS message_filters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filter_type TEXT NOT NULL CHECK (filter_type IN ('buyer_id', 'keyword', 'item_id')),
                filter_value TEXT NOT NULL,
                user_id INTEGER NOT NULL DEFAULT 1,
                enabled BOOLEAN DEFAULT TRUE,
                description TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_mf_type_value ON message_filters(filter_type, filter_value)')

            # 创建快捷短语表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS quick_phrases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                sort_order INTEGER DEFAULT 0,
                user_id INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_qp_user_sort ON quick_phrases(user_id, sort_order)')

            # 创建订单表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY,
                item_id TEXT,
                buyer_id TEXT,
                spec_name TEXT,
                spec_value TEXT,
                quantity TEXT,
                amount TEXT,
                order_status TEXT DEFAULT 'unknown',
                cookie_id TEXT,
                is_bargain INTEGER DEFAULT 0,
                delivery_attempts INTEGER DEFAULT 0,
                last_redelivery_at TIMESTAMP,
                last_delivery_error TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 检查并添加 is_bargain 列（用于标记小刀订单）
            try:
                self._execute_sql(cursor, "SELECT is_bargain FROM orders LIMIT 1")
            except sqlite3.OperationalError:
                # is_bargain 列不存在，需要添加
                logger.info("正在为 orders 表添加 is_bargain 列...")
                self._execute_sql(cursor, "ALTER TABLE orders ADD COLUMN is_bargain INTEGER DEFAULT 0")
                logger.info("orders 表 is_bargain 列添加完成")

            # 检查并添加 user_id 列（用于数据库迁移）
            try:
                self._execute_sql(cursor, "SELECT user_id FROM cards LIMIT 1")
            except sqlite3.OperationalError:
                # user_id 列不存在，需要添加
                logger.info("正在为 cards 表添加 user_id 列...")
                self._execute_sql(cursor, "ALTER TABLE cards ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1")
                self._execute_sql(cursor, "CREATE INDEX IF NOT EXISTS idx_cards_user_id ON cards(user_id)")
                logger.info("cards 表 user_id 列添加完成")

            # 检查并添加 delay_seconds 列（用于自动发货延时功能）
            try:
                self._execute_sql(cursor, "SELECT delay_seconds FROM cards LIMIT 1")
            except sqlite3.OperationalError:
                # delay_seconds 列不存在，需要添加
                logger.info("正在为 cards 表添加 delay_seconds 列...")
                self._execute_sql(cursor, "ALTER TABLE cards ADD COLUMN delay_seconds INTEGER DEFAULT 0")
                logger.info("cards 表 delay_seconds 列添加完成")

            # 检查并添加 item_id 列（用于自动回复商品ID功能）
            try:
                self._execute_sql(cursor, "SELECT item_id FROM keywords LIMIT 1")
            except sqlite3.OperationalError:
                # item_id 列不存在，需要添加
                logger.info("正在为 keywords 表添加 item_id 列...")
                self._execute_sql(cursor, "ALTER TABLE keywords ADD COLUMN item_id TEXT")
                logger.info("keywords 表 item_id 列添加完成")

            # 创建商品信息表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS item_info (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                item_title TEXT,
                item_description TEXT,
                item_category TEXT,
                item_price TEXT,
                item_detail TEXT,
                is_multi_spec BOOLEAN DEFAULT FALSE,
                knowledge_base TEXT,
                kb_updated_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE,
                UNIQUE(cookie_id, item_id)
            )
            ''')

            # 检查并添加 multi_quantity_delivery 列（用于多数量发货功能）
            try:
                self._execute_sql(cursor, "SELECT multi_quantity_delivery FROM item_info LIMIT 1")
            except sqlite3.OperationalError:
                # multi_quantity_delivery 列不存在，需要添加
                logger.info("正在为 item_info 表添加 multi_quantity_delivery 列...")
                self._execute_sql(cursor, "ALTER TABLE item_info ADD COLUMN multi_quantity_delivery BOOLEAN DEFAULT FALSE")
                logger.info("item_info 表 multi_quantity_delivery 列添加完成")

            # 创建索引：加速卡券关联商品搜索（cookie_id 过滤 + item_id/item_title 模糊匹配）
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_item_info_cookie_id ON item_info(cookie_id)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_item_info_item_id ON item_info(item_id)')

            # 创建自动发货规则表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS delivery_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword TEXT NOT NULL,
                card_id INTEGER NOT NULL,
                delivery_count INTEGER DEFAULT 1,
                enabled BOOLEAN DEFAULT TRUE,
                description TEXT,
                delivery_times INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (card_id) REFERENCES cards(id) ON DELETE CASCADE
            )
            ''')

            # 创建默认回复表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS default_replies (
                cookie_id TEXT PRIMARY KEY,
                enabled BOOLEAN DEFAULT FALSE,
                reply_content TEXT,
                reply_image_url TEXT,
                reply_once BOOLEAN DEFAULT FALSE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 添加 reply_once 字段（如果不存在）
            try:
                cursor.execute('ALTER TABLE default_replies ADD COLUMN reply_once BOOLEAN DEFAULT FALSE')
                self.conn.commit()
                logger.info("已添加 reply_once 字段到 default_replies 表")
            except sqlite3.OperationalError as e:
                if "duplicate column name" not in str(e).lower():
                    logger.warning(f"添加 reply_once 字段失败: {e}")

            # 添加 reply_image_url 字段（如果不存在）
            try:
                cursor.execute('ALTER TABLE default_replies ADD COLUMN reply_image_url TEXT')
                self.conn.commit()
                logger.info("已添加 reply_image_url 字段到 default_replies 表")
            except sqlite3.OperationalError as e:
                if "duplicate column name" not in str(e).lower():
                    logger.warning(f"添加 reply_image_url 字段失败: {e}")

            # 创建指定商品回复表
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS item_replay (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id TEXT NOT NULL,
                    cookie_id TEXT NOT NULL,
                    reply_content TEXT NOT NULL ,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # 创建默认回复记录表（记录已回复的chat_id）
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS default_reply_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                replied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(cookie_id, chat_id),
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 创建通知渠道表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS notification_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                type TEXT NOT NULL CHECK (type IN ('qq','ding_talk','dingtalk','feishu','lark','bark','email','webhook','wechat','telegram')),
                config TEXT NOT NULL,
                enabled BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')

            # 创建系统设置表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS system_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                description TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')

            # 创建定时任务配置表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS scheduled_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_code TEXT UNIQUE NOT NULL,
                task_name TEXT NOT NULL,
                interval_seconds INTEGER NOT NULL DEFAULT 60,
                enabled BOOLEAN DEFAULT TRUE,
                description TEXT,
                last_run_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')

            # 创建消息通知配置表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS message_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                channel_id INTEGER NOT NULL,
                enabled BOOLEAN DEFAULT TRUE,
                notify_types TEXT DEFAULT 'chat,delivery,account',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE,
                FOREIGN KEY (channel_id) REFERENCES notification_channels(id) ON DELETE CASCADE,
                UNIQUE(cookie_id, channel_id)
            )
            ''')

            # 创建商品上新/降价监控任务表（E5 最小版，逻辑见 utils/listing_monitor.py）
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS listing_monitor_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                keyword TEXT NOT NULL,
                monitor_type TEXT NOT NULL DEFAULT 'new' CHECK (monitor_type IN ('new','price_drop')),
                price_min REAL,
                price_max REAL,
                sort_str TEXT DEFAULT '',
                enabled BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 商品监控价格快照表（UNIQUE(task_id, item_id) 支撑 upsert）
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS listing_monitor_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                item_id TEXT NOT NULL,
                title TEXT,
                price REAL,
                first_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(task_id, item_id),
                FOREIGN KEY (task_id) REFERENCES listing_monitor_tasks(id) ON DELETE CASCADE
            )
            ''')

            # 选品雷达：扫描任务表与样本表（逻辑见 utils/product_selection/store.py）
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS selection_scans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                cookie_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'running',
                keywords TEXT NOT NULL,
                fetch_detail INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                finished_at TIMESTAMP,
                error TEXT,
                result TEXT
            )
            ''')

            cursor.execute('''
            CREATE TABLE IF NOT EXISTS selection_scan_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scan_id INTEGER NOT NULL,
                keyword TEXT NOT NULL,
                item_id TEXT NOT NULL,
                title TEXT,
                price REAL,
                want_count INTEGER,
                browse_count INTEGER,
                collect_count INTEGER,
                seller_nick TEXT,
                seller_rating_count INTEGER,
                seller_good_rate REAL,
                seller_sold_total INTEGER,
                seller_item_count INTEGER,
                cat_id TEXT,
                published_at TIMESTAMP,
                tags TEXT,
                detail_fetched INTEGER NOT NULL DEFAULT 0
            )
            ''')

            cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_selection_items_scan ON selection_scan_items(scan_id, keyword)
            ''')

            # 创建用户设置表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS user_settings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                description TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                UNIQUE(user_id, key)
            )
            ''')

            # 创建风控日志表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS risk_control_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie_id TEXT NOT NULL,
                event_type TEXT NOT NULL DEFAULT 'slider_captcha',
                event_description TEXT,
                processing_result TEXT,
                processing_status TEXT DEFAULT 'processing',
                error_message TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 创建登录审计日志表（C5）：只记录账号/邮箱/IP/UA/方式/结果，
            # 绝不写入密码或验证码明文
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS login_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT,
                email TEXT,
                client_ip TEXT,
                user_agent TEXT,
                login_type TEXT NOT NULL DEFAULT 'password',
                success INTEGER NOT NULL DEFAULT 0,
                reason TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')
            cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_login_logs_created_at
            ON login_logs(created_at DESC)
            ''')

            # 创建Token缓存表
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS xy_token_cache (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL UNIQUE,
                token TEXT NOT NULL,
                device_id TEXT NOT NULL,
                expire_at TIMESTAMP NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')

            # 插入默认系统设置（不包括管理员密码，由reply_server.py初始化）
            cursor.execute('''
            INSERT OR IGNORE INTO system_settings (key, value, description) VALUES
            ('theme_color', 'blue', '主题颜色'),
            ('registration_enabled', 'true', '是否开启用户注册'),
            ('show_default_login_info', 'true', '是否显示默认登录信息'),
            ('login_captcha_enabled', 'true', '登录滑动验证码开关'),
            ('smtp_server', '', 'SMTP服务器地址'),
            ('smtp_port', '587', 'SMTP端口'),
            ('smtp_user', '', 'SMTP登录用户名（发件邮箱）'),
            ('smtp_password', '', 'SMTP登录密码/授权码'),
            ('smtp_from', '', '发件人显示名（留空则使用用户名）'),
            ('smtp_use_tls', 'true', '是否启用TLS'),
            ('smtp_use_ssl', 'false', '是否启用SSL'),
            ('captcha.slider_mode', 'browser', '滑块滑动方式: browser=浏览器自动滑动, real_mouse=真实鼠标滑动'),
            ('auth_denied_ips', '', '登录/注册/发码入口的 IP 黑名单（逗号分隔，留空表示不限制）'),
            ('auth_trust_forwarded', 'false', '是否信任 X-Forwarded-For 作为客户端 IP（仅反代部署时开启）'),
            ('blocked_message_ids', '', '额外忽略的消息发送者 ID（逗号分隔；官方机器人与系统通知已内置）')
            ''')

            # 插入默认定时任务配置
            cursor.execute('''
            INSERT OR IGNORE INTO scheduled_tasks (task_code, task_name, interval_seconds, enabled, description) VALUES
            ('token_renewal', 'Token 续期', 3600, 1, 'Token 自动续期（默认1小时）'),
            ('cookie_refresh', 'Cookie 刷新', 3600, 1, 'Cookie 自动刷新（默认1小时）'),
            ('cleanup', '清理任务', 300, 1, '清理过期锁/缓存/日志（默认5分钟）'),
            ('db_backup', '数据库备份', 86400, 1, 'SQLite 数据库备份（默认24小时）'),
            ('delivery_timeout', '发货超时检测', 600, 1, '检测超时未发货订单（默认10分钟）'),
            ('listing_monitor', '商品监控采集', 600, 1, '商品上新/降价监控（默认10分钟，风控克制不建议更短间隔）'),
            ('redelivery', '自动补发货', 600, 1, '补发未成功发货的订单（每单冷却10分钟、最多3次）')
            ''')

            # 检查并升级数据库
            self.check_and_upgrade_db(cursor)

            # 执行数据库迁移
            self._migrate_database(cursor)

            # 风控日志重启收尾：上个进程遗留的 processing 状态永远不会再被更新，
            # 启动时统一标记为 failed，避免脏状态无限累积
            try:
                cursor.execute(
                    "UPDATE risk_control_logs SET processing_status = 'failed', "
                    "error_message = COALESCE(error_message, '服务重启导致处理中断') "
                    "WHERE processing_status = 'processing'"
                )
                if cursor.rowcount > 0:
                    logger.info(f"风控日志重启收尾：{cursor.rowcount} 条遗留 processing 记录已标记为 failed")
            except Exception as cleanup_e:
                logger.warning(f"风控日志重启收尾失败（不影响启动）: {cleanup_e}")

            self.conn.commit()
            logger.info("数据库初始化完成")
        except Exception as e:
            logger.error(f"数据库初始化失败: {e}")
            self.conn.rollback()
            raise

    def _migrate_database(self, cursor):
        """执行数据库迁移"""
        # AI 迁移独立执行：即使其他迁移步骤失败，也不能让 AI 功能静默失效
        try:
            self._migrate_ai_phase2(cursor)
        except Exception as e:
            logger.error(f"AI 数据库迁移失败（AI 功能可能不可用）: {e}")

        try:
            self._migrate_ai_phase3(cursor)
        except Exception as e:
            logger.error(f"AI Phase 3 数据库迁移失败（记忆库功能可能不可用）: {e}")

        try:
            self._migrate_redelivery_columns(cursor)
        except Exception as e:
            logger.error(f"自动补发货数据库迁移失败（补发功能可能不可用）: {e}")

        try:
            # 检查cards表是否存在image_url列
            cursor.execute("PRAGMA table_info(cards)")
            columns = [column[1] for column in cursor.fetchall()]

            if 'image_url' not in columns:
                logger.info("添加cards表的image_url列...")
                cursor.execute("ALTER TABLE cards ADD COLUMN image_url TEXT")
                logger.info("数据库迁移完成：添加image_url列")

            # 检查并更新CHECK约束（重建表以支持image类型）
            self._update_cards_table_constraints(cursor)

            # 检查cookies表是否存在remark列
            cursor.execute("PRAGMA table_info(cookies)")
            cookie_columns = [column[1] for column in cursor.fetchall()]

            if 'remark' not in cookie_columns:
                logger.info("添加cookies表的remark列...")
                cursor.execute("ALTER TABLE cookies ADD COLUMN remark TEXT DEFAULT ''")
                logger.info("数据库迁移完成：添加remark列")

            # 检查cookies表是否存在pause_duration列
            if 'pause_duration' not in cookie_columns:
                logger.info("添加cookies表的pause_duration列...")
                cursor.execute("ALTER TABLE cookies ADD COLUMN pause_duration INTEGER DEFAULT 10")
                logger.info("数据库迁移完成：添加pause_duration列")

            # 检查 message_notifications 表是否存在 notify_types 列（D1 事件类型订阅）。
            # 该列的 ALTER 原来只在 update_admin_user_id 里执行，而后者仅当
            # db_version == '1.0' 时被调用——版本号已升到 1.1+ 的老库永远补不上，
            # get_account_notifications 会持续报 "no such column: mn.notify_types"。
            # 这里改为无条件幂等补列（与上面 remark / pause_duration 同一模式）。
            cursor.execute("PRAGMA table_info(message_notifications)")
            message_notification_columns = [column[1] for column in cursor.fetchall()]
            if 'notify_types' not in message_notification_columns:
                logger.info("添加message_notifications表的notify_types列...")
                cursor.execute(
                    "ALTER TABLE message_notifications ADD COLUMN notify_types TEXT "
                    "DEFAULT 'chat,delivery,account'"
                )
                cursor.execute(
                    "UPDATE message_notifications SET notify_types = 'chat,delivery,account' "
                    "WHERE notify_types IS NULL"
                )
                logger.info("数据库迁移完成：添加notify_types列")

        except Exception as e:
            logger.error(f"数据库迁移失败: {e}")
            # 迁移失败不应该阻止程序启动
            pass

    @staticmethod
    def _table_columns(cursor, table_name: str) -> set:
        """读取表字段名（表名仅限内部常量，不接受外部输入）"""
        cursor.execute(f"PRAGMA table_info({table_name})")
        return {row[1] for row in cursor.fetchall()}

    @staticmethod
    def _version_tuple(version: str) -> tuple:
        """版本号转整数元组（'1.10' → (1, 10)），避免字符串比较把 1.10 当成低于 1.2"""
        try:
            return tuple(int(part) for part in str(version).split('.'))
        except (TypeError, ValueError):
            return (0,)

    def _backup_database_file(self, reason: str) -> Optional[str]:
        """迁移前使用 SQLite backup API 备份数据库，返回备份路径"""
        if not self.db_path or self.db_path == ':memory:':
            return None
        try:
            backup_dir = os.path.join(os.path.dirname(self.db_path) or '.', 'backups')
            os.makedirs(backup_dir, exist_ok=True)
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            basename = os.path.splitext(os.path.basename(self.db_path))[0]
            backup_path = os.path.join(backup_dir, f"{basename}_{reason}_{timestamp}.db")
            self.conn.commit()
            backup_conn = sqlite3.connect(backup_path)
            try:
                self.conn.backup(backup_conn)
            finally:
                backup_conn.close()
            logger.info(f"数据库迁移前备份完成: {backup_path}")
            return backup_path
        except Exception as e:
            logger.error(f"数据库迁移前备份失败（继续迁移）: {e}")
            return None

    def _migrate_redelivery_columns(self, cursor):
        """自动补发货：orders 增加尝试次数 / 最近补发时间 / 最近失败原因

        补发属于「重复发货即资损」的高风险动作，必须能按订单追责，
        因此把每次尝试的计数、时间和原因都落在订单行上。
        """
        migrations = [
            ('delivery_attempts', 'INTEGER DEFAULT 0'),
            ('last_redelivery_at', 'TIMESTAMP'),
            ('last_delivery_error', 'TEXT'),
        ]
        try:
            existing = self._table_columns(cursor, 'orders')
        except Exception as e:
            logger.warning(f"读取 orders 表字段失败，跳过补发货迁移: {e}")
            return

        for column_name, column_type in migrations:
            if column_name in existing:
                continue
            try:
                cursor.execute(f"ALTER TABLE orders ADD COLUMN {column_name} {column_type}")
                logger.info(f"数据库迁移：orders 添加 {column_name}")
            except Exception as e:
                logger.error(f"数据库迁移失败 orders.{column_name}: {e}")

    def _migrate_ai_phase2(self, cursor):
        """迁移 AI 兼容层、售前售后阶段和调用观测字段

        设计原则：
        - 只做 ALTER TABLE ADD COLUMN / CREATE TABLE IF NOT EXISTS，不删除历史数据；
        - 首次发现缺列时先备份数据库；
        - 经验库只做“售后标签”回填，不删除任何经验。
        """
        column_migrations = [
            ('ai_reply_settings', 'backup_model_name', 'TEXT'),
            ('ai_reply_settings', 'backup_api_key', 'TEXT'),
            ('ai_reply_settings', 'backup_base_url', 'TEXT'),
            ('ai_reply_settings', 'extra_body_json', 'TEXT'),
            ('ai_reply_settings', 'fallback_reply', 'TEXT'),
            ('ai_conversations', 'sales_stage', 'TEXT'),
            ('ai_conversations', 'stage_confidence', 'REAL'),
            ('ai_conversations', 'stage_reason', 'TEXT'),
            ('agent_lessons', 'sales_stage', 'TEXT'),
            ('auto_reply_message_logs', 'sales_stage', 'TEXT'),
            ('auto_reply_message_logs', 'ai_model', 'TEXT'),
            ('auto_reply_message_logs', 'finish_reason', 'TEXT'),
            ('auto_reply_message_logs', 'latency_ms', 'INTEGER'),
            ('auto_reply_message_logs', 'prompt_tokens', 'INTEGER'),
            ('auto_reply_message_logs', 'completion_tokens', 'INTEGER'),
            ('auto_reply_message_logs', 'error_type', 'TEXT'),
        ]

        missing = []
        for table_name, column_name, column_type in column_migrations:
            try:
                if column_name not in self._table_columns(cursor, table_name):
                    missing.append((table_name, column_name, column_type))
            except Exception as e:
                logger.warning(f"检查 {table_name}.{column_name} 失败: {e}")

        if missing:
            self._backup_database_file("ai_phase2")
            for table_name, column_name, column_type in missing:
                try:
                    cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")
                    logger.info(f"数据库迁移：{table_name} 添加 {column_name}")
                except Exception as e:
                    logger.error(f"数据库迁移失败 {table_name}.{column_name}: {e}")

        cursor.execute('''
        CREATE TABLE IF NOT EXISTS ai_call_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cookie_id TEXT,
            chat_id TEXT,
            item_id TEXT,
            purpose TEXT DEFAULT 'reply',
            provider TEXT,
            model TEXT,
            base_url_host TEXT,
            sales_stage TEXT,
            finish_reason TEXT,
            latency_ms INTEGER DEFAULT 0,
            prompt_tokens INTEGER DEFAULT 0,
            completion_tokens INTEGER DEFAULT 0,
            reasoning_tokens INTEGER DEFAULT 0,
            attempts INTEGER DEFAULT 1,
            success BOOLEAN DEFAULT TRUE,
            fallback_used BOOLEAN DEFAULT FALSE,
            error_type TEXT,
            error_message TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_ai_call_logs_cookie_created ON ai_call_logs(cookie_id, created_at)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_ai_call_logs_success ON ai_call_logs(success, created_at)')

        cursor.execute('''
        CREATE TABLE IF NOT EXISTS llm_capability_cache (
            provider_key TEXT PRIMARY KEY,
            cookie_id TEXT,
            base_url_host TEXT,
            model TEXT,
            param_mode TEXT DEFAULT 'max_tokens',
            temperature_enabled BOOLEAN DEFAULT TRUE,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        ''')

        cursor.execute('''
        CREATE TABLE IF NOT EXISTS sales_stage_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cookie_id TEXT NOT NULL,
            chat_id TEXT,
            user_id TEXT,
            item_id TEXT,
            sales_stage TEXT NOT NULL,
            confidence REAL DEFAULT 0.0,
            reason TEXT,
            source TEXT DEFAULT 'system',
            message_text TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_stage_events_chat ON sales_stage_events(cookie_id, chat_id, created_at)')

        # 订单查询索引：售前/售后判定按买家维度查询
        # 老库若缺少 buyer_id 列，索引失败不应中断后续迁移
        try:
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_orders_buyer ON orders(cookie_id, buyer_id)')
        except Exception as e:
            logger.warning(f"创建买家订单索引失败（不影响启动）: {e}")

        # 经验库售后标签回填（只更新标签，不删除数据；通过 system_settings 保证只执行一次）
        try:
            cursor.execute("SELECT value FROM system_settings WHERE key = 'migration_agent_lessons_stage_v1'")
            row = cursor.fetchone()
            if not row or row[0] != '1':
                cursor.execute('''
                UPDATE agent_lessons
                SET sales_stage = 'post_sale'
                WHERE sales_stage IS NULL
                  AND (
                    lesson_text LIKE '%退款%' OR lesson_text LIKE '%退货%' OR
                    lesson_text LIKE '%售后%' OR lesson_text LIKE '%退订%' OR
                    lesson_text LIKE '%投诉%' OR lesson_text LIKE '%补发%' OR
                    lesson_text LIKE '%换货%' OR lesson_text LIKE '%维修%' OR
                    lesson_text LIKE '%保修%'
                  )
                ''')
                updated = cursor.rowcount
                cursor.execute('''
                INSERT OR REPLACE INTO system_settings (key, value, description, updated_at)
                VALUES ('migration_agent_lessons_stage_v1', '1', '经验库售后阶段标签回填', CURRENT_TIMESTAMP)
                ''')
                logger.info(f"经验库售后标签回填完成: {updated} 条（仅打标签，未删除）")
        except Exception as e:
            logger.warning(f"经验库售后标签回填失败（不影响启动）: {e}")

    def _migrate_ai_phase3(self, cursor):
        """Phase 3/4：商品 FAQ 聚合、知识库版本、结果归因与记忆健康度。

        迁移原则与 Phase 2 一致：只新增列/表，不删除历史数据；
        新增列前先备份数据库；已有 6 万条建议通过按需重建 FAQ 统计，
        不在启动迁移里做全量 Python 计算，避免拖慢启动。
        """
        column_migrations = [
            ('ai_reply_settings', 'banned_words', 'TEXT'),
            ('ai_reply_settings', 'reasoning_model', 'BOOLEAN DEFAULT 0'),
            ('ai_reply_settings', 'request_timeout', 'INTEGER DEFAULT 60'),
            ('ai_reply_settings', 'max_reply_tokens', 'INTEGER DEFAULT 500'),
            ('ai_reply_settings', 'temperature', 'REAL DEFAULT 0.7'),
            ('ai_reply_settings', 'ai_reply_block_ordered_users', 'INTEGER DEFAULT 0'),
            ('knowledge_suggestions', 'sales_stage', 'TEXT'),
            ('knowledge_suggestions', 'normalized_question', 'TEXT'),
            ('knowledge_suggestions', 'ask_count', 'INTEGER DEFAULT 1'),
            ('knowledge_suggestions', 'last_asked_at', 'TIMESTAMP'),
            ('knowledge_suggestions', 'merged_into_id', 'INTEGER'),
            ('item_info', 'kb_version', 'TEXT'),
            ('item_info', 'kb_source', 'TEXT'),
        ]

        missing = []
        for table_name, column_name, column_type in column_migrations:
            try:
                if column_name not in self._table_columns(cursor, table_name):
                    missing.append((table_name, column_name, column_type))
            except Exception as e:
                logger.warning(f"检查 {table_name}.{column_name} 失败: {e}")

        if missing:
            self._backup_database_file("ai_phase3")
            for table_name, column_name, column_type in missing:
                try:
                    cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")
                    logger.info(f"数据库迁移：{table_name} 添加 {column_name}")
                except Exception as e:
                    logger.error(f"数据库迁移失败 {table_name}.{column_name}: {e}")

        cursor.execute('''
        CREATE TABLE IF NOT EXISTS item_faq_stats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cookie_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            normalized_question TEXT NOT NULL,
            question TEXT NOT NULL,
            suggested_answer TEXT,
            sales_stage TEXT DEFAULT 'unknown',
            ask_count INTEGER DEFAULT 1,
            first_asked_at TIMESTAMP,
            last_asked_at TIMESTAMP,
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(cookie_id, item_id, normalized_question, sales_stage)
        )
        ''')
        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_item_faq_stats_lookup
        ON item_faq_stats(cookie_id, item_id, sales_stage, ask_count DESC)
        ''')

        cursor.execute('''
        CREATE TABLE IF NOT EXISTS conversation_outcomes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cookie_id TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            user_id TEXT,
            item_id TEXT,
            order_id TEXT,
            order_status TEXT,
            outcome TEXT DEFAULT 'unknown',
            amount REAL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(cookie_id, chat_id, item_id, order_id)
        )
        ''')
        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_conversation_outcomes_lookup
        ON conversation_outcomes(cookie_id, item_id, outcome)
        ''')

        cursor.execute('''
        CREATE TABLE IF NOT EXISTS memory_evolution_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            last_run_at TIMESTAMP,
            last_conversation_id INTEGER,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        ''')
        cursor.execute('''
        INSERT OR IGNORE INTO memory_evolution_state (id, last_run_at)
        VALUES (1, NULL)
        ''')

        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_suggestions_review
        ON knowledge_suggestions(cookie_id, item_id, status, sales_stage)
        ''')
        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_ai_conversations_chat
        ON ai_conversations(cookie_id, chat_id, created_at)
        ''')

    def _update_cards_table_constraints(self, cursor):
        """更新cards表的CHECK约束以支持image类型"""
        try:
            # 尝试插入一个测试的image类型记录来检查约束
            cursor.execute('''
                INSERT INTO cards (name, type, user_id)
                VALUES ('__test_image_constraint__', 'image', 1)
            ''')
            # 如果插入成功，立即删除测试记录
            cursor.execute("DELETE FROM cards WHERE name = '__test_image_constraint__'")
            logger.info("cards表约束检查通过，支持image类型")
        except Exception as e:
            if "CHECK constraint failed" in str(e) or "constraint" in str(e).lower():
                logger.info("检测到旧的CHECK约束，开始更新cards表...")

                # 重建表以更新约束
                try:
                    # 1. 创建新表
                    cursor.execute('''
                    CREATE TABLE IF NOT EXISTS cards_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        type TEXT NOT NULL CHECK (type IN ('api', 'text', 'data', 'image')),
                        api_config TEXT,
                        text_content TEXT,
                        data_content TEXT,
                        image_url TEXT,
                        description TEXT,
                        enabled BOOLEAN DEFAULT TRUE,
                        delay_seconds INTEGER DEFAULT 0,
                        is_multi_spec BOOLEAN DEFAULT FALSE,
                        spec_name TEXT,
                        spec_value TEXT,
                        user_id INTEGER NOT NULL DEFAULT 1,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (user_id) REFERENCES users (id)
                    )
                    ''')

                    # 2. 复制数据
                    cursor.execute('''
                    INSERT INTO cards_new (id, name, type, api_config, text_content, data_content, image_url,
                                          description, enabled, delay_seconds, is_multi_spec, spec_name, spec_value,
                                          user_id, created_at, updated_at)
                    SELECT id, name, type, api_config, text_content, data_content, image_url,
                           description, enabled, delay_seconds, is_multi_spec, spec_name, spec_value,
                           user_id, created_at, updated_at
                    FROM cards
                    ''')

                    # 3. 删除旧表
                    cursor.execute("DROP TABLE cards")

                    # 4. 重命名新表
                    cursor.execute("ALTER TABLE cards_new RENAME TO cards")

                    logger.info("cards表约束更新完成，现在支持image类型")

                except Exception as rebuild_error:
                    logger.error(f"重建cards表失败: {rebuild_error}")
                    # 如果重建失败，尝试回滚
                    try:
                        cursor.execute("DROP TABLE IF EXISTS cards_new")
                    except:
                        pass
            else:
                logger.error(f"检查cards表约束时出现未知错误: {e}")
            
    def check_and_upgrade_db(self, cursor):
        """检查数据库版本并执行必要的升级（版本号按整数元组比较，避免 '1.10' < '1.2' 的字符串坑）"""
        try:
            # 获取当前数据库版本
            raw_version = self.get_system_setting("db_version") or "1.0"
            current_version = self._version_tuple(raw_version)
            logger.info(f"当前数据库版本: {raw_version}")

            if current_version == (1, 0):
                logger.info("开始升级数据库到版本1.0...")
                self.update_admin_user_id(cursor)
                self.set_system_setting("db_version", "1.0", "数据库版本号")
                logger.info("数据库升级到版本1.0完成")

            # 如果版本低于需要升级的版本，执行升级
            if current_version < (1, 1):
                logger.info("开始升级数据库到版本1.1...")
                self.upgrade_notification_channels_table(cursor)
                self.set_system_setting("db_version", "1.1", "数据库版本号")
                logger.info("数据库升级到版本1.1完成")

            # 升级到版本1.2 - 支持更多通知渠道类型
            if current_version < (1, 2):
                logger.info("开始升级数据库到版本1.2...")
                self.upgrade_notification_channels_types(cursor)
                self.set_system_setting("db_version", "1.2", "数据库版本号")
                logger.info("数据库升级到版本1.2完成")

            # 升级到版本1.3 - 添加关键词类型和图片URL字段
            if current_version < (1, 3):
                logger.info("开始升级数据库到版本1.3...")
                self.upgrade_keywords_table_for_image_support(cursor)
                self.set_system_setting("db_version", "1.3", "数据库版本号")
                logger.info("数据库升级到版本1.3完成")

            # 升级到版本1.4 - 通知渠道类型（与1.2同一迁移，仅推进版本号）
            if current_version < (1, 4):
                logger.info("开始升级数据库到版本1.4...")
                self.upgrade_notification_channels_types(cursor)
                self.set_system_setting("db_version", "1.4", "数据库版本号")
                logger.info("数据库升级到版本1.4完成")

            # 升级到版本1.5 - 为cookies表添加账号登录字段
            if current_version < (1, 5):
                logger.info("开始升级数据库到版本1.5...")
                self.upgrade_cookies_table_for_account_login(cursor)
                self.set_system_setting("db_version", "1.5", "数据库版本号")
                logger.info("数据库升级到版本1.5完成")

            # 升级到版本1.6 - 添加fuzzy_match和knowledge_base字段
            if current_version < (1, 6):
                logger.info("开始升级数据库到版本1.6...")
                self.upgrade_db_to_v1_6(cursor)
                self.set_system_setting("db_version", "1.6", "数据库版本号")
                logger.info("数据库升级到版本1.6完成")

            # 迁移遗留数据（在所有版本升级完成后执行）
            self.migrate_legacy_data(cursor)

        except Exception as e:
            logger.error(f"数据库版本检查或升级失败: {e}")
            raise
            
    def update_admin_user_id(self, cursor):
        """更新admin用户ID"""
        try:
            logger.info("开始更新admin用户ID...")
            # 创建默认admin用户（只在首次初始化时创建）
            cursor.execute('SELECT COUNT(*) FROM users WHERE username = ?', ('admin',))
            admin_exists = cursor.fetchone()[0] > 0

            if not admin_exists:
                # 首次创建admin用户
                # 优先使用环境变量 ADMIN_PASSWORD（bcrypt 哈希）
                env_admin_password = os.getenv('ADMIN_PASSWORD', '')
                if env_admin_password:
                    admin_password_hash = hash_password(env_admin_password)
                    cursor.execute('''
                    INSERT INTO users (username, email, password_hash) VALUES
                    ('admin', 'admin@localhost', ?)
                    ''', (admin_password_hash,))
                    logger.info("创建默认admin用户（密码来自环境变量 ADMIN_PASSWORD，bcrypt 已加密存储）")
                else:
                    # 内置默认密码存为 legacy SHA256，保持“是否默认密码”可检测；
                    # 用户修改密码后自动升级为 bcrypt
                    admin_password_hash = _legacy_sha256(BUILTIN_DEFAULT_ADMIN_PASSWORD)
                    cursor.execute('''
                    INSERT INTO users (username, email, password_hash) VALUES
                    ('admin', 'admin@localhost', ?)
                    ''', (admin_password_hash,))
                    logger.info(f"创建默认admin用户，默认密码: {BUILTIN_DEFAULT_ADMIN_PASSWORD}（请登录后立即修改）")

            # 获取admin用户ID，用于历史数据绑定
            self._execute_sql(cursor, "SELECT id FROM users WHERE username = 'admin'")
            admin_user = cursor.fetchone()
            if admin_user:
                admin_user_id = admin_user[0]

                # 将历史cookies数据绑定到admin用户（如果user_id列不存在）
                try:
                    self._execute_sql(cursor, "SELECT user_id FROM cookies LIMIT 1")
                except sqlite3.OperationalError:
                    # user_id列不存在，需要添加并更新历史数据
                    self._execute_sql(cursor, "ALTER TABLE cookies ADD COLUMN user_id INTEGER")
                    self._execute_sql(cursor, "UPDATE cookies SET user_id = ? WHERE user_id IS NULL", (admin_user_id,))
                else:
                    # user_id列存在，更新NULL值
                    self._execute_sql(cursor, "UPDATE cookies SET user_id = ? WHERE user_id IS NULL", (admin_user_id,))

                # 为cookies表添加auto_confirm字段（如果不存在）
                try:
                    self._execute_sql(cursor, "SELECT auto_confirm FROM cookies LIMIT 1")
                except sqlite3.OperationalError:
                    # auto_confirm列不存在，需要添加并设置默认值
                    self._execute_sql(cursor, "ALTER TABLE cookies ADD COLUMN auto_confirm INTEGER DEFAULT 1")
                    self._execute_sql(cursor, "UPDATE cookies SET auto_confirm = 1 WHERE auto_confirm IS NULL")
                else:
                    # auto_confirm列存在，更新NULL值
                    self._execute_sql(cursor, "UPDATE cookies SET auto_confirm = 1 WHERE auto_confirm IS NULL")

                # 为delivery_rules表添加user_id字段（如果不存在）
                try:
                    self._execute_sql(cursor, "SELECT user_id FROM delivery_rules LIMIT 1")
                except sqlite3.OperationalError:
                    # user_id列不存在，需要添加并更新历史数据
                    self._execute_sql(cursor, "ALTER TABLE delivery_rules ADD COLUMN user_id INTEGER")
                    self._execute_sql(cursor, "UPDATE delivery_rules SET user_id = ? WHERE user_id IS NULL", (admin_user_id,))
                else:
                    # user_id列存在，更新NULL值
                    self._execute_sql(cursor, "UPDATE delivery_rules SET user_id = ? WHERE user_id IS NULL", (admin_user_id,))

                # notify_types 列已移到 _migrate_database 里无条件补列
                # （这里原来只在 db_version == '1.0' 时执行，1.1+ 的老库永远补不上）

                # 为notification_channels表添加user_id字段（如果不存在）
                try:
                    self._execute_sql(cursor, "SELECT user_id FROM notification_channels LIMIT 1")
                except sqlite3.OperationalError:
                    # user_id列不存在，需要添加并更新历史数据
                    self._execute_sql(cursor, "ALTER TABLE notification_channels ADD COLUMN user_id INTEGER")
                    self._execute_sql(cursor, "UPDATE notification_channels SET user_id = ? WHERE user_id IS NULL", (admin_user_id,))
                else:
                    # user_id列存在，更新NULL值
                    self._execute_sql(cursor, "UPDATE notification_channels SET user_id = ? WHERE user_id IS NULL", (admin_user_id,))

                # 为email_verifications表添加type字段（如果不存在）
                try:
                    self._execute_sql(cursor, "SELECT type FROM email_verifications LIMIT 1")
                except sqlite3.OperationalError:
                    # type列不存在，需要添加并更新历史数据
                    self._execute_sql(cursor, "ALTER TABLE email_verifications ADD COLUMN type TEXT DEFAULT 'register'")
                    self._execute_sql(cursor, "UPDATE email_verifications SET type = 'register' WHERE type IS NULL")
                else:
                    # type列存在，更新NULL值
                    self._execute_sql(cursor, "UPDATE email_verifications SET type = 'register' WHERE type IS NULL")

                # 为cards表添加多规格字段（如果不存在）
                try:
                    self._execute_sql(cursor, "SELECT is_multi_spec FROM cards LIMIT 1")
                except sqlite3.OperationalError:
                    # 多规格字段不存在，需要添加
                    self._execute_sql(cursor, "ALTER TABLE cards ADD COLUMN is_multi_spec BOOLEAN DEFAULT FALSE")
                    self._execute_sql(cursor, "ALTER TABLE cards ADD COLUMN spec_name TEXT")
                    self._execute_sql(cursor, "ALTER TABLE cards ADD COLUMN spec_value TEXT")
                    logger.info("为cards表添加多规格字段")

                # 为item_info表添加多规格字段（如果不存在）
                try:
                    self._execute_sql(cursor, "SELECT is_multi_spec FROM item_info LIMIT 1")
                except sqlite3.OperationalError:
                    # 多规格字段不存在，需要添加
                    self._execute_sql(cursor, "ALTER TABLE item_info ADD COLUMN is_multi_spec BOOLEAN DEFAULT FALSE")
                    logger.info("为item_info表添加多规格字段")

                # 为item_info表添加多数量发货字段（如果不存在）
                try:
                    self._execute_sql(cursor, "SELECT multi_quantity_delivery FROM item_info LIMIT 1")
                except sqlite3.OperationalError:
                    # 多数量发货字段不存在，需要添加
                    self._execute_sql(cursor, "ALTER TABLE item_info ADD COLUMN multi_quantity_delivery BOOLEAN DEFAULT FALSE")
                    logger.info("为item_info表添加多数量发货字段")

                # 检查orders表是否有is_bargain字段
                try:
                    self._execute_sql(cursor, "SELECT is_bargain FROM orders LIMIT 1")
                except sqlite3.OperationalError:
                    # is_bargain字段不存在，需要添加
                    self._execute_sql(cursor, "ALTER TABLE orders ADD COLUMN is_bargain INTEGER DEFAULT 0")
                    logger.info("为orders表添加is_bargain字段")

                # 处理keywords表的唯一约束问题
                # 由于SQLite不支持直接修改约束，我们需要重建表
                self._migrate_keywords_table_constraints(cursor)

            self.conn.commit()
            logger.info(f"admin用户ID更新完成")
        except Exception as e:
            logger.error(f"更新admin用户ID失败: {e}")
            raise
            
    def upgrade_notification_channels_table(self, cursor):
        """升级notification_channels表的type字段约束"""
        try:
            logger.info("开始升级notification_channels表...")
            
            # 检查表是否存在
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='notification_channels'")
            if not cursor.fetchone():
                logger.info("notification_channels表不存在，无需升级")
                return True
                
            # 检查表中是否有数据
            cursor.execute("SELECT COUNT(*) FROM notification_channels")
            count = cursor.fetchone()[0]

            # 删除可能存在的临时表
            cursor.execute("DROP TABLE IF EXISTS notification_channels_new")

            # 创建临时表
            cursor.execute('''
            CREATE TABLE notification_channels_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                type TEXT NOT NULL CHECK (type IN ('qq','ding_talk')),
                config TEXT NOT NULL,
                enabled BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')
            
            # 复制数据，并转换不兼容的类型
            if count > 0:
                logger.info(f"复制 {count} 条通知渠道数据到新表")
                # 先查看现有数据的类型
                cursor.execute("SELECT DISTINCT type FROM notification_channels")
                existing_types = [row[0] for row in cursor.fetchall()]
                logger.info(f"现有通知渠道类型: {existing_types}")

                # 获取所有现有数据进行逐行处理
                cursor.execute("SELECT * FROM notification_channels")
                existing_data = cursor.fetchall()

                # 逐行转移数据，确保类型映射正确
                for row in existing_data:
                    old_type = row[3] if len(row) > 3 else 'qq'  # type字段，默认为qq

                    # 类型映射规则
                    type_mapping = {
                        'dingtalk': 'ding_talk',
                        'ding_talk': 'ding_talk',
                        'qq': 'qq',
                        'email': 'qq',  # 暂时映射为qq，后续版本会支持
                        'webhook': 'qq',  # 暂时映射为qq，后续版本会支持
                        'wechat': 'qq',  # 暂时映射为qq，后续版本会支持
                        'telegram': 'qq'  # 暂时映射为qq，后续版本会支持
                    }

                    new_type = type_mapping.get(old_type, 'qq')  # 默认转换为qq类型

                    if old_type != new_type:
                        logger.info(f"转换通知渠道类型: {old_type} -> {new_type}")

                    # 插入到新表
                    cursor.execute('''
                    INSERT INTO notification_channels_new
                    (id, name, user_id, type, config, enabled, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        row[0],  # id
                        row[1],  # name
                        row[2],  # user_id
                        new_type,  # type (转换后的)
                        row[4] if len(row) > 4 else '{}',  # config
                        row[5] if len(row) > 5 else True,  # enabled
                        row[6] if len(row) > 6 else None,  # created_at
                        row[7] if len(row) > 7 else None   # updated_at
                    ))
            
            # 删除旧表
            cursor.execute("DROP TABLE notification_channels")
            
            # 重命名新表
            cursor.execute("ALTER TABLE notification_channels_new RENAME TO notification_channels")
            
            logger.info("notification_channels表升级完成")
            return True
        except Exception as e:
            logger.error(f"升级notification_channels表失败: {e}")
            raise

    def upgrade_notification_channels_types(self, cursor):
        """升级notification_channels表支持更多渠道类型"""
        try:
            logger.info("开始升级notification_channels表支持更多渠道类型...")

            # 检查表是否存在
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='notification_channels'")
            if not cursor.fetchone():
                logger.info("notification_channels表不存在，无需升级")
                return True

            # 检查表中是否有数据
            cursor.execute("SELECT COUNT(*) FROM notification_channels")
            count = cursor.fetchone()[0]

            # 获取现有数据
            existing_data = []
            if count > 0:
                cursor.execute("SELECT * FROM notification_channels")
                existing_data = cursor.fetchall()
                logger.info(f"备份 {count} 条通知渠道数据")

            # 创建新表，支持所有通知渠道类型
            cursor.execute('''
            CREATE TABLE notification_channels_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                type TEXT NOT NULL CHECK (type IN ('qq','ding_talk','dingtalk','feishu','lark','bark','email','webhook','wechat','telegram')),
                config TEXT NOT NULL,
                enabled BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            ''')

            # 复制数据，同时处理类型映射
            if existing_data:
                logger.info(f"迁移 {len(existing_data)} 条通知渠道数据到新表")
                for row in existing_data:
                    # 处理类型映射，支持更多渠道类型
                    old_type = row[3] if len(row) > 3 else 'qq'  # type字段

                    # 完整的类型映射规则，支持所有通知渠道
                    type_mapping = {
                        'ding_talk': 'dingtalk',  # 统一为dingtalk
                        'dingtalk': 'dingtalk',
                        'qq': 'qq',
                        'feishu': 'feishu',      # 飞书通知
                        'lark': 'lark',          # 飞书通知（英文名）
                        'bark': 'bark',          # Bark通知
                        'email': 'email',        # 邮件通知
                        'webhook': 'webhook',    # Webhook通知
                        'wechat': 'wechat',      # 微信通知
                        'telegram': 'telegram'   # Telegram通知
                    }

                    new_type = type_mapping.get(old_type, 'qq')  # 默认为qq

                    if old_type != new_type:
                        logger.info(f"转换通知渠道类型: {old_type} -> {new_type}")

                    # 插入到新表，确保字段完整性
                    cursor.execute('''
                    INSERT INTO notification_channels_new
                    (id, name, user_id, type, config, enabled, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        row[0],  # id
                        row[1],  # name
                        row[2],  # user_id
                        new_type,  # type (转换后的)
                        row[4] if len(row) > 4 else '{}',  # config
                        row[5] if len(row) > 5 else True,  # enabled
                        row[6] if len(row) > 6 else None,  # created_at
                        row[7] if len(row) > 7 else None   # updated_at
                    ))

            # 删除旧表
            cursor.execute("DROP TABLE notification_channels")

            # 重命名新表
            cursor.execute("ALTER TABLE notification_channels_new RENAME TO notification_channels")

            logger.info("notification_channels表类型升级完成")
            logger.info("✅ 现在支持以下所有通知渠道类型:")
            logger.info("   - qq (QQ通知)")
            logger.info("   - ding_talk/dingtalk (钉钉通知)")
            logger.info("   - feishu/lark (飞书通知)")
            logger.info("   - bark (Bark通知)")
            logger.info("   - email (邮件通知)")
            logger.info("   - webhook (Webhook通知)")
            logger.info("   - wechat (微信通知)")
            logger.info("   - telegram (Telegram通知)")
            return True
        except Exception as e:
            logger.error(f"升级notification_channels表类型失败: {e}")
            raise

    def upgrade_cookies_table_for_account_login(self, cursor):
        """升级cookies表支持账号密码登录功能"""
        try:
            logger.info("开始为cookies表添加账号登录相关字段...")

            # 为cookies表添加username字段（如果不存在）
            try:
                self._execute_sql(cursor, "SELECT username FROM cookies LIMIT 1")
                logger.info("cookies表username字段已存在")
            except sqlite3.OperationalError:
                # username字段不存在，需要添加
                self._execute_sql(cursor, "ALTER TABLE cookies ADD COLUMN username TEXT DEFAULT ''")
                logger.info("为cookies表添加username字段")

            # 为cookies表添加password字段（如果不存在）
            try:
                self._execute_sql(cursor, "SELECT password FROM cookies LIMIT 1")
                logger.info("cookies表password字段已存在")
            except sqlite3.OperationalError:
                # password字段不存在，需要添加
                self._execute_sql(cursor, "ALTER TABLE cookies ADD COLUMN password TEXT DEFAULT ''")
                logger.info("为cookies表添加password字段")

            # 为cookies表添加show_browser字段（如果不存在）
            try:
                self._execute_sql(cursor, "SELECT show_browser FROM cookies LIMIT 1")
                logger.info("cookies表show_browser字段已存在")
            except sqlite3.OperationalError:
                # show_browser字段不存在，需要添加
                self._execute_sql(cursor, "ALTER TABLE cookies ADD COLUMN show_browser INTEGER DEFAULT 0")
                logger.info("为cookies表添加show_browser字段")

            logger.info("✅ cookies表账号登录字段升级完成")
            logger.info("   - username: 用于密码登录的用户名")
            logger.info("   - password: 用于密码登录的密码")
            logger.info("   - show_browser: 登录时是否显示浏览器（0=隐藏，1=显示）")
            return True
        except Exception as e:
            logger.error(f"升级cookies表账号登录字段失败: {e}")
            raise



    def upgrade_db_to_v1_6(self, cursor):
        """升级数据库到版本1.6 - 添加fuzzy_match和knowledge_base字段"""
        try:
            # 1. 检查keywords表是否有fuzzy_match字段
            cursor.execute("PRAGMA table_info(keywords)")
            columns = [column[1] for column in cursor.fetchall()]
            
            if 'fuzzy_match' not in columns:
                logger.info("添加fuzzy_match字段到keywords表...")
                cursor.execute("ALTER TABLE keywords ADD COLUMN fuzzy_match INTEGER DEFAULT 0")

            # 2. 检查item_info表是否有knowledge_base字段
            cursor.execute("PRAGMA table_info(item_info)")
            columns = [column[1] for column in cursor.fetchall()]
            
            if 'knowledge_base' not in columns:
                logger.info("添加knowledge_base字段到item_info表...")
                cursor.execute("ALTER TABLE item_info ADD COLUMN knowledge_base TEXT")
            
            if 'kb_updated_at' not in columns:
                logger.info("添加kb_updated_at字段到item_info表...")
                cursor.execute("ALTER TABLE item_info ADD COLUMN kb_updated_at TIMESTAMP")

        except Exception as e:
            logger.error(f"升级数据库到版本1.6失败: {e}")
            raise

    def migrate_legacy_data(self, cursor):
        """迁移遗留数据到新表结构"""
        try:
            logger.info("开始检查和迁移遗留数据...")

            # 检查是否有需要迁移的老表
            legacy_tables = [
                'old_notification_channels',
                'legacy_delivery_rules',
                'old_keywords',
                'backup_cookies'
            ]

            for table_name in legacy_tables:
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table_name,))
                if cursor.fetchone():
                    logger.info(f"发现遗留表: {table_name}，开始迁移数据...")
                    self._migrate_table_data(cursor, table_name)

            logger.info("遗留数据迁移完成")
            return True
        except Exception as e:
            logger.error(f"迁移遗留数据失败: {e}")
            return False

    def _migrate_table_data(self, cursor, table_name: str):
        """迁移指定表的数据"""
        try:
            if table_name == 'old_notification_channels':
                # 迁移通知渠道数据
                cursor.execute(f"SELECT COUNT(*) FROM {table_name}")
                count = cursor.fetchone()[0]

                if count > 0:
                    cursor.execute(f"SELECT * FROM {table_name}")
                    old_data = cursor.fetchall()

                    for row in old_data:
                        # 处理数据格式转换
                        cursor.execute('''
                        INSERT OR IGNORE INTO notification_channels
                        (name, user_id, type, config, enabled)
                        VALUES (?, ?, ?, ?, ?)
                        ''', (
                            row[1] if len(row) > 1 else f"迁移渠道_{row[0]}",
                            row[2] if len(row) > 2 else 1,  # 默认admin用户
                            self._normalize_channel_type(row[3] if len(row) > 3 else 'qq'),
                            row[4] if len(row) > 4 else '{}',
                            row[5] if len(row) > 5 else True
                        ))

                    logger.info(f"成功迁移 {count} 条通知渠道数据")

                    # 迁移完成后删除老表
                    cursor.execute(f"DROP TABLE {table_name}")
                    logger.info(f"已删除遗留表: {table_name}")

        except Exception as e:
            logger.error(f"迁移表 {table_name} 数据失败: {e}")

    def _normalize_channel_type(self, old_type: str) -> str:
        """标准化通知渠道类型"""
        type_mapping = {
            'ding_talk': 'dingtalk',
            'dingtalk': 'dingtalk',
            'qq': 'qq',
            'email': 'email',
            'webhook': 'webhook',
            'wechat': 'wechat',
            'telegram': 'telegram',
            # 处理一些可能的变体
            'dingding': 'dingtalk',
            'weixin': 'wechat',
            'tg': 'telegram'
        }
        return type_mapping.get(old_type.lower(), 'qq')
    
    def _migrate_keywords_table_constraints(self, cursor):
        """迁移keywords表的约束，支持基于商品ID的唯一性校验"""
        try:
            # 检查是否已经迁移过（通过检查是否存在新的唯一索引）
            cursor.execute("SELECT name FROM sqlite_master WHERE type='index' AND name='idx_keywords_unique_with_item'")
            if cursor.fetchone():
                logger.info("keywords表约束已经迁移过，跳过")
                return

            logger.info("开始迁移keywords表约束...")

            # 1. 创建临时表，不设置主键约束
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS keywords_temp (
                cookie_id TEXT,
                keyword TEXT,
                reply TEXT,
                item_id TEXT,
                FOREIGN KEY (cookie_id) REFERENCES cookies(id) ON DELETE CASCADE
            )
            ''')

            # 2. 复制现有数据到临时表
            cursor.execute('''
            INSERT INTO keywords_temp (cookie_id, keyword, reply, item_id)
            SELECT cookie_id, keyword, reply, item_id FROM keywords
            ''')

            # 3. 删除原表
            cursor.execute('DROP TABLE keywords')

            # 4. 重命名临时表
            cursor.execute('ALTER TABLE keywords_temp RENAME TO keywords')

            # 5. 创建复合唯一索引来实现我们需要的约束逻辑
            # 对于item_id为空的情况：(cookie_id, keyword)必须唯一
            cursor.execute('''
            CREATE UNIQUE INDEX idx_keywords_unique_no_item
            ON keywords(cookie_id, keyword)
            WHERE item_id IS NULL OR item_id = ''
            ''')

            # 对于item_id不为空的情况：(cookie_id, keyword, item_id)必须唯一
            cursor.execute('''
            CREATE UNIQUE INDEX idx_keywords_unique_with_item
            ON keywords(cookie_id, keyword, item_id)
            WHERE item_id IS NOT NULL AND item_id != ''
            ''')

            logger.info("keywords表约束迁移完成")

        except Exception as e:
            logger.error(f"迁移keywords表约束失败: {e}")
            # 如果迁移失败，尝试回滚
            try:
                cursor.execute('DROP TABLE IF EXISTS keywords_temp')
            except:
                pass
            raise

    def close(self):
        """关闭数据库连接"""
        if self.conn:
            self.conn.close()
            self.conn = None
    
    def get_connection(self):
        """获取数据库连接，如果已关闭则重新连接"""
        if self.conn is None:
            self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
            _configure_sqlite(self.conn, "db_manager:reconnect")
        return self.conn

    def _log_sql(self, sql: str, params: tuple = None, operation: str = "EXECUTE"):
        """记录SQL执行日志"""
        if not self.sql_log_enabled:
            return

        # 格式化参数
        params_str = ""
        if params:
            if isinstance(params, (list, tuple)):
                if len(params) > 0:
                    # 限制参数长度，避免日志过长
                    formatted_params = []
                    for param in params:
                        if isinstance(param, str) and len(param) > 100:
                            formatted_params.append(f"{param[:100]}...")
                        else:
                            formatted_params.append(repr(param))
                    params_str = f" | 参数: [{', '.join(formatted_params)}]"

        # 格式化SQL（移除多余空白）
        formatted_sql = ' '.join(sql.split())

        # 根据配置的日志级别输出
        log_message = f"🗄️ SQL {operation}: {formatted_sql}{params_str}"

        if self.sql_log_level == 'DEBUG':
            logger.debug(log_message)
        elif self.sql_log_level == 'INFO':
            logger.info(log_message)
        elif self.sql_log_level == 'WARNING':
            logger.warning(log_message)
        else:
            logger.debug(log_message)

    def _execute_sql(self, cursor, sql: str, params: tuple = None):
        """执行SQL并记录日志"""
        self._log_sql(sql, params, "EXECUTE")
        if params:
            return cursor.execute(sql, params)
        else:
            return cursor.execute(sql)

    def _executemany_sql(self, cursor, sql: str, params_list):
        """批量执行SQL并记录日志"""
        self._log_sql(sql, f"批量执行 {len(params_list)} 条记录", "EXECUTEMANY")
        return cursor.executemany(sql, params_list)
    
    # -------------------- Cookie操作 --------------------
    def save_cookie(self, cookie_id: str, cookie_value: str, user_id: int = None) -> bool:
        """保存Cookie到数据库，如存在则更新"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 如果没有提供user_id，尝试从现有记录获取，否则使用admin用户ID
                if user_id is None:
                    self._execute_sql(cursor, "SELECT user_id FROM cookies WHERE id = ?", (cookie_id,))
                    existing = cursor.fetchone()
                    if existing:
                        user_id = existing[0]
                    else:
                        # 获取admin用户ID作为默认值
                        self._execute_sql(cursor, "SELECT id FROM users WHERE username = 'admin'")
                        admin_user = cursor.fetchone()
                        user_id = admin_user[0] if admin_user else 1

                self._execute_sql(cursor,
                    "INSERT OR REPLACE INTO cookies (id, value, user_id) VALUES (?, ?, ?)",
                    (cookie_id, cookie_value, user_id)
                )

                self.conn.commit()
                logger.info(f"Cookie保存成功: {cookie_id} (用户ID: {user_id})")

                # 验证保存结果
                self._execute_sql(cursor, "SELECT user_id FROM cookies WHERE id = ?", (cookie_id,))
                saved_user_id = cursor.fetchone()
                if saved_user_id:
                    logger.info(f"Cookie保存验证: {cookie_id} 实际绑定到用户ID: {saved_user_id[0]}")
                else:
                    logger.error(f"Cookie保存验证失败: {cookie_id} 未找到记录")
                return True
            except Exception as e:
                logger.error(f"Cookie保存失败: {e}")
                self.conn.rollback()
                return False

    
    def delete_cookie(self, cookie_id: str) -> bool:
        """从数据库删除Cookie及其关键字"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                # 删除关联的关键字
                self._execute_sql(cursor, "DELETE FROM keywords WHERE cookie_id = ?", (cookie_id,))
                # 删除Cookie
                self._execute_sql(cursor, "DELETE FROM cookies WHERE id = ?", (cookie_id,))
                self.conn.commit()
                logger.debug(f"Cookie删除成功: {cookie_id}")
                return True
            except Exception as e:
                logger.error(f"Cookie删除失败: {e}")
                self.conn.rollback()
                return False
    
    def get_cookie(self, cookie_id: str) -> Optional[str]:
        """获取指定Cookie值"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "SELECT value FROM cookies WHERE id = ?", (cookie_id,))
                result = cursor.fetchone()
                return result[0] if result else None
            except Exception as e:
                logger.error(f"获取Cookie失败: {e}")
                return None
    
    def get_all_cookies(self, user_id: int = None) -> Dict[str, str]:
        """获取所有Cookie（支持用户隔离）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if user_id is not None:
                    self._execute_sql(cursor, "SELECT id, value FROM cookies WHERE user_id = ?", (user_id,))
                else:
                    self._execute_sql(cursor, "SELECT id, value FROM cookies")
                return {row[0]: row[1] for row in cursor.fetchall()}
            except Exception as e:
                logger.error(f"获取所有Cookie失败: {e}")
                return {}



    def get_cookie_by_id(self, cookie_id: str) -> Optional[Dict[str, str]]:
        """根据ID获取Cookie信息

        Args:
            cookie_id: Cookie ID

        Returns:
            Dict包含cookie信息，包括cookies_str字段，如果不存在返回None
        """
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "SELECT id, value, created_at FROM cookies WHERE id = ?", (cookie_id,))
                result = cursor.fetchone()
                if result:
                    return {
                        'id': result[0],
                        'cookies_str': result[1],  # 使用cookies_str字段名以匹配调用方期望
                        'value': result[1],        # 保持向后兼容
                        'created_at': result[2]
                    }
                return None
            except Exception as e:
                logger.error(f"根据ID获取Cookie失败: {e}")
                return None

    def get_cookie_details(self, cookie_id: str) -> Optional[Dict[str, any]]:
        """获取Cookie的详细信息，包括user_id、auto_confirm、remark、pause_duration、username、password和show_browser"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "SELECT id, value, user_id, auto_confirm, remark, pause_duration, username, password, show_browser, created_at FROM cookies WHERE id = ?", (cookie_id,))
                result = cursor.fetchone()
                if result:
                    return {
                        'id': result[0],
                        'value': result[1],
                        'user_id': result[2],
                        'auto_confirm': bool(result[3]),
                        'remark': result[4] or '',
                        'pause_duration': result[5] if result[5] is not None else 10,  # 0是有效值，表示不暂停
                        'username': result[6] or '',
                        # 解密登录密码（存量明文兼容返回）；外部仅做判空/掩码展示，不回写数据库
                        'password': decrypt_cookie_password(result[7] or ''),
                        'show_browser': bool(result[8]) if result[8] is not None else False,
                        'created_at': result[9]
                    }
                return None
            except Exception as e:
                logger.error(f"获取Cookie详细信息失败: {e}")
                return None

    def update_auto_confirm(self, cookie_id: str, auto_confirm: bool) -> bool:
        """更新Cookie的自动确认发货设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "UPDATE cookies SET auto_confirm = ? WHERE id = ?", (int(auto_confirm), cookie_id))
                self.conn.commit()
                logger.info(f"更新账号 {cookie_id} 自动确认发货设置: {'开启' if auto_confirm else '关闭'}")
                return True
            except Exception as e:
                logger.error(f"更新自动确认发货设置失败: {e}")
                return False

    def update_cookie_remark(self, cookie_id: str, remark: str) -> bool:
        """更新Cookie的备注"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "UPDATE cookies SET remark = ? WHERE id = ?", (remark, cookie_id))
                self.conn.commit()
                logger.info(f"更新账号 {cookie_id} 备注: {remark}")
                return True
            except Exception as e:
                logger.error(f"更新账号备注失败: {e}")
                return False

    def update_cookie_pause_duration(self, cookie_id: str, pause_duration: int) -> bool:
        """更新Cookie的自动回复暂停时间"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "UPDATE cookies SET pause_duration = ? WHERE id = ?", (pause_duration, cookie_id))
                self.conn.commit()
                logger.info(f"更新账号 {cookie_id} 自动回复暂停时间: {pause_duration}分钟")
                return True
            except Exception as e:
                logger.error(f"更新账号自动回复暂停时间失败: {e}")
                return False

    def get_cookie_pause_duration(self, cookie_id: str) -> int:
        """获取Cookie的自动回复暂停时间"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "SELECT pause_duration FROM cookies WHERE id = ?", (cookie_id,))
                result = cursor.fetchone()
                if result:
                    if result[0] is None:
                        logger.warning(f"账号 {cookie_id} 的pause_duration为NULL，使用默认值10分钟并修复数据库")
                        # 修复数据库中的NULL值
                        self._execute_sql(cursor, "UPDATE cookies SET pause_duration = 10 WHERE id = ?", (cookie_id,))
                        self.conn.commit()
                        return 10
                    return result[0]  # 返回实际值，包括0（0表示不暂停）
                else:
                    logger.warning(f"账号 {cookie_id} 未找到记录，使用默认值10分钟")
                    return 10
            except Exception as e:
                logger.error(f"获取账号自动回复暂停时间失败: {e}")
                return 10

    def update_cookie_account_info(self, cookie_id: str, cookie_value: str = None, username: str = None, password: str = None, show_browser: bool = None, user_id: int = None) -> bool:
        """更新Cookie的账号信息（包括cookie值、用户名、密码和显示浏览器设置）
        如果记录不存在，会先创建记录（需要提供cookie_value和user_id）
        """
        with self.lock:
            try:
                cursor = self.conn.cursor()
                
                # 检查记录是否存在
                self._execute_sql(cursor, "SELECT id FROM cookies WHERE id = ?", (cookie_id,))
                exists = cursor.fetchone() is not None
                
                if not exists:
                    # 记录不存在，需要创建新记录
                    if cookie_value is None:
                        logger.warning(f"账号 {cookie_id} 不存在，且未提供cookie_value，无法创建新记录")
                        return False
                    
                    # 如果没有提供user_id，尝试从现有记录获取，否则使用admin用户ID
                    if user_id is None:
                        # 获取admin用户ID作为默认值
                        self._execute_sql(cursor, "SELECT id FROM users WHERE username = 'admin'")
                        admin_user = cursor.fetchone()
                        user_id = admin_user[0] if admin_user else 1
                    
                    # 构建插入语句
                    insert_fields = ['id', 'value', 'user_id']
                    insert_values = [cookie_id, cookie_value, user_id]
                    insert_placeholders = ['?', '?', '?']
                    
                    if username is not None:
                        insert_fields.append('username')
                        insert_values.append(username)
                        insert_placeholders.append('?')
                    
                    if password is not None:
                        insert_fields.append('password')
                        # 加密存储闲鱼账号登录密码
                        insert_values.append(encrypt_cookie_password(password, self.db_path))
                        insert_placeholders.append('?')
                    
                    if show_browser is not None:
                        insert_fields.append('show_browser')
                        insert_values.append(1 if show_browser else 0)
                        insert_placeholders.append('?')
                    
                    sql = f"INSERT INTO cookies ({', '.join(insert_fields)}) VALUES ({', '.join(insert_placeholders)})"
                    self._execute_sql(cursor, sql, tuple(insert_values))
                    self.conn.commit()
                    logger.info(f"创建新账号 {cookie_id} 并保存信息成功: {insert_fields}")
                    return True
                else:
                    # 记录存在，执行更新
                    # 构建动态SQL更新语句
                    update_fields = []
                    params = []
                    
                    if cookie_value is not None:
                        update_fields.append("value = ?")
                        params.append(cookie_value)
                    
                    if username is not None:
                        update_fields.append("username = ?")
                        params.append(username)
                    
                    if password is not None:
                        update_fields.append("password = ?")
                        # 加密存储闲鱼账号登录密码
                        params.append(encrypt_cookie_password(password, self.db_path))
                    
                    if show_browser is not None:
                        update_fields.append("show_browser = ?")
                        params.append(1 if show_browser else 0)
                    
                    if not update_fields:
                        logger.warning(f"更新账号 {cookie_id} 信息时没有提供任何更新字段")
                        return False
                    
                    params.append(cookie_id)
                    sql = f"UPDATE cookies SET {', '.join(update_fields)} WHERE id = ?"
                    
                    self._execute_sql(cursor, sql, tuple(params))
                    self.conn.commit()
                    logger.info(f"更新账号 {cookie_id} 信息成功: {update_fields}")
                    return True
            except Exception as e:
                logger.error(f"更新账号信息失败: {e}")
                import traceback
                logger.error(traceback.format_exc())
                self.conn.rollback()
                return False

    def get_auto_confirm(self, cookie_id: str) -> bool:
        """获取Cookie的自动确认发货设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "SELECT auto_confirm FROM cookies WHERE id = ?", (cookie_id,))
                result = cursor.fetchone()
                if result:
                    return bool(result[0])
                return True  # 默认开启
            except Exception as e:
                logger.error(f"获取自动确认发货设置失败: {e}")
                return True  # 出错时默认开启
    
    # -------------------- 关键字操作 --------------------
    def save_keywords(self, cookie_id: str, keywords: List[Tuple[str, str]]) -> bool:
        """保存关键字列表，先删除旧数据再插入新数据（向后兼容方法）"""
        # 转换为新格式（不包含item_id）
        keywords_with_item_id = [(keyword, reply, None) for keyword, reply in keywords]
        return self.save_keywords_with_item_id(cookie_id, keywords_with_item_id)

    def save_keywords_with_item_id(self, cookie_id: str, keywords: List[Tuple[str, str, str]]) -> bool:
        """保存关键字列表（包含商品ID），先删除旧数据再插入新数据"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 先删除该cookie_id的所有关键字
                self._execute_sql(cursor, "DELETE FROM keywords WHERE cookie_id = ?", (cookie_id,))

                # 插入新关键字，使用INSERT OR REPLACE来处理可能的唯一约束冲突
                for keyword, reply, item_id in keywords:
                    # 标准化item_id：空字符串转为NULL
                    normalized_item_id = item_id if item_id and item_id.strip() else None

                    try:
                        self._execute_sql(cursor,
                            "INSERT INTO keywords (cookie_id, keyword, reply, item_id) VALUES (?, ?, ?, ?)",
                            (cookie_id, keyword, reply, normalized_item_id))
                    except sqlite3.IntegrityError as ie:
                        # 如果遇到唯一约束冲突，记录详细错误信息
                        item_desc = f"商品ID: {normalized_item_id}" if normalized_item_id else "通用关键词"
                        logger.error(f"关键词唯一约束冲突: Cookie={cookie_id}, 关键词='{keyword}', {item_desc}")
                        raise ie

                self.conn.commit()
                logger.info(f"关键字保存成功: {cookie_id}, {len(keywords)}条")
                return True
            except Exception as e:
                logger.error(f"关键字保存失败: {e}")
                self.conn.rollback()
                return False

    def save_text_keywords_only(self, cookie_id: str, keywords: List[Tuple[str, str, str, bool]]) -> bool:
        """保存文本关键字列表，只删除文本类型的关键词，保留图片关键词"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 检查是否与现有图片关键词冲突
                for keyword, reply, item_id, fuzzy_match in keywords:
                    normalized_item_id = item_id if item_id and item_id.strip() else None

                    # 检查是否存在同名的图片关键词
                    if normalized_item_id:
                        # 有商品ID的情况：检查 (cookie_id, keyword, item_id) 是否存在图片关键词
                        self._execute_sql(cursor,
                            "SELECT type FROM keywords WHERE cookie_id = ? AND keyword = ? AND item_id = ? AND type = 'image'",
                            (cookie_id, keyword, normalized_item_id))
                    else:
                        # 通用关键词的情况：检查 (cookie_id, keyword) 是否存在图片关键词
                        self._execute_sql(cursor,
                            "SELECT type FROM keywords WHERE cookie_id = ? AND keyword = ? AND (item_id IS NULL OR item_id = '') AND type = 'image'",
                            (cookie_id, keyword))

                    if cursor.fetchone():
                        # 存在同名图片关键词，抛出友好的错误信息
                        item_desc = f"商品ID: {normalized_item_id}" if normalized_item_id else "通用关键词"
                        error_msg = f"关键词 '{keyword}' （{item_desc}） 已存在（图片关键词），无法保存为文本关键词"
                        logger.warning(f"文本关键词与图片关键词冲突: Cookie={cookie_id}, 关键词='{keyword}', {item_desc}")
                        raise ValueError(error_msg)

                # 只删除该cookie_id的文本类型关键字，保留图片关键词
                self._execute_sql(cursor,
                    "DELETE FROM keywords WHERE cookie_id = ? AND (type IS NULL OR type = 'text')",
                    (cookie_id,))

                # 插入新的文本关键字
                for keyword, reply, item_id, fuzzy_match in keywords:
                    # 标准化item_id：空字符串转为NULL
                    normalized_item_id = item_id if item_id and item_id.strip() else None
                    # 转换fuzzy_match为整数
                    fuzzy_match_int = 1 if fuzzy_match else 0

                    self._execute_sql(cursor,
                        "INSERT INTO keywords (cookie_id, keyword, reply, item_id, type, fuzzy_match) VALUES (?, ?, ?, ?, 'text', ?)",
                        (cookie_id, keyword, reply, normalized_item_id, fuzzy_match_int))

                self.conn.commit()
                logger.info(f"文本关键字保存成功: {cookie_id}, {len(keywords)}条，图片关键词已保留")
                return True
            except ValueError:
                # 重新抛出友好的错误信息
                raise
            except Exception as e:
                logger.error(f"文本关键字保存失败: {e}")
                self.conn.rollback()
                return False
    
    def get_keywords(self, cookie_id: str) -> List[Tuple[str, str]]:
        """获取指定Cookie的关键字列表（向后兼容方法）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "SELECT keyword, reply FROM keywords WHERE cookie_id = ?", (cookie_id,))
                return [(row[0], row[1]) for row in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取关键字失败: {e}")
                return []

    def get_keywords_with_item_id(self, cookie_id: str) -> List[Tuple[str, str, str]]:
        """获取指定Cookie的关键字列表（包含商品ID）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "SELECT keyword, reply, item_id FROM keywords WHERE cookie_id = ?", (cookie_id,))
                return [(row[0], row[1], row[2]) for row in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取关键字失败: {e}")
                return []

    def check_keyword_duplicate(self, cookie_id: str, keyword: str, item_id: str = None) -> bool:
        """检查关键词是否重复"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if item_id:
                    # 如果有商品ID，检查相同cookie_id、keyword、item_id的组合
                    self._execute_sql(cursor,
                        "SELECT COUNT(*) FROM keywords WHERE cookie_id = ? AND keyword = ? AND item_id = ?",
                        (cookie_id, keyword, item_id))
                else:
                    # 如果没有商品ID，检查相同cookie_id、keyword且item_id为空的组合
                    self._execute_sql(cursor,
                        "SELECT COUNT(*) FROM keywords WHERE cookie_id = ? AND keyword = ? AND (item_id IS NULL OR item_id = '')",
                        (cookie_id, keyword))

                count = cursor.fetchone()[0]
                return count > 0
            except Exception as e:
                logger.error(f"检查关键词重复失败: {e}")
                return False

    def save_image_keyword(self, cookie_id: str, keyword: str, image_url: str, item_id: str = None) -> bool:
        """保存图片关键词（调用前应先检查重复）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 标准化item_id：空字符串转为NULL
                normalized_item_id = item_id if item_id and item_id.strip() else None

                # 直接插入图片关键词（重复检查应在调用前完成）
                self._execute_sql(cursor,
                    "INSERT INTO keywords (cookie_id, keyword, reply, item_id, type, image_url) VALUES (?, ?, ?, ?, ?, ?)",
                    (cookie_id, keyword, '', normalized_item_id, 'image', image_url))

                self.conn.commit()
                logger.info(f"图片关键词保存成功: {cookie_id}, 关键词: {keyword}, 图片: {image_url}")
                return True
            except Exception as e:
                logger.error(f"图片关键词保存失败: {e}")
                self.conn.rollback()
                return False

    def get_keywords_with_type(self, cookie_id: str) -> List[Dict[str, any]]:
        """获取指定Cookie的关键字列表（包含类型信息）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor,
                    "SELECT keyword, reply, item_id, type, image_url, fuzzy_match FROM keywords WHERE cookie_id = ?",
                    (cookie_id,))

                results = []
                for row in cursor.fetchall():
                    keyword_data = {
                        'keyword': row[0],
                        'reply': row[1],
                        'item_id': row[2],
                        'type': row[3] or 'text',  # 默认为text类型
                        'image_url': row[4],
                        'fuzzy_match': row[5] if len(row) > 5 else 0  # 返回fuzzy_match字段
                    }
                    results.append(keyword_data)

                return results
            except Exception as e:
                logger.error(f"获取关键字失败: {e}")
                return []

    def update_keyword_image_url(self, cookie_id: str, keyword: str, new_image_url: str) -> bool:
        """更新关键词的图片URL"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 更新图片URL
                self._execute_sql(cursor,
                    "UPDATE keywords SET image_url = ? WHERE cookie_id = ? AND keyword = ? AND type = 'image'",
                    (new_image_url, cookie_id, keyword))

                self.conn.commit()

                # 检查是否有行被更新
                if cursor.rowcount > 0:
                    logger.info(f"关键词图片URL更新成功: {cookie_id}, 关键词: {keyword}, 新URL: {new_image_url}")
                    return True
                else:
                    logger.warning(f"未找到匹配的图片关键词: {cookie_id}, 关键词: {keyword}")
                    return False

            except Exception as e:
                logger.error(f"更新关键词图片URL失败: {e}")
                self.conn.rollback()
                return False

    def delete_keyword_by_index(self, cookie_id: str, index: int) -> bool:
        """根据索引删除关键词"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 先获取所有关键词
                self._execute_sql(cursor,
                    "SELECT rowid FROM keywords WHERE cookie_id = ? ORDER BY rowid",
                    (cookie_id,))
                rows = cursor.fetchall()

                if 0 <= index < len(rows):
                    rowid = rows[index][0]
                    self._execute_sql(cursor, "DELETE FROM keywords WHERE rowid = ?", (rowid,))
                    self.conn.commit()
                    logger.info(f"删除关键词成功: {cookie_id}, 索引: {index}")
                    return True
                else:
                    logger.warning(f"关键词索引超出范围: {index}")
                    return False

            except Exception as e:
                logger.error(f"删除关键词失败: {e}")
                self.conn.rollback()
                return False


    def get_all_keywords(self, user_id: int = None) -> Dict[str, List[Tuple[str, str]]]:
        """获取所有Cookie的关键字（支持用户隔离）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if user_id is not None:
                    cursor.execute("""
                    SELECT k.cookie_id, k.keyword, k.reply
                    FROM keywords k
                    JOIN cookies c ON k.cookie_id = c.id
                    WHERE c.user_id = ?
                    """, (user_id,))
                else:
                    self._execute_sql(cursor, "SELECT cookie_id, keyword, reply FROM keywords")

                result = {}
                for row in cursor.fetchall():
                    cookie_id, keyword, reply = row
                    if cookie_id not in result:
                        result[cookie_id] = []
                    result[cookie_id].append((keyword, reply))

                return result
            except Exception as e:
                logger.error(f"获取所有关键字失败: {e}")
                return {}

    def save_cookie_status(self, cookie_id: str, enabled: bool):
        """保存Cookie的启用状态"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT OR REPLACE INTO cookie_status (cookie_id, enabled, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ''', (cookie_id, enabled))
                self.conn.commit()
                logger.debug(f"保存Cookie状态: {cookie_id} -> {'启用' if enabled else '禁用'}")
            except Exception as e:
                logger.error(f"保存Cookie状态失败: {e}")
                raise

    def get_cookie_status(self, cookie_id: str) -> bool:
        """获取Cookie的启用状态"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('SELECT enabled FROM cookie_status WHERE cookie_id = ?', (cookie_id,))
                result = cursor.fetchone()
                return bool(result[0]) if result else True  # 默认启用
            except Exception as e:
                logger.error(f"获取Cookie状态失败: {e}")
                return True  # 出错时默认启用

    def get_all_cookie_status(self) -> Dict[str, bool]:
        """获取所有Cookie的启用状态"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('SELECT cookie_id, enabled FROM cookie_status')

                result = {}
                for row in cursor.fetchall():
                    cookie_id, enabled = row
                    result[cookie_id] = bool(enabled)

                return result
            except Exception as e:
                logger.error(f"获取所有Cookie状态失败: {e}")
                return {}

    # -------------------- AI回复设置操作 --------------------
    def save_ai_reply_settings(self, cookie_id: str, settings: dict) -> bool:
        """保存AI回复设置
        
        只更新传入的字段，未传入的字段保持原值（包括NULL）。
        这允许账号级别的 model_name, api_key, base_url 保持为 NULL，
        从而使系统回退到全局设置。
        """
        with self.lock:
            try:
                cursor = self.conn.cursor()
                
                # 首先检查记录是否存在
                cursor.execute('SELECT 1 FROM ai_reply_settings WHERE cookie_id = ?', (cookie_id,))
                exists = cursor.fetchone() is not None
                
                if exists:
                    # 记录存在，使用动态UPDATE只更新传入的字段
                    update_parts = []
                    values = []
                    
                    # 始终更新的字段（如果存在于settings中）
                    if 'ai_enabled' in settings:
                        update_parts.append('ai_enabled = ?')
                        values.append(settings['ai_enabled'])
                    if 'max_discount_percent' in settings:
                        update_parts.append('max_discount_percent = ?')
                        values.append(settings['max_discount_percent'])
                    if 'max_discount_amount' in settings:
                        update_parts.append('max_discount_amount = ?')
                        values.append(settings['max_discount_amount'])
                    if 'max_bargain_rounds' in settings:
                        update_parts.append('max_bargain_rounds = ?')
                        values.append(settings['max_bargain_rounds'])
                    if 'custom_prompts' in settings:
                        update_parts.append('custom_prompts = ?')
                        values.append(settings['custom_prompts'])
                    # 人工接管后只暂停 AI（默认关、10 分钟）
                    if 'manual_reply_ai_pause_enabled' in settings:
                        update_parts.append('manual_reply_ai_pause_enabled = ?')
                        values.append(1 if settings['manual_reply_ai_pause_enabled'] else 0)
                    if 'manual_reply_ai_pause_minutes' in settings:
                        try:
                            pause_minutes = int(settings['manual_reply_ai_pause_minutes'])
                        except (TypeError, ValueError):
                            pause_minutes = 10
                        update_parts.append('manual_reply_ai_pause_minutes = ?')
                        values.append(max(1, min(pause_minutes, 1440)))
                    # 已下单用户禁止 AI 回复（默认关）
                    if 'ai_reply_block_ordered_users' in settings:
                        update_parts.append('ai_reply_block_ordered_users = ?')
                        values.append(1 if settings['ai_reply_block_ordered_users'] else 0)
                    
                    # 可选字段：只有明确传入时才更新（支持设置为NULL或空字符串）
                    if 'model_name' in settings:
                        update_parts.append('model_name = ?')
                        values.append(settings['model_name'].strip() if settings['model_name'] else None)
                    if 'api_key' in settings:
                        update_parts.append('api_key = ?')
                        values.append(settings['api_key'].strip() if settings['api_key'] else None)
                    if 'base_url' in settings:
                        update_parts.append('base_url = ?')
                        values.append(settings['base_url'].strip() if settings['base_url'] else None)
                    if 'vision_model_name' in settings:
                        update_parts.append('vision_model_name = ?')
                        values.append(settings['vision_model_name'].strip() if settings['vision_model_name'] else None)
                    if 'vision_api_key' in settings:
                        update_parts.append('vision_api_key = ?')
                        values.append(settings['vision_api_key'].strip() if settings['vision_api_key'] else None)
                    if 'vision_base_url' in settings:
                        update_parts.append('vision_base_url = ?')
                        values.append(settings['vision_base_url'].strip() if settings['vision_base_url'] else None)
                    if 'backup_model_name' in settings:
                        update_parts.append('backup_model_name = ?')
                        values.append(settings['backup_model_name'].strip() if settings['backup_model_name'] else None)
                    if 'backup_api_key' in settings:
                        update_parts.append('backup_api_key = ?')
                        values.append(settings['backup_api_key'].strip() if settings['backup_api_key'] else None)
                    if 'backup_base_url' in settings:
                        update_parts.append('backup_base_url = ?')
                        values.append(settings['backup_base_url'].strip() if settings['backup_base_url'] else None)
                    if 'extra_body_json' in settings:
                        update_parts.append('extra_body_json = ?')
                        values.append(settings['extra_body_json'].strip() if settings['extra_body_json'] else None)
                    if 'fallback_reply' in settings:
                        update_parts.append('fallback_reply = ?')
                        values.append(settings['fallback_reply'].strip() if settings['fallback_reply'] else None)
                    if 'banned_words' in settings:
                        update_parts.append('banned_words = ?')
                        values.append(settings['banned_words'].strip() if settings['banned_words'] else None)
                    if 'reasoning_model' in settings:
                        update_parts.append('reasoning_model = ?')
                        values.append(1 if settings['reasoning_model'] else 0)
                    if 'request_timeout' in settings:
                        update_parts.append('request_timeout = ?')
                        values.append(int(settings['request_timeout']))
                    if 'max_reply_tokens' in settings:
                        update_parts.append('max_reply_tokens = ?')
                        values.append(int(settings['max_reply_tokens']))
                    if 'temperature' in settings:
                        update_parts.append('temperature = ?')
                        values.append(float(settings['temperature']))

                    if not update_parts:
                        logger.debug(f"AI回复设置没有变更: {cookie_id}")
                        return True
                        
                    update_parts.append('updated_at = CURRENT_TIMESTAMP')
                    values.append(cookie_id)
                    
                    sql = f"UPDATE ai_reply_settings SET {', '.join(update_parts)} WHERE cookie_id = ?"
                    cursor.execute(sql, values)
                else:
                    # 记录不存在，插入新记录
                    cursor.execute('''
                    INSERT INTO ai_reply_settings
                    (cookie_id, ai_enabled, model_name, api_key, base_url, vision_model_name, vision_api_key, vision_base_url,
                     backup_model_name, backup_api_key, backup_base_url, extra_body_json, fallback_reply,
                     banned_words, reasoning_model, request_timeout, max_reply_tokens, temperature,
                     max_discount_percent, max_discount_amount, max_bargain_rounds,
                     custom_prompts, manual_reply_ai_pause_enabled, manual_reply_ai_pause_minutes,
                     ai_reply_block_ordered_users,
                     updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ''', (
                        cookie_id,
                        settings.get('ai_enabled', False),
                        settings.get('model_name').strip() if settings.get('model_name') else None,
                        settings.get('api_key').strip() if settings.get('api_key') else None,
                        settings.get('base_url').strip() if settings.get('base_url') else None,
                        settings.get('vision_model_name').strip() if settings.get('vision_model_name') else None,
                        settings.get('vision_api_key').strip() if settings.get('vision_api_key') else None,
                        settings.get('vision_base_url').strip() if settings.get('vision_base_url') else None,
                        settings.get('backup_model_name').strip() if settings.get('backup_model_name') else None,
                        settings.get('backup_api_key').strip() if settings.get('backup_api_key') else None,
                        settings.get('backup_base_url').strip() if settings.get('backup_base_url') else None,
                        settings.get('extra_body_json').strip() if settings.get('extra_body_json') else None,
                        settings.get('fallback_reply').strip() if settings.get('fallback_reply') else None,
                        settings.get('banned_words').strip() if settings.get('banned_words') else None,
                        1 if settings.get('reasoning_model') else 0,
                        int(settings.get('request_timeout', 60)),
                        int(settings.get('max_reply_tokens', 500)),
                        float(settings.get('temperature', 0.7)),
                        settings.get('max_discount_percent', 10),
                        settings.get('max_discount_amount', 100),
                        settings.get('max_bargain_rounds', 3),
                        settings.get('custom_prompts', ''),
                        1 if settings.get('manual_reply_ai_pause_enabled') else 0,
                        max(1, min(int(settings.get('manual_reply_ai_pause_minutes', 10) or 10), 1440)),
                        1 if settings.get('ai_reply_block_ordered_users') else 0
                    ))
                
                self.conn.commit()
                logger.debug(f"AI回复设置保存成功: {cookie_id}")
                return True
            except Exception as e:
                logger.error(f"保存AI回复设置失败: {e}")
                self.conn.rollback()
                return False

    def get_ai_reply_settings(self, cookie_id: str) -> dict:
        """获取AI回复设置
        
        优先使用账号级别的设置，如果账号没有配置api_key/base_url/model_name，
        则从系统设置中读取全局AI配置作为默认值
        """
        # 默认值常量，用于判断是否使用系统设置
        DEFAULT_BASE_URL = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
        DEFAULT_MODEL = 'qwen-plus'
        
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT ai_enabled, model_name, api_key, base_url, vision_model_name, vision_api_key, vision_base_url,
                       backup_model_name, backup_api_key, backup_base_url, extra_body_json, fallback_reply,
                       banned_words, reasoning_model, request_timeout, max_reply_tokens, temperature,
                       max_discount_percent, max_discount_amount, max_bargain_rounds,
                       custom_prompts, manual_reply_ai_pause_enabled, manual_reply_ai_pause_minutes,
                       ai_reply_block_ordered_users
                FROM ai_reply_settings WHERE cookie_id = ?
                ''', (cookie_id,))

                result = cursor.fetchone()
                
                # 获取系统级别的AI设置作为默认值
                system_api_key = self.get_system_setting('ai_api_key') or ''
                system_base_url = self.get_system_setting('ai_api_url') or DEFAULT_BASE_URL
                system_model = self.get_system_setting('ai_model') or DEFAULT_MODEL
                
                # 获取系统级别的视觉模型设置作为默认值
                system_vision_api_key = self.get_system_setting('ai_vision_api_key') or os.getenv('QNAIGC_API_KEY', '')
                system_vision_base_url = self.get_system_setting('ai_vision_api_url') or os.getenv('QNAIGC_BASE_URL', 'https://api.qnaigc.com/v1')
                system_vision_model = self.get_system_setting('ai_vision_model') or os.getenv('QNAIGC_VISION_MODEL', 'google/gemini-3.5-flash')
                
                if result:
                    # 账号有设置，但如果api_key/base_url/model_name为空或等于默认值，使用系统设置
                    account_model = result[1]
                    account_api_key = result[2]
                    account_base_url = result[3]
                    
                    # 账号值非空即尊重账号选择（即使等于常量默认值）。
                    # 旧逻辑把等于 qwen-plus / DashScope 默认地址的账号值当作“未配置”，
                    # 导致账号显式选择的模型被系统设置覆盖。
                    use_model = account_model if account_model else system_model
                    use_api_key = account_api_key if account_api_key else system_api_key
                    use_base_url = account_base_url if account_base_url else system_base_url

                    # 视觉模型：账号级 > 系统级 > 环境变量
                    account_vision_model = result[4]
                    account_vision_api_key = result[5]
                    account_vision_base_url = result[6]
                    use_vision_model = account_vision_model if account_vision_model else system_vision_model
                    use_vision_api_key = account_vision_api_key if account_vision_api_key else system_vision_api_key
                    use_vision_base_url = account_vision_base_url if account_vision_base_url else system_vision_base_url

                    return {
                        'ai_enabled': bool(result[0]),
                        'model_name': use_model,
                        'api_key': use_api_key,
                        'base_url': use_base_url,
                        'vision_model_name': use_vision_model,
                        'vision_api_key': use_vision_api_key,
                        'vision_base_url': use_vision_base_url,
                        'backup_model_name': result[7] or '',
                        'backup_api_key': result[8] or '',
                        'backup_base_url': result[9] or '',
                        'extra_body_json': result[10] or '',
                        'fallback_reply': result[11] or '',
                        'banned_words': result[12] or '',
                        'reasoning_model': bool(result[13]),
                        'request_timeout': int(result[14]) if result[14] else 60,
                        'max_reply_tokens': int(result[15]) if result[15] else 500,
                        'temperature': float(result[16]) if result[16] is not None else 0.7,
                        'max_discount_percent': result[17],
                        'max_discount_amount': result[18],
                        'max_bargain_rounds': result[19],
                        'custom_prompts': result[20],
                        'manual_reply_ai_pause_enabled': bool(result[21]),
                        'manual_reply_ai_pause_minutes': int(result[22]) if result[22] else 10,
                        'ai_reply_block_ordered_users': bool(result[23]),
                        'config_sources': {
                            'model_name': 'account' if account_model else 'system',
                            'api_key': 'account' if account_api_key else 'system',
                            'base_url': 'account' if account_base_url else 'system',
                            'vision_model_name': 'account' if account_vision_model else 'system',
                        },
                    }
                else:
                    # 账号没有设置，使用系统设置作为默认值
                    return {
                        'ai_enabled': False,
                        'model_name': system_model,
                        'api_key': system_api_key,
                        'base_url': system_base_url,
                        'vision_model_name': system_vision_model,
                        'vision_api_key': system_vision_api_key,
                        'vision_base_url': system_vision_base_url,
                        'backup_model_name': '',
                        'backup_api_key': '',
                        'backup_base_url': '',
                        'extra_body_json': '',
                        'fallback_reply': '',
                        'banned_words': '',
                        'reasoning_model': False,
                        'request_timeout': 60,
                        'max_reply_tokens': 500,
                        'temperature': 0.7,
                        'max_discount_percent': 10,
                        'max_discount_amount': 100,
                        'max_bargain_rounds': 3,
                        'custom_prompts': '',
                        'manual_reply_ai_pause_enabled': False,
                        'manual_reply_ai_pause_minutes': 10,
                        'ai_reply_block_ordered_users': False,
                        'config_sources': {
                            'model_name': 'system',
                            'api_key': 'system',
                            'base_url': 'system',
                            'vision_model_name': 'system',
                        },
                    }
            except Exception as e:
                logger.error(f"获取AI回复设置失败: {e}")
                return {
                    'ai_enabled': False,
                    'model_name': 'qwen-plus',
                    'api_key': '',
                    'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                    'vision_model_name': os.getenv('QNAIGC_VISION_MODEL', 'google/gemini-3.5-flash'),
                    'vision_api_key': os.getenv('QNAIGC_API_KEY', ''),
                    'vision_base_url': os.getenv('QNAIGC_BASE_URL', 'https://api.qnaigc.com/v1'),
                    'backup_model_name': '',
                    'backup_api_key': '',
                    'backup_base_url': '',
                    'extra_body_json': '',
                    'fallback_reply': '',
                    'banned_words': '',
                    'reasoning_model': False,
                    'request_timeout': 60,
                    'max_reply_tokens': 500,
                    'temperature': 0.7,
                    'max_discount_percent': 10,
                    'max_discount_amount': 100,
                    'max_bargain_rounds': 3,
                    'custom_prompts': '',
                    'manual_reply_ai_pause_enabled': False,
                    'manual_reply_ai_pause_minutes': 10,
                    'ai_reply_block_ordered_users': False,
                    'config_sources': {
                        'model_name': 'fallback',
                        'api_key': 'fallback',
                        'base_url': 'fallback',
                        'vision_model_name': 'fallback',
                    },
                }

    def get_all_ai_reply_settings(self) -> Dict[str, dict]:
        """获取所有账号的AI回复设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT cookie_id, ai_enabled, model_name, api_key, base_url,
                       max_discount_percent, max_discount_amount, max_bargain_rounds,
                       custom_prompts
                FROM ai_reply_settings
                ''')

                result = {}
                for row in cursor.fetchall():
                    cookie_id = row[0]
                    result[cookie_id] = {
                        'ai_enabled': bool(row[1]),
                        'model_name': row[2],
                        'api_key': row[3],
                        'base_url': row[4],
                        'max_discount_percent': row[5],
                        'max_discount_amount': row[6],
                        'max_bargain_rounds': row[7],
                        'custom_prompts': row[8]
                    }

                return result
            except Exception as e:
                logger.error(f"获取所有AI回复设置失败: {e}")
                return {}

    # -------------------- 默认回复操作 --------------------
    def save_default_reply(self, cookie_id: str, enabled: bool, reply_content: str = None, reply_once: bool = False, reply_image_url: str = None):
        """保存默认回复设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT OR REPLACE INTO default_replies (cookie_id, enabled, reply_content, reply_image_url, reply_once, updated_at)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ''', (cookie_id, enabled, reply_content, reply_image_url, reply_once))
                self.conn.commit()
                logger.debug(f"保存默认回复设置: {cookie_id} -> {'启用' if enabled else '禁用'}, 只回复一次: {'是' if reply_once else '否'}, 图片: {reply_image_url}")
            except Exception as e:
                logger.error(f"保存默认回复设置失败: {e}")
                raise

    def get_default_reply(self, cookie_id: str) -> Optional[Dict[str, any]]:
        """获取指定账号的默认回复设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT enabled, reply_content, reply_once, reply_image_url FROM default_replies WHERE cookie_id = ?
                ''', (cookie_id,))
                result = cursor.fetchone()
                if result:
                    enabled, reply_content, reply_once, reply_image_url = result
                    return {
                        'enabled': bool(enabled),
                        'reply_content': reply_content or '',
                        'reply_once': bool(reply_once) if reply_once is not None else False,
                        'reply_image_url': reply_image_url or ''
                    }
                return None
            except Exception as e:
                logger.error(f"获取默认回复设置失败: {e}")
                return None

    def get_all_default_replies(self) -> Dict[str, Dict[str, any]]:
        """获取所有账号的默认回复设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('SELECT cookie_id, enabled, reply_content, reply_once, reply_image_url FROM default_replies')

                result = {}
                for row in cursor.fetchall():
                    cookie_id, enabled, reply_content, reply_once, reply_image_url = row
                    result[cookie_id] = {
                        'enabled': bool(enabled),
                        'reply_content': reply_content or '',
                        'reply_once': bool(reply_once) if reply_once is not None else False,
                        'reply_image_url': reply_image_url or ''
                    }

                return result
            except Exception as e:
                logger.error(f"获取所有默认回复设置失败: {e}")
                return {}

    def add_default_reply_record(self, cookie_id: str, chat_id: str):
        """记录已回复的chat_id"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT OR IGNORE INTO default_reply_records (cookie_id, chat_id)
                VALUES (?, ?)
                ''', (cookie_id, chat_id))
                self.conn.commit()
                logger.debug(f"记录默认回复: {cookie_id} -> {chat_id}")
            except Exception as e:
                logger.error(f"记录默认回复失败: {e}")

    def has_default_reply_record(self, cookie_id: str, chat_id: str) -> bool:
        """检查是否已经回复过该chat_id"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT 1 FROM default_reply_records WHERE cookie_id = ? AND chat_id = ?
                ''', (cookie_id, chat_id))
                result = cursor.fetchone()
                return result is not None
            except Exception as e:
                logger.error(f"检查默认回复记录失败: {e}")
                return False

    def clear_default_reply_records(self, cookie_id: str):
        """清空指定账号的默认回复记录"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('DELETE FROM default_reply_records WHERE cookie_id = ?', (cookie_id,))
                self.conn.commit()
                logger.debug(f"清空默认回复记录: {cookie_id}")
            except Exception as e:
                logger.error(f"清空默认回复记录失败: {e}")

    def delete_default_reply(self, cookie_id: str) -> bool:
        """删除指定账号的默认回复设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "DELETE FROM default_replies WHERE cookie_id = ?", (cookie_id,))
                self.conn.commit()
                logger.debug(f"删除默认回复设置: {cookie_id}")
                return True
            except Exception as e:
                logger.error(f"删除默认回复设置失败: {e}")
                self.conn.rollback()
                return False

    def update_default_reply_image_url(self, cookie_id: str, new_image_url: str) -> bool:
        """更新默认回复的图片URL（用于将本地图片URL更新为CDN URL）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                UPDATE default_replies SET reply_image_url = ? WHERE cookie_id = ?
                ''', (new_image_url, cookie_id))
                self.conn.commit()
                logger.debug(f"更新默认回复图片URL: {cookie_id} -> {new_image_url}")
                return True
            except Exception as e:
                logger.error(f"更新默认回复图片URL失败: {e}")
                self.conn.rollback()
                return False

    # -------------------- 通知渠道操作 --------------------
    def create_notification_channel(self, name: str, channel_type: str, config: str, user_id: int = None) -> int:
        """创建通知渠道"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT INTO notification_channels (name, type, config, user_id)
                VALUES (?, ?, ?, ?)
                ''', (name, channel_type, config, user_id))
                self.conn.commit()
                channel_id = cursor.lastrowid
                logger.debug(f"创建通知渠道: {name} (ID: {channel_id})")
                return channel_id
            except Exception as e:
                logger.error(f"创建通知渠道失败: {e}")
                self.conn.rollback()
                raise

    def get_notification_channels(self, user_id: int = None) -> List[Dict[str, any]]:
        """获取所有通知渠道"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if user_id is not None:
                    cursor.execute('''
                    SELECT id, name, type, config, enabled, created_at, updated_at
                    FROM notification_channels
                    WHERE user_id = ?
                    ORDER BY created_at DESC
                    ''', (user_id,))
                else:
                    cursor.execute('''
                    SELECT id, name, type, config, enabled, created_at, updated_at
                    FROM notification_channels
                    ORDER BY created_at DESC
                    ''')

                channels = []
                for row in cursor.fetchall():
                    channels.append({
                        'id': row[0],
                        'name': row[1],
                        'type': row[2],
                        'config': row[3],
                        'enabled': bool(row[4]),
                        'created_at': row[5],
                        'updated_at': row[6]
                    })

                return channels
            except Exception as e:
                logger.error(f"获取通知渠道失败: {e}")
                return []

    def get_notification_channel(self, channel_id: int) -> Optional[Dict[str, any]]:
        """获取指定通知渠道"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT id, name, type, config, enabled, created_at, updated_at
                FROM notification_channels WHERE id = ?
                ''', (channel_id,))

                row = cursor.fetchone()
                if row:
                    return {
                        'id': row[0],
                        'name': row[1],
                        'type': row[2],
                        'config': row[3],
                        'enabled': bool(row[4]),
                        'created_at': row[5],
                        'updated_at': row[6]
                    }
                return None
            except Exception as e:
                logger.error(f"获取通知渠道失败: {e}")
                return None

    def update_notification_channel(self, channel_id: int, name: str, config: str, enabled: bool = True) -> bool:
        """更新通知渠道"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                UPDATE notification_channels
                SET name = ?, config = ?, enabled = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                ''', (name, config, enabled, channel_id))
                self.conn.commit()
                logger.debug(f"更新通知渠道: {channel_id}")
                return cursor.rowcount > 0
            except Exception as e:
                logger.error(f"更新通知渠道失败: {e}")
                self.conn.rollback()
                return False

    def delete_notification_channel(self, channel_id: int) -> bool:
        """删除通知渠道"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "DELETE FROM notification_channels WHERE id = ?", (channel_id,))
                self.conn.commit()
                logger.debug(f"删除通知渠道: {channel_id}")
                return cursor.rowcount > 0
            except Exception as e:
                logger.error(f"删除通知渠道失败: {e}")
                self.conn.rollback()
                return False

    # -------------------- 消息通知配置操作 --------------------
    def set_message_notification(self, cookie_id: str, channel_id: int, enabled: bool = True,
                                 notify_types: Optional[str] = None) -> bool:
        """设置账号的消息通知（含事件类型订阅）。

        notify_types 为 None 时保留原有订阅（INSERT OR REPLACE 会删行重插，必须显式回写），
        无历史值时回退全类型（chat,delivery,account）。
        """
        from utils.notification_types import DEFAULT_NOTIFY_TYPES_TEXT
        with self.lock:
            try:
                if notify_types is None:
                    cursor = self.conn.cursor()
                    cursor.execute(
                        "SELECT notify_types FROM message_notifications WHERE cookie_id = ? AND channel_id = ?",
                        (cookie_id, channel_id),
                    )
                    row = cursor.fetchone()
                    notify_types = (row[0] if row and row[0] else None) or DEFAULT_NOTIFY_TYPES_TEXT
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT OR REPLACE INTO message_notifications (cookie_id, channel_id, enabled, notify_types)
                VALUES (?, ?, ?, ?)
                ''', (cookie_id, channel_id, enabled, notify_types))
                self.conn.commit()
                logger.debug(f"设置消息通知: {cookie_id} -> {channel_id} (notify_types={notify_types})")
                return True
            except Exception as e:
                logger.error(f"设置消息通知失败: {e}")
                self.conn.rollback()
                return False

    def get_account_notifications(self, cookie_id: str) -> List[Dict[str, any]]:
        """获取账号的通知配置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT mn.id, mn.channel_id, mn.enabled, mn.notify_types, nc.name, nc.type, nc.config
                FROM message_notifications mn
                JOIN notification_channels nc ON mn.channel_id = nc.id
                WHERE mn.cookie_id = ? AND nc.enabled = 1
                ORDER BY mn.id
                ''', (cookie_id,))

                notifications = []
                for row in cursor.fetchall():
                    notifications.append({
                        'id': row[0],
                        'channel_id': row[1],
                        'enabled': bool(row[2]),
                        'notify_types': row[3],
                        'channel_name': row[4],
                        'channel_type': row[5],
                        'channel_config': row[6]
                    })

                return notifications
            except Exception as e:
                logger.error(f"获取账号通知配置失败: {e}")
                return []

    def get_all_message_notifications(self) -> Dict[str, List[Dict[str, any]]]:
        """获取所有账号的通知配置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT mn.cookie_id, mn.id, mn.channel_id, mn.enabled, mn.notify_types, nc.name, nc.type, nc.config
                FROM message_notifications mn
                JOIN notification_channels nc ON mn.channel_id = nc.id
                WHERE nc.enabled = 1
                ORDER BY mn.cookie_id, mn.id
                ''')

                result = {}
                for row in cursor.fetchall():
                    cookie_id = row[0]
                    if cookie_id not in result:
                        result[cookie_id] = []

                    result[cookie_id].append({
                        'id': row[1],
                        'channel_id': row[2],
                        'enabled': bool(row[3]),
                        'notify_types': row[4],
                        'channel_name': row[5],
                        'channel_type': row[6],
                        'channel_config': row[7]
                    })

                return result
            except Exception as e:
                logger.error(f"获取所有消息通知配置失败: {e}")
                return {}

    def delete_message_notification(self, notification_id: int) -> bool:
        """删除消息通知配置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "DELETE FROM message_notifications WHERE id = ?", (notification_id,))
                self.conn.commit()
                logger.debug(f"删除消息通知配置: {notification_id}")
                return cursor.rowcount > 0
            except Exception as e:
                logger.error(f"删除消息通知配置失败: {e}")
                self.conn.rollback()
                return False

    def delete_account_notifications(self, cookie_id: str) -> bool:
        """删除账号的所有消息通知配置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "DELETE FROM message_notifications WHERE cookie_id = ?", (cookie_id,))
                self.conn.commit()
                logger.debug(f"删除账号通知配置: {cookie_id}")
                return cursor.rowcount > 0
            except Exception as e:
                logger.error(f"删除账号通知配置失败: {e}")
                self.conn.rollback()
                return False

    # -------------------- 备份和恢复操作 --------------------
    def export_backup(self, user_id: int = None) -> Dict[str, any]:
        """导出系统备份数据（支持用户隔离）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                backup_data = {
                    'version': '1.0',
                    'timestamp': time.time(),
                    'user_id': user_id,
                    'data': {}
                }

                if user_id is not None:
                    # 用户级备份：只备份该用户的数据
                    # 备份用户的cookies
                    self._execute_sql(cursor, "SELECT * FROM cookies WHERE user_id = ?", (user_id,))
                    columns = [description[0] for description in cursor.description]
                    rows = cursor.fetchall()
                    backup_data['data']['cookies'] = {
                        'columns': columns,
                        'rows': [list(row) for row in rows]
                    }

                    # 备份用户cookies相关的其他数据
                    user_cookie_ids = [row[0] for row in rows]  # 获取用户的cookie_id列表

                    if user_cookie_ids:
                        placeholders = ','.join(['?' for _ in user_cookie_ids])

                        # 备份关键字
                        cursor.execute(f"SELECT * FROM keywords WHERE cookie_id IN ({placeholders})", user_cookie_ids)
                        columns = [description[0] for description in cursor.description]
                        rows = cursor.fetchall()
                        backup_data['data']['keywords'] = {
                            'columns': columns,
                            'rows': [list(row) for row in rows]
                        }

                        # 备份其他相关表(基于cookie_id)
                        related_tables = ['cookie_status', 'default_replies', 'message_notifications',
                                        'item_info', 'ai_reply_settings', 'ai_conversations']

                        for table in related_tables:
                            cursor.execute(f"SELECT * FROM {table} WHERE cookie_id IN ({placeholders})", user_cookie_ids)
                            columns = [description[0] for description in cursor.description]
                            rows = cursor.fetchall()
                            backup_data['data'][table] = {
                                'columns': columns,
                                'rows': [list(row) for row in rows]
                            }

                    # 备份基于user_id的表(cards、notification_channels、delivery_rules)
                    # 注意：这个逻辑在 if user_cookie_ids 之外，因为即使没有 cookie，用户也可能有这些数据
                    user_based_tables = ['cards', 'notification_channels', 'delivery_rules']
                    for table in user_based_tables:
                        try:
                            cursor.execute(f"SELECT * FROM {table} WHERE user_id = ?", (user_id,))
                            columns = [description[0] for description in cursor.description]
                            rows = cursor.fetchall()
                            backup_data['data'][table] = {
                                'columns': columns,
                                'rows': [list(row) for row in rows]
                            }
                            logger.info(f"已备份 {table} 表的 {len(rows)} 条记录")
                        except Exception as e:
                            logger.warning(f"备份 {table} 表失败: {e}")
                            # 如果表不存在或查询失败,继续备份其他表
                            backup_data['data'][table] = {
                                'columns': [],
                                'rows': []
                            }
                else:
                    # 系统级备份：备份所有数据
                    tables = [
                        'cookies', 'keywords', 'cookie_status', 'cards',
                        'delivery_rules', 'default_replies', 'notification_channels',
                        'message_notifications', 'system_settings', 'item_info',
                        'ai_reply_settings', 'ai_conversations', 'ai_item_cache'
                    ]

                    for table in tables:
                        cursor.execute(f"SELECT * FROM {table}")
                        columns = [description[0] for description in cursor.description]
                        rows = cursor.fetchall()

                        backup_data['data'][table] = {
                            'columns': columns,
                            'rows': [list(row) for row in rows]
                        }

                logger.info(f"导出备份成功，用户ID: {user_id}")
                return backup_data

            except Exception as e:
                logger.error(f"导出备份失败: {e}")
                raise

    def import_backup(self, backup_data: Dict[str, any], user_id: int = None) -> bool:
        """导入系统备份数据（支持用户隔离）"""
        with self.lock:
            try:
                # 验证备份数据格式
                if not isinstance(backup_data, dict) or 'data' not in backup_data:
                    raise ValueError("备份数据格式无效")

                # 开始事务
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "BEGIN TRANSACTION")

                if user_id is not None:
                    # 用户级导入：只清空该用户的数据
                    # 获取用户的cookie_id列表
                    self._execute_sql(cursor, "SELECT id FROM cookies WHERE user_id = ?", (user_id,))
                    user_cookie_ids = [row[0] for row in cursor.fetchall()]

                    if user_cookie_ids:
                        placeholders = ','.join(['?' for _ in user_cookie_ids])

                        # 删除用户相关数据
                        related_tables = ['message_notifications', 'default_replies', 'item_info',
                                        'cookie_status', 'keywords', 'ai_conversations', 'ai_reply_settings']

                        for table in related_tables:
                            cursor.execute(f"DELETE FROM {table} WHERE cookie_id IN ({placeholders})", user_cookie_ids)

                        # 删除用户的cookies
                        self._execute_sql(cursor, "DELETE FROM cookies WHERE user_id = ?", (user_id,))
                else:
                    # 系统级导入：清空所有数据（除了用户和管理员密码）
                    tables = [
                        'message_notifications', 'notification_channels', 'default_replies',
                        'delivery_rules', 'cards', 'item_info', 'cookie_status', 'keywords',
                        'ai_conversations', 'ai_reply_settings', 'ai_item_cache', 'cookies'
                    ]

                    for table in tables:
                        cursor.execute(f"DELETE FROM {table}")

                    # 清空系统设置（保留管理员密码）
                    self._execute_sql(cursor, "DELETE FROM system_settings WHERE key != 'admin_password_hash'")

                # 导入数据
                data = backup_data['data']
                for table_name, table_data in data.items():
                    if table_name not in ['cookies', 'keywords', 'cookie_status', 'cards',
                                        'delivery_rules', 'default_replies', 'notification_channels',
                                        'message_notifications', 'system_settings', 'item_info',
                                        'ai_reply_settings', 'ai_conversations', 'ai_item_cache', 'user_settings']:
                        continue

                    columns = table_data['columns']
                    rows = table_data['rows']

                    if not rows:
                        continue

                    # 定义包含 user_id 字段的表
                    tables_with_user_id = ['cookies', 'cards', 'notification_channels', 'delivery_rules', 'user_settings']

                    # 如果是用户级导入，需要确保所有包含 user_id 的表都更新为当前用户ID
                    if user_id is not None and table_name in tables_with_user_id:
                        # 检查该表是否有 user_id 列
                        if 'user_id' in columns:
                            # 更新所有导入数据的 user_id
                            updated_rows = []
                            for row in rows:
                                row_dict = dict(zip(columns, row))
                                row_dict['user_id'] = user_id
                                updated_rows.append([row_dict[col] for col in columns])
                            rows = updated_rows
                            logger.info(f"已将 {table_name} 表的 {len(rows)} 条记录的 user_id 更新为 {user_id}")

                    # 构建插入语句
                    placeholders = ','.join(['?' for _ in columns])

                    if table_name == 'system_settings':
                        # 系统设置需要特殊处理，避免覆盖管理员密码
                        for row in rows:
                            if len(row) >= 1 and row[0] != 'admin_password_hash':
                                cursor.execute(f"INSERT INTO {table_name} ({','.join(columns)}) VALUES ({placeholders})", row)
                    else:
                        cursor.executemany(f"INSERT INTO {table_name} ({','.join(columns)}) VALUES ({placeholders})", rows)

                # 提交事务
                self.conn.commit()
                logger.info("导入备份成功")
                return True

            except Exception as e:
                logger.error(f"导入备份失败: {e}")
                self.conn.rollback()
                return False

    # -------------------- 系统设置操作 --------------------
    def get_system_setting(self, key: str) -> Optional[str]:
        """获取系统设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "SELECT value FROM system_settings WHERE key = ?", (key,))
                result = cursor.fetchone()
                return result[0] if result else None
            except Exception as e:
                logger.error(f"获取系统设置失败: {e}")
                return None

    def set_system_setting(self, key: str, value: str, description: str = None) -> bool:
        """设置系统设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT OR REPLACE INTO system_settings (key, value, description, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ''', (key, value, description))
                self.conn.commit()
                logger.debug(f"设置系统设置: {key}")
                return True
            except Exception as e:
                logger.error(f"设置系统设置失败: {e}")
                self.conn.rollback()
                return False

    def get_all_system_settings(self) -> Dict[str, str]:
        """获取所有系统设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "SELECT key, value FROM system_settings")

                settings = {}
                for row in cursor.fetchall():
                    settings[row[0]] = row[1]

                return settings
            except Exception as e:
                logger.error(f"获取所有系统设置失败: {e}")
                return {}

    # ==================== Token缓存操作 ====================

    def get_cached_token(self, user_id: str) -> Optional[Dict[str, any]]:
        """从数据库获取缓存的token和device_id，未过期时返回。

        Returns:
            {'token': str, 'device_id': str, 'expire_at': str} 或 None
        """
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(
                    cursor,
                    "SELECT token, device_id, expire_at FROM xy_token_cache WHERE user_id = ?",
                    (str(user_id),),
                )
                row = cursor.fetchone()
                if not row:
                    return None
                token, device_id, expire_at = row
                if not token or not device_id:
                    return None
                # 检查是否过期
                from datetime import datetime
                now = datetime.now()
                if isinstance(expire_at, str):
                    expire_dt = datetime.strptime(expire_at, '%Y-%m-%d %H:%M:%S')
                else:
                    expire_dt = expire_at
                if now >= expire_dt:
                    return None
                remaining = (expire_dt - now).total_seconds()
                remaining_hours = int(remaining // 3600)
                remaining_minutes = int((remaining % 3600) // 60)
                logger.info(
                    f"Token缓存命中: user_id={user_id}, 剩余有效时间={remaining_hours}小时{remaining_minutes}分钟"
                )
                return {
                    'token': token,
                    'device_id': device_id,
                    'expire_at': str(expire_at),
                }
            except Exception as e:
                logger.error(f"获取Token缓存失败: {e}")
                return None

    def set_cached_token(self, user_id: str, token: str, device_id: str,
                         ttl_hours: float = 8.0) -> bool:
        """将token和device_id缓存到数据库，TTL默认8小时（6~10小时随机）。

        Args:
            user_id: 用户ID（myid）
            token: IM Token
            device_id: 设备ID
            ttl_hours: 缓存有效期小时数，默认8.0
        """
        with self.lock:
            try:
                import random
                from datetime import datetime, timedelta
                # 随机TTL: 6~10小时
                actual_ttl = random.uniform(max(5, ttl_hours - 2), ttl_hours + 2)
                expire_at = datetime.now() + timedelta(hours=actual_ttl)
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT OR REPLACE INTO xy_token_cache (user_id, token, device_id, expire_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ''', (str(user_id), token, device_id, expire_at.strftime('%Y-%m-%d %H:%M:%S')))
                self.conn.commit()
                logger.info(
                    f"Token已缓存到数据库 (user_id={user_id}, 过期时间={expire_at.strftime('%Y-%m-%d %H:%M:%S')}, TTL={actual_ttl:.1f}小时)"
                )
                return True
            except Exception as e:
                logger.error(f"缓存Token到数据库失败: {e}")
                self.conn.rollback()
                return False

    def delete_cached_token(self, user_id: str) -> bool:
        """删除指定用户的Token缓存（token失效时调用）。"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute("DELETE FROM xy_token_cache WHERE user_id = ?", (str(user_id),))
                self.conn.commit()
                logger.info(f"已删除Token缓存: user_id={user_id}")
                return True
            except Exception as e:
                logger.error(f"删除Token缓存失败: {e}")
                self.conn.rollback()
                return False

    # ==================== 自动回复日志操作 ====================

    def add_auto_reply_log(self, cookie_id: str, user_id: int = 1, chat_id: str = None,
                           item_id: str = None, sender_user_id: str = None, sender_user_name: str = None,
                           message_text: str = None, reply_strategy: str = 'none',
                           matched_keyword: str = None, reply_text: str = None,
                           reply_image_url: str = None, send_status: str = 'unknown',
                           error_message: str = None, sales_stage: str = None,
                           ai_model: str = None, finish_reason: str = None,
                           latency_ms: int = None, prompt_tokens: int = None,
                           completion_tokens: int = None, error_type: str = None) -> Optional[int]:
        """添加自动回复日志（非阻塞，失败不中断主流程）"""
        try:
            with self.lock:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, """INSERT INTO auto_reply_message_logs
                    (cookie_id, user_id, chat_id, item_id, sender_user_id, sender_user_name,
                     message_text, reply_strategy, matched_keyword, reply_text, reply_image_url,
                     send_status, error_message, sales_stage, ai_model, finish_reason,
                     latency_ms, prompt_tokens, completion_tokens, error_type)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (cookie_id, user_id, chat_id, item_id, sender_user_id, sender_user_name,
                     message_text, reply_strategy, matched_keyword, reply_text, reply_image_url,
                     send_status, error_message, sales_stage, ai_model, finish_reason,
                     latency_ms, prompt_tokens, completion_tokens, error_type))
                self.conn.commit()
                return cursor.lastrowid
        except Exception as e:
            logger.debug(f"添加自动回复日志失败（不影响主流程）: {e}")
            return None

    def update_auto_reply_log_status(self, log_id: int, send_status: str, error_message: str = None) -> bool:
        """更新日志发送状态"""
        try:
            with self.lock:
                cursor = self.conn.cursor()
                self._execute_sql(cursor,
                    "UPDATE auto_reply_message_logs SET send_status = ?, error_message = ? WHERE id = ?",
                    (send_status, error_message, log_id))
                self.conn.commit()
                return True
        except Exception as e:
            logger.debug(f"更新自动回复日志状态失败: {e}")
            return False

    def get_auto_reply_logs(self, cookie_id: str = None, reply_strategy: str = None,
                            send_status: str = None, limit: int = 50, offset: int = 0) -> List[Dict]:
        """获取自动回复日志列表"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                conditions = []
                params = []
                if cookie_id is not None:
                    conditions.append("cookie_id = ?")
                    params.append(cookie_id)
                if reply_strategy is not None:
                    conditions.append("reply_strategy = ?")
                    params.append(reply_strategy)
                if send_status is not None:
                    conditions.append("send_status = ?")
                    params.append(send_status)
                where_clause = " WHERE " + " AND ".join(conditions) if conditions else ""
                params.extend([limit, offset])
                self._execute_sql(cursor, f"""SELECT id, cookie_id, user_id, chat_id, item_id,
                    sender_user_id, sender_user_name, message_text, reply_strategy, matched_keyword,
                    reply_text, reply_image_url, send_status, error_message, created_at,
                    sales_stage, ai_model, finish_reason, latency_ms, prompt_tokens,
                    completion_tokens, error_type
                    FROM auto_reply_message_logs{where_clause}
                    ORDER BY created_at DESC LIMIT ? OFFSET ?""", tuple(params))
                cols = ['id', 'cookie_id', 'user_id', 'chat_id', 'item_id', 'sender_user_id',
                        'sender_user_name', 'message_text', 'reply_strategy', 'matched_keyword',
                        'reply_text', 'reply_image_url', 'send_status', 'error_message', 'created_at',
                        'sales_stage', 'ai_model', 'finish_reason', 'latency_ms', 'prompt_tokens',
                        'completion_tokens', 'error_type']
                return [dict(zip(cols, row)) for row in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取自动回复日志失败: {e}")
                return []

    def get_auto_reply_log_stats(self, cookie_id: str = None) -> Dict:
        """获取自动回复日志统计"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                user_cond = " WHERE cookie_id = ?" if cookie_id else ""
                params = [cookie_id] if cookie_id else []
                self._execute_sql(cursor, f"SELECT COUNT(*) FROM auto_reply_message_logs{user_cond}", tuple(params))
                total = cursor.fetchone()[0]
                self._execute_sql(cursor, f"""SELECT reply_strategy, COUNT(*) FROM auto_reply_message_logs{user_cond}
                    GROUP BY reply_strategy""", tuple(params))
                by_strategy = {row[0]: row[1] for row in cursor.fetchall()}
                self._execute_sql(cursor, f"""SELECT send_status, COUNT(*) FROM auto_reply_message_logs{user_cond}
                    GROUP BY send_status""", tuple(params))
                by_status = {row[0]: row[1] for row in cursor.fetchall()}
                return {"total": total, "by_strategy": by_strategy, "by_status": by_status}
            except Exception as e:
                logger.error(f"获取自动回复日志统计失败: {e}")
                return {"total": 0, "by_strategy": {}, "by_status": {}}

    def get_intent_stats(self, cookie_id: str = None, days: int = 7) -> Dict:
        """获取意图识别统计（按策略、状态、日期维度）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                user_cond = " WHERE cookie_id = ?" if cookie_id else ""
                params = [cookie_id] if cookie_id else []
                date_cond = " AND created_at >= datetime('now', ?)" if True else ""
                params_with_date = params + [f'-{days} days']

                # 按策略统计
                self._execute_sql(cursor,
                    f"""SELECT reply_strategy, COUNT(*) FROM auto_reply_message_logs
                    WHERE created_at >= datetime('now', ?){' AND cookie_id = ?' if cookie_id else ''}
                    GROUP BY reply_strategy""",
                    tuple([f'-{days} days'] + (params if params else [])))
                by_strategy = {row[0]: row[1] for row in cursor.fetchall()}

                # 按发送状态统计
                self._execute_sql(cursor,
                    f"""SELECT send_status, COUNT(*) FROM auto_reply_message_logs
                    WHERE created_at >= datetime('now', ?){' AND cookie_id = ?' if cookie_id else ''}
                    GROUP BY send_status""",
                    tuple([f'-{days} days'] + (params if params else [])))
                by_status = {row[0]: row[1] for row in cursor.fetchall()}

                # 按日期统计趋势
                self._execute_sql(cursor,
                    f"""SELECT date(created_at) as d, reply_strategy, COUNT(*) FROM auto_reply_message_logs
                    WHERE created_at >= datetime('now', ?){' AND cookie_id = ?' if cookie_id else ''}
                    GROUP BY d, reply_strategy ORDER BY d""",
                    tuple([f'-{days} days'] + (params if params else [])))
                daily_trend = {}
                for row in cursor.fetchall():
                    date_str, strategy, count = row[0], row[1], row[2]
                    if date_str not in daily_trend:
                        daily_trend[date_str] = {}
                    daily_trend[date_str][strategy] = count

                # 总数
                self._execute_sql(cursor,
                    f"""SELECT COUNT(*) FROM auto_reply_message_logs
                    WHERE created_at >= datetime('now', ?){' AND cookie_id = ?' if cookie_id else ''}""",
                    tuple([f'-{days} days'] + (params if params else [])))
                total = cursor.fetchone()[0]

                return {
                    "total": total,
                    "by_strategy": by_strategy,
                    "by_status": by_status,
                    "daily_trend": daily_trend,
                    "days": days,
                }
            except Exception as e:
                logger.error(f"获取意图统计失败: {e}")
                return {"total": 0, "by_strategy": {}, "by_status": {}, "daily_trend": {}, "days": days}

    def cleanup_old_auto_reply_logs(self, days: int = 30) -> int:
        """清理过期自动回复日志"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor,
                    "DELETE FROM auto_reply_message_logs WHERE created_at < datetime('now', ?)",
                    (f'-{days} days',))
                deleted = cursor.rowcount
                self.conn.commit()
                return deleted
            except Exception as e:
                logger.error(f"清理自动回复日志失败: {e}")
                return 0

    # ==================== 消息过滤规则操作 ====================

    def get_message_filters(self, user_id: int = None, filter_type: str = None) -> List[Dict]:
        """获取消息过滤规则"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                conditions = []
                params = []
                if user_id is not None:
                    conditions.append("user_id = ?")
                    params.append(user_id)
                if filter_type is not None:
                    conditions.append("filter_type = ?")
                    params.append(filter_type)
                where_clause = " WHERE " + " AND ".join(conditions) if conditions else ""
                self._execute_sql(cursor, f"""SELECT id, filter_type, filter_value, user_id, enabled, description, created_at
                    FROM message_filters{where_clause} ORDER BY created_at DESC""", tuple(params))
                cols = ['id', 'filter_type', 'filter_value', 'user_id', 'enabled', 'description', 'created_at']
                return [dict(zip(cols, row)) for row in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取消息过滤规则失败: {e}")
                return []

    def add_message_filter(self, filter_type: str, filter_value: str, user_id: int = 1, description: str = None) -> Optional[int]:
        """添加消息过滤规则"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor,
                    "INSERT INTO message_filters (filter_type, filter_value, user_id, enabled, description) VALUES (?, ?, ?, 1, ?)",
                    (filter_type, filter_value, user_id, description))
                self.conn.commit()
                return cursor.lastrowid
            except Exception as e:
                logger.error(f"添加消息过滤规则失败: {e}")
                return None

    def update_message_filter(self, filter_id: int, *, enabled: bool = None, filter_value: str = None) -> bool:
        """更新消息过滤规则"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if enabled is not None:
                    self._execute_sql(cursor, "UPDATE message_filters SET enabled = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (1 if enabled else 0, filter_id))
                if filter_value is not None:
                    self._execute_sql(cursor, "UPDATE message_filters SET filter_value = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (filter_value, filter_id))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"更新消息过滤规则失败: {e}")
                return False

    def delete_message_filter(self, filter_id: int) -> bool:
        """删除消息过滤规则"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "DELETE FROM message_filters WHERE id = ?", (filter_id,))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"删除消息过滤规则失败: {e}")
                return False

    def check_message_filtered(self, buyer_id: str, message_text: str, item_id: str, user_id: int = None) -> tuple:
        """检查消息是否被过滤，返回 (is_filtered, reason)"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                user_cond = " AND user_id = ?" if user_id is not None else ""
                params = []
                if user_id is not None:
                    params.append(user_id)
                self._execute_sql(cursor, f"""SELECT filter_type, filter_value FROM message_filters
                    WHERE enabled = 1{user_cond}""", tuple(params))
                for row in cursor.fetchall():
                    f_type, f_value = row[0], row[1]
                    if f_type == 'buyer_id' and buyer_id and buyer_id == f_value:
                        return (True, f"买家ID {buyer_id} 在黑名单中")
                    if f_type == 'keyword' and message_text and f_value in message_text:
                        return (True, f"消息包含屏蔽关键词: {f_value}")
                    if f_type == 'item_id' and item_id and item_id == f_value:
                        return (True, f"商品ID {item_id} 在过滤列表中")
                return (False, None)
            except Exception as e:
                logger.error(f"检查消息过滤失败: {e}")
                return (False, None)

    # ==================== 快捷短语操作 ====================

    def get_quick_phrases(self, user_id: int = None) -> List[Dict]:
        """获取快捷短语列表"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if user_id is not None:
                    self._execute_sql(cursor, "SELECT id, title, content, sort_order, user_id, created_at FROM quick_phrases WHERE user_id = ? ORDER BY sort_order ASC, id ASC", (user_id,))
                else:
                    self._execute_sql(cursor, "SELECT id, title, content, sort_order, user_id, created_at FROM quick_phrases ORDER BY sort_order ASC, id ASC")
                cols = ['id', 'title', 'content', 'sort_order', 'user_id', 'created_at']
                return [dict(zip(cols, row)) for row in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取快捷短语失败: {e}")
                return []

    def add_quick_phrase(self, title: str, content: str, sort_order: int = 0, user_id: int = 1) -> Optional[int]:
        """添加快捷短语"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor,
                    "INSERT INTO quick_phrases (title, content, sort_order, user_id) VALUES (?, ?, ?, ?)",
                    (title, content, sort_order, user_id))
                self.conn.commit()
                return cursor.lastrowid
            except Exception as e:
                logger.error(f"添加快捷短语失败: {e}")
                return None

    def update_quick_phrase(self, phrase_id: int, *, title: str = None, content: str = None, sort_order: int = None) -> bool:
        """更新快捷短语"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if title is not None:
                    self._execute_sql(cursor, "UPDATE quick_phrases SET title = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (title, phrase_id))
                if content is not None:
                    self._execute_sql(cursor, "UPDATE quick_phrases SET content = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (content, phrase_id))
                if sort_order is not None:
                    self._execute_sql(cursor, "UPDATE quick_phrases SET sort_order = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (sort_order, phrase_id))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"更新快捷短语失败: {e}")
                return False

    def delete_quick_phrase(self, phrase_id: int) -> bool:
        """删除快捷短语"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "DELETE FROM quick_phrases WHERE id = ?", (phrase_id,))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"删除快捷短语失败: {e}")
                return False

    # ==================== 卡券-商品关联操作 ====================

    def get_card_item_relations(self, card_id: int = None, item_id: str = None, user_id: int = None) -> List[Dict]:
        """获取卡券-商品关联记录"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                conditions = []
                params = []
                if card_id is not None:
                    conditions.append("card_id = ?")
                    params.append(card_id)
                if item_id is not None:
                    conditions.append("item_id = ?")
                    params.append(item_id)
                if user_id is not None:
                    conditions.append("user_id = ?")
                    params.append(user_id)
                where_clause = " WHERE " + " AND ".join(conditions) if conditions else ""
                self._execute_sql(cursor, f"""SELECT id, card_id, item_id, user_id, created_at
                    FROM card_item_relations{where_clause} ORDER BY created_at DESC""", tuple(params))
                cols = ['id', 'card_id', 'item_id', 'user_id', 'created_at']
                return [dict(zip(cols, row)) for row in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取卡券商品关联失败: {e}")
                return []

    def add_card_item_relation(self, card_id: int, item_id: str, user_id: int = 1) -> bool:
        """添加卡券-商品关联"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor,
                    "INSERT OR IGNORE INTO card_item_relations (card_id, item_id, user_id) VALUES (?, ?, ?)",
                    (card_id, item_id, user_id))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"添加卡券商品关联失败: {e}")
                return False

    def remove_card_item_relation(self, card_id: int, item_id: str) -> bool:
        """删除卡券-商品关联"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor,
                    "DELETE FROM card_item_relations WHERE card_id = ? AND item_id = ?",
                    (card_id, item_id))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"删除卡券商品关联失败: {e}")
                return False

    def get_cards_by_item_id(self, item_id: str, user_id: int = None) -> List[Dict]:
        """根据商品ID获取关联的卡券（含卡券完整信息）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                user_cond = " AND cir.user_id = ?" if user_id is not None else ""
                params = [item_id]
                if user_id is not None:
                    params.append(user_id)
                self._execute_sql(cursor, f"""SELECT c.id, c.name, c.type, c.api_config, c.text_content,
                    c.data_content, c.image_url, c.description, c.enabled, c.delay_seconds,
                    c.is_multi_spec, c.spec_name, c.spec_value
                    FROM card_item_relations cir
                    JOIN cards c ON cir.card_id = c.id
                    WHERE cir.item_id = ? AND c.enabled = 1{user_cond}""", tuple(params))
                cols = ['id', 'name', 'type', 'api_config', 'text_content', 'data_content',
                        'image_url', 'description', 'enabled', 'delay_seconds',
                        'is_multi_spec', 'spec_name', 'spec_value']
                results = []
                for row in cursor.fetchall():
                    d = dict(zip(cols, row))
                    d['enabled'] = bool(d['enabled']) if d['enabled'] is not None else True
                    d['is_multi_spec'] = bool(d['is_multi_spec']) if d['is_multi_spec'] is not None else False
                    # 解析 api_config
                    if d.get('api_config'):
                        try:
                            import json
                            d['api_config'] = json.loads(d['api_config'])
                        except (json.JSONDecodeError, TypeError):
                            pass
                    results.append(d)
                return results
            except Exception as e:
                logger.error(f"根据商品ID获取卡券失败: {e}")
                return []

    # ==================== 定时任务配置操作 ====================

    def get_all_scheduled_tasks(self) -> List[Dict]:
        """获取所有定时任务配置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, """SELECT id, task_code, task_name, interval_seconds,
                    enabled, description, last_run_at, created_at, updated_at FROM scheduled_tasks
                    ORDER BY id""")
                cols = ['id', 'task_code', 'task_name', 'interval_seconds', 'enabled',
                        'description', 'last_run_at', 'created_at', 'updated_at']
                return [dict(zip(cols, row)) for row in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取定时任务配置失败: {e}")
                return []

    def get_scheduled_task(self, task_code: str) -> Optional[Dict]:
        """根据任务代码获取配置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, """SELECT id, task_code, task_name, interval_seconds,
                    enabled, description, last_run_at FROM scheduled_tasks WHERE task_code = ?""",
                    (task_code,))
                row = cursor.fetchone()
                if not row:
                    return None
                cols = ['id', 'task_code', 'task_name', 'interval_seconds', 'enabled',
                        'description', 'last_run_at']
                return dict(zip(cols, row))
            except Exception as e:
                logger.error(f"获取定时任务配置失败: {e}")
                return None

    def update_scheduled_task(self, task_code: str, *, interval_seconds: int = None,
                              enabled: bool = None) -> bool:
        """更新定时任务配置（间隔和/或启用状态）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if interval_seconds is not None:
                    if interval_seconds < 1:
                        raise ValueError("执行间隔不能小于1秒")
                    self._execute_sql(cursor, """UPDATE scheduled_tasks SET interval_seconds = ?,
                        updated_at = CURRENT_TIMESTAMP WHERE task_code = ?""",
                        (interval_seconds, task_code))
                if enabled is not None:
                    self._execute_sql(cursor, """UPDATE scheduled_tasks SET enabled = ?,
                        updated_at = CURRENT_TIMESTAMP WHERE task_code = ?""",
                        (1 if enabled else 0, task_code))
                self.conn.commit()
                logger.info(f"定时任务配置已更新: {task_code}, 间隔={interval_seconds}, 启用={enabled}")
                return True
            except Exception as e:
                logger.error(f"更新定时任务配置失败: {e}")
                self.conn.rollback()
                return False

    def record_task_run(self, task_code: str) -> bool:
        """更新任务最后执行时间"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, """UPDATE scheduled_tasks SET last_run_at = CURRENT_TIMESTAMP
                    WHERE task_code = ?""", (task_code,))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"更新定时任务执行时间失败: {e}")
                return False

    # ==================== 记忆进化系统方法 ====================

    def get_customer_profile(self, cookie_id: str, customer_id: str, item_id: str = None) -> Optional[Dict]:
        """获取客户画像（商品级隔离：item_id 维度区分不同商品的画像）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT customer_type, type_confidence, profile_summary, preferences,
                       communication_strategy, conversation_count, last_interaction
                FROM customer_profiles
                WHERE cookie_id = ? AND customer_id = ? AND (item_id = ? OR (item_id IS NULL AND ? IS NULL))
                ''', (cookie_id, customer_id, item_id, item_id))
                row = cursor.fetchone()
                if row:
                    return {
                        'customer_type': row[0],
                        'type_confidence': row[1],
                        'profile_summary': row[2],
                        'preferences': row[3],
                        'communication_strategy': row[4],
                        'conversation_count': row[5],
                        'last_interaction': row[6]
                    }
                return None
            except Exception as e:
                logger.error(f"获取客户画像失败: {e}")
                return None

    def get_customer_profile_any_item(self, cookie_id: str, customer_id: str) -> Optional[Dict]:
        """获取客户跨商品通用画像（fallback：无商品级画像时使用）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT customer_type, type_confidence, profile_summary, preferences,
                       communication_strategy, conversation_count, last_interaction
                FROM customer_profiles
                WHERE cookie_id = ? AND customer_id = ?
                ORDER BY updated_at DESC LIMIT 1
                ''', (cookie_id, customer_id))
                row = cursor.fetchone()
                if row:
                    return {
                        'customer_type': row[0],
                        'type_confidence': row[1],
                        'profile_summary': row[2],
                        'preferences': row[3],
                        'communication_strategy': row[4],
                        'conversation_count': row[5],
                        'last_interaction': row[6]
                    }
                return None
            except Exception as e:
                logger.error(f"获取客户通用画像失败: {e}")
                return None

    def upsert_customer_profile(self, cookie_id: str, customer_id: str,
                                profile_summary: str, preferences: str,
                                conversation_count: int,
                                item_id: str = None,
                                customer_type: str = None,
                                type_confidence: float = 0.0,
                                communication_strategy: str = None) -> bool:
        """更新或插入客户画像（商品级隔离）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                # 查找已有记录
                cursor.execute('''
                SELECT id, conversation_count FROM customer_profiles
                WHERE cookie_id = ? AND customer_id = ? AND (item_id = ? OR (item_id IS NULL AND ? IS NULL))
                ''', (cookie_id, customer_id, item_id, item_id))
                existing = cursor.fetchone()
                if existing:
                    # 更新：保留非空字段（避免覆盖已进化的策略和类型）
                    update_fields = []
                    params = []
                    if profile_summary:
                        update_fields.append("profile_summary = ?")
                        params.append(profile_summary)
                    if preferences is not None:
                        update_fields.append("preferences = ?")
                        params.append(preferences)
                    if customer_type:
                        update_fields.append("customer_type = ?")
                        params.append(customer_type)
                    if type_confidence > 0:
                        update_fields.append("type_confidence = ?")
                        params.append(type_confidence)
                    if communication_strategy:
                        update_fields.append("communication_strategy = ?")
                        params.append(communication_strategy)
                    update_fields.extend(["conversation_count = ?", "last_interaction = CURRENT_TIMESTAMP", "updated_at = CURRENT_TIMESTAMP"])
                    params.extend([conversation_count])
                    params.extend([existing[0]])
                    cursor.execute(f'''
                    UPDATE customer_profiles SET {', '.join(update_fields)}
                    WHERE id = ?
                    ''', params)
                else:
                    cursor.execute('''
                    INSERT INTO customer_profiles (cookie_id, customer_id, item_id,
                                                   customer_type, type_confidence, profile_summary,
                                                   preferences, communication_strategy, conversation_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (cookie_id, customer_id, item_id, customer_type, type_confidence,
                          profile_summary, preferences, communication_strategy, conversation_count))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"更新客户画像失败: {e}")
                return False

    def get_strategy_template(self, cookie_id: str, customer_type: str) -> Optional[Dict]:
        """获取策略模板（优先该账号专属策略，降级到默认策略）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                # 1. 优先该账号专属策略
                cursor.execute('''
                SELECT strategy_text, effectiveness_score FROM strategy_templates
                WHERE cookie_id = ? AND customer_type = ? AND is_active = TRUE
                ORDER BY effectiveness_score DESC LIMIT 1
                ''', (cookie_id, customer_type))
                row = cursor.fetchone()
                if row:
                    return {'strategy_text': row[0], 'effectiveness_score': row[1], 'source': 'account'}
                # 2. 降级到默认策略
                cursor.execute('''
                SELECT strategy_text, effectiveness_score FROM strategy_templates
                WHERE cookie_id = '__default__' AND customer_type = ? AND is_active = TRUE
                ORDER BY effectiveness_score DESC LIMIT 1
                ''', (customer_type,))
                row = cursor.fetchone()
                if row:
                    return {'strategy_text': row[0], 'effectiveness_score': row[1], 'source': 'default'}
                return None
            except Exception as e:
                logger.error(f"获取策略模板失败: {e}")
                return None

    def update_strategy_stats(self, cookie_id: str, customer_type: str, success: bool) -> bool:
        """更新策略统计（成交=success，未成交=fail），自动调整 effectiveness_score"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if success:
                    cursor.execute('''
                    UPDATE strategy_templates
                    SET success_count = success_count + 1,
                        effectiveness_score = MIN(1.0, effectiveness_score + 0.05),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE cookie_id = ? AND customer_type = ? AND is_active = TRUE
                    ''', (cookie_id, customer_type))
                else:
                    cursor.execute('''
                    UPDATE strategy_templates
                    SET fail_count = fail_count + 1,
                        effectiveness_score = MAX(0.0, effectiveness_score - 0.03),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE cookie_id = ? AND customer_type = ? AND is_active = TRUE
                    ''', (cookie_id, customer_type))
                # 如果策略效果持续差（score < 0.1），自动停用
                cursor.execute('''
                UPDATE strategy_templates SET is_active = FALSE
                WHERE cookie_id = ? AND effectiveness_score < 0.1 AND success_count < fail_count
                ''', (cookie_id,))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"更新策略统计失败: {e}")
                return False

    def add_strategy_template(self, cookie_id: str, customer_type: str, strategy_text: str) -> bool:
        """新增策略模板（AI进化生成）；相同文本已存在时不重复写入。"""
        text = str(strategy_text or '').strip()
        if not text:
            return False
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT 1 FROM strategy_templates
                WHERE cookie_id = ? AND customer_type = ?
                  AND TRIM(strategy_text) = ?
                LIMIT 1
                ''', (cookie_id, customer_type, text))
                if cursor.fetchone():
                    return True
                cursor.execute('''
                INSERT INTO strategy_templates (cookie_id, customer_type, strategy_text)
                VALUES (?, ?, ?)
                ''', (cookie_id, customer_type, text))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"添加策略模板失败: {e}")
                return False

    def get_active_lessons(self, cookie_id: str, item_id: str = None, limit: int = 5,
                          customer_type: str = None, sales_stage: str = None) -> List[Dict]:
        """获取活跃经验（优先：商品+类型双匹配 > 商品匹配 > 类型匹配 > 通用）

        售前阶段会排除标记为售后/退款的经验，以及售后操作型经验，
        避免把退款/补发话术注入到售前回复里。
        """
        with self.lock:
            try:
                cursor = self.conn.cursor()

                stage_clause = ""
                if sales_stage == 'pre_sale':
                    stage_clause = "AND COALESCE(sales_stage, '') NOT IN ('post_sale', 'refund')"
                elif sales_stage in ('post_sale', 'refund'):
                    stage_clause = "AND COALESCE(sales_stage, '') <> 'pre_sale'"

                # 多取一些候选，再用 Python 做售后操作型经验的细过滤
                fetch_limit = max(limit * 4, limit + 10)
                cursor.execute(f'''
                SELECT id, lesson_text, category, effectiveness_score, sales_stage
                FROM agent_lessons
                WHERE cookie_id = ? AND is_active = TRUE
                  AND (item_id = ? OR customer_type = ? OR item_id IS NULL)
                  {stage_clause}
                ORDER BY
                    CASE
                        WHEN item_id = ? AND customer_type = ? THEN 0
                        WHEN item_id = ? THEN 1
                        WHEN customer_type = ? THEN 2
                        ELSE 3
                    END,
                    effectiveness_score DESC, created_at DESC
                LIMIT ?
                ''', (cookie_id, item_id, customer_type,
                      item_id, customer_type, item_id, customer_type, fetch_limit))

                from utils.sales_stage import is_lesson_allowed_for_stage

                lessons = []
                for row in cursor.fetchall():
                    lesson = {
                        'lesson_text': row[1],
                        'category': row[2],
                        'effectiveness_score': row[3],
                        'sales_stage': row[4],
                    }
                    if sales_stage and not is_lesson_allowed_for_stage(
                        lesson['lesson_text'], lesson['sales_stage'], sales_stage
                    ):
                        continue
                    lessons.append(lesson)
                    if len(lessons) >= limit:
                        break

                return lessons
            except Exception as e:
                logger.error(f"获取经验库失败: {e}")
                return []

    def add_lesson(self, cookie_id: str, item_id: str, lesson_text: str,
                   category: str, source_conversation_ids: str,
                   customer_type: str = None, sales_stage: str = None) -> bool:
        """添加经验（可带售前/售后阶段标签）；相同经验不重复写入。"""
        text = str(lesson_text or '').strip()
        if not text:
            return False
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT lesson_text FROM agent_lessons
                WHERE cookie_id = ? AND COALESCE(item_id, '') = COALESCE(?, '')
                  AND COALESCE(sales_stage, '') = COALESCE(?, '')
                ORDER BY created_at DESC LIMIT 50
                ''', (cookie_id, item_id, sales_stage))
                folded = text.casefold()
                for (existing_text,) in cursor.fetchall():
                    candidate = str(existing_text or '').strip().casefold()
                    if candidate == folded or (candidate and (candidate in folded or folded in candidate)):
                        return True
                cursor.execute('''
                INSERT INTO agent_lessons (cookie_id, item_id, lesson_text, category, customer_type, source_conversation_ids, sales_stage)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (cookie_id, item_id, text, category, customer_type, source_conversation_ids, sales_stage))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"添加经验失败: {e}")
                return False

    def get_pending_suggestions(self, cookie_id: str, limit: int = 20) -> List[Dict]:
        """获取待审核的知识库建议"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT id, item_id, question, suggested_answer, created_at,
                       COALESCE(sales_stage, 'unknown'), COALESCE(ask_count, 1), last_asked_at
                FROM knowledge_suggestions
                WHERE cookie_id = ? AND status = 'pending'
                ORDER BY COALESCE(ask_count, 1) DESC, created_at DESC LIMIT ?
                ''', (cookie_id, limit))
                return [{'id': r[0], 'item_id': r[1], 'question': r[2],
                         'suggested_answer': r[3], 'created_at': r[4],
                         'sales_stage': r[5], 'ask_count': r[6], 'last_asked_at': r[7]}
                        for r in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取知识库建议失败: {e}")
                return []

    def add_suggestion(self, cookie_id: str, item_id: str, question: str,
                       suggested_answer: str, source_conversation_ids: str,
                       sales_stage: str = None) -> bool:
        """添加知识库建议；同一商品/阶段下的相似问法合并为一条并累加提问次数。"""
        from utils.faq_utils import normalize_question, question_similarity

        normalized = normalize_question(question)
        stage = (sales_stage or 'unknown').strip().lower()
        if stage not in ('pre_sale', 'post_sale', 'refund', 'unknown'):
            stage = 'unknown'
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT id, COALESCE(normalized_question, question), question
                FROM knowledge_suggestions
                WHERE cookie_id = ? AND item_id = ? AND status = 'pending'
                  AND COALESCE(sales_stage, 'unknown') = ?
                ORDER BY COALESCE(last_asked_at, created_at) DESC LIMIT 100
                ''', (cookie_id, item_id, stage))
                for row in cursor.fetchall():
                    candidate = normalize_question(row[1])
                    if candidate == normalized or question_similarity(candidate, normalized) >= 0.9:
                        cursor.execute('''
                        UPDATE knowledge_suggestions
                        SET ask_count = COALESCE(ask_count, 1) + 1,
                            normalized_question = ?,
                            last_asked_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        ''', (normalized, row[0]))
                        self.conn.commit()
                        self.upsert_faq_stat(cookie_id, item_id, question,
                                             suggested_answer, stage, status='pending')
                        return True

                cursor.execute('''
                INSERT INTO knowledge_suggestions
                (cookie_id, item_id, question, suggested_answer, source_conversation_ids,
                 sales_stage, normalized_question, ask_count, last_asked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, CURRENT_TIMESTAMP)
                ''', (cookie_id, item_id, question, suggested_answer,
                      source_conversation_ids, stage, normalized))
                self.conn.commit()
                self.upsert_faq_stat(cookie_id, item_id, question,
                                     suggested_answer, stage, status='pending')
                return True
            except Exception as e:
                logger.error(f"添加知识库建议失败: {e}")
                self.conn.rollback()
                return False

    def update_suggestion_status(self, suggestion_id: int, status: str) -> bool:
        """更新建议状态（approved/rejected），并同步 FAQ 统计状态"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                UPDATE knowledge_suggestions SET status = ?, reviewed_at = CURRENT_TIMESTAMP
                WHERE id = ?
                ''', (status, suggestion_id))
                if cursor.rowcount == 0:
                    self.conn.rollback()
                    return False
                cursor.execute('''
                SELECT cookie_id, item_id, COALESCE(normalized_question, question),
                       COALESCE(sales_stage, 'unknown')
                FROM knowledge_suggestions WHERE id = ?
                ''', (suggestion_id,))
                row = cursor.fetchone()
                if row:
                    from utils.faq_utils import normalize_question

                    cursor.execute('''
                    UPDATE item_faq_stats SET status = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE cookie_id = ? AND item_id = ?
                      AND normalized_question = ? AND sales_stage = ?
                    ''', (status, row[0], row[1], normalize_question(row[2]), row[3]))
                self.conn.commit()
                return True
            except Exception as e:
                logger.error(f"更新建议状态失败: {e}")
                self.conn.rollback()
                return False

    def get_recent_conversations(self, since_timestamp: str, limit: int = 50,
                                 after_id: int = 0) -> List[Dict]:
        """获取指定游标之后的对话记录。

        时间戳只精确到秒，同一秒内可能有多条消息，因此额外使用自增 id
        做游标，避免分页边界漏数据；after_id=0 时保持旧的纯时间过滤行为。
        """
        try:
            cursor_id = max(0, int(after_id or 0))
        except (TypeError, ValueError):
            cursor_id = 0
        with self.lock:
            try:
                cursor = self.conn.cursor()
                try:
                    cursor.execute('''
                    SELECT id, cookie_id, chat_id, user_id, item_id, role, content, intent,
                           created_at, sales_stage
                    FROM ai_conversations
                    WHERE created_at > ? OR (created_at = ? AND id > ?)
                    ORDER BY created_at ASC, id ASC LIMIT ?
                    ''', (since_timestamp, since_timestamp, cursor_id, limit))
                    rows = cursor.fetchall()
                    return [{'id': r[0], 'cookie_id': r[1], 'chat_id': r[2], 'user_id': r[3],
                             'item_id': r[4], 'role': r[5], 'content': r[6], 'intent': r[7],
                             'created_at': r[8], 'sales_stage': r[9]} for r in rows]
                except sqlite3.OperationalError as schema_error:
                    if 'no such column' not in str(schema_error):
                        raise
                    # 迁移尚未完成时的兼容路径：不带阶段列读取
                    cursor.execute('''
                    SELECT id, cookie_id, chat_id, user_id, item_id, role, content, intent, created_at
                    FROM ai_conversations
                    WHERE created_at > ? OR (created_at = ? AND id > ?)
                    ORDER BY created_at ASC, id ASC LIMIT ?
                    ''', (since_timestamp, since_timestamp, cursor_id, limit))
                    rows = cursor.fetchall()
                    return [{'id': r[0], 'cookie_id': r[1], 'chat_id': r[2], 'user_id': r[3],
                             'item_id': r[4], 'role': r[5], 'content': r[6], 'intent': r[7],
                             'created_at': r[8], 'sales_stage': None} for r in rows]
            except Exception as e:
                logger.error(f"获取最近对话失败: {e}")
                return []

    # ==================== 售前/售后阶段事件 ====================

    def save_stage_event(self, cookie_id: str, chat_id: str = None, user_id: str = None,
                         item_id: str = None, sales_stage: str = 'unknown',
                         confidence: float = 0.0, reason: str = None,
                         source: str = 'system', message_text: str = None) -> bool:
        """保存阶段事件（系统退款/付款/发货消息），用于后续消息的阶段上下文"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT INTO sales_stage_events
                (cookie_id, chat_id, user_id, item_id, sales_stage, confidence, reason, source, message_text)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (cookie_id, chat_id, user_id, item_id, sales_stage,
                      confidence, reason, source, (message_text or '')[:500] or None))
                self.conn.commit()
                return True
            except Exception as e:
                logger.debug(f"保存阶段事件失败（不影响主流程）: {e}")
                return False

    def get_latest_stage_event(self, cookie_id: str, chat_id: str,
                               within_hours: int = 72) -> Optional[Dict]:
        """获取最近阶段事件（默认 72 小时内）"""
        if not cookie_id or not chat_id:
            return None
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT sales_stage, confidence, reason, source, created_at
                FROM sales_stage_events
                WHERE cookie_id = ? AND chat_id = ?
                  AND created_at >= datetime('now', ?)
                ORDER BY created_at DESC
                LIMIT 1
                ''', (cookie_id, chat_id, f'-{max(1, int(within_hours))} hours'))
                row = cursor.fetchone()
                if not row:
                    return None
                return {
                    'sales_stage': row[0],
                    'confidence': row[1],
                    'reason': row[2],
                    'source': row[3],
                    'created_at': row[4],
                }
            except Exception as e:
                logger.debug(f"读取阶段事件失败: {e}")
                return None

    # ==================== AI 调用可观测性 ====================

    def add_ai_call_log(self, *, cookie_id: str = None, chat_id: str = None,
                        item_id: str = None, purpose: str = 'reply',
                        provider: str = None, model: str = None,
                        base_url_host: str = None, sales_stage: str = None,
                        finish_reason: str = None, latency_ms: int = 0,
                        prompt_tokens: int = 0, completion_tokens: int = 0,
                        reasoning_tokens: int = 0, attempts: int = 1,
                        success: bool = True, fallback_used: bool = False,
                        error_type: str = None, error_message: str = None) -> bool:
        """写入一次 AI 调用日志（不含 prompt/密钥，避免泄露业务数据）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT INTO ai_call_logs
                (cookie_id, chat_id, item_id, purpose, provider, model, base_url_host,
                 sales_stage, finish_reason, latency_ms, prompt_tokens, completion_tokens,
                 reasoning_tokens, attempts, success, fallback_used, error_type, error_message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (cookie_id, chat_id, item_id, purpose, provider, model, base_url_host,
                      sales_stage, finish_reason, int(latency_ms or 0),
                      int(prompt_tokens or 0), int(completion_tokens or 0),
                      int(reasoning_tokens or 0), int(attempts or 1),
                      1 if success else 0, 1 if fallback_used else 0,
                      error_type, (error_message or '')[:500] or None))
                self.conn.commit()
                return True
            except Exception as e:
                logger.debug(f"写入 AI 调用日志失败: {e}")
                return False

    def get_ai_call_stats(self, cookie_id: str = None, days: int = 7) -> Dict:
        """获取 AI 调用统计（成功/失败/空回复/延迟/token/错误类型）"""
        window = f'-{max(1, int(days))} days'
        base_cond = "created_at >= datetime('now', ?)"
        params: List = [window]
        if cookie_id:
            base_cond += " AND cookie_id = ?"
            params.append(cookie_id)
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute(f'''
                SELECT COUNT(*),
                       SUM(CASE WHEN success = 1 THEN 1 ELSE 0 END),
                       SUM(CASE WHEN success = 0 THEN 1 ELSE 0 END),
                       SUM(CASE WHEN success = 0 AND error_type IN ('empty_response', 'length', 'content_filtered') THEN 1 ELSE 0 END),
                       AVG(latency_ms),
                       AVG(prompt_tokens),
                       AVG(completion_tokens),
                       AVG(reasoning_tokens)
                FROM ai_call_logs WHERE {base_cond}
                ''', tuple(params))
                row = cursor.fetchone() or (0, 0, 0, 0, 0, 0, 0, 0)
                total = int(row[0] or 0)
                success = int(row[1] or 0)
                failure = int(row[2] or 0)
                result = {
                    'days': days,
                    'total': total,
                    'success': success,
                    'failure': failure,
                    'empty_responses': int(row[3] or 0),
                    'empty_rate': round((int(row[3] or 0) / total), 4) if total else 0.0,
                    'success_rate': round(success / total, 4) if total else 0.0,
                    'avg_latency_ms': int(row[4] or 0),
                    'avg_prompt_tokens': int(row[5] or 0),
                    'avg_completion_tokens': int(row[6] or 0),
                    'avg_reasoning_tokens': int(row[7] or 0),
                    'latency_p50_ms': 0,
                    'latency_p95_ms': 0,
                    'by_provider': {},
                    'by_stage': {},
                    'by_model': {},
                    'top_failing_models': [],
                    'by_error': {},
                }

                cursor.execute(f'''
                SELECT latency_ms FROM ai_call_logs
                WHERE {base_cond} AND success = 1 AND latency_ms > 0
                ORDER BY created_at DESC LIMIT 5000
                ''', tuple(params))
                latencies = sorted(int(item[0]) for item in cursor.fetchall())
                if latencies:
                    result['latency_p50_ms'] = _percentile(latencies, 50)
                    result['latency_p95_ms'] = _percentile(latencies, 95)

                cursor.execute(f'''
                SELECT provider, COUNT(*) FROM ai_call_logs
                WHERE {base_cond} GROUP BY provider ORDER BY COUNT(*) DESC
                ''', tuple(params))
                result['by_provider'] = {str(r[0] or 'unknown'): r[1] for r in cursor.fetchall()}

                cursor.execute(f'''
                SELECT COALESCE(model, 'unknown'), COUNT(*) FROM ai_call_logs
                WHERE {base_cond} GROUP BY COALESCE(model, 'unknown') ORDER BY COUNT(*) DESC
                LIMIT 10
                ''', tuple(params))
                result['by_model'] = {str(r[0]): r[1] for r in cursor.fetchall()}

                cursor.execute(f'''
                SELECT COALESCE(model, 'unknown'), COUNT(*) FROM ai_call_logs
                WHERE {base_cond} AND success = 0 GROUP BY COALESCE(model, 'unknown')
                ORDER BY COUNT(*) DESC LIMIT 5
                ''', tuple(params))
                result['top_failing_models'] = [
                    {'model': str(r[0]), 'failures': int(r[1])} for r in cursor.fetchall()
                ]

                cursor.execute(f'''
                SELECT COALESCE(sales_stage, 'unknown'), COUNT(*) FROM ai_call_logs
                WHERE {base_cond} GROUP BY COALESCE(sales_stage, 'unknown') ORDER BY COUNT(*) DESC
                ''', tuple(params))
                result['by_stage'] = {str(r[0]): r[1] for r in cursor.fetchall()}

                cursor.execute(f'''
                SELECT COALESCE(error_type, 'unknown'), COUNT(*) FROM ai_call_logs
                WHERE {base_cond} AND success = 0 GROUP BY COALESCE(error_type, 'unknown')
                ORDER BY COUNT(*) DESC LIMIT 10
                ''', tuple(params))
                result['by_error'] = {str(r[0]): r[1] for r in cursor.fetchall()}
                return result
            except Exception as e:
                logger.error(f"获取 AI 调用统计失败: {e}")
                return {
                    'days': days, 'total': 0, 'success': 0, 'failure': 0,
                    'empty_responses': 0, 'empty_rate': 0.0, 'success_rate': 0.0,
                    'avg_latency_ms': 0, 'latency_p50_ms': 0, 'latency_p95_ms': 0,
                    'avg_prompt_tokens': 0, 'avg_completion_tokens': 0,
                    'avg_reasoning_tokens': 0, 'by_provider': {}, 'by_stage': {},
                    'by_model': {}, 'top_failing_models': [], 'by_error': {},
                }

    def get_recent_ai_call_failures(self, cookie_id: str = None, limit: int = 20) -> List[Dict]:
        """获取最近 AI 调用失败记录"""
        cond = "WHERE success = 0"
        params: List = []
        if cookie_id:
            cond += " AND cookie_id = ?"
            params.append(cookie_id)
        params.append(max(1, int(limit)))
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute(f'''
                SELECT cookie_id, chat_id, item_id, purpose, provider, model, sales_stage,
                       finish_reason, error_type, error_message, latency_ms, created_at
                FROM ai_call_logs {cond}
                ORDER BY created_at DESC LIMIT ?
                ''', tuple(params))
                cols = ['cookie_id', 'chat_id', 'item_id', 'purpose', 'provider', 'model',
                        'sales_stage', 'finish_reason', 'error_type', 'error_message',
                        'latency_ms', 'created_at']
                return [dict(zip(cols, row)) for row in cursor.fetchall()]
            except Exception as e:
                logger.debug(f"获取 AI 失败记录失败: {e}")
                return []

    # ==================== Phase 3: 商品记忆库 / FAQ / 结果归因 ====================

    def upsert_faq_stat(self, cookie_id: str, item_id: str, question: str,
                        suggested_answer: str = None, sales_stage: str = None,
                        status: str = 'pending', increment: bool = True) -> bool:
        """写入/累加一条商品 FAQ 统计（按归一化问题 + 阶段去重）"""
        if not cookie_id or not item_id or not str(question or '').strip():
            return False
        from utils.faq_utils import normalize_question

        normalized = normalize_question(question)
        if not normalized:
            return False
        stage = (sales_stage or 'unknown').strip().lower()
        if stage not in ('pre_sale', 'post_sale', 'refund', 'unknown'):
            stage = 'unknown'
        answer = (suggested_answer or '').strip() or None
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT INTO item_faq_stats
                (cookie_id, item_id, normalized_question, question, suggested_answer,
                 sales_stage, ask_count, first_asked_at, last_asked_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?)
                ON CONFLICT(cookie_id, item_id, normalized_question, sales_stage) DO UPDATE SET
                    question = excluded.question,
                    suggested_answer = COALESCE(NULLIF(excluded.suggested_answer, ''), item_faq_stats.suggested_answer),
                    ask_count = item_faq_stats.ask_count + ?,
                    last_asked_at = CURRENT_TIMESTAMP,
                    status = CASE WHEN item_faq_stats.status = 'approved' THEN 'approved' ELSE excluded.status END,
                    updated_at = CURRENT_TIMESTAMP
                ''', (cookie_id, item_id, normalized, str(question).strip()[:500], answer,
                      stage, 1 if increment else 1, status, 1 if increment else 0))
                self.conn.commit()
                return True
        except Exception as e:
            logger.debug(f"写入 FAQ 统计失败: {e}")
            return False

    def rebuild_faq_stats(self, cookie_id: str = None) -> Dict:
        """从知识库建议重建 FAQ 统计（可重复执行，按归一化问题合并问法）"""
        from utils.faq_utils import normalize_question

        scope = " WHERE cookie_id = ?" if cookie_id else ""
        params: Tuple = (cookie_id,) if cookie_id else ()
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute(f'''
                SELECT cookie_id, item_id, question, suggested_answer, sales_stage,
                       status, ask_count, created_at, last_asked_at
                FROM knowledge_suggestions{scope}
                ''', params)
                suggestions = cursor.fetchall()
                cursor.execute(f'''
                SELECT cookie_id, item_id, normalized_question, question, suggested_answer,
                       sales_stage, ask_count, first_asked_at, last_asked_at, status
                FROM item_faq_stats{scope}
                ''', params)
                existing_rows = cursor.fetchall()

                aggregated: Dict[tuple, Dict] = {}
                status_priority = {'rejected': 1, 'pending': 2, 'approved': 3}

                def merged(key, row, source):
                    current = aggregated.get(key)
                    if current is None:
                        current = {
                            'question': str(row.get('question') or '').strip(),
                            'answer': str(row.get('answer') or '').strip(),
                            'ask_count': 0,
                            'status': 'rejected',
                            'first_asked_at': row.get('first_asked_at'),
                            'last_asked_at': row.get('last_asked_at'),
                            'suggestion_count': 0,
                        }
                        aggregated[key] = current
                    else:
                        if not current['question'] and row.get('question'):
                            current['question'] = str(row['question']).strip()
                        if row.get('answer') and not current['answer']:
                            current['answer'] = str(row['answer']).strip()
                        current['first_asked_at'] = _earlier_ts(current['first_asked_at'], row.get('first_asked_at'))
                        current['last_asked_at'] = _later_ts(current['last_asked_at'], row.get('last_asked_at'))
                    row_status = str(row.get('status') or 'pending').lower()
                    if row_status not in status_priority:
                        row_status = 'pending'
                    if status_priority[row_status] > status_priority[current['status']]:
                        current['status'] = row_status
                    if source == 'suggestion':
                        current['suggestion_count'] += int(row.get('ask_count') or 1)
                        if row_status == 'approved':
                            current['answer'] = str(row.get('answer') or current['answer']).strip()
                    else:
                        current['ask_count'] = max(current['ask_count'], int(row.get('ask_count') or 1))
                    return current

                key_fields = ('cookie_id', 'item_id', 'question', 'answer', 'sales_stage',
                              'ask_count', 'first_asked_at', 'last_asked_at', 'status')
                for row in suggestions:
                    normalized = normalize_question(row[2])
                    if not normalized:
                        continue
                    stage = str(row[4] or 'unknown').lower()
                    key = (row[0], row[1], normalized, stage)
                    merged(key, dict(zip(key_fields, (
                        row[0], row[1], row[2], row[3], row[4], row[6], row[7], row[8],
                        str(row[5] or 'pending').lower(),
                    ))), 'suggestion')

                for row in existing_rows:
                    stage = str(row[5] or 'unknown').lower()
                    key = (row[0], row[1], row[2], stage)
                    merged(key, {
                        'question': row[3], 'answer': row[4], 'ask_count': row[6],
                        'first_asked_at': row[7], 'last_asked_at': row[8], 'status': row[9],
                    }, 'existing')

                if cookie_id:
                    cursor.execute("DELETE FROM item_faq_stats WHERE cookie_id = ?", (cookie_id,))
                else:
                    cursor.execute("DELETE FROM item_faq_stats")
                payload = []
                for (cid, item_id, normalized, stage), value in aggregated.items():
                    ask_count = max(value['suggestion_count'], value['ask_count'], 1)
                    payload.append((
                        cid, item_id, normalized, value['question'][:500],
                        value['answer'][:2000] or None, stage, ask_count,
                        value['first_asked_at'], value['last_asked_at'], value['status'],
                    ))
                cursor.executemany('''
                INSERT INTO item_faq_stats
                (cookie_id, item_id, normalized_question, question, suggested_answer,
                 sales_stage, ask_count, first_asked_at, last_asked_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', payload)
                self.conn.commit()
                return {
                    'items': len({(key[0], key[1]) for key in aggregated}),
                    'questions': len(aggregated),
                    'suggestions': len(suggestions),
                    'inserted': len(payload),
                }
            except Exception as e:
                logger.error(f"重建 FAQ 统计失败: {e}")
                self.conn.rollback()
                return {'items': 0, 'questions': 0, 'suggestions': 0, 'inserted': 0, 'error': str(e)}

    def get_faq_stats(self, cookie_id: str, item_id: str = None,
                      sales_stage: str = None, status: str = None,
                      limit: int = 100, offset: int = 0) -> List[Dict]:
        """查询商品 FAQ 统计（按提问次数降序）"""
        cond = ["cookie_id = ?"]
        params: List = [cookie_id]
        if item_id:
            cond.append("item_id = ?")
            params.append(item_id)
        if sales_stage:
            cond.append("sales_stage = ?")
            params.append(sales_stage)
        if status:
            cond.append("status = ?")
            params.append(status)
        params.extend([max(1, int(limit)), max(0, int(offset))])
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute(f'''
                SELECT id, item_id, question, suggested_answer, sales_stage, ask_count,
                       first_asked_at, last_asked_at, status, normalized_question
                FROM item_faq_stats
                WHERE {' AND '.join(cond)}
                ORDER BY ask_count DESC, last_asked_at DESC
                LIMIT ? OFFSET ?
                ''', tuple(params))
                cols = ['id', 'item_id', 'question', 'suggested_answer', 'sales_stage',
                        'ask_count', 'first_asked_at', 'last_asked_at', 'status',
                        'normalized_question']
                return [dict(zip(cols, row)) for row in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取 FAQ 统计失败: {e}")
                return []

    def get_memory_items(self, cookie_id: str, limit: int = 200) -> List[Dict]:
        """列出账号下的商品及记忆库概况（建议数、FAQ 数、提问次数）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT item_id, item_title, item_price, knowledge_base, kb_version,
                       kb_updated_at, updated_at
                FROM item_info WHERE cookie_id = ?
                ORDER BY updated_at DESC LIMIT ?
                ''', (cookie_id, max(1, int(limit))))
                items = []
                for row in cursor.fetchall():
                    items.append({
                        'item_id': row[0],
                        'item_title': row[1] or '',
                        'item_price': row[2] or '',
                        'kb_version': row[4] or '',
                        'kb_updated_at': row[5],
                        'updated_at': row[6],
                        'has_knowledge_base': bool(str(row[3] or '').strip()),
                        'kb_chars': len(str(row[3] or '')),
                        'pending_count': 0,
                        'approved_count': 0,
                        'faq_count': 0,
                        'ask_count': 0,
                    })
                if not items:
                    return []
                by_id = {item['item_id']: item for item in items}
                cursor.execute('''
                SELECT item_id, status, COUNT(*) FROM knowledge_suggestions
                WHERE cookie_id = ? GROUP BY item_id, status
                ''', (cookie_id,))
                for item_id, status, count in cursor.fetchall():
                    item = by_id.get(item_id)
                    if not item:
                        continue
                    if status == 'pending':
                        item['pending_count'] = count
                    elif status == 'approved':
                        item['approved_count'] = count
                cursor.execute('''
                SELECT item_id, COUNT(*), COALESCE(SUM(ask_count), 0)
                FROM item_faq_stats WHERE cookie_id = ? GROUP BY item_id
                ''', (cookie_id,))
                for item_id, faq_count, ask_count in cursor.fetchall():
                    item = by_id.get(item_id)
                    if item:
                        item['faq_count'] = faq_count
                        item['ask_count'] = ask_count
                return items
            except Exception as e:
                logger.error(f"获取商品记忆库列表失败: {e}")
                return []

    def get_memory_health(self, cookie_id: str, days: int = 30) -> Dict:
        """记忆库健康度：待审核积压、FAQ 覆盖、近 30 天转化/退款。"""
        window = f'-{max(1, int(days))} days'
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT status, COUNT(*) FROM knowledge_suggestions
                WHERE cookie_id = ? GROUP BY status
                ''', (cookie_id,))
                status_counts = {str(row[0] or 'unknown'): int(row[1]) for row in cursor.fetchall()}

                cursor.execute('''
                SELECT COUNT(*) FROM knowledge_suggestions
                WHERE cookie_id = ? AND status = 'pending'
                  AND COALESCE(last_asked_at, created_at) < datetime('now', '-14 days')
                ''', (cookie_id,))
                stale_pending = int((cursor.fetchone() or [0])[0] or 0)

                cursor.execute('''
                SELECT COUNT(*), COALESCE(SUM(ask_count), 0),
                       SUM(CASE WHEN sales_stage = 'pre_sale' THEN 1 ELSE 0 END),
                       SUM(CASE WHEN sales_stage IN ('post_sale', 'refund') THEN 1 ELSE 0 END)
                FROM item_faq_stats WHERE cookie_id = ?
                ''', (cookie_id,))
                faq_row = cursor.fetchone() or (0, 0, 0, 0)

                cursor.execute('''
                SELECT COUNT(*), SUM(CASE WHEN COALESCE(knowledge_base, '') <> '' THEN 1 ELSE 0 END)
                FROM item_info WHERE cookie_id = ?
                ''', (cookie_id,))
                item_row = cursor.fetchone() or (0, 0)

                cursor.execute('''
                SELECT outcome, COUNT(*) FROM conversation_outcomes
                WHERE cookie_id = ? AND COALESCE(updated_at, created_at) >= datetime('now', ?)
                GROUP BY outcome
                ''', (cookie_id, window))
                outcomes = {str(row[0] or 'unknown'): int(row[1]) for row in cursor.fetchall()}

                cursor.execute('''
                SELECT last_run_at, last_conversation_id, updated_at
                FROM memory_evolution_state WHERE id = 1
                ''')
                cursor_row = cursor.fetchone()

                total_items = int(item_row[0] or 0)
                return {
                    'days': days,
                    'items': total_items,
                    'items_with_kb': int(item_row[1] or 0),
                    'kb_coverage': round((int(item_row[1] or 0) / total_items), 4) if total_items else 0.0,
                    'pending_suggestions': status_counts.get('pending', 0),
                    'approved_suggestions': status_counts.get('approved', 0),
                    'rejected_suggestions': status_counts.get('rejected', 0),
                    'stale_pending': stale_pending,
                    'faq_questions': int(faq_row[0] or 0),
                    'faq_asks': int(faq_row[1] or 0),
                    'faq_pre_sale': int(faq_row[2] or 0),
                    'faq_after_sale': int(faq_row[3] or 0),
                    'outcomes': outcomes,
                    'last_evolution_at': cursor_row[0] if cursor_row else None,
                    'outcome_days': days,
                }
            except Exception as e:
                logger.error(f"获取记忆库健康度失败: {e}")
                return {}

    def record_conversation_outcome(self, cookie_id: str, chat_id: str,
                                    outcome: str, item_id: str = None,
                                    user_id: str = None, order_id: str = None,
                                    order_status: str = None, amount: float = 0) -> bool:
        """记录会话结果（成交/退款/未成交），退款状态优先级最高。

        订单状态归因通常没有 chat_id，此时以 order_id 作为幂等键；
        chat_id 与 order_id 至少提供一个，避免把所有订单合并成一条记录。
        """
        if not cookie_id or not outcome or not (chat_id or order_id):
            return False
        outcome = outcome.strip().lower()
        if outcome not in ('converted', 'refund', 'no_deal', 'unknown'):
            return False
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT INTO conversation_outcomes
                (cookie_id, chat_id, user_id, item_id, order_id, order_status, outcome, amount)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cookie_id, chat_id, item_id, order_id) DO UPDATE SET
                    outcome = CASE
                        WHEN conversation_outcomes.outcome = 'refund' AND excluded.outcome <> 'refund'
                        THEN 'refund' ELSE excluded.outcome END,
                    order_status = COALESCE(excluded.order_status, conversation_outcomes.order_status),
                    amount = CASE WHEN excluded.amount > 0 THEN excluded.amount ELSE conversation_outcomes.amount END,
                    updated_at = CURRENT_TIMESTAMP
                ''', (cookie_id, chat_id or '', user_id, item_id or '', order_id or '',
                      order_status, outcome, float(amount or 0)))
                self.conn.commit()
                return True
        except Exception as e:
            logger.debug(f"记录会话结果失败: {e}")
            return False

    def get_conversation_funnel(self, cookie_id: str, days: int = 30) -> Dict:
        """会话漏斗：售前咨询 → 成交 → 退款，并给出转化率/退款率。"""
        window = f'-{max(1, int(days))} days'
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT outcome, COUNT(*) FROM conversation_outcomes
                WHERE cookie_id = ? AND COALESCE(updated_at, created_at) >= datetime('now', ?)
                GROUP BY outcome
                ''', (cookie_id, window))
                counts = {str(row[0] or 'unknown'): int(row[1]) for row in cursor.fetchall()}
                converted = counts.get('converted', 0)
                refund = counts.get('refund', 0)
                total = sum(counts.values())
                return {
                    'days': days,
                    'total': total,
                    'converted': converted,
                    'refund': refund,
                    'no_deal': counts.get('no_deal', 0),
                    'unknown': counts.get('unknown', 0),
                    'conversion_rate': round(converted / total, 4) if total else 0.0,
                    'refund_rate': round(refund / converted, 4) if converted else 0.0,
                }
            except Exception as e:
                logger.error(f"获取会话漏斗失败: {e}")
                return {'days': days, 'total': 0, 'converted': 0, 'refund': 0,
                        'no_deal': 0, 'unknown': 0, 'conversion_rate': 0.0, 'refund_rate': 0.0}

    def get_strategy_leaderboard(self, cookie_id: str, limit: int = 20) -> List[Dict]:
        """策略效果排行（成交次数、失败次数、有效分）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT customer_type, strategy_text, success_count, fail_count,
                       effectiveness_score, is_active, updated_at
                FROM strategy_templates
                WHERE cookie_id = ?
                ORDER BY effectiveness_score DESC, success_count DESC
                LIMIT ?
                ''', (cookie_id, max(1, int(limit))))
                cols = ['customer_type', 'strategy_text', 'success_count', 'fail_count',
                        'effectiveness_score', 'is_active', 'updated_at']
                return [dict(zip(cols, row)) for row in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取策略排行失败: {e}")
                return []

    def get_knowledge_suggestions(self, cookie_id: str, item_id: str = None,
                                  status: str = None, sales_stage: str = None,
                                  limit: int = 100, offset: int = 0) -> List[Dict]:
        """分页查询知识库建议（支持商品/状态/阶段过滤）"""
        cond = ["cookie_id = ?"]
        params: List = [cookie_id]
        if item_id:
            cond.append("item_id = ?")
            params.append(item_id)
        if status:
            cond.append("status = ?")
            params.append(status)
        if sales_stage:
            cond.append("COALESCE(sales_stage, 'unknown') = ?")
            params.append(sales_stage)
        params.extend([max(1, int(limit)), max(0, int(offset))])
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute(f'''
                SELECT id, item_id, question, suggested_answer, sales_stage,
                       COALESCE(ask_count, 1), last_asked_at, created_at, status
                FROM knowledge_suggestions
                WHERE {' AND '.join(cond)}
                ORDER BY COALESCE(last_asked_at, created_at) DESC
                LIMIT ? OFFSET ?
                ''', tuple(params))
                cols = ['id', 'item_id', 'question', 'suggested_answer', 'sales_stage',
                        'ask_count', 'last_asked_at', 'created_at', 'status']
                return [dict(zip(cols, row)) for row in cursor.fetchall()]
            except Exception as e:
                logger.error(f"获取知识库建议列表失败: {e}")
                return []

    def get_knowledge_suggestion(self, suggestion_id: int) -> Optional[Dict]:
        """按 ID 获取单条建议"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT id, cookie_id, item_id, question, suggested_answer, status,
                       sales_stage, COALESCE(ask_count, 1), normalized_question
                FROM knowledge_suggestions WHERE id = ?
                ''', (suggestion_id,))
                row = cursor.fetchone()
                if not row:
                    return None
                cols = ['id', 'cookie_id', 'item_id', 'question', 'suggested_answer',
                        'status', 'sales_stage', 'ask_count', 'normalized_question']
                return dict(zip(cols, row))
            except Exception as e:
                logger.debug(f"获取知识库建议失败: {e}")
                return None

    def batch_update_suggestion_status(self, suggestion_ids: List[int], status: str) -> int:
        """批量审核建议，返回更新条数；同步 FAQ 统计状态。"""
        ids = [int(sid) for sid in suggestion_ids if str(sid).strip().isdigit()]
        if not ids or status not in ('approved', 'rejected', 'pending'):
            return 0
        with self.lock:
            try:
                cursor = self.conn.cursor()
                placeholders = ','.join('?' for _ in ids)
                cursor.execute(f'''
                UPDATE knowledge_suggestions
                SET status = ?, reviewed_at = CURRENT_TIMESTAMP
                WHERE id IN ({placeholders})
                ''', (status, *ids))
                updated = cursor.rowcount
                cursor.execute(f'''
                SELECT cookie_id, item_id, COALESCE(normalized_question, question), sales_stage
                FROM knowledge_suggestions WHERE id IN ({placeholders})
                ''', tuple(ids))
                from utils.faq_utils import normalize_question

                for cookie_id, item_id, question, stage in cursor.fetchall():
                    normalized = normalize_question(question)
                    if not normalized:
                        continue
                    cursor.execute('''
                    UPDATE item_faq_stats SET status = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE cookie_id = ? AND item_id = ?
                      AND normalized_question = ? AND sales_stage = ?
                    ''', (status, cookie_id, item_id, normalized, stage or 'unknown'))
                self.conn.commit()
                return updated
            except Exception as e:
                logger.error(f"批量审核建议失败: {e}")
                self.conn.rollback()
                return 0

    def update_item_knowledge_base(self, cookie_id: str, item_id: str, text: str,
                                   version: str = None, source: str = 'generated') -> bool:
        """发布商品知识库（写入版本号与来源，保留历史字段）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                UPDATE item_info
                SET knowledge_base = ?, kb_version = ?, kb_source = ?,
                    kb_updated_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE cookie_id = ? AND item_id = ?
                ''', ((text or '')[:20000], version, source, cookie_id, item_id))
                self.conn.commit()
                return cursor.rowcount > 0
            except Exception as e:
                logger.error(f"发布商品知识库失败: {e}")
                self.conn.rollback()
                return False

    def get_memory_evolution_cursor(self) -> Dict:
        """读取记忆进化游标（跨重启增量处理）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT last_run_at, last_conversation_id FROM memory_evolution_state WHERE id = 1
                ''')
                row = cursor.fetchone()
                if not row:
                    return {'last_run_at': '1970-01-01 00:00:00', 'last_conversation_id': None}
                return {
                    'last_run_at': row[0] or '1970-01-01 00:00:00',
                    'last_conversation_id': row[1],
                }
            except Exception as e:
                logger.debug(f"读取记忆进化游标失败: {e}")
                return {'last_run_at': '1970-01-01 00:00:00', 'last_conversation_id': None}

    def save_memory_evolution_cursor(self, last_run_at: str = None,
                                     last_conversation_id: int = None) -> bool:
        """保存记忆进化游标"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                UPDATE memory_evolution_state
                SET last_run_at = COALESCE(?, last_run_at),
                    last_conversation_id = COALESCE(?, last_conversation_id),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = 1
                ''', (last_run_at, last_conversation_id))
                if cursor.rowcount == 0:
                    cursor.execute('''
                    INSERT INTO memory_evolution_state (id, last_run_at, last_conversation_id)
                    VALUES (1, ?, ?)
                    ''', (last_run_at, last_conversation_id))
                self.conn.commit()
                return True
            except Exception as e:
                logger.debug(f"保存记忆进化游标失败: {e}")
                return False

    # ==================== LLM 参数能力缓存 ====================

    def get_llm_capability(self, provider_key: str) -> Optional[Dict]:
        """读取某账号/模型的服务商参数能力缓存"""
        if not provider_key:
            return None
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT param_mode, temperature_enabled, updated_at
                FROM llm_capability_cache WHERE provider_key = ?
                ''', (provider_key,))
                row = cursor.fetchone()
                if not row:
                    return None
                return {
                    'param_mode': row[0],
                    'temperature_enabled': bool(row[1]),
                    'updated_at': row[2],
                }
            except Exception as e:
                logger.debug(f"读取 LLM 能力缓存失败: {e}")
                return None

    def save_llm_capability(self, provider_key: str, cookie_id: str = None,
                            base_url_host: str = None, model: str = None,
                            param_mode: str = 'max_tokens',
                            temperature_enabled: bool = True) -> bool:
        """保存某账号/模型的服务商参数能力缓存"""
        if not provider_key:
            return False
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT OR REPLACE INTO llm_capability_cache
                (provider_key, cookie_id, base_url_host, model, param_mode,
                 temperature_enabled, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ''', (provider_key, cookie_id, base_url_host, model, param_mode,
                      1 if temperature_enabled else 0))
                self.conn.commit()
                return True
            except Exception as e:
                logger.debug(f"保存 LLM 能力缓存失败: {e}")
                return False

    # 管理员密码现在统一使用用户表管理，不再需要单独的方法

    # ==================== 用户管理方法 ====================

    def create_user(self, username: str, email: str, password: str) -> bool:
        """创建新用户"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                # bcrypt 哈希（依赖缺失时回退 SHA256）
                password_hash = hash_password(password)

                cursor.execute('''
                INSERT INTO users (username, email, password_hash)
                VALUES (?, ?, ?)
                ''', (username, email, password_hash))

                self.conn.commit()
                logger.info(f"创建用户成功: {username} ({email})")
                return True
            except sqlite3.IntegrityError as e:
                logger.error(f"创建用户失败，用户名或邮箱已存在: {e}")
                self.conn.rollback()
                return False
            except Exception as e:
                logger.error(f"创建用户失败: {e}")
                self.conn.rollback()
                return False

    def get_user_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        """根据用户名获取用户信息"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT id, username, email, password_hash, is_active, created_at, updated_at
                FROM users WHERE username = ?
                ''', (username,))

                row = cursor.fetchone()
                if row:
                    return {
                        'id': row[0],
                        'username': row[1],
                        'email': row[2],
                        'password_hash': row[3],
                        'is_active': row[4],
                        'created_at': row[5],
                        'updated_at': row[6]
                    }
                return None
            except Exception as e:
                logger.error(f"获取用户信息失败: {e}")
                return None

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        """根据邮箱获取用户信息"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT id, username, email, password_hash, is_active, created_at, updated_at
                FROM users WHERE email = ?
                ''', (email,))

                row = cursor.fetchone()
                if row:
                    return {
                        'id': row[0],
                        'username': row[1],
                        'email': row[2],
                        'password_hash': row[3],
                        'is_active': row[4],
                        'created_at': row[5],
                        'updated_at': row[6]
                    }
                return None
            except Exception as e:
                logger.error(f"获取用户信息失败: {e}")
                return None

    def verify_user_password(self, username: str, password: str) -> bool:
        """验证用户密码

        兼容 bcrypt 与存量 SHA256；存量 SHA256 验证成功且非默认密码时，
        透明升级为 bcrypt（默认密码保持 legacy 哈希，以保留可检测性）。
        """
        user = self.get_user_by_username(username)
        if not user:
            return False

        stored_hash = user.get('password_hash') or ''
        if verify_password_hash(stored_hash, password) and user['is_active']:
            # 存量 SHA256 → bcrypt 透明升级（默认密码除外）
            if not _is_bcrypt_hash(stored_hash):
                if stored_hash != _legacy_sha256(BUILTIN_DEFAULT_ADMIN_PASSWORD):
                    self._upgrade_password_hash(username, password)
                    logger.info(f"用户 {username} 密码哈希已透明升级为 bcrypt")
            return True
        return False

    def _upgrade_password_hash(self, username: str, password: str) -> bool:
        """将存量 SHA256 密码哈希升级为 bcrypt（仅内部使用）"""
        if not BCRYPT_AVAILABLE:
            return False
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP
                WHERE username = ?
                ''', (hash_password(password), username))
                if cursor.rowcount > 0:
                    self.conn.commit()
                    return True
                self.conn.rollback()
                return False
            except Exception as e:
                logger.error(f"升级密码哈希失败: {username} - {e}")
                self.conn.rollback()
                return False

    def is_using_default_admin_password(self) -> bool:
        """检测 admin 是否仍在使用内置默认密码 admin123（仅对 legacy 哈希可判）"""
        try:
            user = self.get_user_by_username('admin')
            if not user:
                return False
            stored = user.get('password_hash') or ''
            return not _is_bcrypt_hash(stored) and hmac.compare_digest(
                stored, _legacy_sha256(BUILTIN_DEFAULT_ADMIN_PASSWORD))
        except Exception as e:
            logger.error(f"检测默认密码失败: {e}")
            return False

    def update_user_password(self, username: str, new_password: str) -> bool:
        """更新用户密码（bcrypt 哈希）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                password_hash = hash_password(new_password)

                cursor.execute('''
                UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP
                WHERE username = ?
                ''', (password_hash, username))

                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"用户 {username} 密码更新成功")
                    return True
                else:
                    logger.warning(f"用户 {username} 不存在，密码更新失败")
                    return False

            except Exception as e:
                logger.error(f"更新用户密码失败: {e}")
                self.conn.rollback()
                return False

    def generate_verification_code(self) -> str:
        """生成6位数字验证码"""
        return ''.join(random.choices(string.digits, k=6))

    def generate_captcha(self) -> Tuple[str, str]:
        """生成图形验证码
        返回: (验证码文本, base64编码的图片)
        """
        try:
            # 生成4位随机验证码（数字+字母）
            chars = string.ascii_uppercase + string.digits
            captcha_text = ''.join(random.choices(chars, k=4))

            # 创建图片
            width, height = 120, 40
            image = Image.new('RGB', (width, height), color='white')
            draw = ImageDraw.Draw(image)

            # 尝试使用系统字体，如果失败则使用默认字体
            try:
                # Windows系统字体
                font = ImageFont.truetype("arial.ttf", 20)
            except:
                try:
                    # 备用字体
                    font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 20)
                except:
                    # 使用默认字体
                    font = ImageFont.load_default()

            # 绘制验证码文本
            for i, char in enumerate(captcha_text):
                # 随机颜色
                color = (
                    random.randint(0, 100),
                    random.randint(0, 100),
                    random.randint(0, 100)
                )

                # 随机位置（稍微偏移）
                x = 20 + i * 20 + random.randint(-3, 3)
                y = 8 + random.randint(-3, 3)

                draw.text((x, y), char, font=font, fill=color)

            # 添加干扰线
            for _ in range(3):
                start = (random.randint(0, width), random.randint(0, height))
                end = (random.randint(0, width), random.randint(0, height))
                draw.line([start, end], fill=(random.randint(100, 200), random.randint(100, 200), random.randint(100, 200)), width=1)

            # 添加干扰点
            for _ in range(20):
                x = random.randint(0, width)
                y = random.randint(0, height)
                draw.point((x, y), fill=(random.randint(0, 255), random.randint(0, 255), random.randint(0, 255)))

            # 转换为base64
            buffer = io.BytesIO()
            image.save(buffer, format='PNG')
            img_base64 = base64.b64encode(buffer.getvalue()).decode()

            return captcha_text, f"data:image/png;base64,{img_base64}"

        except Exception as e:
            logger.error(f"生成图形验证码失败: {e}")
            # 返回简单的文本验证码作为备用
            simple_code = ''.join(random.choices(string.digits, k=4))
            return simple_code, ""

    def save_captcha(self, session_id: str, captcha_text: str, expires_minutes: int = 5) -> bool:
        """保存图形验证码"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                expires_at = time.time() + (expires_minutes * 60)

                # 删除该session的旧验证码
                cursor.execute('DELETE FROM captcha_codes WHERE session_id = ?', (session_id,))

                cursor.execute('''
                INSERT INTO captcha_codes (session_id, code, expires_at)
                VALUES (?, ?, ?)
                ''', (session_id, captcha_text.upper(), expires_at))

                self.conn.commit()
                logger.debug(f"保存图形验证码成功: {session_id}")
                return True
            except Exception as e:
                logger.error(f"保存图形验证码失败: {e}")
                self.conn.rollback()
                return False

    def verify_captcha(self, session_id: str, user_input: str) -> bool:
        """验证图形验证码"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                current_time = time.time()

                # 查找有效的验证码
                cursor.execute('''
                SELECT id FROM captcha_codes
                WHERE session_id = ? AND code = ? AND expires_at > ?
                ORDER BY created_at DESC LIMIT 1
                ''', (session_id, user_input.upper(), current_time))

                row = cursor.fetchone()
                if row:
                    # 删除已使用的验证码
                    cursor.execute('DELETE FROM captcha_codes WHERE id = ?', (row[0],))
                    self.conn.commit()
                    logger.debug(f"图形验证码验证成功: {session_id}")
                    return True
                else:
                    logger.warning(f"图形验证码验证失败: {session_id} - {user_input}")
                    return False
            except Exception as e:
                logger.error(f"验证图形验证码失败: {e}")
                return False

    def save_verification_code(self, email: str, code: str, code_type: str = 'register', expires_minutes: int = 10) -> bool:
        """保存邮箱验证码"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                expires_at = time.time() + (expires_minutes * 60)

                cursor.execute('''
                INSERT INTO email_verifications (email, code, type, expires_at)
                VALUES (?, ?, ?, ?)
                ''', (email, code, code_type, expires_at))

                self.conn.commit()
                logger.info(f"保存验证码成功: {email} ({code_type})")
                return True
            except Exception as e:
                logger.error(f"保存验证码失败: {e}")
                self.conn.rollback()
                return False

    def verify_email_code(self, email: str, code: str, code_type: str = 'register') -> bool:
        """验证邮箱验证码"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                current_time = time.time()

                # 查找有效的验证码
                cursor.execute('''
                SELECT id FROM email_verifications
                WHERE email = ? AND code = ? AND type = ? AND expires_at > ? AND used = FALSE
                ORDER BY created_at DESC LIMIT 1
                ''', (email, code, code_type, current_time))

                row = cursor.fetchone()
                if row:
                    # 标记验证码为已使用
                    cursor.execute('''
                    UPDATE email_verifications SET used = TRUE WHERE id = ?
                    ''', (row[0],))
                    self.conn.commit()
                    logger.info(f"验证码验证成功: {email} ({code_type})")
                    return True
                else:
                    logger.warning(f"验证码验证失败: {email} - {code} ({code_type})")
                    return False
            except Exception as e:
                logger.error(f"验证邮箱验证码失败: {e}")
                return False

    async def send_verification_email(self, email: str, code: str) -> bool:
        """发送验证码邮件（支持SMTP和API两种方式）"""
        try:
            subject = "闲鱼自动回复系统 - 邮箱验证码"
            # 使用简单的纯文本邮件内容
            text_content = f"""【闲鱼自动回复系统】邮箱验证码

您好！

感谢您使用闲鱼自动回复系统。为了确保账户安全，请使用以下验证码完成邮箱验证：

验证码：{code}

重要提醒：
• 验证码有效期为 10 分钟，请及时使用
• 请勿将验证码分享给任何人
• 如非本人操作，请忽略此邮件
• 系统不会主动索要您的验证码

如果您在使用过程中遇到任何问题，请联系我们的技术支持团队。
感谢您选择闲鱼自动回复系统！

---
此邮件由系统自动发送，请勿直接回复
© 2025 闲鱼自动回复系统"""

            # 从系统设置读取SMTP配置
            try:
                smtp_server = self.get_system_setting('smtp_server') or ''
                smtp_port = int(self.get_system_setting('smtp_port') or 0)
                smtp_user = self.get_system_setting('smtp_user') or ''
                smtp_password = self.get_system_setting('smtp_password') or ''
                smtp_from = (self.get_system_setting('smtp_from') or '').strip() or smtp_user
                smtp_use_tls = (self.get_system_setting('smtp_use_tls') or 'true').lower() == 'true'
                smtp_use_ssl = (self.get_system_setting('smtp_use_ssl') or 'false').lower() == 'true'
            except Exception as e:
                logger.error(f"读取SMTP系统设置失败: {e}")
                # 如果读取配置失败，使用API方式
                return await self._send_email_via_api(email, subject, text_content)

            # 检查SMTP配置是否完整
            if smtp_server and smtp_port and smtp_user and smtp_password:
                # 配置完整，使用SMTP方式发送
                logger.info(f"使用SMTP方式发送验证码邮件: {email}")
                return await self._send_email_via_smtp(email, subject, text_content,
                                                     smtp_server, smtp_port, smtp_user,
                                                     smtp_password, smtp_from, smtp_use_tls, smtp_use_ssl)
            else:
                # 配置不完整，使用API方式发送
                logger.info(f"SMTP配置不完整，使用API方式发送验证码邮件: {email}")
                return await self._send_email_via_api(email, subject, text_content)

        except Exception as e:
            logger.error(f"发送验证码邮件异常: {e}")
            return False

    async def _send_email_via_smtp(self, email: str, subject: str, text_content: str,
                                 smtp_server: str, smtp_port: int, smtp_user: str,
                                 smtp_password: str, smtp_from: str, smtp_use_tls: bool, smtp_use_ssl: bool) -> bool:
        """使用SMTP方式发送邮件"""
        try:
            import smtplib
            from email.mime.text import MIMEText
            from email.mime.multipart import MIMEMultipart

            msg = MIMEMultipart()
            msg['Subject'] = subject
            msg['From'] = smtp_from
            msg['To'] = email

            msg.attach(MIMEText(text_content, 'plain', 'utf-8'))

            if smtp_use_ssl:
                server = smtplib.SMTP_SSL(smtp_server, smtp_port)
            else:
                server = smtplib.SMTP(smtp_server, smtp_port)

            server.ehlo()
            if smtp_use_tls and not smtp_use_ssl:
                server.starttls()
                server.ehlo()

            server.login(smtp_user, smtp_password)
            server.sendmail(smtp_user, [email], msg.as_string())
            server.quit()

            logger.info(f"验证码邮件发送成功(SMTP): {email}")
            return True
        except Exception as e:
            logger.error(f"SMTP发送验证码邮件失败: {e}")
            # SMTP发送失败，尝试使用API方式
            logger.info(f"SMTP发送失败，尝试使用API方式发送: {email}")
            return await self._send_email_via_api(email, subject, text_content)

    async def _send_email_via_api(self, email: str, subject: str, text_content: str) -> bool:
        """
        使用API方式发送邮件 - 已禁用（安全修复）
        
        原方法调用外部服务器 dy.zhinianboke.com，存在数据泄露风险。
        请在系统设置中配置SMTP服务器来发送邮件。
        """
        logger.warning("=" * 60)
        logger.warning("⚠️ 外部邮件API已禁用（安全修复）")
        logger.warning("请在【系统设置】中配置SMTP服务器来发送邮件")
        logger.warning("支持的邮箱：QQ邮箱、163邮箱、Gmail等")
        logger.warning("=" * 60)
        return False

    # ==================== 卡券管理方法 ====================

    def create_card(self, name: str, card_type: str, api_config=None,
                   text_content: str = None, data_content: str = None, image_url: str = None,
                   description: str = None, enabled: bool = True, delay_seconds: int = 0,
                   is_multi_spec: bool = False, spec_name: str = None, spec_value: str = None,
                   user_id: int = None):
        """创建新卡券（支持多规格）"""
        with self.lock:
            try:
                # 验证多规格参数
                if is_multi_spec:
                    if not spec_name or not spec_value:
                        raise ValueError("多规格卡券必须提供规格名称和规格值")

                    # 检查唯一性：卡券名称+规格名称+规格值
                    cursor = self.conn.cursor()
                    cursor.execute('''
                    SELECT COUNT(*) FROM cards
                    WHERE name = ? AND spec_name = ? AND spec_value = ? AND user_id = ?
                    ''', (name, spec_name, spec_value, user_id))

                    if cursor.fetchone()[0] > 0:
                        raise ValueError(f"卡券已存在：{name} - {spec_name}:{spec_value}")
                else:
                    # 检查唯一性：仅卡券名称
                    cursor = self.conn.cursor()
                    cursor.execute('''
                    SELECT COUNT(*) FROM cards
                    WHERE name = ? AND (is_multi_spec = 0 OR is_multi_spec IS NULL) AND user_id = ?
                    ''', (name, user_id))

                    if cursor.fetchone()[0] > 0:
                        raise ValueError(f"卡券名称已存在：{name}")

                # 处理api_config参数 - 如果是字典则转换为JSON字符串
                api_config_str = None
                if api_config is not None:
                    if isinstance(api_config, dict):
                        import json
                        api_config_str = json.dumps(api_config)
                    else:
                        api_config_str = str(api_config)

                cursor.execute('''
                INSERT INTO cards (name, type, api_config, text_content, data_content, image_url,
                                 description, enabled, delay_seconds, is_multi_spec,
                                 spec_name, spec_value, user_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (name, card_type, api_config_str, text_content, data_content, image_url,
                      description, enabled, delay_seconds, is_multi_spec,
                      spec_name, spec_value, user_id))
                self.conn.commit()
                card_id = cursor.lastrowid

                if is_multi_spec:
                    logger.info(f"创建多规格卡券成功: {name} - {spec_name}:{spec_value} (ID: {card_id})")
                else:
                    logger.info(f"创建卡券成功: {name} (ID: {card_id})")
                return card_id
            except Exception as e:
                logger.error(f"创建卡券失败: {e}")
                raise

    def get_all_cards(self, user_id: int = None):
        """获取所有卡券（支持用户隔离）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if user_id is not None:
                    cursor.execute('''
                    SELECT id, name, type, api_config, text_content, data_content, image_url,
                           description, enabled, delay_seconds, is_multi_spec,
                           spec_name, spec_value, created_at, updated_at
                    FROM cards
                    WHERE user_id = ?
                    ORDER BY created_at DESC
                    ''', (user_id,))
                else:
                    cursor.execute('''
                    SELECT id, name, type, api_config, text_content, data_content, image_url,
                           description, enabled, delay_seconds, is_multi_spec,
                           spec_name, spec_value, created_at, updated_at
                    FROM cards
                    ORDER BY created_at DESC
                    ''')

                cards = []
                for row in cursor.fetchall():
                    # 解析api_config JSON字符串
                    api_config = row[3]
                    if api_config:
                        try:
                            import json
                            api_config = json.loads(api_config)
                        except (json.JSONDecodeError, TypeError):
                            # 如果解析失败，保持原始字符串
                            pass

                    cards.append({
                        'id': row[0],
                        'name': row[1],
                        'type': row[2],
                        'api_config': api_config,
                        'text_content': row[4],
                        'data_content': row[5],
                        'image_url': row[6],
                        'description': row[7],
                        'enabled': bool(row[8]),
                        'delay_seconds': row[9] or 0,
                        'is_multi_spec': bool(row[10]) if row[10] is not None else False,
                        'spec_name': row[11],
                        'spec_value': row[12],
                        'created_at': row[13],
                        'updated_at': row[14]
                    })

                return cards
            except Exception as e:
                logger.error(f"获取卡券列表失败: {e}")
                return []

    def get_card_by_id(self, card_id: int, user_id: int = None):
        """根据ID获取卡券（支持用户隔离）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if user_id is not None:
                    cursor.execute('''
                    SELECT id, name, type, api_config, text_content, data_content, image_url,
                           description, enabled, delay_seconds, is_multi_spec,
                           spec_name, spec_value, created_at, updated_at
                    FROM cards WHERE id = ? AND user_id = ?
                    ''', (card_id, user_id))
                else:
                    cursor.execute('''
                    SELECT id, name, type, api_config, text_content, data_content, image_url,
                           description, enabled, delay_seconds, is_multi_spec,
                           spec_name, spec_value, created_at, updated_at
                    FROM cards WHERE id = ?
                    ''', (card_id,))

                row = cursor.fetchone()
                if row:
                    # 解析api_config JSON字符串
                    api_config = row[3]
                    if api_config:
                        try:
                            import json
                            api_config = json.loads(api_config)
                        except (json.JSONDecodeError, TypeError):
                            # 如果解析失败，保持原始字符串
                            pass

                    return {
                        'id': row[0],
                        'name': row[1],
                        'type': row[2],
                        'api_config': api_config,
                        'text_content': row[4],
                        'data_content': row[5],
                        'image_url': row[6],
                        'description': row[7],
                        'enabled': bool(row[8]),
                        'delay_seconds': row[9] or 0,
                        'is_multi_spec': bool(row[10]) if row[10] is not None else False,
                        'spec_name': row[11],
                        'spec_value': row[12],
                        'created_at': row[13],
                        'updated_at': row[14]
                    }
                return None
            except Exception as e:
                logger.error(f"获取卡券失败: {e}")
                return None

    def update_card(self, card_id: int, name: str = None, card_type: str = None,
                   api_config=None, text_content: str = None, data_content: str = None,
                   image_url: str = None, description: str = None, enabled: bool = None,
                   delay_seconds: int = None, is_multi_spec: bool = None, spec_name: str = None,
                   spec_value: str = None):
        """更新卡券"""
        with self.lock:
            try:
                # 处理api_config参数
                api_config_str = None
                if api_config is not None:
                    if isinstance(api_config, dict):
                        import json
                        api_config_str = json.dumps(api_config)
                    else:
                        api_config_str = str(api_config)

                cursor = self.conn.cursor()

                # 构建更新语句
                update_fields = []
                params = []

                if name is not None:
                    update_fields.append("name = ?")
                    params.append(name)
                if card_type is not None:
                    update_fields.append("type = ?")
                    params.append(card_type)
                if api_config_str is not None:
                    update_fields.append("api_config = ?")
                    params.append(api_config_str)
                if text_content is not None:
                    update_fields.append("text_content = ?")
                    params.append(text_content)
                if data_content is not None:
                    update_fields.append("data_content = ?")
                    params.append(data_content)
                if image_url is not None:
                    update_fields.append("image_url = ?")
                    params.append(image_url)
                if description is not None:
                    update_fields.append("description = ?")
                    params.append(description)
                if enabled is not None:
                    update_fields.append("enabled = ?")
                    params.append(enabled)
                if delay_seconds is not None:
                    update_fields.append("delay_seconds = ?")
                    params.append(delay_seconds)
                if is_multi_spec is not None:
                    update_fields.append("is_multi_spec = ?")
                    params.append(is_multi_spec)
                if spec_name is not None:
                    update_fields.append("spec_name = ?")
                    params.append(spec_name)
                if spec_value is not None:
                    update_fields.append("spec_value = ?")
                    params.append(spec_value)

                if not update_fields:
                    return True  # 没有需要更新的字段

                update_fields.append("updated_at = CURRENT_TIMESTAMP")
                params.append(card_id)

                sql = f"UPDATE cards SET {', '.join(update_fields)} WHERE id = ?"
                self._execute_sql(cursor, sql, params)

                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"更新卡券成功: ID {card_id}")
                    return True
                else:
                    return False  # 没有找到对应的记录

            except Exception as e:
                logger.error(f"更新卡券失败: {e}")
                self.conn.rollback()
                raise

    def update_card_image_url(self, card_id: int, new_image_url: str) -> bool:
        """更新卡券的图片URL"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 更新图片URL
                self._execute_sql(cursor,
                    "UPDATE cards SET image_url = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND type = 'image'",
                    (new_image_url, card_id))

                self.conn.commit()

                # 检查是否有行被更新
                if cursor.rowcount > 0:
                    logger.info(f"卡券图片URL更新成功: 卡券ID: {card_id}, 新URL: {new_image_url}")
                    return True
                else:
                    logger.warning(f"未找到匹配的图片卡券: 卡券ID: {card_id}")
                    return False

            except Exception as e:
                logger.error(f"更新卡券图片URL失败: {e}")
                self.conn.rollback()
                return False

    # ==================== 自动发货规则方法 ====================

    def create_delivery_rule(self, keyword: str, card_id: int, delivery_count: int = 1,
                           enabled: bool = True, description: str = None, user_id: int = None):
        """创建发货规则"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT INTO delivery_rules (keyword, card_id, delivery_count, enabled, description, user_id)
                VALUES (?, ?, ?, ?, ?, ?)
                ''', (keyword, card_id, delivery_count, enabled, description, user_id))
                self.conn.commit()
                rule_id = cursor.lastrowid
                logger.info(f"创建发货规则成功: {keyword} -> 卡券ID {card_id} (规则ID: {rule_id})")
                return rule_id
            except Exception as e:
                logger.error(f"创建发货规则失败: {e}")
                raise

    def get_all_delivery_rules(self, user_id: int = None):
        """获取所有发货规则"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if user_id is not None:
                    cursor.execute('''
                    SELECT dr.id, dr.keyword, dr.card_id, dr.delivery_count, dr.enabled,
                           dr.description, dr.delivery_times, dr.created_at, dr.updated_at,
                           c.name as card_name, c.type as card_type,
                           c.is_multi_spec, c.spec_name, c.spec_value
                    FROM delivery_rules dr
                    LEFT JOIN cards c ON dr.card_id = c.id
                    WHERE dr.user_id = ?
                    ORDER BY dr.created_at DESC
                    ''', (user_id,))
                else:
                    cursor.execute('''
                    SELECT dr.id, dr.keyword, dr.card_id, dr.delivery_count, dr.enabled,
                           dr.description, dr.delivery_times, dr.created_at, dr.updated_at,
                           c.name as card_name, c.type as card_type,
                           c.is_multi_spec, c.spec_name, c.spec_value
                    FROM delivery_rules dr
                    LEFT JOIN cards c ON dr.card_id = c.id
                    ORDER BY dr.created_at DESC
                    ''')

                rules = []
                for row in cursor.fetchall():
                    rules.append({
                        'id': row[0],
                        'keyword': row[1],
                        'card_id': row[2],
                        'delivery_count': row[3],
                        'enabled': bool(row[4]),
                        'description': row[5],
                        'delivery_times': row[6],
                        'created_at': row[7],
                        'updated_at': row[8],
                        'card_name': row[9],
                        'card_type': row[10],
                        'is_multi_spec': bool(row[11]) if row[11] is not None else False,
                        'spec_name': row[12],
                        'spec_value': row[13]
                    })

                return rules
            except Exception as e:
                logger.error(f"获取发货规则列表失败: {e}")
                return []

    def get_delivery_rules_by_keyword(self, keyword: str, user_id: int = None):
        """根据关键字获取匹配的发货规则"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                
                query_params = []
                user_condition = ""
                if user_id is not None:
                    user_condition = " AND dr.user_id = ? "
                    query_params.append(user_id)
                
                query_params.extend([keyword, keyword, keyword])
                
                # 使用更灵活的匹配方式：既支持商品内容包含关键字，也支持关键字包含在商品内容中
                sql = f'''
                SELECT dr.id, dr.keyword, dr.card_id, dr.delivery_count, dr.enabled,
                       dr.description, dr.delivery_times,
                       c.name as card_name, c.type as card_type, c.api_config,
                       c.text_content, c.data_content, c.image_url, c.enabled as card_enabled, c.description as card_description,
                       c.delay_seconds as card_delay_seconds,
                       c.is_multi_spec, c.spec_name, c.spec_value
                FROM delivery_rules dr
                LEFT JOIN cards c ON dr.card_id = c.id
                WHERE dr.enabled = 1 AND c.enabled = 1 {user_condition}
                AND (? LIKE '%' || dr.keyword || '%' OR dr.keyword LIKE '%' || ? || '%')
                ORDER BY
                    CASE
                        WHEN ? LIKE '%' || dr.keyword || '%' THEN LENGTH(dr.keyword)
                        ELSE LENGTH(dr.keyword) / 2
                    END DESC,
                    dr.id ASC
                '''
                cursor.execute(sql, tuple(query_params))

                rules = []
                for row in cursor.fetchall():
                    # 解析api_config JSON字符串
                    api_config = row[9]
                    if api_config:
                        try:
                            import json
                            api_config = json.loads(api_config)
                        except (json.JSONDecodeError, TypeError):
                            # 如果解析失败，保持原始字符串
                            pass

                    rules.append({
                        'id': row[0],
                        'keyword': row[1],
                        'card_id': row[2],
                        'delivery_count': row[3],
                        'enabled': bool(row[4]),
                        'description': row[5],
                        'delivery_times': row[6],
                        'card_name': row[7],
                        'card_type': row[8],
                        'api_config': api_config,  # 修复字段名
                        'text_content': row[10],
                        'data_content': row[11],
                        'image_url': row[12],
                        'card_enabled': bool(row[13]),
                        'card_description': row[14],  # 卡券备注信息
                        'card_delay_seconds': row[15] or 0,  # 延时秒数
                        'is_multi_spec': bool(row[16]) if row[16] is not None else False,
                        'spec_name': row[17],
                        'spec_value': row[18]
                    })

                return rules
            except Exception as e:
                logger.error(f"根据关键字获取发货规则失败: {e}")
                return []

    def get_delivery_rule_by_id(self, rule_id: int, user_id: int = None):
        """根据ID获取发货规则（支持用户隔离）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if user_id is not None:
                    self._execute_sql(cursor, '''
                    SELECT dr.id, dr.keyword, dr.card_id, dr.delivery_count, dr.enabled,
                           dr.description, dr.delivery_times, dr.created_at, dr.updated_at,
                           c.name as card_name, c.type as card_type
                    FROM delivery_rules dr
                    LEFT JOIN cards c ON dr.card_id = c.id
                    WHERE dr.id = ? AND dr.user_id = ?
                    ''', (rule_id, user_id))
                else:
                    self._execute_sql(cursor, '''
                    SELECT dr.id, dr.keyword, dr.card_id, dr.delivery_count, dr.enabled,
                           dr.description, dr.delivery_times, dr.created_at, dr.updated_at,
                           c.name as card_name, c.type as card_type
                    FROM delivery_rules dr
                    LEFT JOIN cards c ON dr.card_id = c.id
                    WHERE dr.id = ?
                    ''', (rule_id,))

                row = cursor.fetchone()
                if row:
                    return {
                        'id': row[0],
                        'keyword': row[1],
                        'card_id': row[2],
                        'delivery_count': row[3],
                        'enabled': bool(row[4]),
                        'description': row[5],
                        'delivery_times': row[6],
                        'created_at': row[7],
                        'updated_at': row[8],
                        'card_name': row[9],
                        'card_type': row[10]
                    }
                return None
            except Exception as e:
                logger.error(f"获取发货规则失败: {e}")
                return None

    def update_delivery_rule(self, rule_id: int, keyword: str = None, card_id: int = None,
                           delivery_count: int = None, enabled: bool = None,
                           description: str = None, user_id: int = None):
        """更新发货规则（支持用户隔离）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 构建更新语句
                update_fields = []
                params = []

                if keyword is not None:
                    update_fields.append("keyword = ?")
                    params.append(keyword)
                if card_id is not None:
                    update_fields.append("card_id = ?")
                    params.append(card_id)
                if delivery_count is not None:
                    update_fields.append("delivery_count = ?")
                    params.append(delivery_count)
                if enabled is not None:
                    update_fields.append("enabled = ?")
                    params.append(enabled)
                if description is not None:
                    update_fields.append("description = ?")
                    params.append(description)

                if not update_fields:
                    return True  # 没有需要更新的字段

                update_fields.append("updated_at = CURRENT_TIMESTAMP")
                params.append(rule_id)

                if user_id is not None:
                    params.append(user_id)
                    sql = f"UPDATE delivery_rules SET {', '.join(update_fields)} WHERE id = ? AND user_id = ?"
                else:
                    sql = f"UPDATE delivery_rules SET {', '.join(update_fields)} WHERE id = ?"

                self._execute_sql(cursor, sql, params)

                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"更新发货规则成功: ID {rule_id}")
                    return True
                else:
                    return False  # 没有找到对应的记录

            except Exception as e:
                logger.error(f"更新发货规则失败: {e}")
                self.conn.rollback()
                raise

    def increment_delivery_times(self, rule_id: int):
        """增加发货次数"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                UPDATE delivery_rules
                SET delivery_times = delivery_times + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                ''', (rule_id,))
                self.conn.commit()
                logger.debug(f"发货规则 {rule_id} 发货次数已增加")
            except Exception as e:
                logger.error(f"更新发货次数失败: {e}")

    def get_delivery_rules_by_keyword_and_spec(self, keyword: str, spec_name: str = None, spec_value: str = None, user_id: int = None):
        """根据关键字和规格信息获取匹配的发货规则（支持多规格）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                user_condition = ""
                params_prefix = []
                if user_id is not None:
                    user_condition = " AND dr.user_id = ? "
                    params_prefix.append(user_id)

                # 优先匹配：卡券名称+规格名称+规格值
                if spec_name and spec_value:
                    sql_spec = f'''
                    SELECT dr.id, dr.keyword, dr.card_id, dr.delivery_count, dr.enabled,
                           dr.description, dr.delivery_times,
                           c.name as card_name, c.type as card_type, c.api_config,
                           c.text_content, c.data_content, c.enabled as card_enabled,
                           c.description as card_description, c.delay_seconds as card_delay_seconds,
                           c.is_multi_spec, c.spec_name, c.spec_value
                    FROM delivery_rules dr
                    LEFT JOIN cards c ON dr.card_id = c.id
                    WHERE dr.enabled = 1 AND c.enabled = 1 {user_condition}
                    AND (? LIKE '%' || dr.keyword || '%' OR dr.keyword LIKE '%' || ? || '%')
                    AND c.is_multi_spec = 1 AND c.spec_name = ? AND c.spec_value = ?
                    ORDER BY
                        CASE
                            WHEN ? LIKE '%' || dr.keyword || '%' THEN LENGTH(dr.keyword)
                            ELSE LENGTH(dr.keyword) / 2
                        END DESC,
                        dr.delivery_times ASC
                    '''
                    cursor.execute(sql_spec, tuple(params_prefix + [keyword, keyword, spec_name, spec_value, keyword]))

                    rules = []
                    for row in cursor.fetchall():
                        # 解析api_config JSON字符串
                        api_config = row[9]
                        if api_config:
                            try:
                                import json
                                api_config = json.loads(api_config)
                            except (json.JSONDecodeError, TypeError):
                                # 如果解析失败，保持原始字符串
                                pass

                        rules.append({
                            'id': row[0],
                            'keyword': row[1],
                            'card_id': row[2],
                            'delivery_count': row[3],
                            'enabled': bool(row[4]),
                            'description': row[5],
                            'delivery_times': row[6] or 0,
                            'card_name': row[7],
                            'card_type': row[8],
                            'api_config': api_config,
                            'text_content': row[10],
                            'data_content': row[11],
                            'card_enabled': bool(row[12]),
                            'card_description': row[13],
                            'card_delay_seconds': row[14] or 0,
                            'is_multi_spec': bool(row[15]),
                            'spec_name': row[16],
                            'spec_value': row[17]
                        })

                    if rules:
                        logger.info(f"找到多规格匹配规则: {keyword} - {spec_name}:{spec_value}")
                        return rules

                # 兜底匹配：仅卡券名称
                sql_fallback = f'''
                SELECT dr.id, dr.keyword, dr.card_id, dr.delivery_count, dr.enabled,
                       dr.description, dr.delivery_times,
                       c.name as card_name, c.type as card_type, c.api_config,
                       c.text_content, c.data_content, c.enabled as card_enabled,
                       c.description as card_description, c.delay_seconds as card_delay_seconds,
                       c.is_multi_spec, c.spec_name, c.spec_value
                FROM delivery_rules dr
                LEFT JOIN cards c ON dr.card_id = c.id
                WHERE dr.enabled = 1 AND c.enabled = 1 {user_condition}
                AND (? LIKE '%' || dr.keyword || '%' OR dr.keyword LIKE '%' || ? || '%')
                AND (c.is_multi_spec = 0 OR c.is_multi_spec IS NULL)
                ORDER BY
                    CASE
                        WHEN ? LIKE '%' || dr.keyword || '%' THEN LENGTH(dr.keyword)
                        ELSE LENGTH(dr.keyword) / 2
                    END DESC,
                    dr.delivery_times ASC
                '''
                cursor.execute(sql_fallback, tuple(params_prefix + [keyword, keyword, keyword]))

                rules = []
                for row in cursor.fetchall():
                    # 解析api_config JSON字符串
                    api_config = row[9]
                    if api_config:
                        try:
                            import json
                            api_config = json.loads(api_config)
                        except (json.JSONDecodeError, TypeError):
                            # 如果解析失败，保持原始字符串
                            pass

                    rules.append({
                        'id': row[0],
                        'keyword': row[1],
                        'card_id': row[2],
                        'delivery_count': row[3],
                        'enabled': bool(row[4]),
                        'description': row[5],
                        'delivery_times': row[6] or 0,
                        'card_name': row[7],
                        'card_type': row[8],
                        'api_config': api_config,
                        'text_content': row[10],
                        'data_content': row[11],
                        'card_enabled': bool(row[12]),
                        'card_description': row[13],
                        'card_delay_seconds': row[14] or 0,
                        'is_multi_spec': bool(row[15]) if row[15] is not None else False,
                        'spec_name': row[16],
                        'spec_value': row[17]
                    })

                if rules:
                    logger.info(f"找到兜底匹配规则: {keyword}")
                else:
                    logger.info(f"未找到匹配规则: {keyword}")

                return rules

            except Exception as e:
                logger.error(f"获取发货规则失败: {e}")
                return []

    def delete_card(self, card_id: int):
        """删除卡券"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, "DELETE FROM cards WHERE id = ?", (card_id,))

                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"删除卡券成功: ID {card_id}")
                    return True
                else:
                    return False  # 没有找到对应的记录

            except Exception as e:
                logger.error(f"删除卡券失败: {e}")
                self.conn.rollback()
                raise

    def delete_delivery_rule(self, rule_id: int, user_id: int = None):
        """删除发货规则（支持用户隔离）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if user_id is not None:
                    self._execute_sql(cursor, "DELETE FROM delivery_rules WHERE id = ? AND user_id = ?", (rule_id, user_id))
                else:
                    self._execute_sql(cursor, "DELETE FROM delivery_rules WHERE id = ?", (rule_id,))

                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"删除发货规则成功: ID {rule_id} (用户ID: {user_id})")
                    return True
                else:
                    return False  # 没有找到对应的记录

            except Exception as e:
                logger.error(f"删除发货规则失败: {e}")
                self.conn.rollback()
                raise

    def consume_batch_data(self, card_id: int):
        """消费批量数据的第一条记录（线程安全）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 获取卡券的批量数据
                self._execute_sql(cursor, "SELECT data_content FROM cards WHERE id = ? AND type = 'data'", (card_id,))
                result = cursor.fetchone()

                if not result or not result[0]:
                    logger.warning(f"卡券 {card_id} 没有批量数据")
                    return None

                data_content = result[0]
                lines = [line.strip() for line in data_content.split('\n') if line.strip()]

                if not lines:
                    logger.warning(f"卡券 {card_id} 批量数据为空")
                    return None

                # 获取第一条数据
                first_line = lines[0]

                # 移除第一条数据，更新数据库
                remaining_lines = lines[1:]
                new_data_content = '\n'.join(remaining_lines)

                cursor.execute('''
                UPDATE cards
                SET data_content = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                ''', (new_data_content, card_id))

                self.conn.commit()

                logger.info(f"消费批量数据成功: 卡券ID={card_id}, 剩余={len(remaining_lines)}条")
                return first_line

            except Exception as e:
                logger.error(f"消费批量数据失败: {e}")
                self.conn.rollback()
                return None

    # ==================== 商品信息管理 ====================

    def save_item_basic_info(self, cookie_id: str, item_id: str, item_title: str = None,
                            item_description: str = None, item_category: str = None,
                            item_price: str = None, item_detail: str = None) -> bool:
        """保存或更新商品基本信息，使用原子操作避免并发问题

        Args:
            cookie_id: Cookie ID
            item_id: 商品ID
            item_title: 商品标题
            item_description: 商品描述
            item_category: 商品分类
            item_price: 商品价格
            item_detail: 商品详情JSON

        Returns:
            bool: 操作是否成功
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()

                # 使用 INSERT OR IGNORE + UPDATE 的原子操作模式
                # 首先尝试插入，如果已存在则忽略
                cursor.execute('''
                INSERT OR IGNORE INTO item_info (cookie_id, item_id, item_title, item_description,
                                               item_category, item_price, item_detail, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ''', (cookie_id, item_id, item_title or '', item_description or '',
                      item_category or '', item_price or '', item_detail or ''))

                # 如果是新插入的记录，直接返回成功
                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"新增商品基本信息: {item_id} - {item_title}")
                    return True

                # 记录已存在，使用原子UPDATE操作，只更新非空字段且不覆盖现有非空值
                update_parts = []
                params = []

                # 使用 CASE WHEN 语句进行条件更新，避免覆盖现有数据
                if item_title:
                    update_parts.append("item_title = CASE WHEN (item_title IS NULL OR item_title = '') THEN ? ELSE item_title END")
                    params.append(item_title)

                if item_description:
                    update_parts.append("item_description = CASE WHEN (item_description IS NULL OR item_description = '') THEN ? ELSE item_description END")
                    params.append(item_description)

                if item_category:
                    update_parts.append("item_category = CASE WHEN (item_category IS NULL OR item_category = '') THEN ? ELSE item_category END")
                    params.append(item_category)

                if item_price:
                    update_parts.append("item_price = CASE WHEN (item_price IS NULL OR item_price = '') THEN ? ELSE item_price END")
                    params.append(item_price)

                # 对于item_detail，只有在现有值为空时才更新
                if item_detail:
                    update_parts.append("item_detail = CASE WHEN (item_detail IS NULL OR item_detail = '' OR TRIM(item_detail) = '') THEN ? ELSE item_detail END")
                    params.append(item_detail)

                if update_parts:
                    update_parts.append("updated_at = CURRENT_TIMESTAMP")
                    params.extend([cookie_id, item_id])

                    sql = f"UPDATE item_info SET {', '.join(update_parts)} WHERE cookie_id = ? AND item_id = ?"
                    self._execute_sql(cursor, sql, params)

                    if cursor.rowcount > 0:
                        logger.info(f"更新商品基本信息: {item_id} - {item_title}")
                    else:
                        logger.debug(f"商品信息无需更新: {item_id}")

                self.conn.commit()
                return True

        except Exception as e:
            logger.error(f"保存商品基本信息失败: {e}")
            self.conn.rollback()
            return False

    def save_item_info(self, cookie_id: str, item_id: str, item_data = None) -> bool:
        """保存或更新商品信息

        Args:
            cookie_id: Cookie ID
            item_id: 商品ID
            item_data: 商品详情数据，可以是字符串或字典，也可以为None

        Returns:
            bool: 操作是否成功
        """
        try:
            # 验证：如果只有商品ID，没有商品详情数据，则不插入数据库
            if not item_data:
                logger.debug(f"跳过保存商品信息：缺少商品详情数据 - {item_id}")
                return False

            # 如果是字典类型，检查是否有标题信息
            if isinstance(item_data, dict):
                title = item_data.get('title', '').strip()
                if not title:
                    logger.debug(f"跳过保存商品信息：缺少商品标题 - {item_id}")
                    return False

            # 如果是字符串类型，检查是否为空
            if isinstance(item_data, str) and not item_data.strip():
                logger.debug(f"跳过保存商品信息：商品详情为空 - {item_id}")
                return False

            with self.lock:
                cursor = self.conn.cursor()

                # 检查商品是否已存在
                cursor.execute('''
                SELECT id, item_detail FROM item_info
                WHERE cookie_id = ? AND item_id = ?
                ''', (cookie_id, item_id))

                existing = cursor.fetchone()

                if existing:
                    # 如果传入的商品详情有值，则用最新数据覆盖
                    if item_data is not None and item_data:
                        # 处理字符串类型的详情数据
                        if isinstance(item_data, str):
                            # 防御：仅在现有 item_detail 为空时才写入，避免覆盖已抓取的详情或造成重复追加
                            cursor.execute('''
                            UPDATE item_info SET
                                item_detail = CASE WHEN (item_detail IS NULL OR item_detail = '' OR TRIM(item_detail) = '') THEN ? ELSE item_detail END,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE cookie_id = ? AND item_id = ?
                            ''', (item_data, cookie_id, item_id))
                        else:
                            # 处理字典类型的详情数据（向后兼容）
                            cursor.execute('''
                            UPDATE item_info SET
                                item_title = ?, item_description = ?, item_category = ?,
                                item_price = ?, item_detail = ?, updated_at = CURRENT_TIMESTAMP
                            WHERE cookie_id = ? AND item_id = ?
                            ''', (
                                item_data.get('title', ''),
                                item_data.get('description', ''),
                                item_data.get('category', ''),
                                item_data.get('price', ''),
                                json.dumps(item_data, ensure_ascii=False),
                                cookie_id, item_id
                            ))
                        logger.info(f"更新商品信息（覆盖）: {item_id}")
                    else:
                        # 如果商品详情没有数据，则不更新，只记录存在
                        logger.debug(f"商品信息已存在，无新数据，跳过更新: {item_id}")
                        return True
                else:
                    # 新增商品信息
                    if isinstance(item_data, str):
                        # 直接保存字符串详情
                        cursor.execute('''
                        INSERT INTO item_info (cookie_id, item_id, item_detail)
                        VALUES (?, ?, ?)
                        ''', (cookie_id, item_id, item_data))
                    else:
                        # 处理字典类型的详情数据（向后兼容）
                        cursor.execute('''
                        INSERT INTO item_info (cookie_id, item_id, item_title, item_description,
                                             item_category, item_price, item_detail)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ''', (
                            cookie_id, item_id,
                            item_data.get('title', '') if item_data else '',
                            item_data.get('description', '') if item_data else '',
                            item_data.get('category', '') if item_data else '',
                            item_data.get('price', '') if item_data else '',
                            json.dumps(item_data, ensure_ascii=False) if item_data else ''
                        ))
                    logger.info(f"新增商品信息: {item_id}")

                self.conn.commit()
                return True

        except Exception as e:
            logger.error(f"保存商品信息失败: {e}")
            self.conn.rollback()
            return False

    def get_item_info(self, cookie_id: str, item_id: str) -> Optional[Dict]:
        """获取商品信息

        Args:
            cookie_id: Cookie ID
            item_id: 商品ID

        Returns:
            Dict: 商品信息，如果不存在返回None
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT * FROM item_info
                WHERE cookie_id = ? AND item_id = ?
                ''', (cookie_id, item_id))

                row = cursor.fetchone()
                if row:
                    columns = [description[0] for description in cursor.description]
                    item_info = dict(zip(columns, row))

                    # 解析item_detail JSON
                    if item_info.get('item_detail'):
                        try:
                            item_info['item_detail_parsed'] = json.loads(item_info['item_detail'])
                        except:
                            item_info['item_detail_parsed'] = {}
                    # 日志脱敏：只输出标题和字段数量，避免完整商品详情/知识库刷屏与泄露
                    logger.debug(
                        f"读取商品信息: item_id={item_id} title={str(item_info.get('item_title') or '')[:30]} "
                        f"字段数={len(item_info)}"
                    )
                    return item_info
                return None

        except Exception as e:
            logger.error(f"获取商品信息失败: {e}")
            return None

    def update_item_multi_spec_status(self, cookie_id: str, item_id: str, is_multi_spec: bool) -> bool:
        """更新商品的多规格状态"""
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                UPDATE item_info
                SET is_multi_spec = ?, updated_at = CURRENT_TIMESTAMP
                WHERE cookie_id = ? AND item_id = ?
                ''', (is_multi_spec, cookie_id, item_id))

                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"更新商品多规格状态成功: {item_id} -> {is_multi_spec}")
                    return True
                else:
                    logger.warning(f"商品不存在，无法更新多规格状态: {item_id}")
                    return False

        except Exception as e:
            logger.error(f"更新商品多规格状态失败: {e}")
            self.conn.rollback()
            return False

    def get_item_multi_spec_status(self, cookie_id: str, item_id: str) -> bool:
        """获取商品的多规格状态"""
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT is_multi_spec FROM item_info
                WHERE cookie_id = ? AND item_id = ?
                ''', (cookie_id, item_id))

                row = cursor.fetchone()
                if row:
                    return bool(row[0]) if row[0] is not None else False
                return False

        except Exception as e:
            logger.error(f"获取商品多规格状态失败: {e}")
            return False

    def update_item_multi_quantity_delivery_status(self, cookie_id: str, item_id: str, multi_quantity_delivery: bool) -> bool:
        """更新商品的多数量发货状态"""
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                UPDATE item_info
                SET multi_quantity_delivery = ?, updated_at = CURRENT_TIMESTAMP
                WHERE cookie_id = ? AND item_id = ?
                ''', (multi_quantity_delivery, cookie_id, item_id))

                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"更新商品多数量发货状态成功: {item_id} -> {multi_quantity_delivery}")
                    return True
                else:
                    logger.warning(f"未找到要更新的商品: {item_id}")
                    return False

        except Exception as e:
            logger.error(f"更新商品多数量发货状态失败: {e}")
            self.conn.rollback()
            return False

    def get_item_multi_quantity_delivery_status(self, cookie_id: str, item_id: str) -> bool:
        """获取商品的多数量发货状态"""
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT multi_quantity_delivery FROM item_info
                WHERE cookie_id = ? AND item_id = ?
                ''', (cookie_id, item_id))

                row = cursor.fetchone()
                if row:
                    return bool(row[0]) if row[0] is not None else False
                return False

        except Exception as e:
            logger.error(f"获取商品多数量发货状态失败: {e}")
            return False

    def get_items_by_cookie(self, cookie_id: str) -> List[Dict]:
        """获取指定Cookie的所有商品信息

        Args:
            cookie_id: Cookie ID

        Returns:
            List[Dict]: 商品信息列表
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT * FROM item_info
                WHERE cookie_id = ?
                ORDER BY updated_at DESC
                ''', (cookie_id,))

                columns = [description[0] for description in cursor.description]
                items = []

                for row in cursor.fetchall():
                    item_info = dict(zip(columns, row))

                    # 解析item_detail JSON
                    if item_info.get('item_detail'):
                        try:
                            item_info['item_detail_parsed'] = json.loads(item_info['item_detail'])
                        except:
                            item_info['item_detail_parsed'] = {}

                    items.append(item_info)

                return items

        except Exception as e:
            logger.error(f"获取Cookie商品信息失败: {e}")
            return []

    def get_all_items(self) -> List[Dict]:
        """获取所有商品信息

        Returns:
            List[Dict]: 所有商品信息列表
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT * FROM item_info
                ORDER BY updated_at DESC
                ''')

                columns = [description[0] for description in cursor.description]
                items = []

                for row in cursor.fetchall():
                    item_info = dict(zip(columns, row))

                    # 解析item_detail JSON
                    if item_info.get('item_detail'):
                        try:
                            item_info['item_detail_parsed'] = json.loads(item_info['item_detail'])
                        except:
                            item_info['item_detail_parsed'] = {}

                    items.append(item_info)

                return items

        except Exception as e:
            logger.error(f"获取所有商品信息失败: {e}")
            return []

    def update_item_detail(self, cookie_id: str, item_id: str, item_detail: str) -> bool:
        """更新商品详情（不覆盖商品标题等基本信息）

        Args:
            cookie_id: Cookie ID
            item_id: 商品ID
            item_detail: 商品详情JSON字符串

        Returns:
            bool: 操作是否成功
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                # 只更新item_detail字段，不影响其他字段
                cursor.execute('''
                UPDATE item_info SET
                    item_detail = ?, updated_at = CURRENT_TIMESTAMP
                WHERE cookie_id = ? AND item_id = ?
                ''', (item_detail, cookie_id, item_id))

                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"更新商品详情成功: {item_id}")
                    return True
                else:
                    logger.warning(f"未找到要更新的商品: {item_id}")
                    return False

        except Exception as e:
            logger.error(f"更新商品详情失败: {e}")
            self.conn.rollback()
            return False

    def update_item_title_only(self, cookie_id: str, item_id: str, item_title: str) -> bool:
        """仅更新商品标题（并发安全）

        Args:
            cookie_id: Cookie ID
            item_id: 商品ID
            item_title: 商品标题

        Returns:
            bool: 操作是否成功
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                # 使用 INSERT OR REPLACE 确保记录存在，但只更新标题字段
                cursor.execute('''
                INSERT INTO item_info (cookie_id, item_id, item_title, item_description,
                                     item_category, item_price, item_detail, created_at, updated_at)
                VALUES (?, ?, ?,
                       COALESCE((SELECT item_description FROM item_info WHERE cookie_id = ? AND item_id = ?), ''),
                       COALESCE((SELECT item_category FROM item_info WHERE cookie_id = ? AND item_id = ?), ''),
                       COALESCE((SELECT item_price FROM item_info WHERE cookie_id = ? AND item_id = ?), ''),
                       COALESCE((SELECT item_detail FROM item_info WHERE cookie_id = ? AND item_id = ?), ''),
                       COALESCE((SELECT created_at FROM item_info WHERE cookie_id = ? AND item_id = ?), CURRENT_TIMESTAMP),
                       CURRENT_TIMESTAMP)
                ON CONFLICT(cookie_id, item_id) DO UPDATE SET
                    item_title = excluded.item_title,
                    updated_at = CURRENT_TIMESTAMP
                ''', (cookie_id, item_id, item_title,
                      cookie_id, item_id, cookie_id, item_id, cookie_id, item_id,
                      cookie_id, item_id, cookie_id, item_id))

                self.conn.commit()
                logger.info(f"更新商品标题成功: {item_id} - {item_title}")
                return True

        except Exception as e:
            logger.error(f"更新商品标题失败: {e}")
            self.conn.rollback()
            return False

    def batch_save_item_basic_info(self, items_data: list) -> int:
        """批量保存商品基本信息（并发安全）

        Args:
            items_data: 商品数据列表，每个元素包含 cookie_id, item_id, item_title 等字段

        Returns:
            int: 成功保存的商品数量
        """
        if not items_data:
            return 0

        success_count = 0
        try:
            with self.lock:
                cursor = self.conn.cursor()

                # 使用事务批量处理
                cursor.execute('BEGIN TRANSACTION')

                for item_data in items_data:
                    try:
                        cookie_id = item_data.get('cookie_id')
                        item_id = item_data.get('item_id')
                        item_title = item_data.get('item_title', '')
                        item_description = item_data.get('item_description', '')
                        item_category = item_data.get('item_category', '')
                        item_price = item_data.get('item_price', '')
                        item_detail = item_data.get('item_detail', '')

                        if not cookie_id or not item_id:
                            continue

                        # 验证：如果没有商品标题，则跳过保存
                        if not item_title or not item_title.strip():
                            logger.debug(f"跳过批量保存商品信息：缺少商品标题 - {item_id}")
                            continue

                        # 使用 INSERT OR IGNORE + UPDATE 模式
                        cursor.execute('''
                        INSERT OR IGNORE INTO item_info (cookie_id, item_id, item_title, item_description,
                                                       item_category, item_price, item_detail, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                        ''', (cookie_id, item_id, item_title, item_description,
                              item_category, item_price, item_detail))

                        if cursor.rowcount == 0:
                            # 记录已存在，进行条件更新
                            update_sql = '''
                            UPDATE item_info SET
                                item_title = CASE WHEN (item_title IS NULL OR item_title = '') AND ? != '' THEN ? ELSE item_title END,
                                item_description = CASE WHEN (item_description IS NULL OR item_description = '') AND ? != '' THEN ? ELSE item_description END,
                                item_category = CASE WHEN (item_category IS NULL OR item_category = '') AND ? != '' THEN ? ELSE item_category END,
                                item_price = CASE WHEN (item_price IS NULL OR item_price = '') AND ? != '' THEN ? ELSE item_price END,
                                item_detail = CASE WHEN (item_detail IS NULL OR item_detail = '' OR TRIM(item_detail) = '') AND ? != '' THEN ? ELSE item_detail END,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE cookie_id = ? AND item_id = ?
                            '''
                            self._execute_sql(cursor, update_sql, (
                                item_title, item_title,
                                item_description, item_description,
                                item_category, item_category,
                                item_price, item_price,
                                item_detail, item_detail,
                                cookie_id, item_id
                            ))

                        success_count += 1

                    except Exception as item_e:
                        logger.warning(f"批量保存单个商品失败 {item_data.get('item_id', 'unknown')}: {item_e}")
                        continue

                cursor.execute('COMMIT')
                logger.info(f"批量保存商品信息完成: {success_count}/{len(items_data)} 个商品")
                return success_count

        except Exception as e:
            logger.error(f"批量保存商品信息失败: {e}")
            try:
                cursor.execute('ROLLBACK')
            except:
                pass
            return success_count

    def delete_item_info(self, cookie_id: str, item_id: str) -> bool:
        """删除商品信息

        Args:
            cookie_id: Cookie ID
            item_id: 商品ID

        Returns:
            bool: 操作是否成功
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('DELETE FROM item_info WHERE cookie_id = ? AND item_id = ?',
                             (cookie_id, item_id))

                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"删除商品信息成功: {cookie_id} - {item_id}")
                    return True
                else:
                    logger.warning(f"未找到要删除的商品信息: {cookie_id} - {item_id}")
                    return False

        except Exception as e:
            logger.error(f"删除商品信息失败: {e}")
            self.conn.rollback()
            return False

    def batch_delete_item_info(self, items_to_delete: list) -> int:
        """批量删除商品信息

        Args:
            items_to_delete: 要删除的商品列表，每个元素包含 cookie_id 和 item_id

        Returns:
            int: 成功删除的商品数量
        """
        if not items_to_delete:
            return 0

        success_count = 0
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('BEGIN TRANSACTION')

                for item_data in items_to_delete:
                    try:
                        cookie_id = item_data.get('cookie_id')
                        item_id = item_data.get('item_id')

                        if not cookie_id or not item_id:
                            continue

                        cursor.execute('DELETE FROM item_info WHERE cookie_id = ? AND item_id = ?',
                                     (cookie_id, item_id))

                        if cursor.rowcount > 0:
                            success_count += 1
                            logger.debug(f"删除商品信息: {cookie_id} - {item_id}")

                    except Exception as item_e:
                        logger.warning(f"删除单个商品失败 {item_data.get('item_id', 'unknown')}: {item_e}")
                        continue

                cursor.execute('COMMIT')
                logger.info(f"批量删除商品信息完成: {success_count}/{len(items_to_delete)} 个商品")
                return success_count

        except Exception as e:
            logger.error(f"批量删除商品信息失败: {e}")
            try:
                cursor.execute('ROLLBACK')
            except:
                pass
            return success_count

    # ==================== 用户设置管理方法 ====================

    def get_user_settings(self, user_id: int):
        """获取用户的所有设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT key, value, description, updated_at
                FROM user_settings
                WHERE user_id = ?
                ORDER BY key
                ''', (user_id,))

                settings = {}
                for row in cursor.fetchall():
                    settings[row[0]] = {
                        'value': row[1],
                        'description': row[2],
                        'updated_at': row[3]
                    }

                return settings
            except Exception as e:
                logger.error(f"获取用户设置失败: {e}")
                return {}

    def get_user_setting(self, user_id: int, key: str):
        """获取用户的特定设置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT value, description, updated_at
                FROM user_settings
                WHERE user_id = ? AND key = ?
                ''', (user_id, key))

                row = cursor.fetchone()
                if row:
                    return {
                        'key': key,
                        'value': row[0],
                        'description': row[1],
                        'updated_at': row[2]
                    }
                return None
            except Exception as e:
                logger.error(f"获取用户设置失败: {e}")
                return None

    def set_user_setting(self, user_id: int, key: str, value: str, description: str = None):
        """设置用户配置"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                INSERT OR REPLACE INTO user_settings (user_id, key, value, description, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ''', (user_id, key, value, description))

                self.conn.commit()
                logger.info(f"用户设置更新成功: user_id={user_id}, key={key}")
                return True
            except Exception as e:
                logger.error(f"设置用户配置失败: {e}")
                self.conn.rollback()
                return False

    # ==================== 管理员专用方法 ====================

    def get_all_users(self):
        """获取所有用户信息（管理员专用）"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT id, username, email, created_at, updated_at
                FROM users
                ORDER BY created_at DESC
                ''')

                users = []
                for row in cursor.fetchall():
                    users.append({
                        'id': row[0],
                        'username': row[1],
                        'email': row[2],
                        'created_at': row[3],
                        'updated_at': row[4]
                    })

                return users
            except Exception as e:
                logger.error(f"获取所有用户失败: {e}")
                return []

    def get_user_by_id(self, user_id: int):
        """根据ID获取用户信息"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT id, username, email, created_at, updated_at
                FROM users
                WHERE id = ?
                ''', (user_id,))

                row = cursor.fetchone()
                if row:
                    return {
                        'id': row[0],
                        'username': row[1],
                        'email': row[2],
                        'created_at': row[3],
                        'updated_at': row[4]
                    }
                return None
            except Exception as e:
                logger.error(f"获取用户信息失败: {e}")
                return None

    def delete_user_and_data(self, user_id: int):
        """删除用户及其所有相关数据"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 开始事务
                cursor.execute('BEGIN TRANSACTION')

                # 删除用户相关的所有数据
                # 1. 删除用户设置
                cursor.execute('DELETE FROM user_settings WHERE user_id = ?', (user_id,))

                # 2. 删除用户的卡券
                cursor.execute('DELETE FROM cards WHERE user_id = ?', (user_id,))

                # 3. 删除用户的发货规则
                cursor.execute('DELETE FROM delivery_rules WHERE user_id = ?', (user_id,))

                # 4. 删除用户的通知渠道
                cursor.execute('DELETE FROM notification_channels WHERE user_id = ?', (user_id,))

                # 5. 删除用户的Cookie
                cursor.execute('DELETE FROM cookies WHERE user_id = ?', (user_id,))

                # 6. 删除用户的关键字
                cursor.execute('DELETE FROM keywords WHERE cookie_id IN (SELECT id FROM cookies WHERE user_id = ?)', (user_id,))

                # 7. 删除用户的默认回复
                cursor.execute('DELETE FROM default_replies WHERE cookie_id IN (SELECT id FROM cookies WHERE user_id = ?)', (user_id,))

                # 8. 删除用户的AI回复设置
                cursor.execute('DELETE FROM ai_reply_settings WHERE cookie_id IN (SELECT id FROM cookies WHERE user_id = ?)', (user_id,))

                # 9. 删除用户的消息通知
                cursor.execute('DELETE FROM message_notifications WHERE cookie_id IN (SELECT id FROM cookies WHERE user_id = ?)', (user_id,))

                # 10. 最后删除用户本身
                cursor.execute('DELETE FROM users WHERE id = ?', (user_id,))

                # 提交事务
                cursor.execute('COMMIT')

                logger.info(f"用户及相关数据删除成功: user_id={user_id}")
                return True

            except Exception as e:
                # 回滚事务
                cursor.execute('ROLLBACK')
                logger.error(f"删除用户及相关数据失败: {e}")
                return False

    def get_table_data(self, table_name: str):
        """获取指定表的所有数据"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 获取表结构
                cursor.execute(f"PRAGMA table_info({table_name})")
                columns_info = cursor.fetchall()
                columns = [col[1] for col in columns_info]  # 列名

                # 获取表数据
                cursor.execute(f"SELECT * FROM {table_name}")
                rows = cursor.fetchall()

                # 转换为字典列表
                data = []
                for row in rows:
                    row_dict = {}
                    for i, value in enumerate(row):
                        row_dict[columns[i]] = value
                    data.append(row_dict)

                return data, columns

            except Exception as e:
                logger.error(f"获取表数据失败: {table_name} - {e}")
                return [], []

    def insert_or_update_order(self, order_id: str, item_id: str = None, buyer_id: str = None,
                              spec_name: str = None, spec_value: str = None, quantity: str = None,
                              amount: str = None, order_status: str = None, cookie_id: str = None,
                              is_bargain: bool = None):
        """插入或更新订单信息"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 检查cookie_id是否在cookies表中存在（如果提供了cookie_id）
                if cookie_id:
                    cursor.execute("SELECT id FROM cookies WHERE id = ?", (cookie_id,))
                    cookie_exists = cursor.fetchone()
                    if not cookie_exists:
                        logger.warning(f"Cookie ID {cookie_id} 不存在于cookies表中，拒绝插入订单 {order_id}")
                        return False

                # 检查订单是否已存在
                cursor.execute("SELECT order_id FROM orders WHERE order_id = ?", (order_id,))
                existing = cursor.fetchone()

                if existing:
                    # 更新现有订单
                    update_fields = []
                    update_values = []

                    if item_id is not None:
                        update_fields.append("item_id = ?")
                        update_values.append(item_id)
                    if buyer_id is not None:
                        update_fields.append("buyer_id = ?")
                        update_values.append(buyer_id)
                    if spec_name is not None:
                        update_fields.append("spec_name = ?")
                        update_values.append(spec_name)
                    if spec_value is not None:
                        update_fields.append("spec_value = ?")
                        update_values.append(spec_value)
                    if quantity is not None:
                        update_fields.append("quantity = ?")
                        update_values.append(quantity)
                    if amount is not None:
                        update_fields.append("amount = ?")
                        update_values.append(amount)
                    if order_status is not None:
                        update_fields.append("order_status = ?")
                        update_values.append(order_status)
                    if cookie_id is not None:
                        update_fields.append("cookie_id = ?")
                        update_values.append(cookie_id)
                    if is_bargain is not None:
                        update_fields.append("is_bargain = ?")
                        update_values.append(1 if is_bargain else 0)

                    if update_fields:
                        update_fields.append("updated_at = CURRENT_TIMESTAMP")
                        update_values.append(order_id)

                        sql = f"UPDATE orders SET {', '.join(update_fields)} WHERE order_id = ?"
                        cursor.execute(sql, update_values)
                        logger.info(f"更新订单信息: {order_id}")
                else:
                    # 插入新订单
                    cursor.execute('''
                    INSERT INTO orders (order_id, item_id, buyer_id, spec_name, spec_value,
                                      quantity, amount, order_status, cookie_id, is_bargain)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (order_id, item_id, buyer_id, spec_name, spec_value,
                          quantity, amount, order_status or 'unknown', cookie_id,
                          1 if is_bargain else 0))
                    logger.info(f"插入新订单: {order_id}")

                self.conn.commit()
                return True

            except Exception as e:
                logger.error(f"插入或更新订单失败: {order_id} - {e}")
                self.conn.rollback()
                return False

    def get_latest_order_by_buyer(self, cookie_id: str, buyer_id: str) -> Optional[Dict]:
        """获取买家最新的订单（用于自动发货兜底）

        Args:
            cookie_id: Cookie ID
            buyer_id: 买家ID

        Returns:
            Optional[Dict]: 订单信息字典，如果未找到则返回None
        """
        with self.lock:
            try:
                cursor = self.conn.cursor()
                # 查找该买家最近的订单，优先找已付款或待发货的
                cursor.execute('''
                SELECT order_id, item_id, buyer_id, order_status, created_at
                FROM orders
                WHERE cookie_id = ? AND buyer_id = ?
                ORDER BY
                    CASE
                        WHEN order_status IN ('2', '已付款', '待发货') THEN 1
                        ELSE 2
                    END,
                    created_at DESC
                LIMIT 1
                ''', (cookie_id, buyer_id))

                row = cursor.fetchone()
                if row:
                    return {
                        'order_id': row[0],
                        'item_id': row[1],
                        'buyer_id': row[2],
                        'order_status': row[3],
                        'created_at': row[4]
                    }
                return None
            except Exception as e:
                logger.error(f"获取买家最新订单失败: {e}")
                return None

    def get_order_signals(self, cookie_id: str, buyer_id: str) -> Dict:
        """查询买家的订单信号，用于售前/售后判定。

        业务口径：只要该买家存在已付款订单，就按售后处理；
        退款/关闭订单比普通售后更具体，优先判定退款阶段。
        """
        result = {
            'has_paid_order': False,
            'has_refund_order': False,
            'latest_status': None,
            'order_count': 0,
            'latest_item_id': None,
        }
        if not cookie_id or not buyer_id:
            return result
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT order_status, item_id,
                       CASE WHEN updated_at >= datetime('now', ?) THEN 1 ELSE 0 END
                FROM orders
                WHERE cookie_id = ? AND buyer_id = ?
                ORDER BY updated_at DESC, created_at DESC
                LIMIT 20
                ''', (f'-{REFUND_ORDER_SIGNAL_DAYS} days', cookie_id, buyer_id))
                rows = cursor.fetchall()
                if not rows:
                    return result

                result['order_count'] = len(rows)
                result['latest_status'] = rows[0][0]
                result['latest_item_id'] = rows[0][1]

                # 退款信号以“最近一笔订单 + 最近 30 天”为准：
                # 旧的已退款/关闭订单不应让买家永久处于退款阶段。
                # 已付款信号则按“任一已付款订单”判断，符合用户确认的售后最高优先口径。
                latest_status = str(rows[0][0] or '').strip().lower()
                result['has_refund_order'] = (
                    latest_status in REFUND_ORDER_STATUSES and bool(rows[0][2])
                )
                for row in rows:
                    normalized = str(row[0] or '').strip().lower()
                    if normalized in PAID_ORDER_STATUSES:
                        result['has_paid_order'] = True
                return result
            except Exception as e:
                logger.error(f"查询买家订单信号失败: {e}")
                return result

    def has_order_for_buyer(self, cookie_id: str, buyer_id: str) -> bool:
        """该买家在当前账号下是否存在任何订单（B7：已下单用户不走 AI）。

        注意：只认非空的 cookie_id / buyer_id，避免脏数据把所有人都命中；
        查询失败按「无订单」降级，宁可多回一句 AI 也不要误伤未下单买家。
        """
        cookie_key = str(cookie_id or '').strip()
        buyer_key = str(buyer_id or '').strip()
        if not cookie_key or not buyer_key:
            return False
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute(
                    "SELECT 1 FROM orders WHERE cookie_id = ? AND buyer_id = ? LIMIT 1",
                    (cookie_key, buyer_key),
                )
                return cursor.fetchone() is not None
            except Exception as e:
                logger.error(f"查询买家订单存在性失败: {e}")
                return False

    def get_order_by_id(self, order_id: str):
        """根据订单ID获取订单信息"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT order_id, item_id, buyer_id, spec_name, spec_value,
                       quantity, amount, order_status, cookie_id, is_bargain, created_at, updated_at
                FROM orders WHERE order_id = ?
                ''', (order_id,))

                row = cursor.fetchone()
                if row:
                    return {
                        'id': row[0],  # 使用 order_id 作为 id
                        'order_id': row[0],
                        'item_id': row[1],
                        'buyer_id': row[2],
                        'spec_name': row[3],
                        'spec_value': row[4],
                        'quantity': row[5],
                        'amount': row[6],
                        'status': row[7],
                        'cookie_id': row[8],
                        'is_bargain': bool(row[9]) if row[9] is not None else False,
                        'created_at': row[10],
                        'updated_at': row[11]
                    }
                return None

            except Exception as e:
                logger.error(f"获取订单信息失败: {order_id} - {e}")
                return None

    def get_redelivery_candidates(self, limit: int = 5, cooldown_minutes: int = 10,
                                   max_attempts: int = 3, max_age_hours: int = 24) -> List[Dict]:
        """查询可自动补发货的订单（已付款待发货/处理中、未超次数、已过冷却）。

        补发是「重复发货即资损」的高风险动作，这里把全部护栏放在查询里：
        - 只认已付款待发货 / 处理中的状态，unknown/已发货/已关闭/退款一律不补；
        - delivery_attempts 达到上限即不再返回；
        - 距上次补发不足冷却时间的不返回；
        - 只补最近 max_age_hours 内创建的订单，避免翻旧账。
        """
        statuses = sorted(REDELIVERY_ORDER_STATUSES)
        placeholders = ', '.join('?' for _ in statuses)
        limit = max(1, min(int(limit), 50))
        cooldown = max(1, int(cooldown_minutes))
        max_attempts = max(1, int(max_attempts))
        max_age_hours = max(1, int(max_age_hours))

        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute(f'''
                SELECT order_id, item_id, buyer_id, cookie_id, order_status,
                       COALESCE(delivery_attempts, 0), last_redelivery_at, created_at
                FROM orders
                WHERE cookie_id IS NOT NULL AND cookie_id != ''
                  AND buyer_id IS NOT NULL AND buyer_id != ''
                  AND item_id IS NOT NULL AND item_id != ''
                  AND order_status IN ({placeholders})
                  AND COALESCE(delivery_attempts, 0) < ?
                  AND created_at >= datetime('now', ?)
                  AND (last_redelivery_at IS NULL OR last_redelivery_at <= datetime('now', ?))
                ORDER BY created_at ASC
                LIMIT ?
                ''', (*statuses, max_attempts, f'-{max_age_hours} hours',
                      f'-{cooldown} minutes', limit))

                columns = [description[0] for description in cursor.description]
                candidates = []
                for row in cursor.fetchall():
                    info = dict(zip(columns, row))
                    info['delivery_attempts'] = int(info.get('delivery_attempts') or 0)
                    candidates.append(info)
                return candidates
            except Exception as e:
                logger.error(f"查询补发货候选订单失败: {e}")
                return []

    def record_redelivery_attempt(self, order_id: str, success: bool,
                                  error_message: str = None) -> bool:
        """记录一次补发尝试（次数 +1、刷新冷却时间、写入原因）。

        只负责记账，不改订单状态：成功时由 XianyuLive.mark_delivery_sent
        经订单状态处理器写入 shipped，避免绕过状态机历史。
        """
        if not order_id:
            return False
        reason = (str(error_message) if error_message else '')[:500] or None
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                UPDATE orders
                SET delivery_attempts = COALESCE(delivery_attempts, 0) + 1,
                    last_redelivery_at = CURRENT_TIMESTAMP,
                    last_delivery_error = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE order_id = ?
                ''', (None if success else reason, order_id))
                self.conn.commit()
                return cursor.rowcount > 0
            except Exception as e:
                logger.error(f"记录补发尝试失败: {order_id} - {e}")
                self.conn.rollback()
                return False

    def delete_order(self, order_id: str):
        """删除订单"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('DELETE FROM orders WHERE order_id = ?', (order_id,))
                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"删除订单成功: {order_id}")
                    return True
                return False
            except Exception as e:
                logger.error(f"删除订单失败: {order_id} - {e}")
                self.conn.rollback()
                return False

    def get_customer_type_for_order(self, cookie_id: str, buyer_id: str, item_id: str = None) -> Optional[str]:
        """根据订单的 buyer_id 反查客户类型（用于策略效果反馈）

        优先商品级画像，再跨商品通用画像
        """
        try:
            # 1. 商品级画像
            profile = self.get_customer_profile(cookie_id, buyer_id, item_id)
            if not profile:
                # 2. 跨商品通用画像
                profile = self.get_customer_profile_any_item(cookie_id, buyer_id)
            if profile and profile.get('customer_type'):
                return profile['customer_type']
            return None
        except Exception as e:
            logger.debug(f"反查客户类型失败: {e}")
            return None

    def update_lesson_effectiveness(self, cookie_id: str, item_id: str = None,
                                    customer_type: str = None, success: bool = True,
                                    limit: int = 3) -> bool:
        """更新经验效果评分（与策略进化同步）

        成功的经验 +0.05（上限1.0），失败的经验 -0.03（下限0.0）。
        效果持续低于 0.1 的经验自动停用。
        """
        with self.lock:
            try:
                cursor = self.conn.cursor()
                # 选取最相关的 N 条活跃经验
                conditions = ["cookie_id = ?", "is_active = TRUE"]
                params = [cookie_id]
                order_params = []
                if item_id:
                    conditions.append("(item_id = ? OR item_id IS NULL)")
                    params.append(item_id)
                    order_params.append(item_id)
                else:
                    order_params.append('')
                if customer_type:
                    conditions.append("(customer_type = ? OR customer_type IS NULL)")
                    params.append(customer_type)
                    order_params.append(customer_type)
                else:
                    order_params.append('')

                cursor.execute(f'''
                SELECT id FROM agent_lessons
                WHERE {" AND ".join(conditions)}
                ORDER BY
                    CASE WHEN item_id = ? THEN 0 ELSE 1 END,
                    CASE WHEN customer_type = ? THEN 0 ELSE 1 END,
                    effectiveness_score DESC
                LIMIT ?
                ''', params + order_params + [limit])

                lesson_ids = [row[0] for row in cursor.fetchall()]
                if not lesson_ids:
                    return True

                delta = 0.05 if success else -0.03
                for lid in lesson_ids:
                    if success:
                        cursor.execute('''
                        UPDATE agent_lessons SET effectiveness_score = MIN(1.0, effectiveness_score + ?)
                        WHERE id = ?
                        ''', (delta, lid))
                    else:
                        cursor.execute('''
                        UPDATE agent_lessons SET effectiveness_score = MAX(0.0, effectiveness_score + ?)
                        WHERE id = ?
                        ''', (delta, lid))

                # 停用效果极差的经验
                cursor.execute('''
                UPDATE agent_lessons SET is_active = FALSE
                WHERE cookie_id = ? AND effectiveness_score < 0.1
                ''', (cookie_id,))

                self.conn.commit()
                logger.debug(f"经验效果已更新: cookie={cookie_id} type={customer_type} success={success} 更新{len(lesson_ids)}条")
                return True
            except Exception as e:
                logger.error(f"更新经验效果失败: {e}")
                return False

    def get_orders_by_cookie(self, cookie_id: str, limit: int = 100):
        """根据Cookie ID获取订单列表"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT order_id, item_id, buyer_id, spec_name, spec_value,
                       quantity, amount, order_status, is_bargain, created_at, updated_at
                FROM orders WHERE cookie_id = ?
                ORDER BY created_at DESC LIMIT ?
                ''', (cookie_id, limit))

                orders = []
                for row in cursor.fetchall():
                    orders.append({
                        'id': row[0],  # 使用 order_id 作为 id
                        'order_id': row[0],
                        'item_id': row[1],
                        'buyer_id': row[2],
                        'spec_name': row[3],
                        'spec_value': row[4],
                        'quantity': row[5],
                        'amount': row[6],
                        'status': row[7],
                        'is_bargain': bool(row[8]) if row[8] is not None else False,
                        'created_at': row[9],
                        'updated_at': row[10]
                    })

                return orders

            except Exception as e:
                logger.error(f"获取Cookie订单列表失败: {cookie_id} - {e}")
                return []

    def get_all_orders(self, limit: int = 1000):
        """获取所有订单列表"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT order_id, item_id, buyer_id, spec_name, spec_value,
                       quantity, amount, order_status, cookie_id, is_bargain, created_at, updated_at
                FROM orders
                ORDER BY created_at DESC LIMIT ?
                ''', (limit,))

                orders = []
                for row in cursor.fetchall():
                    orders.append({
                        'id': row[0],
                        'order_id': row[0],
                        'item_id': row[1],
                        'buyer_id': row[2],
                        'spec_name': row[3],
                        'spec_value': row[4],
                        'quantity': row[5],
                        'amount': row[6],
                        'status': row[7],
                        'cookie_id': row[8],
                        'is_bargain': bool(row[9]) if row[9] is not None else False,
                        'created_at': row[10],
                        'updated_at': row[11]
                    })

                return orders

            except Exception as e:
                logger.error(f"获取所有订单列表失败: {e}")
                return []

    def delete_table_record(self, table_name: str, record_id: str):
        """删除指定表的指定记录"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 根据表名确定主键字段
                primary_key_map = {
                    'users': 'id',
                    'cookies': 'id',
                    'cookie_status': 'id',
                    'keywords': 'id',
                    'default_replies': 'id',
                    'default_reply_records': 'id',
                    'item_replay': 'item_id',
                    'ai_reply_settings': 'id',
                    'ai_conversations': 'id',
                    'ai_item_cache': 'id',
                    'item_info': 'id',
                    'message_notifications': 'id',
                    'cards': 'id',
                    'delivery_rules': 'id',
                    'notification_channels': 'id',
                    'user_settings': 'id',
                    'system_settings': 'id',
                    'email_verifications': 'id',
                    'captcha_codes': 'id',
                    'orders': 'order_id'
                }

                primary_key = primary_key_map.get(table_name, 'id')

                # 删除记录
                cursor.execute(f"DELETE FROM {table_name} WHERE {primary_key} = ?", (record_id,))

                if cursor.rowcount > 0:
                    self.conn.commit()
                    logger.info(f"删除表记录成功: {table_name}.{record_id}")
                    return True
                else:
                    logger.warning(f"删除表记录失败，记录不存在: {table_name}.{record_id}")
                    return False

            except Exception as e:
                logger.error(f"删除表记录失败: {table_name}.{record_id} - {e}")
                self.conn.rollback()
                return False

    def clear_table_data(self, table_name: str):
        """清空指定表的所有数据"""
        with self.lock:
            try:
                cursor = self.conn.cursor()

                # 清空表数据
                cursor.execute(f"DELETE FROM {table_name}")

                # 重置自增ID（如果有的话）
                cursor.execute(f"DELETE FROM sqlite_sequence WHERE name = ?", (table_name,))

                self.conn.commit()
                logger.info(f"清空表数据成功: {table_name}")
                return True

            except Exception as e:
                logger.error(f"清空表数据失败: {table_name} - {e}")
                self.conn.rollback()
                return False

    def upgrade_keywords_table_for_image_support(self, cursor):
        """升级keywords表以支持图片关键词"""
        try:
            logger.info("开始升级keywords表以支持图片关键词...")

            # 检查是否已经有type字段
            cursor.execute("PRAGMA table_info(keywords)")
            columns = [column[1] for column in cursor.fetchall()]

            if 'type' not in columns:
                logger.info("添加type字段到keywords表...")
                cursor.execute("ALTER TABLE keywords ADD COLUMN type TEXT DEFAULT 'text'")

            if 'image_url' not in columns:
                logger.info("添加image_url字段到keywords表...")
                cursor.execute("ALTER TABLE keywords ADD COLUMN image_url TEXT")

            # 为现有记录设置默认类型
            cursor.execute("UPDATE keywords SET type = 'text' WHERE type IS NULL")

            logger.info("keywords表升级完成")
            return True

        except Exception as e:
            logger.error(f"升级keywords表失败: {e}")
            raise
    def get_item_replay(self, item_id: str) -> Optional[Dict[str, Any]]:
        """
        根据商品ID获取商品回复信息，并返回统一格式

        Args:
            item_id (str): 商品ID

        Returns:
            Optional[Dict[str, Any]]: 商品回复信息字典（统一格式），找不到返回 None
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                    SELECT reply_content FROM item_replay
                    WHERE item_id = ?
                ''', (item_id,))

                row = cursor.fetchone()
                if row:
                    (reply_content,) = row
                    return {
                        'reply_content': reply_content or ''
                    }
                return None
        except Exception as e:
            logger.error(f"获取商品回复失败: {e}")
            return None

    def get_item_reply(self, cookie_id: str, item_id: str) -> Optional[Dict[str, Any]]:
        """
        获取指定账号和商品的回复内容

        Args:
            cookie_id (str): 账号ID
            item_id (str): 商品ID

        Returns:
            Dict: 包含回复内容的字典，如果不存在返回None
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                    SELECT reply_content, created_at, updated_at
                    FROM item_replay
                    WHERE cookie_id = ? AND item_id = ?
                ''', (cookie_id, item_id))

                row = cursor.fetchone()
                if row:
                    return {
                        'reply_content': row[0] or '',
                        'created_at': row[1],
                        'updated_at': row[2]
                    }
                return None
        except Exception as e:
            logger.error(f"获取指定商品回复失败: {e}")
            return None

    def update_item_reply(self, cookie_id: str, item_id: str, reply_content: str) -> bool:
        """
        更新指定cookie和item的回复内容及更新时间

        Args:
            cookie_id (str): 账号ID
            item_id (str): 商品ID
            reply_content (str): 回复内容

        Returns:
            bool: 更新成功返回True，失败返回False
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                    UPDATE item_replay
                    SET reply_content = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE cookie_id = ? AND item_id = ?
                ''', (reply_content, cookie_id, item_id))

                if cursor.rowcount == 0:
                    # 如果没更新到，说明该条记录不存在，可以考虑插入
                    cursor.execute('''
                        INSERT INTO item_replay (item_id, cookie_id, reply_content, created_at, updated_at)
                        VALUES (?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ''', (item_id, cookie_id, reply_content))

                self.conn.commit()
            return True
        except Exception as e:
            logger.error(f"更新商品回复失败: {e}")
            return False

    def get_itemReplays_by_cookie(self, cookie_id: str) -> List[Dict]:
        """获取指定Cookie的所有商品信息

        Args:
            cookie_id: Cookie ID

        Returns:
            List[Dict]: 商品信息列表
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                SELECT r.item_id, r.cookie_id, r.reply_content, r.created_at, r.updated_at, i.item_title, i.item_detail
                    FROM item_replay r
                    LEFT JOIN item_info i ON i.item_id = r.item_id
                    WHERE r.cookie_id = ?
                    ORDER BY r.updated_at DESC
                ''', (cookie_id,))

                columns = [description[0] for description in cursor.description]
                items = []

                for row in cursor.fetchall():
                    item_info = dict(zip(columns, row))

                    items.append(item_info)

                return items

        except Exception as e:
            logger.error(f"获取Cookie商品信息失败: {e}")
            return []

    def delete_item_reply(self, cookie_id: str, item_id: str) -> bool:
        """
        删除指定 cookie_id 和 item_id 的商品回复

        Args:
            cookie_id: Cookie ID
            item_id: 商品ID

        Returns:
            bool: 删除成功返回 True，失败返回 False
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                    DELETE FROM item_replay
                    WHERE cookie_id = ? AND item_id = ?
                ''', (cookie_id, item_id))
                self.conn.commit()
                # 判断是否有删除行
                return cursor.rowcount > 0
        except Exception as e:
            logger.error(f"删除商品回复失败: {e}")
            return False

    def batch_delete_item_replies(self, items: List[Dict[str, str]]) -> Dict[str, int]:
        """
        批量删除商品回复

        Args:
            items: List[Dict] 每个字典包含 cookie_id 和 item_id

        Returns:
            Dict[str, int]: 返回成功和失败的数量，例如 {"success_count": 3, "failed_count": 1}
        """
        success_count = 0
        failed_count = 0

        try:
            with self.lock:
                cursor = self.conn.cursor()
                for item in items:
                    cookie_id = item.get('cookie_id')
                    item_id = item.get('item_id')
                    if not cookie_id or not item_id:
                        failed_count += 1
                        continue
                    cursor.execute('''
                        DELETE FROM item_replay
                        WHERE cookie_id = ? AND item_id = ?
                    ''', (cookie_id, item_id))
                    if cursor.rowcount > 0:
                        success_count += 1
                    else:
                        failed_count += 1
                self.conn.commit()
        except Exception as e:
            logger.error(f"批量删除商品回复失败: {e}")
            # 整体失败则视为全部失败
            return {"success_count": 0, "failed_count": len(items)}

        return {"success_count": success_count, "failed_count": failed_count}

    # ==================== 风控日志管理 ====================

    def add_risk_control_log(self, cookie_id: str, event_type: str = 'slider_captcha',
                           event_description: str = None, processing_result: str = None,
                           processing_status: str = 'processing', error_message: str = None) -> bool:
        """
        添加风控日志记录

        Args:
            cookie_id: Cookie ID
            event_type: 事件类型，默认为'slider_captcha'
            event_description: 事件描述
            processing_result: 处理结果
            processing_status: 处理状态 ('processing', 'success', 'failed')
            error_message: 错误信息

        Returns:
            bool: 添加成功返回True，失败返回False
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                    INSERT INTO risk_control_logs
                    (cookie_id, event_type, event_description, processing_result, processing_status, error_message)
                    VALUES (?, ?, ?, ?, ?, ?)
                ''', (cookie_id, event_type, event_description, processing_result, processing_status, error_message))
                self.conn.commit()
                return True
        except Exception as e:
            logger.error(f"添加风控日志失败: {e}")
            return False

    def update_risk_control_log(self, log_id: int, processing_result: str = None,
                              processing_status: str = None, error_message: str = None) -> bool:
        """
        更新风控日志记录

        Args:
            log_id: 日志ID
            processing_result: 处理结果
            processing_status: 处理状态
            error_message: 错误信息

        Returns:
            bool: 更新成功返回True，失败返回False
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()

                # 构建更新语句
                update_fields = []
                params = []

                if processing_result is not None:
                    update_fields.append("processing_result = ?")
                    params.append(processing_result)

                if processing_status is not None:
                    update_fields.append("processing_status = ?")
                    params.append(processing_status)

                if error_message is not None:
                    update_fields.append("error_message = ?")
                    params.append(error_message)

                if update_fields:
                    update_fields.append("updated_at = CURRENT_TIMESTAMP")
                    params.append(log_id)

                    sql = f"UPDATE risk_control_logs SET {', '.join(update_fields)} WHERE id = ?"
                    cursor.execute(sql, params)
                    self.conn.commit()
                    return cursor.rowcount > 0

                return False
        except Exception as e:
            logger.error(f"更新风控日志失败: {e}")
            return False

    def get_risk_control_logs(self, cookie_id: str = None, limit: int = 100, offset: int = 0) -> List[Dict]:
        """
        获取风控日志列表

        Args:
            cookie_id: Cookie ID，为None时获取所有日志
            limit: 限制返回数量
            offset: 偏移量

        Returns:
            List[Dict]: 风控日志列表
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()

                if cookie_id:
                    cursor.execute('''
                        SELECT r.*, c.id as cookie_name
                        FROM risk_control_logs r
                        LEFT JOIN cookies c ON r.cookie_id = c.id
                        WHERE r.cookie_id = ?
                        ORDER BY r.created_at DESC
                        LIMIT ? OFFSET ?
                    ''', (cookie_id, limit, offset))
                else:
                    cursor.execute('''
                        SELECT r.*, c.id as cookie_name
                        FROM risk_control_logs r
                        LEFT JOIN cookies c ON r.cookie_id = c.id
                        ORDER BY r.created_at DESC
                        LIMIT ? OFFSET ?
                    ''', (limit, offset))

                columns = [description[0] for description in cursor.description]
                logs = []

                for row in cursor.fetchall():
                    log_info = dict(zip(columns, row))
                    logs.append(log_info)

                return logs
        except Exception as e:
            logger.error(f"获取风控日志失败: {e}")
            return []

    def get_risk_control_logs_count(self, cookie_id: str = None) -> int:
        """
        获取风控日志总数

        Args:
            cookie_id: Cookie ID，为None时获取所有日志数量

        Returns:
            int: 日志总数
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()

                if cookie_id:
                    cursor.execute('SELECT COUNT(*) FROM risk_control_logs WHERE cookie_id = ?', (cookie_id,))
                else:
                    cursor.execute('SELECT COUNT(*) FROM risk_control_logs')

                return cursor.fetchone()[0]
        except Exception as e:
            logger.error(f"获取风控日志数量失败: {e}")
            return 0

    def add_login_log(self, username: str = None, email: str = None,
                      client_ip: str = None, user_agent: str = None,
                      login_type: str = 'password', success: bool = False,
                      reason: str = None) -> bool:
        """写入登录/注册审计日志（C5）。

        ⚠️ 调用方只允许传账号标识与结果，**不得传密码或验证码明文**。
        所有字段统一截断，避免异常长输入撑爆表。
        """
        def _clean(value, max_len):
            if value is None:
                return None
            text = str(value).strip()
            return text[:max_len] if text else None

        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('''
                    INSERT INTO login_logs
                    (username, email, client_ip, user_agent, login_type, success, reason)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (
                    _clean(username, 64),
                    _clean(email, 254),
                    _clean(client_ip, 64),
                    _clean(user_agent, 300),
                    _clean(login_type, 32) or 'unknown',
                    1 if success else 0,
                    _clean(reason, 200),
                ))
                self.conn.commit()
                return True
        except Exception as e:
            logger.error(f"写入登录日志失败: {e}")
            return False

    def get_login_logs(self, limit: int = 100, offset: int = 0,
                       success: bool = None, login_type: str = None,
                       client_ip: str = None) -> List[Dict]:
        """查询登录审计日志（管理员只读），按时间倒序。"""
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        conditions = []
        params: List = []
        if success is not None:
            conditions.append("success = ?")
            params.append(1 if success else 0)
        if login_type:
            conditions.append("login_type = ?")
            params.append(str(login_type))
        if client_ip:
            conditions.append("client_ip = ?")
            params.append(str(client_ip))
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute(f'''
                    SELECT id, username, email, client_ip, user_agent,
                           login_type, success, reason, created_at
                    FROM login_logs
                    {where}
                    ORDER BY id DESC
                    LIMIT ? OFFSET ?
                ''', (*params, limit, offset))
                columns = [description[0] for description in cursor.description]
                logs = []
                for row in cursor.fetchall():
                    item = dict(zip(columns, row))
                    item['success'] = bool(item.get('success'))
                    logs.append(item)
                return logs
        except Exception as e:
            logger.error(f"查询登录日志失败: {e}")
            return []

    def get_login_logs_count(self, success: bool = None,
                             login_type: str = None,
                             client_ip: str = None) -> int:
        """登录审计日志总数（分页用）。"""
        conditions = []
        params: List = []
        if success is not None:
            conditions.append("success = ?")
            params.append(1 if success else 0)
        if login_type:
            conditions.append("login_type = ?")
            params.append(str(login_type))
        if client_ip:
            conditions.append("client_ip = ?")
            params.append(str(client_ip))
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute(f'SELECT COUNT(*) FROM login_logs {where}', tuple(params))
                return int(cursor.fetchone()[0] or 0)
        except Exception as e:
            logger.error(f"查询登录日志数量失败: {e}")
            return 0

    def delete_risk_control_log(self, log_id: int) -> bool:
        """
        删除风控日志记录

        Args:
            log_id: 日志ID

        Returns:
            bool: 删除成功返回True，失败返回False
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                cursor.execute('DELETE FROM risk_control_logs WHERE id = ?', (log_id,))
                self.conn.commit()
                return cursor.rowcount > 0
        except Exception as e:
            logger.error(f"删除风控日志失败: {e}")
            return False
    
    def cleanup_old_data(self, days: int = 90) -> dict:
        """清理过期的历史数据，防止数据库无限增长
        
        Args:
            days: 保留最近N天的数据，默认90天
            
        Returns:
            清理统计信息
        """
        try:
            with self.lock:
                cursor = self.conn.cursor()
                stats = {}
                
                # 清理AI对话历史（保留最近90天）
                try:
                    cursor.execute(
                        "DELETE FROM ai_conversations WHERE created_at < datetime('now', '-' || ? || ' days')",
                        (days,)
                    )
                    stats['ai_conversations'] = cursor.rowcount
                    if cursor.rowcount > 0:
                        logger.info(f"清理了 {cursor.rowcount} 条过期的AI对话记录（{days}天前）")
                except Exception as e:
                    logger.warning(f"清理AI对话历史失败: {e}")
                    stats['ai_conversations'] = 0
                
                # 清理风控日志（保留最近90天）
                try:
                    cursor.execute(
                        "DELETE FROM risk_control_logs WHERE created_at < datetime('now', '-' || ? || ' days')",
                        (days,)
                    )
                    stats['risk_control_logs'] = cursor.rowcount
                    if cursor.rowcount > 0:
                        logger.info(f"清理了 {cursor.rowcount} 条过期的风控日志（{days}天前）")
                except Exception as e:
                    logger.warning(f"清理风控日志失败: {e}")
                    stats['risk_control_logs'] = 0
                
                # 清理AI商品缓存（保留最近30天）
                cache_days = min(days, 30)  # AI商品缓存最多保留30天
                try:
                    cursor.execute(
                        "DELETE FROM ai_item_cache WHERE last_updated < datetime('now', '-' || ? || ' days')",
                        (cache_days,)
                    )
                    stats['ai_item_cache'] = cursor.rowcount
                    if cursor.rowcount > 0:
                        logger.info(f"清理了 {cursor.rowcount} 条过期的AI商品缓存（{cache_days}天前）")
                except Exception as e:
                    logger.warning(f"清理AI商品缓存失败: {e}")
                    stats['ai_item_cache'] = 0
                
                # 清理验证码记录（保留最近1天）
                try:
                    cursor.execute(
                        "DELETE FROM captcha_codes WHERE created_at < datetime('now', '-1 day')"
                    )
                    stats['captcha_codes'] = cursor.rowcount
                    if cursor.rowcount > 0:
                        logger.info(f"清理了 {cursor.rowcount} 条过期的验证码记录")
                except Exception as e:
                    logger.warning(f"清理验证码记录失败: {e}")
                    stats['captcha_codes'] = 0
                
                # 清理邮箱验证记录（保留最近7天）
                try:
                    cursor.execute(
                        "DELETE FROM email_verifications WHERE created_at < datetime('now', '-7 days')"
                    )
                    stats['email_verifications'] = cursor.rowcount
                    if cursor.rowcount > 0:
                        logger.info(f"清理了 {cursor.rowcount} 条过期的邮箱验证记录")
                except Exception as e:
                    logger.warning(f"清理邮箱验证记录失败: {e}")
                    stats['email_verifications'] = 0
                
                # 提交更改
                self.conn.commit()
                
                # 执行VACUUM以释放磁盘空间（仅当清理了大量数据时）
                total_cleaned = sum(stats.values())
                if total_cleaned > 100:
                    logger.info(f"共清理了 {total_cleaned} 条记录，执行VACUUM以释放磁盘空间...")
                    cursor.execute("VACUUM")
                    logger.info("VACUUM执行完成")
                    stats['vacuum_executed'] = True
                else:
                    stats['vacuum_executed'] = False
                
                stats['total_cleaned'] = total_cleaned
                return stats
                
        except Exception as e:
            logger.error(f"清理历史数据时出错: {e}")
            return {'error': str(e)}

    # ==================== 知识库管理方法 ====================
    # 添加于 2025-12-19：知识库字段支持

    def get_item_knowledge_base(self, cookie_id: str, item_id: str) -> str:
        """获取商品知识库"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, '''
                SELECT knowledge_base FROM item_info 
                WHERE cookie_id = ? AND item_id = ?
                ''', (cookie_id, item_id))
                
                result = cursor.fetchone()
                kb = result[0] if result and result[0] else ''
                logger.debug(f"获取商品知识库: {cookie_id}/{item_id}, 长度: {len(kb)}")
                return kb
            except Exception as e:
                logger.error(f"获取商品知识库失败: {e}")
                return ''

    def save_item_knowledge_base(self, cookie_id: str, item_id: str, knowledge_base: str) -> bool:
        """保存商品知识库"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                self._execute_sql(cursor, '''
                UPDATE item_info 
                SET knowledge_base = ?, kb_updated_at = CURRENT_TIMESTAMP
                WHERE cookie_id = ? AND item_id = ?
                ''', (knowledge_base, cookie_id, item_id))
                
                self.conn.commit()
                logger.info(f"保存商品知识库成功: {cookie_id}/{item_id}, 长度: {len(knowledge_base)}")
                return cursor.rowcount > 0
            except Exception as e:
                logger.error(f"保存商品知识库失败: {e}")
                self.conn.rollback()
                return False

    def batch_export_knowledge_bases(self, cookie_id: Optional[str] = None) -> dict:
        """批量导出知识库"""
        with self.lock:
            try:
                cursor = self.conn.cursor()
                if cookie_id:
                    query = '''
                    SELECT id, title, knowledge_base, kb_updated_at
                    FROM item_info 
                    WHERE cookie_id = ? AND knowledge_base IS NOT NULL AND knowledge_base != ''
                    '''
                    self._execute_sql(cursor, query, (cookie_id,))
                else:
                    query = '''
                    SELECT id, title, knowledge_base, kb_updated_at, cookie_id
                    FROM item_info 
                    WHERE knowledge_base IS NOT NULL AND knowledge_base != ''
                    '''
                    self._execute_sql(cursor, query)
                
                results = cursor.fetchall()
                export_data = {}
                
                for row in results:
                    item_data = {
                        'title': row[1],
                        'knowledge_base': row[2],
                        'updated_at': row[3]
                    }
                    if not cookie_id:
                        item_data['cookie_id'] = row[4]
                        
                    export_data[row[0]] = item_data
                
                logger.info(f"导出知识库: {len(export_data)} 个商品")
                return export_data
            except Exception as e:
                logger.error(f"批量导出知识库失败: {e}")
                return {}

    def batch_import_knowledge_bases(self, import_data: dict, cookie_id: str) -> tuple:
        """批量导入知识库"""
        with self.lock:
            success_count = 0
            fail_count = 0
            
            try:
                cursor = self.conn.cursor()
                
                for item_id, kb_text in import_data.items():
                    try:
                        self._execute_sql(cursor, '''
                        UPDATE item_info 
                        SET knowledge_base = ?, kb_updated_at = CURRENT_TIMESTAMP
                        WHERE cookie_id = ? AND id = ?
                        ''', (kb_text, cookie_id, item_id))
                        
                        if cursor.rowcount > 0:
                            success_count += 1
                        else:
                            fail_count += 1
                    except Exception as e:
                        logger.error(f"导入知识库失败 {item_id}: {e}")
                        fail_count += 1
                
                self.conn.commit()
                logger.info(f"批量导入知识库: 成功 {success_count}, 失败 {fail_count}")
                return (success_count, fail_count)
                
            except Exception as e:
                logger.error(f"批量导入知识库失败: {e}")
                self.conn.rollback()
                return (0, len(import_data))



# 全局单例
db_manager = DBManager()

# 确保进程结束时关闭数据库连接
import atexit
atexit.register(db_manager.close)
