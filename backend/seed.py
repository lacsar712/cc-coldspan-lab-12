# -*- coding: utf-8 -*-
"""Seed sample cold-chain lots for 冷链跨段."""
from __future__ import annotations

import hashlib
import json

from db import connect, ensure_db, now_iso


def seed_data() -> None:
    ensure_db()
    with connect() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM lane_zone").fetchone()["c"]
        if n:
            return
        ts = now_iso()
        lanes = [
            ("L-A2", "A2冷冻廊", -20.0, "启用", "疫苗主廊"),
            ("L-B5", "B5冷藏廊", 2.0, "启用", "普通冷藏"),
            ("L-C1", "C1停用廊", 5.0, "停用", "检修中"),
            ("L-D9", "D9深冷廊", -70.0, "启用", "超低温"),
            ("L-E3", "E3过渡廊", 8.0, "启用", "短驳"),
        ]
        for code, name, temp, st, note in lanes:
            conn.execute(
                "INSERT INTO lane_zone(lane_code, zone_name, temp_set_c, status, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (code, name, temp, st, note, ts, ts),
            )
        boxes = [
            ("BOX-海岚01", "L-A2", "SKU-VAX-9", 120, "正式收货", "LOG-9001"),
            ("BOX-远航18", "L-B5", "SKU-VAX-2", 80, "影收", "LOG-9002"),
            ("BOX-浙甬7", "L-D9", "SKU-VAX-U70", 40, "正式收货", "LOG-9003"),
            ("BOX-霜桥3", "L-E3", "SKU-VAX-T", 60, "正式收货", None),
            ("BOX-冰港9", "L-A2", "SKU-VAX-9", 90, "正式收货", "LOG-9005"),
            ("BOX-寒汀2", "L-B5", "SKU-VAX-2", 50, "影收", None),
        ]
        for i, (box, lane, sku, qty, st, logger) in enumerate(boxes, 1):
            conn.execute(
                "INSERT INTO intake_lot(lot_no, box_code, lane_code, product_sku, qty, status, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (f"LOT-{i:03d}", box, lane, sku, qty, st, "seed", ts, ts),
            )
            if logger:
                conn.execute(
                    "INSERT INTO logger_bind(box_code, logger_no, status, bound_at, unbound_at, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (box, logger, "有效", ts, None, "seed", ts, ts),
                )
        # open excursion for one box (差一步违规料)
        conn.execute(
            "INSERT INTO excursion(box_code, peak_c, threshold_c, status, opened_at, closed_at, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ("BOX-霜桥3", 12.5, 8.0, "未关", ts, None, "seed", ts, ts),
        )
        conn.execute(
            "INSERT INTO hold_box(box_code, reason, status, placed_at, released_at, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            ("BOX-寒汀2", "到件温区可疑", "扣留中", ts, None, "seed", ts, ts),
        )
        conn.execute(
            "INSERT INTO release_cert(cert_no, box_code, cert_kind, status, issued_at, void_reason, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ("RC-DRAFT-01", "BOX-远航18", "草案", "草案", None, None, "seed", ts, ts),
        )
        cur_formal = conn.execute(
            "INSERT INTO release_cert(cert_no, box_code, cert_kind, status, issued_at, void_reason, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ("RC-FORM-01", "BOX-海岚01", "正式", "正式", ts, None, "seed", ts, ts),
        )
        formal_cert_id = int(cur_formal.lastrowid)
        # cs_f12：正式双写轨样例——RC-FORM-01 在中转旁路账册有同事务风格的双写指纹行。
        conn.execute(
            "INSERT INTO bypass_ledger"
            "(ledger_no, box_code, cert_no, track, result, tag, fingerprint, reason, cert_id, snapshot_key, actor, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "BL-SEED-DUAL-01", "BOX-海岚01", "RC-FORM-01", "正式双写", "放行", "",
                hashlib.sha1("RC-FORM-01|BOX-海岚01".encode("utf-8")).hexdigest()[:16],
                "", formal_cert_id, None, "seed", ts,
            ),
        )
        # cs_f12：带温放行被拒的影子样例——BOX-霜桥3 超温未关，放行只留拒回影子、不增正式证。
        conn.execute(
            "INSERT INTO bypass_ledger"
            "(ledger_no, box_code, cert_no, track, result, tag, fingerprint, reason, cert_id, snapshot_key, actor, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "BL-SEED-REJ-01", "BOX-霜桥3", "RC-SEED-WARM-03", "带温影子", "拒回", "",
                hashlib.sha1("BOX-霜桥3|excursion-open".encode("utf-8")).hexdigest()[:16],
                "超温未清：1 条未关事件（峰值 12.5℃），放行席只拦未清超温的放行",
                None, None, "放行岗", ts,
            ),
        )
        # cs_f12：一条已清超温 + 冷链快照清超温键样例（BOX-冰港9 温区事件已闭环）。
        cur_exc_closed = conn.execute(
            "INSERT INTO excursion(box_code, peak_c, threshold_c, status, opened_at, closed_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            ("BOX-冰港9", 10.2, 8.0, "已关", ts, ts, "超温岗", ts, ts),
        )
        exc_closed_id = int(cur_exc_closed.lastrowid)
        clear_key = f"CLR:BOX-冰港9:E{exc_closed_id}"
        snap_payload = json.dumps(
            {"box_code": "BOX-冰港9", "excursion_id": exc_closed_id, "cleared_at": ts},
            ensure_ascii=False,
        )
        conn.execute(
            "INSERT INTO cold_chain_snapshot"
            "(box_code, excursion_id, clear_key, fingerprint, payload_json, actor, cleared_at, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "BOX-冰港9", exc_closed_id, clear_key,
                hashlib.sha1(clear_key.encode("utf-8")).hexdigest()[:16],
                snap_payload, "超温岗", ts, ts, ts,
            ),
        )
        conn.execute(
            "INSERT INTO route_seal(seal_no, box_code, route_seg, status, sealed_at, broken_at, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ("SEAL-1001", "BOX-海岚01", "仓A→站北", "完好", ts, None, "seed", ts, ts),
        )
        conn.execute(
            "INSERT INTO route_seal(seal_no, box_code, route_seg, status, sealed_at, broken_at, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ("SEAL-1002", "BOX-浙甬7", "仓D→站东", "断封", ts, ts, "seed", ts, ts),
        )
        conn.execute(
            "INSERT INTO handoff_survey(survey_no, box_code, kit_light, status, concluded_at, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            ("SV-01", "BOX-海岚01", "齐套", "已贯验", ts, "seed", ts, ts),
        )
        conn.execute(
            "INSERT INTO handoff_survey(survey_no, box_code, kit_light, status, concluded_at, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            ("SV-02", "BOX-霜桥3", "未齐", "待贯验", None, "seed", ts, ts),
        )
        conn.commit()
