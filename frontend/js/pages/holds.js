/* 冷链跨段 · 扣留匣 */
(function () {
  CS.bindPage({
    active: 'holds',
    apiBase: '/api/holds',
    preferredKeys: ['id', 'box_code', 'reason', 'status', 'placed_at'],
    formMap: {

    },
  });
  // cs_f12：释态灯联查（hold_svc × excursion_svc），已放但超温未清仍亮红
  if (window.CSF12) CSF12.mountHolds();
})();
