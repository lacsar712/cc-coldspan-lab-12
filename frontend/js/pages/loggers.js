/* 冷链跨段 · 记录仪绑箱 */
(function () {
  CS.bindPage({
    active: 'loggers',
    apiBase: '/api/loggers',
    preferredKeys: ['id', 'box_code', 'logger_no', 'status', 'bound_at'],
    formMap: {

    },
  });
  // cs_f12：汴苗匣09 绑箱核对（LOG-BM-09 有效，不改绑）
  if (window.CSF12) CSF12.mountLoggers();
})();
