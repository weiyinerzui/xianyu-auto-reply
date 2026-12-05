"""商品上新/降价监控（最小版，参照上游 listing_monitor + xianyu_search_client）

设计约束（与 docs/upstream-audit/E-scheduler-items-monitor.md 的 MVP 一致）：
1. 数据源直调闲鱼官方 PC 搜索接口 mtop.taobao.idlemtopsearch.pc.search，
   仅需 sign + 登录 Cookie，不起浏览器、不复用 Playwright 版 item_search
2. 任务配置与价格快照存 SQLite（listing_monitor_tasks / listing_monitor_items），
   由 utils/scheduler/global_runner 按注册制定时执行（默认间隔 >=600 秒，风控克制）
3. 命中上报走既有 XianyuLive.send_notification 链路；账号实例不在线时跳过并打日志
4. 搜索失败/Cookie 失效只记日志，不中断其他监控任务
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

SEARCH_API = "mtop.taobao.idlemtopsearch.pc.search"
SEARCH_URL = f"https://h5api.m.goofish.com/h5/{SEARCH_API}/1.0/"
APP_KEY = "34839810"

# 单次采集只取第 1 页（MVP），行数与闲鱼 PC 搜索页一致
ROWS_PER_PAGE = 30
# 多个监控任务之间的请求间隔（秒），避免请求过密触发风控
TASK_RUN_INTERVAL_SECONDS = 3
# 单条通知中最多列出的商品数，超出部分仅提示数量
MAX_ITEMS_IN_MESSAGE = 5

VALID_MONITOR_TYPES = ("new", "price_drop")

# sort_str（前端可选项）-> (sortField, sortValue)，语义与上游 _MONITOR_SORT_MAP 一致：
# create=按发布时间倒序（上新），reduce=按降价排序，price=价格从低到高
SORT_PRESETS: Dict[str, Tuple[str, str]] = {
    "": ("", ""),
    "default": ("", ""),
    "create": ("create", "desc"),
    "reduce": ("reduce", "desc"),
    "price": ("price", "asc"),
}
# 未显式配置排序时，按监控类型给默认排序：上新=最新发布，降价=降价优先
MONITOR_TYPE_DEFAULT_SORT = {"new": "create", "price_drop": "reduce"}

# mtop 返回中代表"token 失效/为空"的 ret 码，命中后解析 Set-Cookie 重试一次
_TOKEN_RETRY_RET_CODES = ("FAIL_SYS_TOKEN_EXOIRED", "FAIL_SYS_TOKEN_EMPTY", "FAIL_SYS_TOKEN_EXPIRED")


# ==================== 纯函数：搜索结果解析与判定 ====================

def parse_search_item(result_entry: dict) -> Optional[Dict[str, Any]]:
    """从搜索接口 resultList 单项中解析 item_id / title / price / item_url。

    参照上游 common/services/xianyu_search_client.py 的 parse_search_item，
    仅保留监控判定所需的最小字段；无法解析出 item_id 时返回 None。
    """
    try:
        main = (((result_entry or {}).get("data") or {}).get("item") or {}).get("main") or {}
    except (AttributeError, TypeError):
        return None
    if not main:
        return None

    ex_content = main.get("exContent") or {}
    click_args = ((main.get("clickParam") or {}).get("args")) or {}
    item_id = str(ex_content.get("itemId") or click_args.get("item_id") or click_args.get("id") or "").strip()
    if not item_id:
        return None

    return {
        "item_id": item_id,
        "title": str(ex_content.get("title") or "") or None,
        "price": parse_price_text(_extract_price_raw(ex_content, click_args)),
        "item_url": str(main.get("targetUrl") or "") or None,
    }


def _extract_price_raw(ex_content: dict, click_args: dict) -> Optional[str]:
    """提取价格原始文本：优先 clickParam.args 纯数字，兜底富文本数组拼接。"""
    price = click_args.get("price") or click_args.get("displayPrice")
    if not price:
        price = (ex_content.get("detailParams") or {}).get("soldPrice")
    if not price:
        raw_price = ex_content.get("price")
        if isinstance(raw_price, list):
            price = "".join(
                str(seg.get("text", ""))
                for seg in raw_price
                if isinstance(seg, dict) and seg.get("type") in ("integer", "decimal")
            )
        elif isinstance(raw_price, (str, int, float)):
            price = str(raw_price)
    return price


def parse_price_text(price_raw: Optional[str]) -> Optional[float]:
    """把 '¥123' / '123.00' 一类的价格文本转成 float，失败返回 None。"""
    if price_raw is None:
        return None
    text = str(price_raw).replace("¥", "").replace("￥", "").replace(",", "").strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value >= 0 else None


def _price_in_range(price: float, price_min: Optional[float], price_max: Optional[float]) -> bool:
    if price_min is not None and price < price_min:
        return False
    if price_max is not None and price > price_max:
        return False
    return True


def evaluate_monitor_hits(
    monitor_type: str,
    price_min: Optional[float],
    price_max: Optional[float],
    snapshots: Dict[str, Dict[str, Any]],
    fetched: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """判定本次采集的命中结果（纯函数，不发请求）。

    Args:
        monitor_type: 'new'-上新监控 / 'price_drop'-降价监控
        snapshots: {item_id: {'price': float|None, ...}} 历史快照
        fetched: 本次采集结果（parse_search_item 输出列表）
    Returns:
        (new_hits, price_drop_hits)：新条目命中、降价命中（价格为 None 的项不参与降价判定）
    """
    new_hits: List[Dict[str, Any]] = []
    price_drop_hits: List[Dict[str, Any]] = []
    seen_ids = set()

    for item in fetched:
        item_id = item["item_id"]
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)

        if item_id not in snapshots:
            new_hits.append(item)
            continue

        current_price = item.get("price")
        snapshot_price = snapshots[item_id].get("price")
        if (
            current_price is not None
            and snapshot_price is not None
            and current_price < snapshot_price
            and _price_in_range(current_price, price_min, price_max)
        ):
            price_drop_hits.append({**item, "old_price": snapshot_price})

    if monitor_type == "new":
        return new_hits, []
    if monitor_type == "price_drop":
        return [], price_drop_hits
    return new_hits, price_drop_hits


def resolve_sort(monitor_type: str, sort_str: Optional[str]) -> Tuple[str, str]:
    """把任务配置的 sort_str 解析为 (sortField, sortValue)。

    空值表示未配置排序，按监控类型取默认（上新=最新发布，降价=降价优先）；
    非法值同样回退默认；显式配置 'default' 才是综合排序。
    """
    key = (sort_str or "").strip()
    if not key or key not in SORT_PRESETS:
        key = MONITOR_TYPE_DEFAULT_SORT.get(monitor_type, "")
    return SORT_PRESETS.get(key, ("", ""))


# ==================== 搜索客户端（直调 mtop，不起浏览器） ====================

def build_search_payload(
    keyword: str,
    page_number: int = 1,
    sort_field: str = "",
    sort_value: str = "",
    price_min: Optional[float] = None,
    price_max: Optional[float] = None,
    extra_search_filter: str = "",
) -> str:
    """构造 mtop 搜索接口的 data JSON（payload 结构与上游 xianyu_search_client 一致）。"""
    parts: List[str] = []
    if extra_search_filter:
        parts.append(extra_search_filter)
    if price_min is not None or price_max is not None:
        lo = "" if price_min is None else _format_price(price_min)
        hi = "undefined" if price_max is None else _format_price(price_max)
        parts.append(f"priceRange:{lo},{hi};")
    search_filter = "".join(parts)
    data = {
        "pageNumber": page_number,
        "keyword": keyword,
        "fromFilter": bool(sort_field or search_filter),
        "rowsPerPage": ROWS_PER_PAGE,
        "sortValue": sort_value or "",
        "sortField": sort_field or "",
        "customDistance": "",
        "gps": "",
        "propValueStr": {"searchFilter": search_filter},
        "customGps": "",
        "searchReqFromPage": "pcSearch",
        "extraFilterValue": "{}",
        "userPositionJson": "{}",
    }
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _format_price(price: float) -> str:
    """价格转 searchFilter 片段用的整数字符串（整数价格不带小数点）。"""
    return str(int(price)) if float(price).is_integer() else str(price)


def _split_token(cookies_str: str) -> str:
    for piece in (cookies_str or "").split(";"):
        if "=" not in piece:
            continue
        key, value = piece.split("=", 1)
        if key.strip() == "_m_h5_tk":
            return value.split("_")[0]
    return ""


async def search_items(
    session: Any,
    cookies_str: str,
    keyword: str,
    sort_field: str = "",
    sort_value: str = "",
    price_min: Optional[float] = None,
    price_max: Optional[float] = None,
) -> Dict[str, Any]:
    """调用搜索接口并解析结果，返回 {success, items, error}。

    token 失效/为空时解析响应 Set-Cookie 中的新 _m_h5_tk 自动重试一次；
    items 为 parse_search_item 的输出列表（已按 item_id 去重）。
    """
    # 延迟导入：模块级导入会拉起 execjs/Node 运行时，纯判定逻辑的测试不应依赖它
    from utils.xianyu_utils import generate_sign

    data_val = build_search_payload(keyword, sort_field=sort_field, sort_value=sort_value,
                                    price_min=price_min, price_max=price_max)
    cookies_str = cookies_str or ""
    for attempt in range(2):
        token = _split_token(cookies_str)
        timestamp = str(int(time.time() * 1000))
        sign = generate_sign(timestamp, token, data_val)
        params = {
            'jsv': '2.7.2',
            'appKey': APP_KEY,
            't': timestamp,
            'sign': sign,
            'v': '1.0',
            'type': 'originaljson',
            'accountSite': 'xianyu',
            'dataType': 'json',
            'timeout': '20000',
            'api': SEARCH_API,
            'sessionOption': 'AutoLoginOnly',
            'spm_cnt': 'a21ybx.search.0.0',
        }
        try:
            headers = {'cookie': cookies_str}
            async with session.post(SEARCH_URL, params=params, data={'data': data_val},
                                    headers=headers) as response:
                res_json = await response.json(content_type=None)
                new_token = _extract_token_from_response(response)
        except Exception as e:
            return {'success': False, 'items': [], 'error': f'搜索请求异常: {e}'}

        ret_values = res_json.get('ret', []) if isinstance(res_json, dict) else []
        ret_text = ";".join(str(r) for r in ret_values)
        if any(code in ret_text for code in _TOKEN_RETRY_RET_CODES):
            if attempt == 0 and new_token and new_token != token:
                cookies_str = _replace_token_cookie(cookies_str, new_token)
                continue
            return {'success': False, 'items': [], 'error': f'搜索接口令牌失效: {ret_text}'}
        if not any('SUCCESS' in str(r) for r in ret_values):
            return {'success': False, 'items': [], 'error': f'搜索接口返回失败: {ret_text}'}

        return {'success': True, 'items': _parse_result_list(res_json), 'error': ''}

    return {'success': False, 'items': [], 'error': '搜索接口令牌重试后仍失败'}


def _extract_token_from_response(response: Any) -> str:
    """从响应 Set-Cookie 中提取新的 _m_h5_tk token（提取失败返回空串）。"""
    try:
        new_cookie = response.cookies.get('_m_h5_tk')
    except Exception:
        return ''
    if not new_cookie:
        return ''
    return str(new_cookie).split('_')[0]


def _replace_token_cookie(cookies_str: str, new_token: str) -> str:
    """把 Cookie 串中的 _m_h5_tk 替换为新值（无则追加），其余 Cookie 原样保留。"""
    pieces = [p for p in (cookies_str or '').split(';') if p.strip()]
    rebuilt = []
    replaced = False
    for piece in pieces:
        key = piece.split('=', 1)[0].strip()
        if key == '_m_h5_tk':
            rebuilt.append(f'_m_h5_tk={new_token}')
            replaced = True
        else:
            rebuilt.append(piece.strip())
    if not replaced:
        rebuilt.append(f'_m_h5_tk={new_token}')
    return '; '.join(rebuilt)


def _parse_result_list(res_json: dict) -> List[Dict[str, Any]]:
    """解析 data.resultList，按 item_id 去重（保留最后一次出现）。"""
    data_node = (res_json or {}).get('data', {}) or {}
    result_list = data_node.get('resultList', []) or []
    dedup: Dict[str, Dict[str, Any]] = {}
    for entry in result_list:
        parsed = parse_search_item(entry)
        if parsed:
            dedup[parsed['item_id']] = parsed
    return list(dedup.values())


# ==================== 任务与快照的数据库操作（同步、内部持 db_manager.lock） ====================

_TASK_COLUMNS = ('id', 'cookie_id', 'keyword', 'monitor_type', 'price_min', 'price_max', 'sort_str', 'enabled', 'created_at')


def _task_row_to_dict(row: tuple) -> Dict[str, Any]:
    task = dict(zip(_TASK_COLUMNS, row))
    task['enabled'] = bool(task['enabled'])
    return task


def get_enabled_tasks() -> List[Dict[str, Any]]:
    """读取所有启用的监控任务。"""
    from db_manager import db_manager
    with db_manager.lock:
        cursor = db_manager.conn.cursor()
        cursor.execute(
            "SELECT id, cookie_id, keyword, monitor_type, price_min, price_max, sort_str, enabled, created_at "
            "FROM listing_monitor_tasks WHERE enabled = 1 ORDER BY id"
        )
        rows = cursor.fetchall()
    return [_task_row_to_dict(row) for row in rows]


def get_tasks_by_cookies(cookie_ids: List[str]) -> List[Dict[str, Any]]:
    """读取指定账号集合下的所有监控任务（供 API 按用户过滤）。"""
    from db_manager import db_manager
    if not cookie_ids:
        return []
    placeholders = ','.join('?' for _ in cookie_ids)
    with db_manager.lock:
        cursor = db_manager.conn.cursor()
        cursor.execute(
            f"SELECT id, cookie_id, keyword, monitor_type, price_min, price_max, sort_str, enabled, created_at "
            f"FROM listing_monitor_tasks WHERE cookie_id IN ({placeholders}) ORDER BY id",
            tuple(cookie_ids),
        )
        rows = cursor.fetchall()
    return [_task_row_to_dict(row) for row in rows]


def get_task(task_id: int) -> Optional[Dict[str, Any]]:
    from db_manager import db_manager
    with db_manager.lock:
        cursor = db_manager.conn.cursor()
        cursor.execute(
            "SELECT id, cookie_id, keyword, monitor_type, price_min, price_max, sort_str, enabled, created_at "
            "FROM listing_monitor_tasks WHERE id = ?",
            (task_id,),
        )
        row = cursor.fetchone()
    return _task_row_to_dict(row) if row else None


def create_task(cookie_id: str, keyword: str, monitor_type: str,
                price_min: Optional[float], price_max: Optional[float],
                sort_str: str, enabled: bool = True) -> Optional[int]:
    from db_manager import db_manager
    with db_manager.lock:
        try:
            cursor = db_manager.conn.cursor()
            cursor.execute(
                "INSERT INTO listing_monitor_tasks (cookie_id, keyword, monitor_type, price_min, price_max, sort_str, enabled) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cookie_id, keyword, monitor_type, price_min, price_max, sort_str, 1 if enabled else 0),
            )
            db_manager.conn.commit()
            return cursor.lastrowid
        except Exception as e:
            logger.error(f"[商品监控] 创建任务失败: {e}")
            db_manager.conn.rollback()
            return None


def update_task(task_id: int, *, keyword: str, monitor_type: str,
                price_min: Optional[float], price_max: Optional[float],
                sort_str: str, enabled: bool) -> bool:
    """全量更新监控任务字段（调用方先合并出最终值，价格区间可显式清空为 None）。"""
    from db_manager import db_manager
    with db_manager.lock:
        try:
            cursor = db_manager.conn.cursor()
            cursor.execute(
                "UPDATE listing_monitor_tasks SET keyword = ?, monitor_type = ?, price_min = ?, "
                "price_max = ?, sort_str = ?, enabled = ? WHERE id = ?",
                (keyword, monitor_type, price_min, price_max, sort_str, 1 if enabled else 0, task_id),
            )
            db_manager.conn.commit()
            return cursor.rowcount > 0
        except Exception as e:
            logger.error(f"[商品监控] 更新任务失败: {e}")
            db_manager.conn.rollback()
            return False


def delete_task(task_id: int) -> bool:
    """删除监控任务及其价格快照（快照显式删除，不依赖外键级联开关）。"""
    from db_manager import db_manager
    with db_manager.lock:
        try:
            cursor = db_manager.conn.cursor()
            cursor.execute("DELETE FROM listing_monitor_items WHERE task_id = ?", (task_id,))
            cursor.execute("DELETE FROM listing_monitor_tasks WHERE id = ?", (task_id,))
            deleted = cursor.rowcount > 0
            db_manager.conn.commit()
            return deleted
        except Exception as e:
            logger.error(f"[商品监控] 删除任务失败: {e}")
            db_manager.conn.rollback()
            return False


def load_snapshots(task_id: int) -> Dict[str, Dict[str, Any]]:
    """读取任务的价格快照，返回 {item_id: {'price': float|None, 'title': str}}。"""
    from db_manager import db_manager
    with db_manager.lock:
        cursor = db_manager.conn.cursor()
        cursor.execute(
            "SELECT item_id, price FROM listing_monitor_items WHERE task_id = ?",
            (task_id,),
        )
        rows = cursor.fetchall()
    return {row[0]: {'price': row[1]} for row in rows}


def persist_snapshots(task_id: int, items: List[Dict[str, Any]]) -> None:
    """把本次采集结果 upsert 进价格快照表。"""
    from db_manager import db_manager
    if not items:
        return
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    with db_manager.lock:
        try:
            cursor = db_manager.conn.cursor()
            cursor.executemany(
                """INSERT INTO listing_monitor_items (task_id, item_id, title, price, first_seen_at, last_seen_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(task_id, item_id) DO UPDATE SET
                     title = excluded.title,
                     price = excluded.price,
                     last_seen_at = excluded.last_seen_at""",
                [(task_id, item['item_id'], item.get('title'), item.get('price'), now, now) for item in items],
            )
            db_manager.conn.commit()
        except Exception as e:
            logger.error(f"[商品监控] 快照写入失败: {e}")
            db_manager.conn.rollback()


# ==================== 通知与执行入口 ====================

def _format_hit_lines(hits: List[Dict[str, Any]]) -> str:
    lines = []
    for index, hit in enumerate(hits[:MAX_ITEMS_IN_MESSAGE], 1):
        title = hit.get('title') or '无标题'
        price = f"¥{hit['price']:.2f}" if hit.get('price') is not None else '价格未知'
        old_price = hit.get('old_price')
        extra = f"（原价 ¥{old_price:.2f}）" if old_price is not None else ""
        lines.append(f"{index}. {title} - {price}{extra}（ID: {hit['item_id']}）")
    if len(hits) > MAX_ITEMS_IN_MESSAGE:
        lines.append(f"……及其他 {len(hits) - MAX_ITEMS_IN_MESSAGE} 件")
    return "\n".join(lines)


def build_hit_message(task: Dict[str, Any], hits: List[Dict[str, Any]]) -> str:
    """构造命中的通知正文。"""
    header = "🔔 商品上新监控" if task['monitor_type'] == 'new' else "💰 商品降价监控"
    return (
        f"{header}\n\n"
        f"账号: {task['cookie_id']}\n"
        f"关键词: {task['keyword']}\n"
        f"发现 {len(hits)} 个{'新商品' if task['monitor_type'] == 'new' else '降价商品'}:\n"
        f"{_format_hit_lines(hits)}\n\n"
        f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
    )


async def _notify_hits(task: Dict[str, Any], hits: List[Dict[str, Any]]) -> bool:
    """通过既有 XianyuLive.send_notification 链路上报命中；实例不在线时记日志跳过。"""
    if not hits:
        return False
    try:
        from XianyuAutoAsync import XianyuLive
    except Exception as e:
        logger.warning(f"[商品监控] 导入 XianyuLive 失败，跳过通知: {e}")
        return False

    live = XianyuLive.get_instance(task['cookie_id'])
    if live is None:
        logger.warning(f"[商品监控] 账号 {task['cookie_id']} 实例不在线，跳过任务 {task['id']} 的命中通知")
        return False

    try:
        await live.send_notification("商品监控", "listing_monitor", build_hit_message(task, hits))
        return True
    except Exception as e:
        logger.error(f"[商品监控] 发送命中通知失败（任务 {task['id']}）: {e}")
        return False


async def _run_single_task(task: Dict[str, Any]) -> Dict[str, int]:
    """执行单个监控任务：搜索 -> 判定 -> 写快照 -> 通知。"""
    import aiohttp
    from db_manager import db_manager

    cookie_info = db_manager.get_cookie_by_id(task['cookie_id'])
    if not cookie_info or not cookie_info.get('cookies_str'):
        logger.warning(f"[商品监控] 账号 {task['cookie_id']} Cookie 不存在，跳过任务 {task['id']}")
        return {'fetched': 0, 'hits': 0}

    sort_field, sort_value = resolve_sort(task['monitor_type'], task.get('sort_str'))
    from config import DEFAULT_HEADERS
    session_headers = dict(DEFAULT_HEADERS)
    session_headers['cookie'] = cookie_info['cookies_str']
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(headers=session_headers, timeout=timeout) as session:
        result = await search_items(
            session, cookie_info['cookies_str'], task['keyword'],
            sort_field=sort_field, sort_value=sort_value,
            price_min=task.get('price_min'), price_max=task.get('price_max'),
        )
    if not result['success']:
        logger.warning(f"[商品监控] 任务 {task['id']}（{task['keyword']}）搜索失败: {result['error']}")
        return {'fetched': 0, 'hits': 0}

    fetched = result['items']
    snapshots = load_snapshots(task['id'])
    new_hits, price_drop_hits = evaluate_monitor_hits(
        task['monitor_type'], task.get('price_min'), task.get('price_max'), snapshots, fetched,
    )
    persist_snapshots(task['id'], fetched)
    hits = new_hits if task['monitor_type'] == 'new' else price_drop_hits
    if hits:
        await _notify_hits(task, hits)
    logger.info(f"[商品监控] 任务 {task['id']}（{task['keyword']}）采集 {len(fetched)} 条，命中 {len(hits)} 条")
    return {'fetched': len(fetched), 'hits': len(hits)}


async def execute_listing_monitor() -> str:
    """定时任务入口（注册在 utils/scheduler/global_runner）：遍历启用的监控任务。

    单任务失败只记日志，不影响其他任务。
    """
    from db_manager import db_manager
    if db_manager.conn is None:
        return "数据库未初始化，跳过商品监控"

    tasks = get_enabled_tasks()
    if not tasks:
        return "无启用的监控任务"

    logger.info(f"[商品监控] 开始执行，共 {len(tasks)} 个任务")
    total_fetched, total_hits = 0, 0
    for index, task in enumerate(tasks):
        try:
            stats = await _run_single_task(task)
            total_fetched += stats['fetched']
            total_hits += stats['hits']
        except Exception as e:
            logger.error(f"[商品监控] 任务 {task.get('task_id')} 执行异常: {e}")
        if index != len(tasks) - 1:
            await asyncio.sleep(TASK_RUN_INTERVAL_SECONDS)
    return f"执行 {len(tasks)} 个任务，采集 {total_fetched} 条，命中 {total_hits} 条"


# ==================== 选品雷达：原始搜索响应（供 utils/product_selection 解析） ====================

# mtop 返回中代表“登录态失效”的 ret 码（选品雷达据此判定需要重新登录）
_LOGIN_EXPIRED_RET_CODES = ("FAIL_SYS_SESSION_EXPIRED",)
# 响应正文不是 JSON 时的哨兵（_parse_mtop_body 返回，表示验证页特征）
_NON_JSON_BODY = object()
# mtop 返回中出现即视为命中风控的标记（选品雷达策略，不可放宽）
_RISK_CTRL_MARKERS = (
    "FAIL_SYS_USER_VALIDATE",
    "RGV587",
    "FAIL_SYS_ILLEGAL_ACCESS",
    "哎哟喂",
    "挤爆",
    "punish",
    "captcha",
)


def _parse_mtop_body(text: str, content_type: str) -> Optional[dict]:
    """把响应正文解析成 dict：非 JSON（Content-Type 不是 JSON 且正文不以 { 开头）→ 哨兵 _NON_JSON_BODY。"""
    stripped = text.lstrip()
    if not ('json' in (content_type or '').lower() or stripped.startswith('{')):
        return _NON_JSON_BODY
    try:
        res_json = json.loads(text)
    except ValueError:
        return None
    return res_json if isinstance(res_json, dict) else None


def _new_fetch_result() -> Dict[str, Any]:
    """fetch_search_page / fetch_detail_page 统一的返回骨架。"""
    return {'success': False, 'res_json': None, 'error': '', 'risk_ctrl': False,
            'auth_failed': False, 'token_expired': False, 'new_token': '', 'http_status': 0}


def _mtop_request_params(api: str, spm_cnt: str, timestamp: str, sign: str) -> Dict[str, str]:
    """mtop 接口的 GET 参数（搜索与详情共用）。"""
    return {
        'jsv': '2.7.2', 'appKey': APP_KEY, 't': timestamp, 'sign': sign, 'v': '1.0',
        'type': 'originaljson', 'accountSite': 'xianyu', 'dataType': 'json',
        'timeout': '20000', 'api': api, 'sessionOption': 'AutoLoginOnly', 'spm_cnt': spm_cnt,
    }


async def _read_mtop_response(response: Any) -> Tuple[int, str, str, str]:
    """读 mtop 响应：返回 (HTTP 状态码, 新令牌, Content-Type, 正文)。须在响应上下文内调用。"""
    return (int(response.status), _extract_token_from_response(response),
            response.headers.get('Content-Type', ''), await response.text())


def _finalize_fetch_result(result: Dict[str, Any], res_json: Any, label: str) -> Dict[str, Any]:
    """按 §3.4 / §5 B1 语义给响应体分类（risk_ctrl / auth_failed / token_expired / 成败）。

    res_json 是 _parse_mtop_body 的输出：dict / None（解析失败）/ _NON_JSON_BODY（验证页）。
    """
    if res_json is _NON_JSON_BODY:
        result['risk_ctrl'] = True
        result['error'] = f'{label}响应不是 JSON（疑似验证页），HTTP {result["http_status"]}'
        return result
    if res_json is None:
        result['error'] = f'{label}响应 JSON 解析失败（HTTP {result["http_status"]}）'
        return result
    ret_values = res_json.get('ret', [])
    ret_text = ";".join(str(r) for r in ret_values)
    if any(marker in ret_text for marker in _RISK_CTRL_MARKERS):
        result['risk_ctrl'] = True
        result['error'] = f'{label}接口命中风控: {ret_text}'
    elif any(code in ret_text for code in _LOGIN_EXPIRED_RET_CODES):
        result['auth_failed'] = True
        result['error'] = f'账号登录态失效，请重新登录: {ret_text}'
    elif any(code in ret_text for code in _TOKEN_RETRY_RET_CODES):
        result['token_expired'] = True
        result['error'] = f'{label}接口令牌失效: {ret_text}'
    elif result['http_status'] != 200:
        result['error'] = f'{label}接口 HTTP 状态码异常: {result["http_status"]}'
    elif not any('SUCCESS' in str(r) for r in ret_values):
        result['error'] = f'{label}接口返回失败: {ret_text}'
    else:
        result['success'] = True
        result['res_json'] = res_json
    return result


async def fetch_search_page(
    session: Any,
    cookies_str: str,
    keyword: str,
    *,
    page_number: int = 1,
    sort_field: str = "",
    sort_value: str = "",
    search_filter: str = "",
) -> Dict[str, Any]:
    """单次搜索请求（原始响应供 utils/product_selection 解析）。

    只发一次请求、绝不重试、绝不 sleep——令牌轮换、重试计时、预算计数
    全部由 sampler（utils/product_selection/sampler.py）驱动：
    - risk_ctrl=True → 命中风控标记或响应非 JSON（验证页特征），调用方应中止扫描并熔断；
    - auth_failed=True → 登录态失效，扫描 failed，不熔断；
    - token_expired=True → 令牌失效/为空，new_token 为从 Set-Cookie 提取的新令牌（可能为 ''),
      调用方更新 Cookie 后重新走限流器再发一次；
    - http_status 非 200 时 success 必为 False（5xx 连续 2 次的中止判定由调用方维护）。

    返回 {success, res_json, error, risk_ctrl, auth_failed, token_expired, new_token, http_status}。
    """
    from utils.xianyu_utils import generate_sign

    data_val = build_search_payload(
        keyword, page_number, sort_field=sort_field, sort_value=sort_value,
        extra_search_filter=search_filter,
    )
    cookies_str = cookies_str or ""
    timestamp = str(int(time.time() * 1000))
    sign = generate_sign(timestamp, _split_token(cookies_str), data_val)
    params = _mtop_request_params(SEARCH_API, 'a21ybx.search.0.0', timestamp, sign)
    result = _new_fetch_result()
    try:
        headers = {'cookie': cookies_str}
        async with session.post(SEARCH_URL, params=params, data={'data': data_val},
                                headers=headers) as response:
            status, new_token, content_type, body = await _read_mtop_response(response)
    except Exception as e:
        result['error'] = f'搜索请求异常: {e}'
        return result
    result['http_status'] = status
    result['new_token'] = new_token
    return _finalize_fetch_result(result, _parse_mtop_body(body, content_type), '搜索')
