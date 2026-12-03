/* 冷链跨段 · 交班贯验 */
(function () {
  CS.bindPage({
    active: 'surveys',
    apiBase: '/api/surveys',
    preferredKeys: ['id', 'survey_no', 'box_code', 'kit_light', 'status', 'concluded_at'],
    formMap: {

    },
  });
  // cs_f12：齐套灯 × 放行联查灯双灯联读，超温未清不双绿
  if (window.CSF12) CSF12.mountSurveys();
})();
