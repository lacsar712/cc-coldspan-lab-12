/* 冷链跨段 · 放行证 */
(function () {
  CS.bindPage({
    active: 'releases',
    apiBase: '/api/releases',
    preferredKeys: ['id', 'cert_no', 'box_code', 'cert_kind', 'status', 'issued_at'],
    formMap: {

    },
  });
  // cs_f12：放行席四下 + 正式集合读集 + 已清/未清拆分 + 释扣牌指纹集
  if (window.CSF12) CSF12.mountReleases();
})();
