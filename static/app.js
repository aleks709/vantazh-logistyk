// app.js — інтерфейс: тема, меню, підтвердження дій, форма заявки, PWA
(function () {
  const root = document.documentElement;
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) {} },
  };

  // ---- тема ----
  document.querySelectorAll("[data-theme-toggle]").forEach(b => b.addEventListener("click", () => {
    const next = root.dataset.theme === "dark" ? "light" : "dark";
    root.dataset.theme = next;
    store.set("theme", next);
  }));

  // ---- мобільне меню ----
  const side = document.querySelector(".side");
  document.querySelectorAll("[data-menu]").forEach(b => b.addEventListener("click", () => side && side.classList.toggle("open")));

  // ---- підтвердження небезпечних дій ----
  document.querySelectorAll("form[data-confirm]").forEach(f => f.addEventListener("submit", e => {
    if (!window.confirm(f.dataset.confirm)) e.preventDefault();
  }));

  // ---- швидкий вхід демо-користувачем ----
  document.querySelectorAll("[data-demo]").forEach(b => b.addEventListener("click", () => {
    document.querySelector("[name=email]").value = b.dataset.demo;
    document.querySelector("[name=password]").focus();
  }));

  // ---- автозастосування фільтрів-селектів ----
  document.querySelectorAll("form[data-autosubmit] select").forEach(s => s.addEventListener("change", () => s.form.submit()));

  // ---- копіювання посилання ----
  document.querySelectorAll("[data-copy]").forEach(b => b.addEventListener("click", async () => {
    const input = document.querySelector(b.dataset.copy);
    try { await navigator.clipboard.writeText(input.value); }
    catch (e) { input.select(); document.execCommand && document.execCommand("copy"); }
    const old = b.textContent; b.textContent = "Скопійовано"; setTimeout(() => b.textContent = old, 1800);
  }));

  // ---- PWA ----
  if ("serviceWorker" in navigator && location.hostname) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  // ---- форма заявки ----
  const list = document.getElementById("cargo-list");
  if (!list) return;
  const tpl = document.getElementById("cargo-template").innerHTML;
  let next = list.querySelectorAll(".cargo-row").length;

  function bindRow(row) {
    const type = row.querySelector("select[name^=cargo_type_id]");
    const temp = row.querySelector(".temp-fields");
    const adr = row.querySelector(".adr-field");
    const fragile = row.querySelector("input[name^=is_fragile]");
    const stack = row.querySelector("input[name^=is_stackable]");
    const layers = row.querySelector(".layers-field");
    function sync() {
      const opt = type.options[type.selectedIndex];
      const needTemp = opt && opt.dataset.temp === "1";
      temp.hidden = !needTemp;
      if (!needTemp) temp.querySelectorAll("input").forEach(i => i.value = "");
      const needAdr = opt && opt.dataset.adr === "1";
      adr.hidden = !needAdr;
      if (!needAdr) adr.querySelector("select").value = "";
      if (fragile.checked) stack.checked = false;
      stack.disabled = fragile.checked;
      layers.hidden = !stack.checked;
    }
    [type, fragile, stack].forEach(el => el.addEventListener("change", sync));
    sync();
    row.querySelector(".rm").addEventListener("click", () => {
      if (list.querySelectorAll(".cargo-row").length > 1) row.remove();
    });
  }
  function addRow() {
    const wrap = document.createElement("div");
    wrap.innerHTML = tpl.replace(/__i__/g, next++);
    const row = wrap.firstElementChild;
    list.appendChild(row);
    bindRow(row);
  }
  list.querySelectorAll(".cargo-row").forEach(bindRow);
  if (!list.querySelector(".cargo-row")) addRow();
  document.getElementById("add-cargo").addEventListener("click", addRow);

  const dist = JSON.parse(document.getElementById("distances").textContent);
  const routes = JSON.parse(document.getElementById("routes").textContent);
  const $ = n => document.querySelector(`[name=${n}]`);
  const o = $("origin_city_id"), d = $("dest_city_id"), km = $("distance_km"), client = $("client_id"), saved = $("saved_route");

  function fillKm() {
    const a = parseInt(o.value), b = parseInt(d.value);
    if (!a || !b) return;
    if (a === b) { km.value = km.value || 25; return; }
    const key = Math.min(a, b) + "-" + Math.max(a, b);
    if (dist[key]) km.value = dist[key];
  }
  o.addEventListener("change", fillKm);
  d.addEventListener("change", fillKm);

  function fillRoutes() {
    if (!saved) return;
    const cid = client ? client.value : saved.dataset.client;
    const items = routes[cid] || [];
    saved.innerHTML = '<option value="">— новий маршрут —</option>' +
      items.map(r => `<option value="${r.id}">${r.label.replace(/</g, "&lt;")}</option>`).join("");
    saved.closest(".saved-wrap").hidden = items.length === 0;
  }
  if (saved) {
    fillRoutes();
    if (client) client.addEventListener("change", fillRoutes);
    saved.addEventListener("change", () => {
      const cid = client ? client.value : saved.dataset.client;
      const r = (routes[cid] || []).find(x => String(x.id) === saved.value);
      if (!r) return;
      o.value = r.origin_city_id; d.value = r.dest_city_id;
      $("origin_address").value = r.origin_address; $("dest_address").value = r.dest_address;
      km.value = r.distance_km;
    });
  }

  const p = $("pickup_at"), del = $("deliver_by");
  p.addEventListener("change", () => { del.min = p.value; if (!del.value || del.value <= p.value) del.value = p.value; });
})();
