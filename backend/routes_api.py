# -*- coding: utf-8 -*-
"""JSON API routes for 冷链跨段."""
from __future__ import annotations

from typing import Any, Callable

from litestar import Request, Response, get, post
from litestar.exceptions import HTTPException

from db import connect
from auth import can_write
from services import (
    excursion_svc,
    f12_case,
    hold_svc,
    intake_svc,
    lane_svc,
    logger_svc,
    release_svc,
    seal_svc,
    survey_svc,
)
from services import linkage
from services.policy import policy_bundle
from session_util import clear_session_cookie, read_session, set_session_cookie


def _user(request: Request) -> dict[str, Any]:
    u = read_session(request).get("user")
    if not u:
        raise HTTPException(status_code=401, detail="未登录")
    return u


def _require_write(request: Request) -> dict[str, Any]:
    u = _user(request)
    if not can_write(u.get("role", "")):
        raise HTTPException(status_code=403, detail="观察员只读")
    return u


@get("/api/session")
async def api_session(request: Request) -> dict[str, Any]:
    u = read_session(request).get("user")
    if not u:
        return {"ok": False}
    return {"ok": True, "user": u, "can_write": can_write(u.get("role", ""))}


@post("/api/login")
async def api_login(data: dict[str, Any]) -> Response:
    from auth import verify

    u = verify(str(data.get("username") or ""), str(data.get("password") or ""))
    if not u:
        raise HTTPException(status_code=400, detail="账号或密码错误")
    body = {"ok": True, "user": u, "can_write": can_write(u["role"])}
    resp = Response(content=body, media_type="application/json")
    set_session_cookie(resp, {"user": u})
    return resp


@post("/api/logout")
async def api_logout() -> Response:
    resp = Response(content={"ok": True}, media_type="application/json")
    clear_session_cookie(resp)
    return resp


@get("/api/box/{box_code:str}/cross")
async def api_box_cross(request: Request, box_code: str) -> dict[str, Any]:
    _user(request)
    return {
        "notes": intake_svc.cross_check_notes(box_code),
        "snapshot": linkage.snapshot_box(box_code),
        "handoff": linkage.handoff_readiness(box_code),
    }


@get("/api/linkage/overview")
async def api_linkage_overview(request: Request) -> dict[str, Any]:
    _user(request)
    return linkage.lab_overview()


@get("/api/policy")
async def api_policy(request: Request) -> dict[str, Any]:
    _user(request)
    return policy_bundle()


@get("/api/health")
async def api_health(request: Request) -> dict[str, Any]:
    from db import health_snapshot, recent_audit

    _user(request)
    snap = health_snapshot()
    snap["recent_audit"] = recent_audit(12)
    return snap


@post("/api/linkage/evaluate")
async def api_linkage_evaluate(request: Request, data: dict[str, Any]) -> dict[str, Any]:
    _user(request)
    box = str(data.get("box_code") or "").strip()
    lane = str(data.get("lane_code") or "").strip() or None
    if not box:
        raise HTTPException(status_code=400, detail="箱号不能为空")
    return {
        "box_code": box,
        "lane_code": lane,
        "blockers": linkage.explain_blockers(box, lane),
        "snapshot": linkage.snapshot_box(box),
        "handoff": linkage.handoff_readiness(box),
        "formal_ok": linkage.can_issue_formal(box),
        "policy": policy_bundle(),
    }


def _desk_state(box_code: str) -> dict[str, Any]:
    """放行席四下的聚合读口：超温旗 / 扣留释态 / 放行门闩 / 拒回影子 / 快照键。"""
    with connect() as conn:
        logger = conn.execute(
            "SELECT * FROM logger_bind WHERE box_code=? ORDER BY id DESC LIMIT 1", (box_code,)
        ).fetchone()
        intake = conn.execute(
            "SELECT * FROM intake_lot WHERE box_code=? ORDER BY id DESC LIMIT 1", (box_code,)
        ).fetchone()
    return {
        "box_code": box_code,
        "excursion_open": excursion_svc.open_flag_for_box(box_code),
        "open_excursions": excursion_svc.open_for_box(box_code),
        "snapshots": excursion_svc.list_snapshots(box_code),
        "hold_view": hold_svc.release_view_for_box(box_code),
        "release_eval": release_svc.evaluate_release(box_code),
        "latest_rejection": release_svc.latest_rejection(box_code),
        "shadow_ledger": release_svc.list_shadow_ledger(box_code, 50),
        "reconcile": release_svc.reconcile_shadows(box_code),
        "logger": dict(logger) if logger else None,
        "intake": dict(intake) if intake else None,
    }


@post("/api/releases/issue")
async def api_release_issue(request: Request, data: dict[str, Any]) -> dict[str, Any]:
    """放行席「尝试放行」写口：未清超温拒回（400 带拒因），争用重复出证 409。"""
    u = _require_write(request)
    box = str(data.get("box_code") or "").strip()
    if not box:
        raise HTTPException(status_code=400, detail="箱号不能为空")
    cert_no = str(data.get("cert_no") or "").strip() or None
    try:
        result = release_svc.issue_formal_release(box, cert_no=cert_no, actor=u["username"])
    except release_svc.ReleaseConflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"ok": True, **result}


@get("/api/releases/read-set")
async def api_release_read_set(request: Request) -> dict[str, Any]:
    _user(request)
    return release_svc.release_read_set()


