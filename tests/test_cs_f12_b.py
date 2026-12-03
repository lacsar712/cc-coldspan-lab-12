# -*- coding: utf-8 -*-
"""失败测乙 · cs_f12_b。

场景：汴苗匣09 的扣留行已是「已放」（旧前端 STATUS_CLASS 把「已放」直接映射成
st-ok 安全绿），但 excursion 超温旗仍是「未关」。旧 hold_svc 只有单表 CRUD，
释态读口不联查超温，于是扣留详情的释态灯假装安全绿（假绿）。

验收（本文件只钉乙）：
1. hold_svc 必须提供「释态 × 超温旗」联查读口 release_view_for_box；
2. 超温未清时释态灯必须为红（safe=False / light='红'），拒因/灯语含「超温」；
3. 联检与交班贯验读口同样不得就绪（不双绿）；
4. 清超温（清超温键入冷链快照表）后，同一读口转绿。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from f12_support import BOX, build_bianmiao09, use_tmp_db  # noqa: E402
from services import excursion_svc, hold_svc  # noqa: E402
from services import linkage  # noqa: E402


def test_b_release_light_is_red_when_excursion_open(tmp_path, monkeypatch):
    use_tmp_db(tmp_path, monkeypatch)
    ids = build_bianmiao09()

    # 旧绿来源：扣留行自身状态确实是「已放」，单看本页徽章会被涂成安全绿。
    hold = hold_svc.get_item(ids["hold_id"])
    assert hold is not None and hold["status"] == "已放"
    assert linkage.has_open_excursion(BOX) is True

    # 修复后的释态联查读口（修复前该函数不存在 → 本测先红）。
    view = hold_svc.release_view_for_box(BOX)
    assert view["box_code"] == BOX
    assert view["joint"] is True
    assert view["hold_status"] == "已放"
    assert view["excursion_open"] is True
    assert view["safe"] is False
    assert view["light"] == "红"
    assert "超温" in str(view.get("reason") or "")
    assert view["open_excursions"] and view["open_excursions"][0]["status"] == "未关"

    # 跨表联检 / 交班贯验不得把该箱读成双绿就绪。
    snap = linkage.snapshot_box(BOX)
    assert snap["excursion_open"] is True
    assert snap["on_hold"] is False  # 扣留确实已释
    ready = linkage.handoff_readiness(BOX)
    assert ready["ready"] is False
    assert any("超温" in r for r in ready["blockers"])


def test_b_light_turns_green_after_clear_key_snapshot(tmp_path, monkeypatch):
    use_tmp_db(tmp_path, monkeypatch)
    ids = build_bianmiao09()

    # 清超温：excursion_svc 写「已关」并把清超温键存进冷链快照表（同一事务语义）。
    cleared = excursion_svc.clear_excursion(ids["excursion_id"], "超温岗")
    snapshot = cleared["snapshot"]
    assert snapshot["box_code"] == BOX
    assert snapshot["excursion_id"] == ids["excursion_id"]
    assert snapshot["clear_key"]
    assert snapshot["fingerprint"]

    view = hold_svc.release_view_for_box(BOX)
    assert view["excursion_open"] is False
    assert view["safe"] is True
    assert view["light"] == "绿"
    assert snapshot["clear_key"] in view["clear_keys"]

    snaps = excursion_svc.list_snapshots(BOX)
    assert len(snaps) == 1 and snaps[0]["clear_key"] == snapshot["clear_key"]


def test_b_release_hold_write_port_records_release(tmp_path, monkeypatch):
    """扣留岗按箱解除扣留的写口：写已放与 released_at，并返回联查释态。"""
    use_tmp_db(tmp_path, monkeypatch)
    ids = build_bianmiao09(hold_status="扣留中")

    result = hold_svc.release_for_box(BOX, "扣留岗")
    assert result["hold"]["status"] == "已放"
    assert result["hold"]["released_at"]
    # 超温仍未清 → 释态灯依旧红（释扣不等于超温已清）。
    assert result["view"]["light"] == "红"
    assert result["view"]["safe"] is False

    # 重复解除幂等，不报错、不伪造新状态。
    again = hold_svc.release_for_box(BOX, "扣留岗")
    assert again["hold"]["status"] == "已放"
    assert again["view"]["light"] == "红"
