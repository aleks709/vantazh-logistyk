// застосувати збережену тему до відмальовування сторінки (без «спалаху»)
(function () { try { var t = localStorage.getItem("theme"); if (t) document.documentElement.dataset.theme = t;
  else if (window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches) document.documentElement.dataset.theme = "dark"; } catch (e) {} })();