@get("/api/releases/shadow-ledger")
async def api_release_shadow_ledger(request: Request) -> dict[str, Any]:
    _user(request)
    box = str(request.query_params.get("box") or "").strip() or None
    return {"items": release_svc.list_shadow_ledger(box), "box_code": box}


@get("/api/releases/reconcile")
async def api_release_reconcile(request: Request) -> dict[str, Any]:
    _user(request)
    box = str(request.query_params.get("box") or "").strip() or None
    return release_svc.reconcile_shadows(box)


@post("/api/holds/release")
async def api_hold_release_by_box(request: Request, data: dict[str, Any]) -> dict[str, Any]:
    """扣留岗按箱解除扣留写口；返回的释态灯已联查超温旗。"""
    u = _require_write(request)
    box = str(data.get("box_code") or "").strip()
    if not box:
        raise HTTPException(status_code=400, detail="箱号不能为空")
    try:
        return {"ok": True, **hold_svc.release_for_box(box, u["username"])}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@get("/api/holds/release-view/{box_code:str}")
async def api_hold_release_view(request: Request, box_code: str) -> dict[str, Any]:
    _user(request)
    return hold_svc.release_view_for_box(box_code)


@post("/api/excursions/clear-box")
async def api_excursion_clear_box(request: Request, data: dict[str, Any]) -> dict[str, Any]:
    """清超温写口：关事件 + 清超温键存冷链快照表（同事务）。"""
    u = _require_write(request)
    box = str(data.get("box_code") or "").strip()
    if not box:
        raise HTTPException(status_code=400, detail="箱号不能为空")
    try:
        return {"ok": True, **excursion_svc.clear_open_for_box(box, u["username"])}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@get("/api/excursions/snapshots")
async def api_excursion_snapshots(request: Request) -> dict[str, Any]:
    _user(request)
    box = str(request.query_params.get("box") or "").strip() or None
    return {"items": excursion_svc.list_snapshots(box)}


@post("/api/f12/setup")
async def api_f12_setup(request: Request, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """装配/复位汴苗匣09 现场（race_cs_12 与放行席核验共用）。"""
    u = _require_write(request)
    reset = bool((data or {}).get("reset"))
    case = f12_case.build_bianmiao09(reset=reset, actor=u["username"])
    return {"ok": True, "case": case, "desk": _desk_state(f12_case.BOX_CODE)}


@get("/api/f12/desk/{box_code:str}")
async def api_f12_desk(request: Request, box_code: str) -> dict[str, Any]:
    _user(request)
    return _desk_state(box_code)


def _bind_crud(svc: Any, prefix: str, tag: str) -> list[Callable[..., Any]]:
    @get(prefix, name=f"list_{tag}")
    async def list_items(request: Request) -> dict[str, Any]:
        _user(request)
        return {"items": svc.list_items(), "page": svc.describe_for_page()}

    @get(prefix + "/summary", name=f"summary_{tag}")
    async def summary(request: Request) -> dict[str, Any]:
        _user(request)
        return svc.summarize()

    @get(prefix + "/risks", name=f"risks_{tag}")
    async def risks(request: Request) -> dict[str, Any]:
        _user(request)
        return {
            "risks": svc.list_open_risks(),
            "checklists": [getattr(svc, f"checklist_item_{i:02d}")() for i in range(1, 12)],
        }

    @get(prefix + "/{item_id:int}", name=f"get_{tag}")
    async def get_one(request: Request, item_id: int) -> dict[str, Any]:
        _user(request)
        item = svc.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="记录不存在")
        return {"item": item}

    @post(prefix, name=f"create_{tag}")
    async def create(request: Request, data: dict[str, Any]) -> dict[str, Any]:
        u = _require_write(request)
        try:
            item = svc.create_item(data, u["username"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"item": item}

    @post(prefix + "/{item_id:int}/status", name=f"status_{tag}")
    async def set_status(request: Request, item_id: int, data: dict[str, Any]) -> dict[str, Any]:
        u = _require_write(request)
        try:
            item = svc.update_status(item_id, str(data.get("status") or ""), u["username"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"item": item}

    @get(prefix + "/search", name=f"search_{tag}")
    async def search(request: Request) -> dict[str, Any]:
        _user(request)
        kw = str(request.query_params.get("q") or "")
        return {"items": svc.search_keyword(kw), "q": kw}

    return [list_items, summary, risks, get_one, create, set_status, search]


API_HANDLERS: list[Any] = [
    api_session,
    api_login,
    api_logout,
    api_box_cross,
    api_linkage_overview,
    api_policy,
    api_health,
    api_linkage_evaluate,
    api_release_issue,
    api_release_read_set,
    api_release_shadow_ledger,
    api_release_reconcile,
    api_hold_release_by_box,
    api_hold_release_view,
    api_excursion_clear_box,
    api_excursion_snapshots,
    api_f12_setup,
    api_f12_desk,
    *_bind_crud(lane_svc, "/api/lanes", "lanes"),
    *_bind_crud(intake_svc, "/api/intake", "intake"),
    *_bind_crud(logger_svc, "/api/loggers", "loggers"),
    *_bind_crud(excursion_svc, "/api/excursions", "excursions"),
    *_bind_crud(hold_svc, "/api/holds", "holds"),
    *_bind_crud(release_svc, "/api/releases", "releases"),
    *_bind_crud(seal_svc, "/api/seals", "seals"),
    *_bind_crud(survey_svc, "/api/surveys", "surveys"),
]
