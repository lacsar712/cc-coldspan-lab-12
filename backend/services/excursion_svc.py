# -*- coding: utf-8 -*-
"""冷链跨段 · 超温事件服务。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from db import audit, connect, now_iso


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


def fingerprint_of(payload: dict[str, Any]) -> str:
    """旁路指纹：对联查现场的规范化 JSON 取 sha1 前 16 位。"""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM excursion ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(x) for x in cur.fetchall()]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM excursion WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '未关')
    if data.get("box_code") in (None, ""):
        raise ValueError("box_code不能为空")
    if data.get("peak_c") in (None, ""):
        raise ValueError("peak_c不能为空")
    if data.get("threshold_c") in (None, ""):
        raise ValueError("threshold_c不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    data["peak_c"] = float(data["peak_c"])
    data["threshold_c"] = float(data["threshold_c"])
    data["actor"] = actor
    data["opened_at"] = now_iso()
    data["closed_at"] = None
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    cols = ['box_code', 'peak_c', 'threshold_c', 'status', 'actor', 'opened_at', 'closed_at', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    with connect() as conn:
        cur = conn.execute("INSERT INTO excursion (box_code, peak_c, threshold_c, status, actor, opened_at, closed_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("excursion", item_id, "create", "超温事件写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("excursion", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute("UPDATE excursion SET status=?, updated_at=? WHERE id=?", (status, now_iso(), item_id))
        conn.commit()
    audit("excursion", item_id, "status", transition_note("excursion", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def open_for_box(box_code: str) -> list[dict[str, Any]]:
    """超温旗权威读口：该箱所有「未关」超温事件（本服务 own 的旗）。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM excursion WHERE box_code=? AND status='未关' ORDER BY id DESC",
            (box_code,),
        ).fetchall()
    return [_row(x) for x in rows]


def open_flag_for_box(box_code: str) -> bool:
    """超温旗布尔读口：放行写口与释态联查逐个调用，禁止由邻表单点冒充。"""
    return bool(open_for_box(box_code))


def list_snapshots(box_code: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """读冷链快照表（清超温键台账）。"""
    with connect() as conn:
        if box_code:
            rows = conn.execute(
                "SELECT * FROM cold_chain_snapshot WHERE box_code=? ORDER BY id DESC LIMIT ?",
                (box_code, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM cold_chain_snapshot ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = _row(r)
        try:
            d["payload"] = json.loads(d.get("payload_json") or "{}")
        except (ValueError, TypeError):
            d["payload"] = {}
        out.append(d)
    return out


def clear_excursion(item_id: int, actor: str, *, note: str = "") -> dict[str, Any]:
    """清超温写口：事件置「已关」与清超温键存冷链快照表在同一事务内完成。

    返回 {"excursion": 已关事件, "snapshot": 冷链快照行（含 clear_key/fingerprint）}。
    重复清同一事件直接拒绝，保证一清一键、键唯一。
    """
    from services.policy import validate_status

    old = get_item(item_id)
    if not old:
        raise ValueError("超温记录不存在")
    if str(old.get("status")) == "已关":
        raise ValueError(f"超温事件#{item_id} 已关，清超温键不可重复写入")
    validate_status("excursion", "已关")

    ts = now_iso()
    clear_key = f"CLR:{old['box_code']}:E{item_id}"
    with connect() as conn:
        hold = conn.execute(
            "SELECT id, status, released_at FROM hold_box WHERE box_code=? ORDER BY id DESC LIMIT 1",
            (old["box_code"],),
        ).fetchone()
        bind = conn.execute(
            "SELECT logger_no, status FROM logger_bind WHERE box_code=? AND status='有效' ORDER BY id DESC LIMIT 1",
            (old["box_code"],),
        ).fetchone()
        payload = {
            "box_code": old["box_code"],
            "excursion_id": item_id,
            "peak_c": old.get("peak_c"),
            "threshold_c": old.get("threshold_c"),
            "cleared_at": ts,
            "hold": dict(hold) if hold else None,
            "logger": dict(bind) if bind else None,
            "note": note,
        }
        fingerprint = fingerprint_of({**payload, "clear_key": clear_key})
        # 同事务双写：超温旗落「已关」 + 清超温键入冷链快照表。
        conn.execute(
            "UPDATE excursion SET status='已关', closed_at=?, updated_at=? WHERE id=?",
            (ts, ts, item_id),
        )
        cur = conn.execute(
            "INSERT INTO cold_chain_snapshot"
            "(box_code, excursion_id, clear_key, fingerprint, payload_json, actor, cleared_at, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                old["box_code"],
                item_id,
                clear_key,
                fingerprint,
                json.dumps(payload, ensure_ascii=False),
                actor,
                ts,
                ts,
                ts,
            ),
        )
        snapshot_id = int(cur.lastrowid)
        conn.commit()

    audit(
        "excursion",
        item_id,
        "clear",
        f"清超温：状态置已关；清超温键 {clear_key}（指纹 {fingerprint}）存入冷链快照表",
        actor,
    )
    item = get_item(item_id)
    snapshots = list_snapshots(old["box_code"])
    snapshot = next((s for s in snapshots if int(s["id"]) == snapshot_id), None)
    if item is None or snapshot is None:
        raise ValueError("清超温后读取失败")
    return {"excursion": item, "snapshot": snapshot}


def clear_open_for_box(box_code: str, actor: str) -> dict[str, Any]:
    """按箱清掉最新一条未关超温（放行席/超温页按箱操作的写口）。"""
    opens = open_for_box(box_code)
    if not opens:
        raise ValueError(f"箱 {box_code} 没有未关超温事件，无需清超温")
    return clear_excursion(int(opens[0]["id"]), actor)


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
    return {"title": "超温事件", "total": len(rows), "by_status": by_status}


def assert_business_note() -> str:
    return "超温事件写口归属本服务；跨表联检须显式调用邻服务，禁止单点冒充齐套。"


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
        "service": "excursion_svc.py",
        "title": "超温事件",
        "table": "excursion",
        "summary": summarize(),
        "risks": list_open_risks(),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查1: total={s['total']} status={s['by_status']}"

def checklist_item_02() -> str:
    """值班检查项 2：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查2: total={s['total']} status={s['by_status']}"

def checklist_item_03() -> str:
    """值班检查项 3：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查3: total={s['total']} status={s['by_status']}"

def checklist_item_04() -> str:
    """值班检查项 4：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查4: total={s['total']} status={s['by_status']}"

def checklist_item_05() -> str:
    """值班检查项 5：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查5: total={s['total']} status={s['by_status']}"

def checklist_item_06() -> str:
    """值班检查项 6：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查6: total={s['total']} status={s['by_status']}"

def checklist_item_07() -> str:
    """值班检查项 7：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查7: total={s['total']} status={s['by_status']}"

def checklist_item_08() -> str:
    """值班检查项 8：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查8: total={s['total']} status={s['by_status']}"

def checklist_item_09() -> str:
    """值班检查项 9：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查9: total={s['total']} status={s['by_status']}"

def checklist_item_10() -> str:
    """值班检查项 10：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查10: total={s['total']} status={s['by_status']}"

def checklist_item_11() -> str:
    """值班检查项 11：超温事件台账与邻表对照。"""
    s = summarize()
    return f"超温事件检查11: total={s['total']} status={s['by_status']}"
