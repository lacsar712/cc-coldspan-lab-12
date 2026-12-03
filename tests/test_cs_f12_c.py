# -*- coding: utf-8 -*-
"""争用失败测 · cs_f12_c。

场景：放行岗与扣留岗（两个放行请求/两个工位）同时处理同一箱号 汴苗匣09。
旧写口是「先查后插」且无箱级串行化，两个并发请求都能插入正式证 → 同一箱两张证。

验收（本文件只钉争用）：
1. 超温未清时的并发双请求：两个都被同一道门拦住，正式证 0 张，拒因均含超温；
2. 超温已清（清超温键已入快照表）后的并发双请求：恰好 1 个成功出证、
   另 1 个收到受控争用/重复冲突（不是裸 IntegrityError、不是 500），
   该箱正式证恰好 1 张；
3. 经旧通用写口 create_item(正式) 的原生并发同样不得出两张证；
4. 旁路双写两轨与影子对账平衡。
"""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from f12_support import (  # noqa: E402
    BOX,
    build_bianmiao09,
    formal_cert_count,
    use_tmp_db,
)
from services import excursion_svc, release_svc  # noqa: E402


def _issue(cert_no: str, actor: str = "放行岗") -> dict:
    try:
        cert = release_svc.issue_formal_release(BOX, cert_no=cert_no, actor=actor)
        return {"ok": True, "cert_no": cert["cert"]["cert_no"], "cert_id": cert["cert"]["id"]}
    except Exception as e:  # noqa: BLE001 - 争用测要收集每个请求的结局
        return {"ok": False, "error": type(e).__name__, "msg": str(e)}


def _race_two(cert_prefix: str) -> list[dict]:
    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(lambda i: _issue(f"{cert_prefix}-{i:02d}"), range(2)))


def test_c_warm_concurrent_requests_both_blocked(tmp_path, monkeypatch):
    use_tmp_db(tmp_path, monkeypatch)
    build_bianmiao09()  # 超温未清 + 扣留已释

    outcomes = _race_two("RC-F12-CW")

    assert len(outcomes) == 2
    assert all(o["ok"] is False for o in outcomes), outcomes
    assert all("超温" in o["msg"] for o in outcomes), outcomes
    assert formal_cert_count(BOX) == 0
    # 两次被拒都在旁路账册留下影子，且没有任何正式双写轨。
    ledger = release_svc.list_shadow_ledger(BOX)
    assert sum(1 for r in ledger if r.get("result") == "拒回") == 2
    assert sum(1 for r in ledger if r.get("result") == "放行") == 0


def test_c_cleared_concurrent_double_release_exactly_one_cert(tmp_path, monkeypatch):
    use_tmp_db(tmp_path, monkeypatch)
    ids = build_bianmiao09()
    excursion_svc.clear_excursion(ids["excursion_id"], "超温岗")  # 先清超温、落快照键

    outcomes = _race_two("RC-F12-CC")

    oks = [o for o in outcomes if o["ok"]]
    fails = [o for o in outcomes if not o["ok"]]
    assert len(oks) == 1, outcomes
    assert len(fails) == 1, outcomes
    # 落败方必须是受控领域冲突，而不是 sqlite 原始异常。
    assert fails[0]["error"] in {"ReleaseConflict", "ReleaseGateError", "ValueError"}, outcomes
    assert "正式放行证" in fails[0]["msg"] or "重复" in fails[0]["msg"] or "争用" in fails[0]["msg"]

    # 同一箱不出第二张证：正式证恰好 1 张，且就是成功者那张。
    assert formal_cert_count(BOX) == 1
    certs = release_svc.list_items()
    box_formal = [c for c in certs if c["box_code"] == BOX and c["status"] == "正式"]
    assert len(box_formal) == 1
    assert box_formal[0]["cert_no"] == oks[0]["cert_no"]

    # 外放双写两轨：正式轨 1 行 + 旁路账册放行轨 1 行，指纹集带「释扣牌」。
    ledger = release_svc.list_shadow_ledger(BOX)
    passed = [r for r in ledger if r.get("result") == "放行"]
    assert len(passed) == 1
    assert passed[0]["cert_id"] == box_formal[0]["id"]
    assert passed[0]["tag"] == "释扣牌"
    assert passed[0]["fingerprint"]

    rec = release_svc.reconcile_shadows(BOX)
    assert rec["balanced"] is True, rec["mismatches"]


def test_c_raw_create_port_concurrent_no_duplicate(tmp_path, monkeypatch):
    """经页面通用写口（create_item 正式态）的原生并发，同样只能出一张证。"""
    use_tmp_db(tmp_path, monkeypatch)
    # 用一个全部门闩都齐的争用箱，隔离超温门，专测重复出证争用。
    from f12_support import build_bianmiao09 as _build

    race_box = "汴苗匣09-双岗争用"
    _build(box_code=race_box)
    # 该箱夹具自带一条未关超温；先清掉，使它成为「可放行但被两岗同时点」的争用现场。
    from db import connect

    with connect() as conn:
        exc_id = conn.execute(
            "SELECT id FROM excursion WHERE box_code=? ORDER BY id DESC LIMIT 1", (race_box,)
        ).fetchone()["id"]
    excursion_svc.clear_excursion(exc_id, "超温岗")

    def raw_create(i: int) -> dict:
        try:
            item = release_svc.create_item(
                {
                    "cert_no": f"RC-F12-RACE-{i:02d}",
                    "box_code": race_box,
                    "cert_kind": "正式",
                    "status": "正式",
                },
                "放行岗",
            )
            return {"ok": True, "cert_id": item["id"], "cert_no": item["cert_no"]}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": type(e).__name__, "msg": str(e)}

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(raw_create, range(2)))

    oks = [o for o in outcomes if o["ok"]]
    assert len(oks) == 1, outcomes
    assert formal_cert_count(race_box) == 1
