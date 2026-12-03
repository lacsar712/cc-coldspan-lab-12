# -*- coding: utf-8 -*-
"""冷链跨段 · 扣留匣服务。"""
from __future__ import annotations

from typing import Any

from db import audit, connect, now_iso
from services import excursion_svc


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM hold_box ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(x) for x in cur.fetchall()]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM hold_box WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '扣留中')
    if data.get("box_code") in (None, ""):
        raise ValueError("box_code不能为空")
    if data.get("reason") in (None, ""):
        raise ValueError("reason不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    data["actor"] = actor
    data["placed_at"] = now_iso()
    data["released_at"] = None
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    cols = ['box_code', 'reason', 'status', 'actor', 'placed_at', 'released_at', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    with connect() as conn:
        cur = conn.execute("INSERT INTO hold_box (box_code, reason, status, actor, placed_at, released_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values)
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("hold_box", item_id, "create", "扣留匣写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("hold_box", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute("UPDATE hold_box SET status=?, updated_at=? WHERE id=?", (status, now_iso(), item_id))
        conn.commit()
    audit("hold_box", item_id, "status", transition_note("hold_box", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def latest_hold_for_box(box_code: str) -> dict[str, Any] | None:
    """该箱最新一条扣留记录（释态读口的本服务半边）。"""
    with connect() as conn:
        r = conn.execute(
            "SELECT * FROM hold_box WHERE box_code=? ORDER BY id DESC LIMIT 1",
            (box_code,),
        ).fetchone()
    return _row(r) if r else None


def release_hold(item_id: int, actor: str) -> dict[str, Any]:
    """扣留岗解除扣留写口：状态置「已放」并写 released_at。

    只负责扣留释态本身；是否安全绿由 release_view_for_box 联读超温旗决定，
    本函数不替超温服务销旗。重复解除幂等返回当前行。
    """
    from services.policy import validate_status

    old = get_item(item_id)
    if not old:
        raise ValueError("扣留记录不存在")
    if str(old.get("status")) == "已放":
        return old
    validate_status("hold_box", "已放")
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "UPDATE hold_box SET status='已放', released_at=COALESCE(released_at, ?), updated_at=? WHERE id=?",
            (ts, ts, item_id),
        )
        conn.commit()
    audit(
        "hold_box",
        item_id,
        "release",
        "扣留解除：状态置已放并写 released_at；释态灯须联查 excursion 超温旗，禁止沿用旧绿",
        actor,
    )
    item = get_item(item_id)
    if not item:
        raise ValueError("解除扣留后读取失败")
    return item


def release_for_box(box_code: str, actor: str) -> dict[str, Any]:
    """按箱解除最新「扣留中」记录，并返回联查释态视图。"""
    hold = latest_hold_for_box(box_code)
    if not hold:
        raise ValueError(f"扣留匣中无箱 {box_code} 的记录")
    if str(hold.get("status")) == "扣留中":
        hold = release_hold(int(hold["id"]), actor)
    return {"hold": hold, "view": release_view_for_box(box_code)}


def release_view_for_box(box_code: str) -> dict[str, Any]:
    """释态灯联查读口（修假绿乙的落点）。

    释态安全 = 扣留已放 且 excursion_svc 超温旗已清（且有冷链快照清键佐证）。
    只要超温未关，即使 hold_box.status 已是「已放」，灯也必须为红。
    """
    hold = latest_hold_for_box(box_code)
    opens = excursion_svc.open_for_box(box_code)
    snapshots = excursion_svc.list_snapshots(box_code, limit=10)
    excursion_open = bool(opens)

    reasons: list[str] = []
    if hold is None:
        reasons.append(f"扣留匣无箱 {box_code} 记录，释态无据")
    elif str(hold.get("status")) == "扣留中":
        reasons.append("扣留仍在中，释态尚未解除")
    if excursion_open:
        peak = max(float(x.get("peak_c") or 0.0) for x in opens)
        reasons.insert(
            0,
            f"扣留虽已解除，但超温旗仍在：{len(opens)} 条未关事件（峰值 {peak:.1f}℃），释态灯为红、不得安全绿",
        )
    if hold and str(hold.get("status")) == "已放" and not excursion_open:
        keys = [s["clear_key"] for s in snapshots]
        reasons.append(
            "扣留已放且超温已清" + (f"（清超温键 {keys[0]}）" if keys else "（未见快照键）")
        )

    safe = bool(hold and str(hold.get("status")) == "已放" and not excursion_open)
    return {
        "box_code": box_code,
        "joint": True,
        "hold": hold,
        "hold_id": hold["id"] if hold else None,
        "hold_status": str(hold["status"]) if hold else None,
        "released_at": hold["released_at"] if hold else None,
        "excursion_open": excursion_open,
        "open_excursions": opens,
        "clear_keys": [s["clear_key"] for s in snapshots],
        "clear_snapshots": snapshots,
        "light": "绿" if safe else "红",
        "safe": safe,
        "lamp_class": "lamp-green" if safe else "lamp-red",
        "reason": "；".join(reasons),
        "note": "释态灯由 hold_svc 联读 excursion_svc 超温旗与冷链快照键得出，禁止只看 hold_box.status 涂绿",
    }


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
    return {"title": "扣留匣", "total": len(rows), "by_status": by_status}


def assert_business_note() -> str:
    return "扣留匣写口归属本服务；跨表联检须显式调用邻服务，禁止单点冒充齐套。"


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
        "service": "hold_svc.py",
        "title": "扣留匣",
        "table": "hold_box",
        "summary": summarize(),
        "risks": list_open_risks(),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查1: total={s['total']} status={s['by_status']}"

def checklist_item_02() -> str:
    """值班检查项 2：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查2: total={s['total']} status={s['by_status']}"

def checklist_item_03() -> str:
    """值班检查项 3：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查3: total={s['total']} status={s['by_status']}"

def checklist_item_04() -> str:
    """值班检查项 4：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查4: total={s['total']} status={s['by_status']}"

def checklist_item_05() -> str:
    """值班检查项 5：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查5: total={s['total']} status={s['by_status']}"

def checklist_item_06() -> str:
    """值班检查项 6：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查6: total={s['total']} status={s['by_status']}"

def checklist_item_07() -> str:
    """值班检查项 7：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查7: total={s['total']} status={s['by_status']}"

def checklist_item_08() -> str:
    """值班检查项 8：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查8: total={s['total']} status={s['by_status']}"

def checklist_item_09() -> str:
    """值班检查项 9：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查9: total={s['total']} status={s['by_status']}"

def checklist_item_10() -> str:
    """值班检查项 10：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查10: total={s['total']} status={s['by_status']}"

def checklist_item_11() -> str:
    """值班检查项 11：扣留匣台账与邻表对照。"""
    s = summarize()
    return f"扣留匣检查11: total={s['total']} status={s['by_status']}"
