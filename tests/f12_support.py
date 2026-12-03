# -*- coding: utf-8 -*-
"""cs_f12 共享夹具：汴苗匣09 现场。

现场形态（任务给定）：
- 到件为正式收货，记录仪 LOG-BM-09 有效绑箱（修复全程不得改绑）；
- 扣留匣中汴苗匣09 刚解除扣留（hold_box.status=已放，released_at 已写）；
- 超温事件仍为「未关」（超温旗还在），清超温快照尚不存在；
- 尚无任何正式放行证（事故态由失败测自己通过旧写口复现）。

本模块只依赖既有表结构写现场，保证在「未修复代码」上也能完成夹具搭建。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
from db import connect, now_iso  # noqa: E402

BOX = "汴苗匣09"
LOGGER_NO = "LOG-BM-09"
LANE_CODE = "L-B5"
LOT_NO = "LOT-F12-09"


def use_tmp_db(tmp_path: Path, monkeypatch: Any) -> Path:
    """把 db 模块的库路径重定向到 pytest 临时目录（DB_PATH 在 import 时绑定，须改模块全局）。"""
    data_dir = Path(tmp_path) / "csdata"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COLDSPAN_DATA", str(data_dir))
    monkeypatch.setattr(db, "DATA_DIR", data_dir)
    monkeypatch.setattr(db, "DB_PATH", data_dir / "coldspan.sqlite3")
    db.ensure_db()
    return data_dir


def build_bianmiao09(
    *,
    excursion_status: str = "未关",
    hold_status: str = "已放",
    box_code: str = BOX,
) -> dict[str, int]:
    """写入汴苗匣09（或指定箱号）的五表现场，返回 excursion_id / hold_id。"""
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO intake_lot(lot_no, box_code, lane_code, product_sku, qty, status, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (LOT_NO if box_code == BOX else f"LOT-F12-{abs(hash(box_code)) % 100000}",
             box_code, LANE_CODE, "SKU-BM-09", 48, "正式收货", "f12-fixture", ts, ts),
        )
        conn.execute(
            "INSERT INTO logger_bind(box_code, logger_no, status, bound_at, unbound_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (box_code, LOGGER_NO if box_code == BOX else f"LOG-BM-{box_code[-2:]}",
             "有效", ts, None, "f12-fixture", ts, ts),
        )
        closed_at = ts if excursion_status == "已关" else None
        cur_exc = conn.execute(
            "INSERT INTO excursion(box_code, peak_c, threshold_c, status, opened_at, closed_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (box_code, 9.6, 8.0, excursion_status, ts, closed_at, "超温岗", ts, ts),
        )
        exc_id = int(cur_exc.lastrowid)
        released_at = ts if hold_status == "已放" else None
        cur_hold = conn.execute(
            "INSERT INTO hold_box(box_code, reason, status, actor, placed_at, released_at, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (box_code, "汴苗09温区可疑·超温未清即释扣", hold_status, "扣留岗",
             ts, released_at, ts, ts),
        )
        hold_id = int(cur_hold.lastrowid)
        conn.commit()
    return {"excursion_id": exc_id, "hold_id": hold_id}


def certs_for_box(box_code: str = BOX, *, status: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM release_cert WHERE box_code=?"
    args: list[Any] = [box_code]
    if status:
        sql += " AND status=?"
        args.append(status)
    sql += " ORDER BY id"
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def formal_cert_count(box_code: str = BOX) -> int:
    return len(certs_for_box(box_code, status="正式"))


def logger_binding(box_code: str = BOX) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute(
            "SELECT * FROM logger_bind WHERE box_code=? ORDER BY id DESC LIMIT 1",
            (box_code,),
        ).fetchone()
    return dict(r) if r else None


def raw_hold(hold_id: int) -> dict[str, Any]:
    with connect() as conn:
        r = conn.execute("SELECT * FROM hold_box WHERE id=?", (hold_id,)).fetchone()
    return dict(r)
