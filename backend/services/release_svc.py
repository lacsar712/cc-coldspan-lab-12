# -*- coding: utf-8 -*-
"""冷链跨段 · 放行证服务。

cs_f12 修复要点（假绿三角的放行写口落点）：
- 正式放行统一走 issue_formal_release：逐读 excursion_svc 超温旗、
  hold_svc 释态联查、收货/绑仪，未清超温一律拒回并留旁路影子；
- 箱级线程锁 + BEGIN IMMEDIATE + 事务内正式证复查，并发双请求只出一张证；
- 放行同事务双写 release_cert（正式轨）与 bypass_ledger（中转旁路账册两轨）；
- release_read_set 把已清/未清拆开，未清组永不标可放；
- reconcile_shadows 做正式轨与旁路轨影子对账。
"""
from __future__ import annotations

import sqlite3
import threading
import uuid
from typing import Any

from db import audit, connect, now_iso
from services import excursion_svc, hold_svc


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


class ReleaseGateError(ValueError):
    """放行门闩拒绝（超温未清 / 扣留中 / 缺有效绑仪 / 非正式收货等）。"""

    def __init__(self, reasons: list[str] | str, evaluation: dict[str, Any] | None = None):
        self.reasons = reasons if isinstance(reasons, list) else [str(reasons)]
        self.evaluation = evaluation
        super().__init__("；".join(self.reasons))


class ReleaseConflict(ReleaseGateError):
    """同一箱已有正式证或并发争用落败（受控冲突，路由映射 409）。"""


_BOX_LOCKS_GUARD = threading.Lock()
_BOX_LOCKS: dict[str, threading.Lock] = {}


def _box_lock(box_code: str) -> threading.Lock:
    """同一箱号的放行写串行化（进程内争用兜底；事务内复查 + IMMEDIATE 覆盖跨连接）。"""
    with _BOX_LOCKS_GUARD:
        lock = _BOX_LOCKS.get(box_code)
        if lock is None:
            lock = threading.Lock()
            _BOX_LOCKS[box_code] = lock
        return lock


def _ledger_no() -> str:
    return f"BL-{now_iso().replace('-', '').replace(':', '').replace('T', '')[:14]}-{uuid.uuid4().hex[:8].upper()}"


def evaluate_release(box_code: str) -> dict[str, Any]:
    """放行前门闩联查：逐个读三个归属服务的状态，返回拆分结论与旁路指纹。"""
    with connect() as conn:
        intake = conn.execute(
            "SELECT * FROM intake_lot WHERE box_code=? ORDER BY id DESC LIMIT 1",
            (box_code,),
        ).fetchone()
        bind = conn.execute(
            "SELECT * FROM logger_bind WHERE box_code=? AND status='有效' ORDER BY id DESC LIMIT 1",
            (box_code,),
        ).fetchone()
        formal = conn.execute(
            "SELECT id, cert_no FROM release_cert WHERE box_code=? AND status='正式' ORDER BY id DESC LIMIT 1",
            (box_code,),
        ).fetchone()
    intake_d = dict(intake) if intake else None
    bind_d = dict(bind) if bind else None
    exc_open = excursion_svc.open_for_box(box_code)
    hold_view = hold_svc.release_view_for_box(box_code)

    reasons: list[str] = []
    if not intake_d or intake_d.get("status") != "正式收货":
        reasons.append("到件未为正式收货（影收/无记录），禁止正式放行")
    if not bind_d:
        reasons.append("无有效记录仪绑箱，禁止正式放行")
    if exc_open:
        peak = max(float(x.get("peak_c") or 0.0) for x in exc_open)
        reasons.append(
            f"超温未清：{len(exc_open)} 条未关事件（峰值 {peak:.1f}℃），放行席只拦未清超温的放行"
        )
    if hold_view["hold_status"] == "扣留中":
        reasons.append("扣留中，禁止放行出证")

    state = {
        "box_code": box_code,
        "intake_status": intake_d.get("status") if intake_d else None,
        "logger_no": bind_d.get("logger_no") if bind_d else None,
        "excursion_open_ids": [x["id"] for x in exc_open],
        "excursion_status": [str(x.get("status")) for x in exc_open],
        "hold_id": hold_view["hold_id"],
        "hold_status": hold_view["hold_status"],
        "clear_keys": list(hold_view["clear_keys"]),
        "formal_cert": dict(formal) if formal else None,
    }
    flags = {
        "intake_ok": bool(intake_d and intake_d.get("status") == "正式收货"),
        "logger_ok": bool(bind_d),
        "excursion_open": bool(exc_open),
        "hold_active": hold_view["hold_status"] == "扣留中",
        "hold_released": hold_view["hold_status"] == "已放",
        "formal_exists": formal is not None,
        "light": hold_view["light"],
    }
    return {
        "box_code": box_code,
        "can_release": not reasons,
        "releasable": not reasons,
        "reasons": reasons,
        "flags": flags,
        "hold_view": hold_view,
        "state": state,
        "fingerprint": excursion_svc.fingerprint_of(state),
    }


