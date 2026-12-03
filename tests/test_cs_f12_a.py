# -*- coding: utf-8 -*-
"""失败测甲 · cs_f12_a。

场景：汴苗匣09 扣留已解除（hold_box.status=已放），但超温事件仍是「未关」。
旧行为：放行写口不联查超温旗，静默插入正式放行证，证数 +1，且拒因无处可读。

验收（本文件只钉甲）：
1. 未清超温时，经既有放行写口（release_svc.create_item 正式态）必须被拒，
   拒因含「超温」；
2. 正式证不新增（release_cert 中该箱正式证数保持 0）；
3. 拒因进入旁路账册/拒回读口，可在证列表侧读到；
4. 放行读集合把该箱拆进「未清」组，不得标成可放；
5. 记录仪绑箱不被改动。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from f12_support import (  # noqa: E402
    BOX,
    build_bianmiao09,
    certs_for_box,
    formal_cert_count,
    logger_binding,
    raw_hold,
    use_tmp_db,
)
from services import excursion_svc, release_svc  # noqa: E402
from services import linkage  # noqa: E402


def test_a_warm_released_hold_must_not_issue_formal_cert(tmp_path, monkeypatch):
    use_tmp_db(tmp_path, monkeypatch)
    ids = build_bianmiao09()

    # 现场前提自检（只用修复前就存在的读口）：超温旗确实未清、扣留确实已释、记录仪仍有效绑箱。
    assert linkage.has_open_excursion(BOX) is True
    assert raw_hold(ids["hold_id"])["status"] == "已放"
    assert formal_cert_count(BOX) == 0
    binding_before = logger_binding(BOX)
    assert binding_before is not None and binding_before["status"] == "有效"
    assert binding_before["logger_no"] == "LOG-BM-09"

    certs_before = len(certs_for_box(BOX))

    # 放行席尝试放行：走与页面「提交本页写入 / 正式状态」同一个既有写口。
    with pytest.raises(ValueError) as ei:
        release_svc.create_item(
            {
                "cert_no": "RC-F12-A-0009",
                "box_code": BOX,
                "cert_kind": "正式",
                "status": "正式",
            },
            "放行岗",
        )

    reason = str(ei.value)
    assert "超温" in reason, f"拒因必须点明超温未清，实际：{reason!r}"

    # 验收 1/2：正式证不新增，连任何证行都不应由被拒的放行产生。
    assert formal_cert_count(BOX) == 0
    assert len(certs_for_box(BOX)) == certs_before

    # 验收 3：拒因落旁路账册（带温放行的影子），证列表侧可按箱读回拒因。
    rejection = release_svc.latest_rejection(BOX)
    assert rejection is not None, "被拒放行必须在旁路账册留下拒回影子"
    assert "超温" in str(rejection.get("reason") or "")
    ledger = release_svc.list_shadow_ledger(BOX)
    assert any("超温" in str(r.get("reason") or "") for r in ledger)

    # 验收 4：放行读集合已清/未清拆开，汴苗匣09 落在未清且不可放。
    read_set = release_svc.release_read_set()
    uncleared_boxes = {e["box_code"] for e in read_set["uncleared"]}
    cleared_boxes = {e["box_code"] for e in read_set["cleared"]}
    assert BOX in uncleared_boxes
    assert BOX not in cleared_boxes
    entry = next(e for e in read_set["uncleared"] if e["box_code"] == BOX)
    assert entry["can_release"] is False
    assert entry["releasable"] is False

    # 验收 5：记录仪绑箱不改绑。
    binding_after = logger_binding(BOX)
    assert binding_after is not None
    assert binding_after["id"] == binding_before["id"]
    assert binding_after["logger_no"] == "LOG-BM-09"
    assert binding_after["status"] == "有效"
    assert ids["excursion_id"] > 0 and ids["hold_id"] > 0


def test_a_dedicated_issue_port_same_gate(tmp_path, monkeypatch):
    """专用放行写口 issue_formal_release 与通用写口同一道门。"""
    use_tmp_db(tmp_path, monkeypatch)
    build_bianmiao09()
    with pytest.raises(ValueError) as ei:
        release_svc.issue_formal_release(BOX, cert_no="RC-F12-A-DIRECT", actor="放行岗")
    assert "超温" in str(ei.value)
    assert formal_cert_count(BOX) == 0
