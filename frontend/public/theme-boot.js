/* 首屏主题引导 —— 必须同步加载，先于任何样式求值。
   服务端 CSP 为 script-src 'self'，不允许内联脚本。 */
(function () {
  var theme = 'dark';
  try {
    if (localStorage.getItem('livescope-theme') === 'light') theme = 'light';
  } catch (_) {
    /* 读不到存储时按默认深色。 */
  }
  document.documentElement.dataset.theme = theme;
})();