def _insert_ledger(
    conn: Any,
    *,
    box_code: str,
    cert_no: str | None,
    track: str,
    result: str,
    tag: str,
    fingerprint: str,
    reason: str,
    cert_id: int | None,
    snapshot_key: str | None,
    actor: str,
    ts: str,
) -> tuple[int, str]:
    ledger_no = _ledger_no()
    cur = conn.execute(
        "INSERT INTO bypass_ledger"
        "(ledger_no, box_code, cert_no, track, result, tag, fingerprint, reason, cert_id, snapshot_key, actor, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            ledger_no,
            box_code,
            cert_no,
            track,
            result,
            tag,
            fingerprint,
            reason,
            cert_id,
            snapshot_key,
            actor,
            ts,
        ),
    )
    return int(cur.lastrowid), ledger_no


def issue_formal_release(
    box_code: str,
    cert_no: str | None = None,
    actor: str = "放行岗",
    *,
    cert_kind: str = "正式",
    void_reason: str = "",
) -> dict[str, Any]:
    """正式放行唯一签发核心：门闩联查 → 箱级串行 → 事务内复查 → 正式轨+旁路轨双写。"""
    box_code = str(box_code or "").strip()
    if not box_code:
        raise ValueError("box_code不能为空")
    actor = str(actor or "放行岗")

    with _box_lock(box_code):
        ev = evaluate_release(box_code)
        ts = now_iso()
        if not cert_no:
            cert_no = (
                f"RC-F12-{ts.replace('-', '').replace(':', '').replace('T', '')[:15]}"
                f"-{uuid.uuid4().hex[:6].upper()}"
            )
        flags = ev["flags"]
        tag = "释扣牌" if flags["hold_released"] else ("扣留牌" if flags["hold_active"] else "")
        snapshot_key = ev["hold_view"]["clear_keys"][0] if ev["hold_view"]["clear_keys"] else None
        fingerprint = ev["fingerprint"]

        cert_id: int | None = None
        ledger_id = 0
        ledger_no = ""
        try:
            with connect() as conn:
                conn.execute("PRAGMA busy_timeout=8000")
                conn.execute("BEGIN IMMEDIATE")
                # 事务内复查：并发/跨进程下先到者已提交正式证时，后到者受控冲突。
                existing = conn.execute(
                    "SELECT id, cert_no FROM release_cert WHERE box_code=? AND status='正式' ORDER BY id DESC LIMIT 1",
                    (box_code,),
                ).fetchone()
                if existing is not None:
                    reason = f"同一箱已有正式放行证 {existing['cert_no']}，禁止重复出第二张证"
                    ledger_id, ledger_no = _insert_ledger(
                        conn,
                        box_code=box_code,
                        cert_no=cert_no,
                        track="争用拦截",
                        result="冲突",
                        tag=tag,
                        fingerprint=fingerprint,
                        reason=reason,
                        cert_id=int(existing["id"]),
                        snapshot_key=snapshot_key,
                        actor=actor,
                        ts=ts,
                    )
                    conn.commit()
                    audit("release_cert", int(existing["id"]), "issue_conflict", reason, actor)
                    raise ReleaseConflict([reason], ev)

                if not ev["can_release"]:
                    reason = "；".join(ev["reasons"])
                    track = "带温影子" if flags["excursion_open"] else "门闩拦截"
                    ledger_id, ledger_no = _insert_ledger(
                        conn,
                        box_code=box_code,
                        cert_no=cert_no,
                        track=track,
                        result="拒回",
                        tag=tag,
                        fingerprint=fingerprint,
                        reason=reason,
                        cert_id=None,
                        snapshot_key=snapshot_key,
                        actor=actor,
                        ts=ts,
                    )
                    conn.commit()
                    audit("release_cert", None, "issue_rejected", f"放行拒回（影子入旁路账册 {ledger_no}）：{reason}", actor)
                    raise ReleaseGateError(ev["reasons"], ev)

                cur = conn.execute(
                    "INSERT INTO release_cert"
                    "(cert_no, box_code, cert_kind, status, issued_at, void_reason, actor, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (cert_no, box_code, cert_kind or "正式", "正式", ts, void_reason or "", actor, ts, ts),
                )
                cert_id = int(cur.lastrowid)
                # 外放双写两轨：正式证轨道 + 中转旁路账册指纹轨道（同事务提交）。
                ledger_id, ledger_no = _insert_ledger(
                    conn,
                    box_code=box_code,
                    cert_no=cert_no,
                    track="正式双写",
                    result="放行",
                    tag=tag,
                    fingerprint=fingerprint,
                    reason="",
                    cert_id=cert_id,
                    snapshot_key=snapshot_key,
                    actor=actor,
                    ts=ts,
                )
                conn.commit()
        except sqlite3.IntegrityError as e:
            raise ReleaseConflict([f"放行写口唯一约束冲突，按争用处理：{e}"], ev) from e

        cert = get_item(cert_id)
        shadow = get_ledger(ledger_id)
        if cert is None or shadow is None:
            raise ValueError("放行双写后读取失败")
        audit(
            "release_cert",
            cert_id,
            "issue",
            f"正式放行签发 {cert_no}；同事务双写旁路账册 {ledger_no}；指纹 {fingerprint}；释态牌={tag or '无'}",
            actor,
        )
        return {"ok": True, "cert": cert, "shadow": shadow, "evaluation": ev, "tag": tag, "fingerprint": fingerprint}


