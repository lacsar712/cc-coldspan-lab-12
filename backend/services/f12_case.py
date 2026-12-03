# -*- coding: utf-8 -*-
"""cs_f12 汴苗匣09 现场装配（测试夹具与并发脚本/HTTP 复位共用同一真实现场）。

现场：到件正式收货 + LOG-BM-09 有效绑箱（修复不动绑箱）+ 超温未关 +
扣留已放（刚解除）+ 无正式证。这正是「释扣带超温」的事故临界态。
"""
from __future__ import annotations

from typing import Any

from db import audit, connect, ensure_db, now_iso

BOX_CODE = "汴苗匣09"
LOT_NO = "LOT-F12-09"
LOGGER_NO = "LOG-BM-09"
LANE_CODE = "L-B5"


def _box_exists(conn: Any, box_code: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM intake_lot WHERE box_code=? LIMIT 1", (box_code,)
        ).fetchone()
    )


def build_bianmiao09(*, reset: bool = False, actor: str = "f12-fixture") -> dict[str, Any]:
    """幂等装配汴苗匣09 现场；reset=True 先清该箱全部 f12 台账再重建。"""
    ensure_db()
    ts = now_iso()
    with connect() as conn:
        if reset:
            for table in (
                "bypass_ledger",
                "cold_chain_snapshot",
                "release_cert",
                "excursion",
                "hold_box",
                "logger_bind",
                "intake_lot",
            ):
                conn.execute(f"DELETE FROM {table} WHERE box_code=?", (BOX_CODE,))
            conn.commit()
        elif _box_exists(conn, BOX_CODE):
            return {"box_code": BOX_CODE, "already": True, "reset": False}

        conn.execute(
            "INSERT INTO intake_lot"
            "(lot_no, box_code, lane_code, product_sku, qty, status, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (LOT_NO, BOX_CODE, LANE_CODE, "SKU-BM-09", 48, "正式收货", actor, ts, ts),
        )
        conn.execute(
            "INSERT INTO logger_bind"
            "(box_code, logger_no, status, bound_at, unbound_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (BOX_CODE, LOGGER_NO, "有效", ts, None, actor, ts, ts),
        )
        cur_exc = conn.execute(
            "INSERT INTO excursion"
            "(box_code, peak_c, threshold_c, status, opened_at, closed_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (BOX_CODE, 9.6, 8.0, "未关", ts, None, "超温岗", ts, ts),
        )
        excursion_id = int(cur_exc.lastrowid)
        cur_hold = conn.execute(
            "INSERT INTO hold_box"
            "(box_code, reason, status, actor, placed_at, released_at, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                BOX_CODE,
                "汴苗09温区可疑·超温未清即释扣",
                "已放",
                "扣留岗",
                ts,
                ts,
                actor,
                ts,
            ),
        )
        hold_id = int(cur_hold.lastrowid)
        conn.commit()

    audit(
        "f12_case",
        hold_id,
        "seed",
        f"装配 cs_f12 现场 {BOX_CODE}：扣留已放、超温#{excursion_id} 未关、{LOGGER_NO} 有效绑箱",
        actor,
    )
    return {
        "box_code": BOX_CODE,
        "already": False,
        "reset": reset,
        "excursion_id": excursion_id,
        "hold_id": hold_id,
        "logger_no": LOGGER_NO,
    }


# 启动种子用的幂等别名。
ensure_bianmiao09 = build_bianmiao09
