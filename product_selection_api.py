"""选品雷达 B4：HTTP 接口（仓库无 routers/ 目录，先例是顶层 api_captcha_remote.py）。

五个端点（权限 / 状态码语义见任务书 §5 B4 表）：
- POST   /api/product-selection/scans            发起扫描 → {scan_id}
- GET    /api/product-selection/scans/{id}/progress 进度
- GET    /api/product-selection/scans/{id}       完整结果
- GET    /api/product-selection/scans            历史列表（默认 20 条）
- DELETE /api/product-selection/scans/{id}       删除（进行中 → 409）

认证：_current_user 依赖在函数内导入 reply_server 的 verify_token /
_enforce_password_change——reply_server 在 captcha 路由处导入本模块，模块级
import 会与其循环导入。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from utils.product_selection import store
from utils.product_selection.limiter import MAX_KEYWORDS_PER_SCAN
from utils.product_selection.scanner import scan_runner

router = APIRouter(prefix="/api/product-selection", tags=["product-selection"])

MAX_KEYWORD_LENGTH = 30

_security = HTTPBearer(auto_error=False)


class ScanCreateRequest(BaseModel):
    cookie_id: str
    keywords: List[str]
    fetch_detail: bool = False


async def _current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_security),
) -> Dict[str, Any]:
    """认证依赖：函数内导入 reply_server 的校验逻辑（避免循环导入）。"""
    from reply_server import _enforce_password_change, verify_token

    user_info = verify_token(credentials, request)
    if not user_info:
        raise HTTPException(status_code=401, detail="未授权访问")
    _enforce_password_change(user_info, request)
    return user_info


def _clean_keywords(raw: List[str]) -> List[str]:
    """去空白、去重（保持顺序）；不合法由调用方判定。"""
    cleaned: List[str] = []
    for keyword in raw:
        text = (keyword or "").strip()
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned


def _validate_keywords(keywords: List[str]) -> None:
    if not keywords:
        raise HTTPException(status_code=422, detail="至少需要 1 个关键词")
    if len(keywords) > MAX_KEYWORDS_PER_SCAN:
        raise HTTPException(
            status_code=422, detail=f"关键词最多 {MAX_KEYWORDS_PER_SCAN} 个（当前 {len(keywords)}）"
        )
    too_long = [k for k in keywords if len(k) > MAX_KEYWORD_LENGTH]
    if too_long:
        raise HTTPException(
            status_code=422,
            detail=f"单个关键词不能超过 {MAX_KEYWORD_LENGTH} 字：{too_long[0][:MAX_KEYWORD_LENGTH]}…",
        )


@router.post("/scans")
async def create_scan(
    request: ScanCreateRequest, current_user: Dict[str, Any] = Depends(_current_user)
) -> Dict[str, int]:
    keywords = _clean_keywords(request.keywords)
    _validate_keywords(keywords)
    user_id = int(current_user["user_id"])
    from db_manager import db_manager

    if request.cookie_id not in db_manager.get_all_cookies(user_id):
        raise HTTPException(status_code=403, detail="无权限使用该账号")
    if scan_runner.cookie_running(request.cookie_id):
        raise HTTPException(status_code=409, detail="该账号已有扫描在进行，请稍后再试")
    remaining = scan_runner.circuit_remaining_seconds(request.cookie_id)
    if remaining > 0:
        raise HTTPException(
            status_code=429,
            detail=f"该账号触发风控熔断中，请 {int(remaining) + 1} 秒后再试",
            headers={"Retry-After": str(int(remaining) + 1)},
        )
    scan_id = store.create_scan(
        user_id=user_id, cookie_id=request.cookie_id,
        keywords=keywords, fetch_detail=request.fetch_detail,
    )
    if not scan_runner.start(
        scan_id=scan_id, user_id=user_id, cookie_id=request.cookie_id,
        keywords=keywords, fetch_detail=request.fetch_detail,
    ):
        store.finish_scan(scan_id, status="failed", error="该账号已有扫描在进行（并发竞争）")
        raise HTTPException(status_code=409, detail="该账号已有扫描在进行，请稍后再试")
    return {"scan_id": scan_id}


@router.get("/scans/{scan_id}/progress")
async def get_scan_progress(
    scan_id: int, current_user: Dict[str, Any] = Depends(_current_user)
) -> Dict[str, Any]:
    user_id = int(current_user["user_id"])
    scan = store.get_scan(scan_id, user_id)
    if scan is None:
        raise HTTPException(status_code=404, detail="扫描不存在")
    progress = scan_runner.progress(user_id=user_id, scan_id=scan_id)
    if progress is not None and progress.get("state") == "running":
        return {key: progress.get(key) for key in (
            "state", "done_keywords", "total_keywords", "requests_used", "current_keyword",
        )}
    return {"state": scan["status"]}


@router.get("/scans/{scan_id}")
async def get_scan(
    scan_id: int, current_user: Dict[str, Any] = Depends(_current_user)
) -> Dict[str, Any]:
    user_id = int(current_user["user_id"])
    scan = store.get_scan(scan_id, user_id)
    if scan is None:
        raise HTTPException(status_code=404, detail="扫描不存在")
    return scan


@router.get("/scans")
async def list_scans(
    limit: int = Query(20, ge=1, le=100),
    current_user: Dict[str, Any] = Depends(_current_user),
) -> Dict[str, Any]:
    user_id = int(current_user["user_id"])
    return {"scans": store.list_scans(user_id, limit=limit)}


@router.delete("/scans/{scan_id}")
async def delete_scan(
    scan_id: int, current_user: Dict[str, Any] = Depends(_current_user)
) -> Dict[str, bool]:
    user_id = int(current_user["user_id"])
    scan = store.get_scan(scan_id, user_id)
    if scan is None:
        raise HTTPException(status_code=404, detail="扫描不存在")
    if scan_runner.scan_running(scan_id):
        raise HTTPException(status_code=409, detail="扫描正在进行中，无法删除")
    deleted = store.delete_scan(scan_id, user_id)
    return {"success": deleted}
