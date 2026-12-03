#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""race_cs_12 · coldspan-12 / 汴苗匣09 放行争用与四验收端到端并发脚本。

用法：
    python3 race_cs_12.py                         # 默认 http://127.0.0.1:13100
    CS_BASE_URL=http://127.0.0.1:13111 python3 race_cs_12.py   # docker 映射口
    python3 race_cs_12.py --base-url http://127.0.0.1:13111

流程（与任务给定的放行席四下 / 五条验收一一对应）：
  0. dispatcher 登录（coldspan_session cookie）
  1. 按规定顺序核五页：扣留匣 -> 放行证 -> 超温事件 -> 记录仪绑箱 -> 交班贯验
     （同时核 f12 样式与 /static/js/f12.js 已挂载）
  2. POST /api/f12/setup reset=true 复位「汴苗匣09」现场：已释扣 + 超温未清 + 无正式证
  3.  warm：单次带温放行必须 400 且拒因含「超温」；双岗并发两请求都必须 400；
     正式证计数保持 0；拒回影子落 bypass_ledger（带温影子）
  4. 交班贯验联查：超温未清时 handoff.ready=false 且阻断含「超温」（不双绿）
  5. 记录仪仍为 LOG-BM-09 / 有效（绑箱不改绑）
  6. 清超温：POST /api/excursions/clear-box -> clear_key 入 cold_chain_snapshot；
     释态灯联查转绿
  7.  cold：双岗带 Barrier 同时 POST /api/releases/issue -> 恰一 200 / 一 409；
     正式证恰好一张；胜者 shadow.tag=释扣牌 且同事务双写 cert_id
  8. 对账 reconcile balanced；账册 1 放行双写 + 1 争用拦截 + >=3 拒回
  9. 读集合：汴苗匣09 在已清组、can_release=true；formal_set 含胜者；指纹集有释扣牌
 10. 结果写 race_cs_12_result.json；任一检查失败退出码 1。

仅依赖 Python 标准库，系统 python3 即可运行。
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BOX = "汴苗匣09"
LOGGER_NO = "LOG-BM-09"
RESULT_PATH = Path(__file__).resolve().parent / "race_cs_12_result.json"

PAGE_ORDER = [
    ("/holds", "扣留匣", "f12-hold-panel"),
    ("/releases", "放行证", "f12-release-desk"),
    ("/excursions", "超温事件", "f12-exc-panel"),
    ("/loggers", "记录仪绑箱", "f12-logger-panel"),
    ("/surveys", "交班贯验", "f12-survey-panel"),
]


class RaceClient:
    """带会话 cookie 的极简 JSON HTTP 客户端；cookie 头显式传递以保证线程安全。"""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        self.cookie_header = ""

    def login(self, username: str, password: str) -> tuple[int, dict[str, Any]]:
        status, payload = self.request("POST", "/api/login", {"username": username, "password": password})
        # 登录 Set-Cookie 已进 cookiejar；抽出成显式头，供并发线程只读复用。
        self.cookie_header = "; ".join(f"{c.name}={c.value}" for c in jar_iter(self._opener))
        return status, payload

    def request(self, method: str, path: str, body: dict[str, Any] | None = None,
                timeout: float = 30.0) -> tuple[int, Any]:
        url = self.base_url + path
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self.cookie_header:
            headers["Cookie"] = self.cookie_header
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                status = resp.status
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            status = e.code
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ConnectionError(f"无法连接 {url}: {e}") from e
        try:
            return status, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return status, {"_raw": raw}

    def get_text(self, path: str, timeout: float = 30.0) -> tuple[int, str]:
        req = urllib.request.Request(
            self.base_url + path,
            headers={"Accept": "text/html", "Cookie": self.cookie_header} if self.cookie_header
            else {"Accept": "text/html"},
        )
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", errors="replace")


def jar_iter(opener: urllib.request.OpenerDirector) -> list[http.cookiejar.Cookie]:
    for processor in opener.handlers:
        if isinstance(processor, urllib.request.HTTPCookieProcessor):
            return list(processor.cookiejar)
    return []


def enc_box(box: str = BOX) -> str:
    from urllib.parse import quote

    return quote(box, safe="")


def is_2xx(status: Any) -> bool:
    """Litestar 的 @post 路由默认返回 201 Created；浏览器 fetch 与本脚本都按 2xx 认成功。"""
    return isinstance(status, int) and 200 <= status < 300


