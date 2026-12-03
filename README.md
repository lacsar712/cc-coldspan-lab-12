# cc-coldspan-lab · 冷链跨段中转台

其他垂类 · 冷链药品中转合规。

- 后端：Litestar + Uvicorn + SQLite  
- 前端：多 HTML 真翻页 + 右侧冰青抽屉  
- 端口：**13100**（docker compose 宿主映射 **13111:13100**）  
- 账号：`dispatcher` / `coldspan`（写）或 `observer` / `coldspan`（只读）

## 主链八页

廊道名册 → 到件收货 → 记录仪绑箱 → 超温事件 → 扣留匣 → 放行证 → 路段铅封 → 交班贯验

跨表联检读口走 `/api/linkage/*` 与页面「跨表联检」面板，禁止单点冒充齐套。

## 本地

```powershell
cd claude-workspace\scripts
python _smoke_lab_access.py --dir ..\cc-coldspan-lab --keep-up
# http://127.0.0.1:13100/login
```

## cs_f12 · 汴苗匣09「扣留刚解除、超温未清就出放行证」修复

场景：**汴苗匣09** 已解除扣留（hold_box=已放），但 9.6℃ 超温事件未关闭。旧链路下释态灯可能假安全绿、warm 尝试可能静默出正式证、两个放行席并发处理同一箱可能出第二张证。本次修复范围仅限「扣留释放后未清超温仍放行」，不改动既有收货/绑仪/铅封/贯验门闩，**全程不改绑 LOG-BM-09**。

### 四条验收口径与代码落点

| 验收口径 | 后端归属（各自修各自读/写口，禁止单点救齐） | 前端呈现 |
| --- | --- | --- |
| ① 超温未清不得放行 | `services/excursion_svc.py` 拥有超温旗与清键；清超温把 `clear_key`+规范指纹写入 `cold_chain_snapshot`（UNIQUE）。`services/release_svc.py` 的 `evaluate_release` 联读超温旗/释态/收货/绑仪，`issue_formal_release` 是唯一正式放行写口，未清超温一律 `ReleaseGateError`（HTTP 400） | 放行页①卡显示未关事件与清键；读集合未清组行按钮 `disabled`，文案「超温/门闩未清·禁放」 |
| ② 被拦尝试不新增正式证 | 拒回在**同一事务**写 `bypass_ledger`（track=`带温影子`/`门闩拦截`，result=`拒回`）并提交后才抛错；`release_cert` 不插入任何行 | 闪条回刷完整中文拒因；③卡读最新拒回影子；触发通用证列表刷新（顺势拒回刷） |
| ③ 释态灯不再假安全 | `services/hold_svc.py` 的 `release_view_for_box` 是释态灯唯一读口：`safe = 扣留状态=='已放' and not excursion_open`，输出 `light` 红/绿与 `lamp_class`；`linkage.py` 保持只读聚合 | 扣留页大灯、放行页④灯、贯验页双灯全部直接渲染后端结论，前端不自行判定安全 |
| ④ 同一箱不出第二张证（含并发） | 箱级 `threading.Lock` 串行 + `PRAGMA busy_timeout` + `BEGIN IMMEDIATE` + 事务内正式证复查；重复者写 `争用拦截/冲突` 账册后抛 `ReleaseConflict`（HTTP 409）。成功时 `release_cert`（正式轨）与 `bypass_ledger`（track=`正式双写`，result=`放行`，挂 cert_id）**同事务双写**；`reconcile_shadows` 双向对账 | 行内放行成功后再点同一行，收到 409「同一箱已有正式放行证…禁止重复出第二张证」并回刷 |

放行读册形态：`release_read_set()` 返回 `cleared`/`uncleared` 拆分（按超温旗，未清组绝不涂可放）、`formal_set`（放行册只收 `status='正式'`）、`cards`（`bypass_ledger` 中 `tag='释扣牌'` 的旁路指纹卡）与 `fingerprint_set`。新增现场复位口 `POST /api/f12/setup {"reset":true}` 重建 warm 现场（扣留已放 + 超温未清 + 无汴苗正式证）。

### 验证命令

```bash
# 1) f12 三组红/绿测试（test_cs_f12_a/b/c，先红后绿，未跳过）
/tmp/cs-venv/bin/python -m pytest tests/test_cs_f12_a.py tests/test_cs_f12_b.py tests/test_cs_f12_c.py -q
# 全量测试（含既有主链/种子测试；f12 测试各自重定向临时库，
# 既有 6 个 repo 测试默认用 db.py 的 /data，沙箱无写权限时覆盖到可写目录）
COLDSPAN_DATA=/tmp/cs-pytest-data /tmp/cs-venv/bin/python -m pytest tests/ -q

# 2) 并发双桌脚本 race_cs_12.py（stdlib，真实 HTTP + Barrier 双线程，47 项检查）
python3 race_cs_12.py --base-url http://127.0.0.1:13100
# Docker 映射端口：python3 race_cs_12.py --base-url http://127.0.0.1:13111
# 结果落 race_cs_12_result.json；warm 双请求均 400、cold 双请求恰一 2xx 一 409、
# 正式证恰一张、旁路账册 放行=1/冲突=1/拒回≥3 且对账 balanced

# 3) 起服务（本地裸跑）
cd backend && COLDSPAN_DATA=./data COLDSPAN_FRONTEND=../frontend \
  PYTHONPATH=. /tmp/cs-venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 13100
# 或 docker compose up --build 后访问 http://127.0.0.1:13111

# 4) 五页人工/脚本走查顺序：/holds → /releases → /excursions → /loggers → /surveys
#    每页底部「cs_f12」面板默认箱号 汴苗匣09；建议顺序：
#    holds 看红灯且解除扣留仍红 → releases warm 放行被 400 拒回 →
#    excursions 点「清超温并写键」得到 CLR:汴苗匣09:E* 快照 →
#    loggers 核对 LOG-BM-09/有效且不改绑 → surveys 双灯联读 →
#    回 releases 已清组行内「放行」成功，再点同一行得 409。
```

前端另有 jsdom 真实页面冒烟（加载五个真实 HTML + 真实 `common.js`/`f12.js`/页面 JS，fetch 透传运行中的服务器并驱动点击），曾捕获并修复行按钮 `data-f12-issue` 属性少闭合引号导致箱号串味的缺陷；修复后五页交互全绿、无脚本运行时错误。
