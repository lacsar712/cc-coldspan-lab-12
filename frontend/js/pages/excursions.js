/* 冷链跨段 · 超温事件 */
(function () {
  CS.bindPage({
    active: 'excursions',
    apiBase: '/api/excursions',
    preferredKeys: ['id', 'box_code', 'peak_c', 'threshold_c', 'status', 'opened_at'],
    formMap: {
      peak_c: (v) => Number(v),
      threshold_c: (v) => Number(v),
    },
  });
  // cs_f12：清超温键落冷链快照表，回显 clear_key / 指纹
  if (window.CSF12) CSF12.mountExcursions();
})();