def run_concurrent(n: int, fn, *, barrier: bool = True) -> tuple[list[Any], float]:
    """n 个线程同时调用 fn(i)；可选 Barrier 保证同时发请求。"""
    results: list[Any] = [None] * n
    start_barrier = threading.Barrier(n) if barrier else None

    def worker(i: int) -> None:
        if start_barrier is not None:
            start_barrier.wait()
        try:
            results[i] = fn(i)
        except Exception as e:  # 并发线程内任何异常都收成结果，不让线程静默死掉
            results[i] = ("EXC", f"{type(e).__name__}: {e}")

    threads = [threading.Thread(target=worker, args=(i,), name=f"race-{i}") for i in range(n)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    return results, time.perf_counter() - t0


class Report:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.passed = 0
        self.failed = 0

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        ok = bool(ok)
        self.checks.append({"name": name, "ok": ok, "detail": str(detail)[:800]})
        if ok:
            self.passed += 1
            print(f"  ✓ {name}" + (f" — {detail}" if detail else ""))
        else:
            self.failed += 1
            print(f"  ✗ {name}" + (f" — {detail}" if detail else ""))
        return ok

    def section(self, title: str) -> None:
        print(f"\n=== {title} ===")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="cs_f12 汴苗匣09 放行争用并发脚本")
    parser.add_argument("--base-url", default=os.environ.get("CS_BASE_URL", "http://127.0.0.1:13100"))
    parser.add_argument("--username", default="dispatcher")
    parser.add_argument("--password", default="coldspan")
    parser.add_argument("--out", default=str(RESULT_PATH))
    args = parser.parse_args(argv)

    rep = Report()
    started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"race_cs_12 · 目标 {args.base_url} · 箱 {BOX} · 开始 {started}")

    client = RaceClient(args.base_url)
    try:
        status, login = client.login(args.username, args.password)
    except ConnectionError as e:
        print(f"\n[致命] {e}\n请先启动服务：uvicorn main:app --port 13100（backend 目录）或 docker compose up。")
        _write_result(args.out, args.base_url, started, rep, None)
        return 2

    rep.check("登录 dispatcher 并取得可写会话", is_2xx(status) and login.get("ok") is True
              and login.get("can_write") is True, f"HTTP {status}")

    # 1) 五页按规定顺序核验 + f12 静态资源
    rep.section("一、五页顺序核验：扣留匣 → 放行证 → 超温事件 → 记录仪绑箱 → 交班贯验")
    for path, title, marker in PAGE_ORDER:
        st, html = client.get_text(path)
        rep.check(f"页面 {title} {path} 返回 200", st == 200, f"HTTP {st}")
        rep.check(f"页面 {title} 含 cs_f12 面板 {marker}", marker in html, f"marker={marker}")
    st_css, css = client.get_text("/static/css/coldspan-f12.css")
    rep.check("f12 样式 /static/css/coldspan-f12.css 可访问", st_css == 200 and "f12-lamp" in css, f"HTTP {st_css}")
    st_js, js = client.get_text("/static/js/f12.js")
    rep.check("f12 共享脚本 /static/js/f12.js 可访问", st_js == 200 and "CSF12" in js, f"HTTP {st_js}")

    # 2) 复位现场
    rep.section("二、复位汴苗匣09现场（已释扣 · 超温未清 · 无正式证）")
    st, setup = client.request("POST", "/api/f12/setup", {"reset": True})
    rep.check("POST /api/f12/setup reset=true 成功", is_2xx(st) and setup.get("ok") is True,
              f"HTTP {st} {str(setup)[:200]}")
    desk0 = setup.get("desk") or {}
    hv0 = desk0.get("hold_view") or {}
    ev0 = desk0.get("release_eval") or {}
    rep.check("超温旗在（excursion_open=true）", desk0.get("excursion_open") is True,
              f"open={desk0.get('excursion_open')}")
    rep.check("扣留状态=已放（刚解除）", hv0.get("hold_status") == "已放", f"hold_status={hv0.get('hold_status')}")
    rep.check("释态灯为红且 safe=false（假绿前提已复现）",
              hv0.get("light") == "红" and hv0.get("safe") is False,
              f"light={hv0.get('light')} safe={hv0.get('safe')}")
    rep.check("放行评估不可放且拒因含「超温」",
              ev0.get("can_release") is False and any("超温" in r for r in ev0.get("reasons", [])),
              ";".join(ev0.get("reasons", [])))
    rep.check("复位后该箱无正式证", (ev0.get("state") or {}).get("formal_cert") is None,
              f"formal_cert={(ev0.get('state') or {}).get('formal_cert')}")

    def formal_certs() -> list[dict[str, Any]]:
        st, rel = client.request("GET", "/api/releases")
        items = rel.get("items") if isinstance(rel, dict) else []
        return [c for c in items if c.get("box_code") == BOX and c.get("status") == "正式"]

    def ledger_rows() -> list[dict[str, Any]]:
        st, led = client.request("GET", "/api/releases/shadow-ledger?box=" + enc_box())
        return (led or {}).get("items", []) if isinstance(led, dict) else []

    def logger_row() -> dict[str, Any] | None:
        st, log = client.request("GET", "/api/loggers")
        rows = [r for r in (log.get("items") or []) if r.get("box_code") == BOX]
        return max(rows, key=lambda r: int(r.get("id") or 0)) if rows else None

    # 3) warm：单次 + 双岗并发，全部必须被超温门闩拒回
    rep.section("三、带温放行：单次与双岗并发都必须拒回，正式证零新增")
    st, warm_one = client.request("POST", "/api/releases/issue", {"box_code": BOX})
    detail_one = str(warm_one.get("detail", "")) if isinstance(warm_one, dict) else str(warm_one)
    rep.check("单次带温放行 → HTTP 400", st == 400, f"HTTP {st}")
    rep.check("单次拒因含「超温」", "超温" in detail_one, detail_one[:200])

    warm_results, warm_dt = run_concurrent(
        2, lambda i: client.request("POST", "/api/releases/issue", {"box_code": BOX})
    )
    warm_statuses = [r[0] if isinstance(r, tuple) else None for r in warm_results]
    rep.check("双岗带温并发两请求均 HTTP 400", all(s == 400 for s in warm_statuses),
              f"statuses={warm_statuses} 耗时={warm_dt:.3f}s")
    rep.check("并发两条拒因均含「超温」",
              all("超温" in str(r[1].get("detail", "")) for r in warm_results
                  if isinstance(r, tuple) and isinstance(r[1], dict)),
              str([(r[0], (r[1] or {}).get("detail") if isinstance(r[1], dict) else r[1]) for r in warm_results])[:500])

    formal_warm = formal_certs()
    rep.check("带温阶段正式证不新增（计数=0）", len(formal_warm) == 0,
              f"formal_certs={[c.get('cert_no') for c in formal_warm]}")

    rows_warm = ledger_rows()
    rej_warm = [r for r in rows_warm if r.get("result") == "拒回"]
    rep.check("拒回影子入中转旁路账册（单次1+并发2=3 行）", len(rej_warm) >= 3,
              f"拒回行数={len(rej_warm)}（账册共 {len(rows_warm)} 行）")
    rep.check("影子轨道=带温影子且原因含超温",
              all(r.get("track") == "带温影子" and "超温" in str(r.get("reason", "")) for r in rej_warm),
              str([(r.get("ledger_no"), r.get("track"), r.get("result")) for r in rej_warm])[:400])

    # 4) 交班贯验不双绿
    rep.section("四、交班贯验联查：超温未清不得双绿")
    st, link = client.request("POST", "/api/linkage/evaluate", {"box_code": BOX})
    ho = (link or {}).get("handoff") or {}
    blockers = ho.get("blockers") or []
    rep.check("handoff.ready=false", ho.get("ready") is False, f"ready={ho.get('ready')}")
    rep.check("阻断清单含「超温未关，禁止交班贯验双绿」",
              any("超温" in b for b in blockers), "；".join(blockers)[:300])

    # 5) 记录仪不改绑
    rep.section("五、记录仪绑箱核对（不改绑）")
    lg = logger_row()
    rep.check("最新绑箱记录为 LOG-BM-09 / 有效",
              bool(lg) and lg.get("logger_no") == LOGGER_NO and lg.get("status") == "有效",
              f"logger={lg.get('logger_no') if lg else None} status={lg.get('status') if lg else None}")

    # 6) 清超温 + 清键快照
    rep.section("六、清超温：清超温键写入冷链快照表，释态灯转绿")
    st, cleared = client.request("POST", "/api/excursions/clear-box", {"box_code": BOX})
    snap = cleared.get("snapshot") or {} if isinstance(cleared, dict) else {}
    clear_key = str(snap.get("clear_key") or "")
    rep.check("清超温接口 2xx 且返回 CLR 清键",
              is_2xx(st) and clear_key.startswith(f"CLR:{BOX}:E"),
              f"HTTP {st} clear_key={clear_key}")
    st, snaps_resp = client.request("GET", "/api/excursions/snapshots?box=" + enc_box())
    snap_rows = (snaps_resp or {}).get("items") or []
    rep.check("cold_chain_snapshot 读到该清键且带指纹",
              any(r.get("clear_key") == clear_key and r.get("fingerprint") for r in snap_rows),
              f"snapshots={[(r.get('clear_key'), r.get('fingerprint')) for r in snap_rows][:3]}")
    st, desk1 = client.request("GET", "/api/f12/desk/" + enc_box())
    hv1 = (desk1 or {}).get("hold_view") or {}
    rep.check("清超温后 excursion_open=false", desk1.get("excursion_open") is False,
              f"excursion_open={desk1.get('excursion_open') if isinstance(desk1, dict) else None}")
    rep.check("释态灯联查转绿 safe=true 且带清键",
              hv1.get("light") == "绿" and hv1.get("safe") is True and clear_key in (hv1.get("clear_keys") or []),
              f"light={hv1.get('light')} clear_keys={hv1.get('clear_keys')}")

    # 7) cold 争用：双岗同时放行
    rep.section("七、清超温后双岗并发放行：同一箱只出一张证")
    cold_results, cold_dt = run_concurrent(
        2, lambda i: client.request("POST", "/api/releases/issue", {"box_code": BOX})
    )
    cold_summary = [
        (r[0], (r[1] or {}).get("detail") if isinstance(r, tuple) and isinstance(r[1], dict) else r)
        for r in cold_results
    ]
    wins = [r for r in cold_results if isinstance(r, tuple) and is_2xx(r[0])]
    conflicts = [r for r in cold_results if isinstance(r, tuple) and r[0] == 409]
    others = [
        r for r in cold_results
        if not (isinstance(r, tuple) and (is_2xx(r[0]) or r[0] == 409))
    ]
    rep.check("并发结果恰为 1 个 2xx 成功 + 1 个 409（受控争用冲突）",
              len(wins) == 1 and len(conflicts) == 1 and not others,
              f"{cold_summary} 耗时={cold_dt:.3f}s")
    if conflicts:
        cdetail = str(conflicts[0][1].get("detail", ""))
        rep.check("落败方拒因指向同一箱已有正式证（不出第二张）",
                  "同一箱已有正式放行证" in cdetail or "重复出第二张证" in cdetail, cdetail[:200])
    else:
        rep.check("落败方拒因指向同一箱已有正式证（不出第二张）", False, "无 409 响应")

    winner = wins[0][1] if wins else {}
    cert = winner.get("cert") or {}
    wshadow = winner.get("shadow") or {}
    rep.check("胜者证书为正式证且属于汴苗匣09",
              cert.get("status") == "正式" and cert.get("box_code") == BOX and bool(cert.get("cert_no")),
              f"cert={cert.get('cert_no')} id={cert.get('id')}")
    rep.check("胜者 tag=释扣牌", winner.get("tag") == "释扣牌" and wshadow.get("tag") == "释扣牌",
              f"tag={winner.get('tag')} shadow.tag={wshadow.get('tag')}")
    rep.check("正式轨+旁路轨同事务双写且 cert_id 同源、带指纹",
              wshadow.get("result") == "放行" and wshadow.get("cert_id") == cert.get("id")
              and bool(wshadow.get("fingerprint")),
              f"ledger={wshadow.get('ledger_no')} cert_id={wshadow.get('cert_id')} fp={wshadow.get('fingerprint')}")

    formal_after = formal_certs()
    rep.check("同一箱正式证恰好一张（验收核心④）",
              len(formal_after) == 1 and formal_after[0].get("cert_no") == cert.get("cert_no"),
              f"formal_certs={[c.get('cert_no') for c in formal_after]}")

    # 8) 影子对账 + 账册两轨计数
    rep.section("八、影子对账与旁路账册两轨")
    st, rec = client.request("GET", "/api/releases/reconcile?box=" + enc_box())
    rep.check("reconcile_shadows balanced=true 且无 mismatch",
              isinstance(rec, dict) and rec.get("balanced") is True and not rec.get("mismatches"),
              json.dumps(rec, ensure_ascii=False)[:400])
    rows_final = ledger_rows()
    rel_rows = [r for r in rows_final if r.get("result") == "放行"]
    conf_rows = [r for r in rows_final if r.get("result") == "冲突"]
    rej_rows = [r for r in rows_final if r.get("result") == "拒回"]
    rep.check("账册计数：放行双写=1、争用拦截=1、拒回>=3",
              len(rel_rows) == 1 and len(conf_rows) == 1 and len(rej_rows) >= 3,
              f"放行={len(rel_rows)} 冲突={len(conf_rows)} 拒回={len(rej_rows)} 总行={len(rows_final)}")
    rep.check("唯一放行行挂胜者正式证 id",
              bool(rel_rows) and rel_rows[0].get("cert_id") == cert.get("id"),
              f"rel cert_id={rel_rows[0].get('cert_id') if rel_rows else None} winner={cert.get('id')}")

    # 9) 放行读集合：已清/未清拆分 + 正式集合 + 释扣牌指纹集
    rep.section("九、放行读集合改读正式集合与旁路指纹集")
    st, rs = client.request("GET", "/api/releases/read-set")
    rs = rs if isinstance(rs, dict) else {}
    uncleared_boxes = [e.get("box_code") for e in rs.get("uncleared", [])]
    cleared_entries = [e for e in rs.get("cleared", []) if e.get("box_code") == BOX]
    entry = cleared_entries[0] if cleared_entries else None
    rep.check("汴苗匣09 归入已清组且不在未清组",
              BOX in [e.get("box_code") for e in rs.get("cleared", [])] and BOX not in uncleared_boxes,
              f"uncleared={uncleared_boxes[:10]}")
    rep.check("已清组中该箱 can_release=true（未清组永不涂可放由后端拆分保证）",
              bool(entry) and entry.get("can_release") is True,
              f"entry={json.dumps(entry, ensure_ascii=False)[:300] if entry else None}")
    rep.check("放行册 formal_set 含胜者证号",
              any(c.get("cert_no") == cert.get("cert_no") for c in rs.get("formal_set", [])),
              f"formal_set={[c.get('cert_no') for c in rs.get('formal_set', [])][:8]}")
    bm_cards = [c for c in rs.get("cards", []) if c.get("box_code") == BOX]
    rep.check("旁路指纹集含汴苗匣09「释扣牌」",
              len(bm_cards) >= 1 and all(c.get("tag") == "释扣牌" and c.get("fingerprint") for c in bm_cards),
              f"cards={[(c.get('ledger_no'), c.get('tag'), c.get('fingerprint')) for c in bm_cards]}")

    # 10) 全流程后记录仪仍是 LOG-BM-09/有效
    lg2 = logger_row()
    rep.check("全流程后记录仪仍为 LOG-BM-09 / 有效（绑箱不改绑）",
              bool(lg2) and lg2.get("logger_no") == LOGGER_NO and lg2.get("status") == "有效",
              f"logger={lg2.get('logger_no') if lg2 else None} status={lg2.get('status') if lg2 else None}")

    finished = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    summary = {
        "started_at": started,
        "finished_at": finished,
        "base_url": args.base_url,
        "box_code": BOX,
        "total": rep.passed + rep.failed,
        "passed": rep.passed,
        "failed": rep.failed,
        "warm_concurrency_seconds": round(warm_dt, 3),
        "cold_concurrency_seconds": round(cold_dt, 3),
        "winner_cert_no": cert.get("cert_no"),
        "checks": rep.checks,
    }
    _write_result(args.out, args.base_url, started, rep, summary)

    print("\n" + "=" * 64)
    if rep.failed == 0:
        print(f"race_cs_12 全部通过：{rep.passed} 项检查 ✓  结果已写 {args.out}")
        print("四条验收：超温未清不得放行 ✓  正式证不新增 ✓  释态灯不假绿 ✓  同箱不出第二张证 ✓")
        return 0
    print(f"race_cs_12 存在失败：通过 {rep.passed} / 失败 {rep.failed}；详情见 {args.out}")
    return 1


def _write_result(out_path: str, base_url: str, started: str, rep: Report | None,
                  summary: dict[str, Any] | None) -> None:
    try:
        payload = summary or {
            "started_at": started,
            "base_url": base_url,
            "box_code": BOX,
            "total": 0,
            "passed": 0,
            "failed": 1,
            "checks": [],
            "fatal": "server unreachable",
        }
        Path(out_path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        print(f"[warn] 结果文件写入失败 {out_path}: {e}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
