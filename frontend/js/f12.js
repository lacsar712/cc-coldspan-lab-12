/* cs_f12 · 冷链跨段 f12 共享联查组件
 *
 * 工程形态（与后端三服务一一对应，前端不自行判定安全灯）：
 * - 放行席四下 mountReleases：① 超温旗(excursion_svc) ② 尝试放行(release_svc 写口)
 *   ③ 证列表读拒因(bypass_ledger) ④ 扣留详情对释态(hold_svc 联查灯)；
 *   放行读集合 release_read_set 拆已清/未清，未清行按钮禁用、绝不涂可放；
 *   放行册只读 formal_set（status=正式）；旁路指纹集渲染「释扣牌」卡。
 * - mountHolds：释态灯直接渲染 hold_svc.release_view_for_box 的 joint 结论。
 * - mountExcursions：清超温写口把 clear_key 存入 cold_chain_snapshot，回显键与指纹。
 * - mountLoggers：记录仪绑箱核对（LOG-BM-09 不改绑）。
 * - mountSurveys：齐套灯 × 放行联查灯双灯联读 linkage.handoff_readiness，拒绝假双绿。
 */
(function () {
  "use strict";

  var DEFAULT_BOX = "汴苗匣09";

  function esc(v) {
    return CS.esc(v);
  }

  function encBox(box) {
    return encodeURIComponent(box);
  }

  function valueOf(id, fallback) {
    var el = document.getElementById(id);
    var v = el && el.value ? el.value.trim() : "";
    return v || fallback || DEFAULT_BOX;
  }

  function paintLamp(el, light) {
    if (!el) return;
    var cls = light === "绿" ? "lamp-green" : light === "红" ? "lamp-red" : "lamp-gray";
    var label = light ? light + "灯" : "未联查";
    el.className = "f12-lamp " + cls;
    el.innerHTML = '<span class="lamp-dot"></span>' + esc(label);
  }

  function lampSpan(view) {
    var cls = view && view.lamp_class ? view.lamp_class : "lamp-gray";
    var light = view && view.light ? view.light : "?";
    return (
      '<span class="f12-lamp ' + cls + '"><span class="lamp-dot"></span>' +
      esc(light + "灯") + "</span>"
    );
  }

  function mono(text) {
    return '<span class="f12-key-mono">' + esc(text == null ? "" : text) + "</span>";
  }

  function flagChip(ok, okText, badText) {
    return ok
      ? '<span class="f12-ok-text">✓ ' + esc(okText) + "</span>"
      : '<span class="f12-bad-text">✗ ' + esc(badText) + "</span>";
  }

  function ledgerMiniTable(rows, limit) {
    if (!rows || !rows.length) {
      return '<p class="empty" style="margin:.35rem 0 0">账册暂无记录</p>';
    }
    var body = rows
      .slice(0, limit || 5)
      .map(function (r) {
        return (
          "<tr>" +
          "<td>" + esc(r.ledger_no) + "</td>" +
          "<td>" + esc(r.track) + "</td>" +
          "<td>" + esc(r.result) + "</td>" +
          "<td>" + esc(r.tag || "—") + "</td>" +
          "<td>" + esc(r.reason || "—") + "</td>" +
          "</tr>"
        );
      })
      .join("");
    return (
      '<table class="f12-mini-table"><thead><tr>' +
      "<th>账册号</th><th>轨道</th><th>结果</th><th>牌</th><th>拒因/备注</th>" +
      "</tr></thead><tbody>" + body + "</tbody></table>"
    );
  }

  function refreshLegacyTable() {
    var btn = document.getElementById("btn-refresh");
    if (btn) btn.click();
  }

  /* ---------------- 放行证页：放行席四下 + 正式集合读集 ---------------- */

  function mountReleases() {
    var boxInput = document.getElementById("f12-box");
    var out = document.getElementById("f12-desk-out");
    var topLamp = document.getElementById("f12-desk-lamp");
    var readSetHost = document.getElementById("f12-read-set");
    var fpCardsHost = document.getElementById("f12-fp-cards");
    var formalHost = document.getElementById("f12-formal-set");
    var noteEl = document.getElementById("f12-readset-note");
    if (!boxInput || !out) return;

    var lastDesk = null;

    function renderDesk(desk) {
      lastDesk = desk;
      paintLamp(topLamp, desk.hold_view && desk.hold_view.light);

      var ex = desk.open_excursions || [];
      var card1;
      if (desk.excursion_open && ex.length) {
        card1 =
          '<div class="f12-check-card is-red"><h4>① 看超温是否还在 · excursion_svc 超温旗</h4>' +
          '<div class="f12-line f12-bad-text">超温旗仍在：' + ex.length + " 条未关事件</div>" +
          ex
            .map(function (e) {
              return (
                '<div class="f12-line">事件 #' + esc(e.id) + "：峰值 " + esc(e.peak_c) +
                "℃ / 阈值 " + esc(e.threshold_c) + "℃ · 开于 " + esc(e.opened_at) + "</div>"
              );
            })
            .join("") +
          '<div class="f12-line" style="margin-top:.35rem">清超温键快照：' +
          (desk.snapshots.length ? desk.snapshots.map(function (s) { return mono(s.clear_key); }).join(" ") : "尚无") +
          "</div></div>";
      } else {
        card1 =
          '<div class="f12-check-card is-green"><h4>① 看超温是否还在 · excursion_svc</h4>' +
          '<div class="f12-line f12-ok-text">无未关超温事件</div>' +
          '<div class="f12-line" style="margin-top:.35rem">冷链快照清键：' +
          (desk.snapshots.length ? desk.snapshots.map(function (s) { return mono(s.clear_key); }).join(" ") : "暂无") +
          "</div></div>";
      }

      var ev = desk.release_eval || {};
      var f = ev.flags || {};
      var gateLine =
        flagChip(f.intake_ok, "正式收货", "到件未正式收货") + "　" +
        flagChip(f.logger_ok, "记录仪 " + ((ev.state && ev.state.logger_no) || "") + " 有效", "无有效记录仪") +
        "　" +
        flagChip(!f.excursion_open, "超温已清", "超温未清") + "　" +
        flagChip(!f.hold_active, "无扣留中", "扣留中") + "　" +
        flagChip(!f.formal_exists, "尚无正式证", "已有正式证");
      var card2 =
        '<div class="f12-check-card ' + (ev.can_release ? "is-green" : "is-red") +
        '"><h4>② 尝试放行 · release_svc 门闩联查（写口前评估）</h4>' +
        '<div class="f12-line">' + gateLine + "</div>" +
        (ev.reasons && ev.reasons.length
          ? '<div class="f12-line f12-bad-text" style="margin-top:.35rem">拒因：' +
            ev.reasons.map(esc).join("<br>") + "</div>"
          : '<div class="f12-line f12-ok-text" style="margin-top:.35rem">门闩全过，②可正式签发（同事务双写两轨）</div>') +
        '<div class="f12-line" style="margin-top:.35rem">放行指纹 ' + mono(ev.fingerprint) + "</div></div>";

      var rj = desk.latest_rejection;
      var card3 =
        '<div class="f12-check-card ' + (rj ? "is-red" : "is-green") +
        '"><h4>③ 在证列表读拒因 · bypass_ledger 中转旁路账册</h4>' +
        (rj
          ? '<div class="f12-reject-item"><b>' + esc(rj.track) + " · " + esc(rj.result) + "</b>（" +
            esc(rj.ledger_no) + "）<br>" + esc(rj.reason) +
            '<div class="f12-box-meta">' + esc(rj.created_at) + " · 证号 " + esc(rj.cert_no || "—") +
            " · 释扣牌=" + esc(rj.tag || "无") + "</div></div>"
          : '<div class="f12-line f12-ok-text">该箱暂无拒回/冲突影子（尝试被拦后会在此回显并刷新证列表）</div>') +
        ledgerMiniTable(desk.shadow_ledger, 5) + "</div>";

      var hv = desk.hold_view || {};
      var card4 =
        '<div class="f12-check-card ' + (hv.safe ? "is-green" : "is-red") +
        '"><h4>④ 打开扣留详情对释态 · hold_svc 联查灯</h4>' +
        '<div class="f12-line">' + lampSpan(hv) +
        " 扣留行 #" + esc(hv.hold_id == null ? "—" : hv.hold_id) + " 状态 " +
        CS.statusBadge(hv.hold_status || "无记录") +
        (hv.released_at ? " · 出匣 " + esc(hv.released_at) : "") + "</div>" +
        '<div class="f12-line" style="margin-top:.35rem">' + esc(hv.reason || "") + "</div>" +
        '<div class="f12-line" style="margin-top:.35rem">清超温键：' +
        ((hv.clear_keys && hv.clear_keys.length)
          ? hv.clear_keys.map(mono).join(" ")
          : "无（超温未清时不得出现安全绿）") + "</div>" +
        '<p class="chain-note" style="margin:.35rem 0 0">' + esc(hv.note || "") + "</p></div>";

      out.innerHTML = card1 + card2 + card3 + card4;
    }

    async function loadDesk() {
      var box = valueOf("f12-box", DEFAULT_BOX);
      out.innerHTML = '<p class="empty">联查中…</p>';
      try {
        var desk = await CS.api("GET", "/api/f12/desk/" + encBox(box));
        renderDesk(desk);
        return desk;
      } catch (e) {
        out.innerHTML =
          '<div class="f12-check-card is-red"><h4>联查失败</h4><div class="f12-line f12-bad-text">' +
          esc(e.message || e) + "</div></div>";
        throw e;
      }
    }

    function boxRow(e) {
      var blocked = !e.can_release;
      var firstReason = e.reasons && e.reasons.length ? e.reasons[0] : "门闩全过";
      return (
        '<div class="f12-box-row"><div><b>' + esc(e.box_code) + "</b>" +
        (e.flags && e.flags.hold_released ? '<span class="f12-tag">释扣牌</span>' : "") +
        '<div class="f12-box-meta">释态灯 ' + esc(e.light) + " · " + esc(firstReason) + "</div></div>" +
        '<button type="button" data-f12-issue="' + esc(e.box_code) + '"' +
        (blocked ? " disabled" : "") + ' title="' + esc((e.reasons || []).join("；") || "可放行") + '">' +
        (blocked ? "超温/门闩未清·禁放" : "放行") + "</button></div>"
      );
    }

    async function loadReadSet() {
      if (!readSetHost) return;
      var rs = await CS.api("GET", "/api/releases/read-set");
      readSetHost.innerHTML =
        '<div class="f12-group f12-group-uncleared"><h3>🔴 未清超温组（' +
        (rs.uncleared || []).length + "）· 列表不涂可放</h3>" +
        ((rs.uncleared || []).length ? rs.uncleared.map(boxRow).join("") : '<p class="empty">无未清组</p>') +
        "</div>" +
        '<div class="f12-group f12-group-cleared"><h3>🟢 已清/无超温组（' +
        (rs.cleared || []).length + "）</h3>" +
        ((rs.cleared || []).length ? rs.cleared.map(boxRow).join("") : '<p class="empty">无已清组</p>') +
        "</div>";
      readSetHost.querySelectorAll("[data-f12-issue]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          issueBox(btn.getAttribute("data-f12-issue"), btn);
        });
      });

      if (formalHost) {
        var fs = rs.formal_set || [];
        formalHost.innerHTML = fs.length
          ? '<table class="f12-mini-table"><thead><tr><th>正式证号</th><th>箱号</th><th>证类</th><th>签发时刻</th><th>签发人</th></tr></thead><tbody>' +
            fs
              .map(function (c) {
                return "<tr><td>" + esc(c.cert_no) + "</td><td>" + esc(c.box_code) + "</td><td>" +
                  CS.statusBadge(c.cert_kind || "正式") + "</td><td>" + esc(c.issued_at || "—") +
                  "</td><td>" + esc(c.actor) + "</td></tr>";
              })
              .join("") + "</tbody></table>"
          : '<p class="empty">正式集合为空：尚无 status=正式 的放行证</p>';
      }

      if (fpCardsHost) {
        var cards = rs.cards || [];
        fpCardsHost.innerHTML = cards.length
          ? cards
              .slice(0, 12)
              .map(function (c) {
                return (
                  '<div class="f12-reject-item" style="border-left-color:var(--warn)">' +
                  '<span class="f12-tag">释扣牌 · 旁路指纹集</span> <b>' + esc(c.box_code) + "</b> · " +
                  esc(c.cert_no || "") + " · " + esc(c.ledger_no) + "<br>指纹 " + mono(c.fingerprint) +
                  " · 结果 " + esc(c.result) + " · " + esc(c.created_at) + "</div>"
                );
              })
              .join("")
          : '<p class="empty">旁路指纹集暂无「释扣牌」行（成功外放双写后在此出现）</p>';
      }
      if (noteEl) {
        noteEl.textContent =
          (rs.split_note || "") + "；旁路指纹集合 " + (rs.fingerprint_set || []).length + " 枚。";
      }
    }

    async function refreshAll() {
      try {
        await loadDesk();
      } catch (_) {}
      try {
        await loadReadSet();
      } catch (e) {
        CS.flash("放行读集合刷新失败：" + (e.message || e), true);
      }
      refreshLegacyTable(); // 拒回刷 / 正式证新增后，证列表同步重拉
    }

    async function issueBox(box, btn) {
      if (!CS.canWrite()) {
        CS.flash("观察员只读，不能执行放行", true);
        return;
      }
      if (btn) btn.disabled = true;
      try {
        var r = await CS.api("POST", "/api/releases/issue", { box_code: box });
        CS.flash(
          "正式放行成功：" + r.cert.cert_no + "；正式轨+旁路账册 " + r.shadow.ledger_no +
            " 同事务双写；释扣牌=" + (r.tag || "无")
        );
      } catch (e) {
        // 顺势拒回刷：后端 400 带完整中文拒因（超温未清等），闪条 + ④卡片 + 证列表刷新
        CS.flash("放行被拒，拒因已回刷：" + (e.message || e), true);
      } finally {
        if (btn) btn.disabled = false;
      }
      await refreshAll();
    }

    document.getElementById("f12-btn-check").addEventListener("click", function () {
      loadDesk().catch(function () {});
    });
    document.getElementById("f12-btn-rej").addEventListener("click", function () {
      loadDesk().catch(function () {});
      refreshLegacyTable();
    });
    document.getElementById("f12-btn-hold").addEventListener("click", function () {
      loadDesk().catch(function () {});
    });
    document.getElementById("f12-btn-issue").addEventListener("click", function (ev) {
      issueBox(valueOf("f12-box", DEFAULT_BOX), ev.currentTarget);
    });
    var resetBtn = document.getElementById("f12-btn-reset");
    if (resetBtn) {
      resetBtn.addEventListener("click", async function (ev) {
        if (!CS.canWrite()) {
          CS.flash("观察员只读，不能复位现场", true);
          return;
        }
        if (!window.confirm("复位「汴苗匣09」现场？将清除该箱 f12 台账并重建为：扣留已放 + 超温未清 + 无正式证。")) {
          return;
        }
        var btn = ev.currentTarget; // 同步捕获：await 后 event.currentTarget 会被置空
        btn.disabled = true;
        try {
          await CS.api("POST", "/api/f12/setup", { reset: true });
          CS.flash("汴苗匣09 现场已复位：释扣态 + 超温未清");
          boxInput.value = DEFAULT_BOX;
          await refreshAll();
        } catch (e) {
          CS.flash("复位失败：" + (e.message || e), true);
        } finally {
          btn.disabled = false;
        }
      });
    }

    CS.ready(function () {
      loadDesk().catch(function () {});
      loadReadSet().catch(function (e) {
        CS.flash("放行读集合加载失败：" + (e.message || e), true);
      });
    });
  }

  /* ---------------- 扣留匣页：释态灯联查 ---------------- */

  function mountHolds() {
    var boxInput = document.getElementById("f12-hold-box");
    var out = document.getElementById("f12-hold-out");
    var lampEl = document.getElementById("f12-hold-lamp");
    if (!boxInput || !out) return;

    function renderView(hv) {
      paintLamp(lampEl, hv.light);
      var opens = hv.open_excursions || [];
      out.innerHTML =
        '<div class="f12-check-card ' + (hv.safe ? "is-green" : "is-red") +
        '" style="margin-top:.8rem"><h4>hold_svc.release_view_for_box · 释态灯（联读 excursion_svc 超温旗 + 快照清键）</h4>' +
        '<div class="f12-line">' + lampSpan(hv) +
        " 扣留行 #" + esc(hv.hold_id == null ? "—" : hv.hold_id) + " 状态 " +
        CS.statusBadge(hv.hold_status || "无记录") +
        (hv.released_at ? " · released_at=" + esc(hv.released_at) : "") + "</div>" +
        '<div class="f12-verdict ' + (hv.safe ? "is-green" : "is-red") + '">' +
        (hv.safe ? "释态安全：扣留已放且超温已清" : "释态不安全：禁止假安全绿") + "</div>" +
        '<div class="f12-line">' + esc(hv.reason || "") + "</div>" +
        (opens.length
          ? '<table class="f12-mini-table"><thead><tr><th>超温事件</th><th>峰值℃</th><th>阈值℃</th><th>状态</th><th>开事件</th></tr></thead><tbody>' +
            opens
              .map(function (e) {
                return "<tr><td>#" + esc(e.id) + "</td><td>" + esc(e.peak_c) + "</td><td>" +
                  esc(e.threshold_c) + "</td><td>" + CS.statusBadge(e.status) + "</td><td>" +
                  esc(e.opened_at) + "</td></tr>";
              })
              .join("") + "</tbody></table>"
          : '<div class="f12-line f12-ok-text" style="margin-top:.4rem">无未关超温事件</div>') +
        '<div class="f12-line" style="margin-top:.4rem">清超温键：' +
        ((hv.clear_keys && hv.clear_keys.length) ? hv.clear_keys.map(mono).join(" ") : "无") + "</div>" +
        '<p class="chain-note" style="margin:.4rem 0 0">' + esc(hv.note || "") + "</p></div>";
    }

    async function loadView() {
      var box = valueOf("f12-hold-box", DEFAULT_BOX);
      out.innerHTML = '<p class="empty">联查中…</p>';
      try {
        var hv = await CS.api("GET", "/api/holds/release-view/" + encBox(box));
        renderView(hv);
        return hv;
      } catch (e) {
        out.innerHTML =
          '<div class="f12-check-card is-red"><h4>释态联查失败</h4><div class="f12-line f12-bad-text">' +
          esc(e.message || e) + "</div></div>";
        paintLamp(lampEl, null);
        throw e;
      }
    }

    document.getElementById("f12-hold-view-btn").addEventListener("click", function () {
      loadView().catch(function () {});
    });
    document.getElementById("f12-hold-release-btn").addEventListener("click", async function (ev) {
      if (!CS.canWrite()) {
        CS.flash("观察员只读，不能解除扣留", true);
        return;
      }
      var box = valueOf("f12-hold-box", DEFAULT_BOX);
      var btn = ev.currentTarget; // 同步捕获：await 后 event.currentTarget 会被置空
      btn.disabled = true;
      try {
        var r = await CS.api("POST", "/api/holds/release", { box_code: box });
        renderView(r.view);
        CS.flash(
          "扣留岗已处理 " + box + "：hold_box 置已放（幂等）；联查释态灯=" + r.view.light +
            (r.view.safe ? "（安全绿）" : "（超温未清，仍为红，不得涂绿）"),
          !r.view.safe
        );
        refreshLegacyTable();
      } catch (e) {
        CS.flash("解除扣留失败：" + (e.message || e), true);
      } finally {
        btn.disabled = false;
      }
    });

    CS.ready(function () {
      loadView().catch(function () {});
    });
  }

  /* ---------------- 超温事件页：清超温键 → 冷链快照表 ---------------- */

  function mountExcursions() {
    var boxInput = document.getElementById("f12-exc-box");
    var out = document.getElementById("f12-exc-out");
    if (!boxInput || !out) return;

    function render(desk) {
      var opens = desk.open_excursions || [];
      var snaps = desk.snapshots || [];
      var head = desk.excursion_open
        ? '<div class="f12-verdict is-red">超温旗未清：' + opens.length + " 条未关事件 —— 放行席必须拦</div>"
        : '<div class="f12-verdict is-green">超温旗已清：清超温键已入冷链快照表</div>';
      var openTable = opens.length
        ? '<table class="f12-mini-table"><thead><tr><th>事件</th><th>箱号</th><th>峰值℃</th><th>阈值℃</th><th>状态</th><th>开事件</th></tr></thead><tbody>' +
          opens
            .map(function (e) {
              return "<tr><td>#" + esc(e.id) + "</td><td>" + esc(e.box_code) + "</td><td>" +
                esc(e.peak_c) + "</td><td>" + esc(e.threshold_c) + "</td><td>" +
                CS.statusBadge(e.status) + "</td><td>" + esc(e.opened_at) + "</td></tr>";
            })
            .join("") + "</tbody></table>"
        : '<p class="empty">该箱没有未关超温事件</p>';
      var snapTable = snaps.length
        ? '<table class="f12-mini-table"><thead><tr><th>清超温键 clear_key</th><th>指纹</th><th>事件#</th><th>操作人</th><th>清除时刻</th></tr></thead><tbody>' +
          snaps
            .map(function (s) {
              return "<tr><td>" + mono(s.clear_key) + "</td><td>" + mono(s.fingerprint) + "</td><td>#" +
                esc(s.excursion_id) + "</td><td>" + esc(s.actor) + "</td><td>" + esc(s.cleared_at) +
                "</td></tr>";
            })
            .join("") + "</tbody></table>"
        : '<p class="empty">cold_chain_snapshot 暂无该箱清键快照（点「清超温并写键」同事务写入）</p>';
      out.innerHTML =
        '<div class="f12-check-card ' + (desk.excursion_open ? "is-red" : "is-green") +
        '" style="margin-top:.8rem"><h4>excursion_svc 超温旗 + cold_chain_snapshot 清键</h4>' +
        head + openTable +
        '<h4 style="margin-top:.7rem">冷链快照表（清超温键存证，UNIQUE）</h4>' + snapTable + "</div>";
    }

    async function load() {
      var box = valueOf("f12-exc-box", DEFAULT_BOX);
      out.innerHTML = '<p class="empty">联查中…</p>';
      try {
        render(await CS.api("GET", "/api/f12/desk/" + encBox(box)));
      } catch (e) {
        out.innerHTML =
          '<div class="f12-check-card is-red"><h4>联查失败</h4><div class="f12-line f12-bad-text">' +
          esc(e.message || e) + "</div></div>";
      }
    }

    document.getElementById("f12-exc-check").addEventListener("click", load);
    document.getElementById("f12-exc-clear").addEventListener("click", async function (ev) {
      if (!CS.canWrite()) {
        CS.flash("观察员只读，不能清超温", true);
        return;
      }
      var box = valueOf("f12-exc-box", DEFAULT_BOX);
      var btn = ev.currentTarget; // 同步捕获：await 后 event.currentTarget 会被置空
      btn.disabled = true;
      try {
        var r = await CS.api("POST", "/api/excursions/clear-box", { box_code: box });
        var snap = r.snapshot || {};
        CS.flash(
          "超温已清：事件 #" + (r.excursion && r.excursion.id) + " 已关；清超温键 " +
            snap.clear_key + " 已写入冷链快照表（指纹 " + snap.fingerprint + "）"
        );
        await load();
        refreshLegacyTable();
      } catch (e) {
        CS.flash("清超温失败：" + (e.message || e), true);
        await load();
      } finally {
        btn.disabled = false;
      }
    });

    CS.ready(load);
  }

  /* ---------------- 记录仪绑箱页：绑箱核对不改绑 ---------------- */

  function mountLoggers() {
    var boxInput = document.getElementById("f12-logger-box");
    var out = document.getElementById("f12-logger-out");
    if (!boxInput || !out) return;

    async function load() {
      var box = valueOf("f12-logger-box", DEFAULT_BOX);
      out.innerHTML = '<p class="empty">核对中…</p>';
      try {
        var desk = await CS.api("GET", "/api/f12/desk/" + encBox(box));
        var lg = desk.logger;
        var expectBm = box === DEFAULT_BOX;
        var intact = !!lg && lg.logger_no === "LOG-BM-09" && lg.status === "有效";
        var cardCls = !lg ? "is-red" : intact || !expectBm ? "is-green" : "is-red";
        var body;
        if (!lg) {
          body = '<div class="f12-line f12-bad-text">该箱没有任何记录仪绑箱记录</div>';
        } else {
          body =
            '<div class="f12-line">记录仪号：<b>' + esc(lg.logger_no) + "</b>　状态：" +
            CS.statusBadge(lg.status) + "</div>" +
            '<div class="f12-line" style="margin-top:.3rem">绑定时刻 ' + esc(lg.bound_at) +
            " · 解绑时刻 " + esc(lg.unbound_at || "—") + " · 操作人 " + esc(lg.actor) + "</div>" +
            (expectBm
              ? '<div class="f12-verdict ' + (intact ? "is-green" : "is-red") + '">' +
                (intact
                  ? "汴苗匣09 绑箱核对通过：LOG-BM-09 有效，修复全程不改绑"
                  : "汴苗匣09 绑箱异常：应为 LOG-BM-09 / 有效") +
                "</div>"
              : '<div class="f12-line f12-ok-text" style="margin-top:.4rem">该箱绑箱记录已读</div>') +
            (desk.intake
              ? '<div class="f12-line" style="margin-top:.3rem">到件批号 ' + esc(desk.intake.lot_no) +
                " · 品规 " + esc(desk.intake.product_sku) + " · 收货状态 " +
                CS.statusBadge(desk.intake.status) + "</div>"
              : "");
        }
        out.innerHTML =
          '<div class="f12-check-card ' + cardCls +
          '" style="margin-top:.8rem"><h4>logger_bind 绑箱核对（放行门闩之一；f12 不动绑箱）</h4>' +
          body + "</div>";
      } catch (e) {
        out.innerHTML =
          '<div class="f12-check-card is-red"><h4>绑箱核对失败</h4><div class="f12-line f12-bad-text">' +
          esc(e.message || e) + "</div></div>";
      }
    }

    document.getElementById("f12-logger-check").addEventListener("click", load);
    CS.ready(load);
  }

  /* ---------------- 交班贯验页：齐套灯 × 放行联查灯 双灯 ---------------- */

  function mountSurveys() {
    var boxInput = document.getElementById("f12-survey-box");
    var out = document.getElementById("f12-survey-out");
    if (!boxInput || !out) return;

    async function load() {
      var box = valueOf("f12-survey-box", DEFAULT_BOX);
      out.innerHTML = '<p class="empty">双灯联读中…</p>';
      try {
        var pair = await Promise.all([
          CS.api("GET", "/api/f12/desk/" + encBox(box)),
          CS.api("POST", "/api/linkage/evaluate", { box_code: box }),
        ]);
        var desk = pair[0];
        var link = pair[1];
        var ho = link.handoff || {};
        var hv = desk.hold_view || {};
        var kitLamp = ho.kit_ok
          ? '<span class="f12-lamp lamp-green"><span class="lamp-dot"></span>齐套灯 绿</span>'
          : '<span class="f12-lamp lamp-red"><span class="lamp-dot"></span>齐套灯 非绿</span>';
        var releaseLamp = lampSpan(hv);
        var survey = ho.survey;
        out.innerHTML =
          '<div class="f12-check-card ' + (ho.ready ? "is-green" : "is-red") +
          '" style="margin-top:.8rem"><h4>交班贯验双灯联读 · linkage.handoff_readiness（禁止单点按钮冒充双绿）</h4>' +
          '<div class="f12-desk-out" style="margin-top:0">' +
          '<div class="f12-check-card"><h4>齐套灯（handoff_survey.kit_light）</h4><div class="f12-line">' +
          kitLamp +
          (survey ? "　单号 " + esc(survey.survey_no) + " / " + CS.statusBadge(survey.status) : "　该箱无贯验单") +
          "</div></div>" +
          '<div class="f12-check-card"><h4>放行/释态联查灯（hold_svc × release_svc）</h4><div class="f12-line">' +
          releaseLamp +
          "　正式证：" + (ho.formal_release ? '<span class="f12-ok-text">已存在</span>' : '<span class="f12-bad-text">无</span>') +
          "</div></div></div>" +
          '<div class="f12-verdict ' + (ho.ready ? "is-green" : "is-red") + '">' +
          (ho.ready ? "交班贯验就绪：齐套 + 已贯验 + 无阻断 + 正式放行，四者联读通过" : "交班贯验未就绪：存在阻断，不得双绿交班") +
          "</div>" +
          '<div class="f12-line">联检拒因：' +
          ((ho.blockers || []).length
            ? ho.blockers.map(function (b) { return '<div class="f12-bad-text">• ' + esc(b) + "</div>"; }).join("")
            : '<span class="f12-ok-text">无阻断</span>') +
          "</div>" +
          '<p class="chain-note" style="margin:.4rem 0 0">' + esc(ho.note || "") + "</p></div>";
      } catch (e) {
        out.innerHTML =
          '<div class="f12-check-card is-red"><h4>双灯联查失败</h4><div class="f12-line f12-bad-text">' +
          esc(e.message || e) + "</div></div>";
      }
    }

    document.getElementById("f12-survey-check").addEventListener("click", load);
    CS.ready(load);
  }

  window.CSF12 = {
    DEFAULT_BOX: DEFAULT_BOX,
    mountReleases: mountReleases,
    mountHolds: mountHolds,
    mountExcursions: mountExcursions,
    mountLoggers: mountLoggers,
    mountSurveys: mountSurveys,
  };
})();
