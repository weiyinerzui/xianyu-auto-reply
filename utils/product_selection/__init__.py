"""选品雷达（product-selection radar）纯逻辑层（Task A 交付）。

模块划分（无网络、无 HTTP、无 FastAPI）：
- parser：mtop 搜索 / 详情响应解析（数据契约见 docs/brainstorm/product-selection-tasks.md）
- metrics：单关键词指标计算
- scoring：多关键词横向排名与选品分
- limiter：请求节流 / 预算 / 熔断（风控策略，纯内存）
- store：扫描任务与样本的 SQLite 持久化（表结构见 db_manager.init_db）
"""
from utils.product_selection.limiter import (
    CircuitBroken,
    LimiterExceeded,
    RequestLimiter,
    ScanBudget,
)
from utils.product_selection.metrics import compute_keyword_metrics
from utils.product_selection.parser import (
    ItemDetail,
    SearchItem,
    SearchPage,
    SellerLabel,
    parse_detail_response,
    parse_search_response,
    parse_seller_label,
    parse_tag_contents,
    parse_want_count,
)
from utils.product_selection.scoring import score_keywords
from utils.product_selection.store import (
    create_scan,
    delete_scan,
    finish_scan,
    get_scan,
    insert_items,
    list_scans,
)

__all__ = [
    "CircuitBroken",
    "ItemDetail",
    "LimiterExceeded",
    "RequestLimiter",
    "ScanBudget",
    "SearchItem",
    "SearchPage",
    "SellerLabel",
    "compute_keyword_metrics",
    "create_scan",
    "delete_scan",
    "finish_scan",
    "get_scan",
    "insert_items",
    "list_scans",
    "parse_detail_response",
    "parse_search_response",
    "parse_seller_label",
    "parse_tag_contents",
    "parse_want_count",
    "score_keywords",
]