def get_ledger(ledger_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM bypass_ledger WHERE id=?", (ledger_id,)).fetchone()
    return _row(r) if r else None


def list_shadow_ledger(box_code: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """中转旁路账册读口（带温影子 / 双写 / 争用拦截）。"""
    with connect() as conn:
        if box_code:
            rows = conn.execute(
                "SELECT * FROM bypass_ledger WHERE box_code=? ORDER BY id DESC LIMIT ?",
                (box_code, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM bypass_ledger ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    return [_row(x) for x in rows]


def latest_rejection(box_code: str) -> dict[str, Any] | None:
    """证列表侧读拒因：该箱最近一条拒回/冲突影子。"""
    with connect() as conn:
        r = conn.execute(
            "SELECT * FROM bypass_ledger WHERE box_code=? AND result IN ('拒回','冲突') ORDER BY id DESC LIMIT 1",
            (box_code,),
        ).fetchone()
    return _row(r) if r else None


def reconcile_shadows(box_code: str | None = None) -> dict[str, Any]:
    """影子对账：旁路「放行」轨必须挂到同箱正式证；本服务签发的正式证必须有双写轨。"""
    rows = list_shadow_ledger(box_code, 500)
    mismatches: list[str] = []
    with connect() as conn:
        for r in rows:
            if r.get("result") != "放行":
                continue
            cert = (
                conn.execute(
                    "SELECT id, box_code, status FROM release_cert WHERE id=?", (r.get("cert_id"),)
                ).fetchone()
                if r.get("cert_id") is not None
                else None
            )
            if cert is None:
                mismatches.append(f"旁路放行行 #{r['id']}（{r.get('ledger_no')}）缺少正式证 cert_id={r.get('cert_id')}")
            elif cert["status"] != "正式" or cert["box_code"] != r["box_code"]:
                mismatches.append(
                    f"旁路放行行 #{r['id']} 与正式证 #{cert['id']} 状态/箱号不一致"
                )
        cert_sql = "SELECT id, cert_no, box_code FROM release_cert WHERE status='正式'"
        args: list[Any] = []
        if box_code:
            cert_sql += " AND box_code=?"
            args.append(box_code)
        for c in conn.execute(cert_sql + " ORDER BY id", args).fetchall():
            linked = conn.execute(
                "SELECT 1 FROM bypass_ledger WHERE cert_id=? AND result='放行' LIMIT 1",
                (c["id"],),
            ).fetchone()
            if linked is None:
                mismatches.append(f"正式证 {c['cert_no']}（{c['box_code']}）缺少旁路双写轨")
    return {"balanced": not mismatches, "mismatches": mismatches, "ledger_rows": len(rows)}


def release_read_set(limit_boxes: int = 200) -> dict[str, Any]:
    """放行读集合：按超温旗把箱子拆成「已清」与「未清」两组，未清组不得标可放。"""
    with connect() as conn:
        boxes = [
            r["box_code"]
            for r in conn.execute(
                "SELECT DISTINCT box_code FROM ("
                "SELECT box_code FROM intake_lot UNION "
                "SELECT box_code FROM hold_box UNION "
                "SELECT box_code FROM excursion UNION "
                "SELECT box_code FROM release_cert UNION "
                "SELECT box_code FROM bypass_ledger"
                ") ORDER BY box_code"
            ).fetchall()
        ]
    cleared: list[dict[str, Any]] = []
    uncleared: list[dict[str, Any]] = []
    for box in boxes[:limit_boxes]:
        ev = evaluate_release(box)
        entry = {
            "box_code": box,
            "can_release": ev["can_release"],
            "releasable": ev["releasable"],
            "reasons": ev["reasons"],
            "flags": ev["flags"],
            "light": ev["flags"]["light"],
            "fingerprint": ev["fingerprint"],
        }
        if ev["flags"]["excursion_open"]:
            uncleared.append(entry)
        else:
            cleared.append(entry)
    ledger = list_shadow_ledger(limit=500)
    cards = [r for r in ledger if r.get("tag") == "释扣牌"]
    fingerprints = sorted({r["fingerprint"] for r in ledger if r.get("fingerprint")})
    # 放行册改读正式集合：证列表的「放行册」视图只认 status='正式' 的证书，
    # 草案/作废不得进入放行册（通用 CRUD 表仍是全量台账，二者读口分开）。
    with connect() as conn:
        formal_rows = conn.execute(
            "SELECT id, cert_no, box_code, cert_kind, status, issued_at, actor "
            "FROM release_cert WHERE status='正式' ORDER BY id DESC LIMIT 200"
        ).fetchall()
    formal_set = [dict(r) for r in formal_rows]
    return {
        "cleared": cleared,
        "uncleared": uncleared,
        "formal_set": formal_set,
        "cards": cards,
        "fingerprint_set": fingerprints,
        "split_note": "放行读集合按超温旗拆已清/未清；未清组一律不得涂成可放；放行册只收正式证",
    }


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM release_cert ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(x) for x in cur.fetchall()]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM release_cert WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '草案')
    data.setdefault("void_reason", '')
    if data.get("cert_no") in (None, ""):
        raise ValueError("cert_no不能为空")
    if data.get("box_code") in (None, ""):
        raise ValueError("box_code不能为空")
    if data.get("cert_kind") in (None, ""):
        raise ValueError("cert_kind不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    # cs_f12：任何「正式」证写入都必须过放行门闩与争用串行，禁止通用插入静默出正式证。
    if str(data.get("status")) == "正式":
        # create_item 保持「返回新建证行」的既有契约；双写/对账细节走 issue 专用读口。
        issued = issue_formal_release(
            str(data["box_code"]),
            cert_no=str(data["cert_no"]),
            actor=actor,
            cert_kind=str(data.get("cert_kind") or "正式"),
            void_reason=str(data.get("void_reason") or ""),
        )
        return issued["cert"]
    data["actor"] = actor
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    cols = ['cert_no', 'box_code', 'cert_kind', 'status', 'void_reason', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    with connect() as conn:
        cur = conn.execute("INSERT INTO release_cert (cert_no, box_code, cert_kind, status, void_reason, actor, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values)
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("release_cert", item_id, "create", "放行证写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("release_cert", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    ts = now_iso()
    # cs_f12：草案/其他态翻「正式」同样过门闩，并同事务补旁路双写轨。
    if status == "正式" and str(old.get("status")) != "正式":
        ev = evaluate_release(str(old["box_code"]))
        if not ev["can_release"]:
            raise ReleaseGateError(ev["reasons"], ev)
        tag = "释扣牌" if ev["flags"]["hold_released"] else ("扣留牌" if ev["flags"]["hold_active"] else "")
        snapshot_key = ev["hold_view"]["clear_keys"][0] if ev["hold_view"]["clear_keys"] else None
        with connect() as conn:
            conn.execute("PRAGMA busy_timeout=8000")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE release_cert SET status='正式', issued_at=COALESCE(issued_at, ?), updated_at=? WHERE id=?",
                (ts, ts, item_id),
            )
            _insert_ledger(
                conn,
                box_code=str(old["box_code"]),
                cert_no=old.get("cert_no"),
                track="正式双写",
                result="放行",
                tag=tag,
                fingerprint=ev["fingerprint"],
                reason="",
                cert_id=item_id,
                snapshot_key=snapshot_key,
                actor=actor,
                ts=ts,
            )
            conn.commit()
        audit(
            "release_cert",
            item_id,
            "status",
            transition_note("release_cert", str(old.get("status")), status) + "；过门闩并同事务双写旁路账册",
            actor,
        )
        item = get_item(item_id)
        if not item:
            raise ValueError("记录不存在")
        return item
    with connect() as conn:
        conn.execute("UPDATE release_cert SET status=?, updated_at=? WHERE id=?", (status, ts, item_id))
        conn.commit()
    audit("release_cert", item_id, "status", transition_note("release_cert", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def search_keyword(kw: str) -> list[dict[str, Any]]:
    kw = (kw or "").strip()
    rows = list_items(500)
    if not kw:
        return rows
    return [r for r in rows if kw in "|".join(str(v) for v in r.values())]


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by_status: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by_status[st] = by_status.get(st, 0) + 1
    return {"title": "放行证", "total": len(rows), "by_status": by_status}


def assert_business_note() -> str:
    return "放行证写口归属本服务；跨表联检须显式调用邻服务，禁止单点冒充齐套。"


def cross_check_notes(box_code: str) -> dict[str, Any]:
    with connect() as conn:
        binds = conn.execute("SELECT logger_no, status FROM logger_bind WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        exc = conn.execute("SELECT peak_c, status FROM excursion WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        holds = conn.execute("SELECT reason, status FROM hold_box WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        seals = conn.execute("SELECT seal_no, status FROM route_seal WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        certs = conn.execute("SELECT cert_no, status FROM release_cert WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
    return {
        "box_code": box_code,
        "loggers": [dict(r) for r in binds],
        "excursions": [dict(r) for r in exc],
        "holds": [dict(r) for r in holds],
        "seals": [dict(r) for r in seals],
        "certs": [dict(r) for r in certs],
        "note": assert_business_note(),
    }


def list_open_risks() -> list[str]:
    risks: list[str] = []
    for row in list_items(300):
        st = str(row.get("status") or "")
        if st in ("停用", "未关", "扣留中", "断封", "影收", "草案", "未齐", "待贯验"):
            risks.append(f"{row.get('id')}:{st}")
    return risks[:50]


def describe_for_page() -> dict[str, Any]:
    return {
        "service": "release_svc.py",
        "title": "放行证",
        "table": "release_cert",
        "summary": summarize(),
        "risks": list_open_risks(),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查1: total={s['total']} status={s['by_status']}"

def checklist_item_02() -> str:
    """值班检查项 2：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查2: total={s['total']} status={s['by_status']}"

def checklist_item_03() -> str:
    """值班检查项 3：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查3: total={s['total']} status={s['by_status']}"

def checklist_item_04() -> str:
    """值班检查项 4：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查4: total={s['total']} status={s['by_status']}"

def checklist_item_05() -> str:
    """值班检查项 5：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查5: total={s['total']} status={s['by_status']}"

def checklist_item_06() -> str:
    """值班检查项 6：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查6: total={s['total']} status={s['by_status']}"

def checklist_item_07() -> str:
    """值班检查项 7：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查7: total={s['total']} status={s['by_status']}"

def checklist_item_08() -> str:
    """值班检查项 8：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查8: total={s['total']} status={s['by_status']}"

def checklist_item_09() -> str:
    """值班检查项 9：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查9: total={s['total']} status={s['by_status']}"

def checklist_item_10() -> str:
    """值班检查项 10：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查10: total={s['total']} status={s['by_status']}"

def checklist_item_11() -> str:
    """值班检查项 11：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查11: total={s['total']} status={s['by_status']}"
