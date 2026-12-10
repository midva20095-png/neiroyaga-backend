/* Справка внутри чата поддержки. Кнопки и поиск не открывают соединение с оператором. */
(function () {
  "use strict";
  var root = document.getElementById("nyhelp");
  if (!root || root.dataset.kbReady) return;
  root.dataset.kbReady = "1";
  var log = root.querySelector(".log");
  var input = root.querySelector("textarea");
  var draft = root.querySelector(".draft");
  var opener = root.querySelector(".kbopen");
  if (!log || !input) return;
  var api = (root.getAttribute("data-api") || "").replace(/\/$/, "");
  var demoNode = document.getElementById("nyhelp-kb-data");
  var demo = null;
  if (root.getAttribute("data-demo") === "1" && demoNode) {
    try { demo = JSON.parse(demoNode.textContent); } catch (e) { demo = null; }
  }
  var state = { ready: false, operator: false, stack: [], card: null, pack: null, zoomFrom: null };

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function btn(label, fn, cls) {
    var b = el("button", cls || "kbbtn", label);
    b.type = "button";
    b.addEventListener("click", function () { fn(); });
    return b;
  }
  function humanActive() {
    return !!log.querySelector(".row.outgoing");
  }
  function status(text) {
    var box = state.card && state.card.querySelector(".kblive");
    if (box) box.textContent = text || "";
  }
  function assetUrl(file) {
    if (!file) return "";
    if (demo) return "images/" + file;
    return api + "/api/support/kb/assets/" + encodeURIComponent(file);
  }
  function articleById(id) {
    var list = (state.pack && state.pack.articles) || [];
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
    return null;
  }
  function detach() { state.card = null; }
  function mount() {
    var old = log.querySelector(".kbcard");
    if (old) old.remove();
    var card = el("div", "row kbcard");
    card.setAttribute("data-kind", "kb_card");
    var bubble = el("div", "bubble kb");
    var live = el("div", "kblive");
    live.setAttribute("role", "status");
    live.setAttribute("aria-live", "polite");
    bubble.appendChild(live);
    card.appendChild(bubble);
    log.appendChild(card);
    state.card = card;
    log.scrollTop = log.scrollHeight;
    return bubble;
  }
  function showMenu() {
    var bubble = mount();
    bubble.appendChild(el("b", "kbtitle", "Здравствуйте! Чем помочь?"));
    bubble.appendChild(el("p", "kbtext", "Выберите тему. Я покажу инструкцию по шагам."));
    bubble.appendChild(searchBox());
    var grid = el("div", "kbgrid");
    (state.pack.categories || []).forEach(function (cat) {
      grid.appendChild(btn(cat.title, function () { showCategory(cat); }));
    });
    grid.appendChild(btn("Связаться с оператором", function () { needOperator("Связаться с оператором"); }, "kbbtn gold"));
    bubble.appendChild(grid);
    footnote(bubble);
  }
  function searchBox() {
    var wrap = el("form", "kbsearch");
    wrap.setAttribute("role", "search");
    var field = el("input");
    field.type = "search";
    field.maxLength = 200;
    field.placeholder = "Например: не пришли кредиты";
    field.setAttribute("aria-label", "Поиск по справке");
    wrap.appendChild(field);
    wrap.addEventListener("submit", function (e) {
      e.preventDefault();
      runSearch(field.value);
    });
    return wrap;
  }
  function footnote(bubble) {
    bubble.appendChild(el("p", "kbnote", "Справочные действия не расходуют кредиты и не уходят оператору."));
  }
  function showCategory(cat) {
    var bubble = mount();
    bubble.appendChild(el("b", "kbtitle", cat.title));
    var grid = el("div", "kbgrid");
    (state.pack.articles || []).filter(function (a) { return a.category === cat.id; }).forEach(function (a) {
      grid.appendChild(btn(a.title, function () { loadArticle(a.id); }));
    });
    bubble.appendChild(grid);
    nav(bubble, function () { showMenu(); });
  }
  function showArticle(article, stepIndex) {
    var steps = article.steps || [];
    var step = steps[stepIndex] || { n: 1, text: article.title };
    var bubble = mount();
    bubble.appendChild(el("b", "kbtitle", article.title));
    bubble.appendChild(el("p", "kbtext", (step.n || stepIndex + 1) + ". " + (step.text || "")));
    if (step.asset || step.image) {
      var file = step.asset || String(step.image || "").split("/").pop();
      var zoom = el("button", "kbzoom");
      zoom.type = "button";
      zoom.setAttribute("aria-label", "Увеличить изображение, шаг " + (step.n || stepIndex + 1));
      var img = el("img");
      img.src = assetUrl(file);
      img.alt = step.alt || article.title;
      img.loading = "lazy";
      var badge = el("span", "kbbadge", String(step.n || stepIndex + 1));
      zoom.appendChild(badge);
      zoom.appendChild(img);
      zoom.addEventListener("click", function () { openZoom(img.src, img.alt, zoom); });
      bubble.appendChild(zoom);
    }
    if (article.note) bubble.appendChild(el("p", "kbnote", article.note));
    var row = el("div", "kbgrid");
    if (stepIndex > 0) row.appendChild(btn("Предыдущий шаг", function () { showArticle(article, stepIndex - 1); }));
    if (stepIndex < steps.length - 1) row.appendChild(btn("Следующий шаг", function () { showArticle(article, stepIndex + 1); }));
    bubble.appendChild(row);
    if (article.url) {
      var link = el("a", "kblink", "Открыть страницу");
      link.href = article.url;
      link.target = "_blank";
      link.rel = "noopener";
      bubble.appendChild(link);
    }
    var related = el("div", "kbgrid");
    (article.related || []).forEach(function (rel) {
      var id = rel.id || rel;
      var title = rel.title || (articleById(id) || {}).title || id;
      related.appendChild(btn(title, function () { loadArticle(id); }));
    });
    if (related.childNodes.length) {
      bubble.appendChild(el("p", "kbtext", "По теме"));
      bubble.appendChild(related);
    }
    var end = el("div", "kbgrid");
    end.appendChild(btn("Помогло", function () { helpful(article); }, "kbbtn gold"));
    end.appendChild(btn("Нужен оператор", function () { needOperator(article.title); }));
    bubble.appendChild(end);
    nav(bubble, function () {
      var cat = (state.pack.categories || []).filter(function (c) { return c.id === article.category; })[0];
      if (cat) showCategory(cat); else showMenu();
    });
    var title = bubble.querySelector(".kbtitle");
    if (title) { title.tabIndex = -1; title.focus(); }
  }
  function nav(bubble, back) {
    var row = el("div", "kbgrid");
    row.appendChild(btn("Назад", back));
    row.appendChild(btn("Главное меню", showMenu));
    bubble.appendChild(row);
  }
  function showResults(payload, query) {
    var bubble = mount();
    var results = payload.results || [];
    bubble.appendChild(el("b", "kbtitle", results.length ? "Нашёл в справке" : "В справке нет готового ответа"));
    if (!results.length) {
      bubble.appendChild(el("p", "kbtext", "Можно открыть меню или написать оператору. Сообщение само не отправится."));
    } else if (!payload.confident) {
      bubble.appendChild(el("p", "kbtext", "Выберите подходящую тему."));
    }
    var grid = el("div", "kbgrid");
    results.forEach(function (item) {
      grid.appendChild(btn(item.title, function () {
        loadArticle(item.id);
      }));
    });
    grid.appendChild(btn("Главное меню", showMenu));
    grid.appendChild(btn("Нужен оператор", function () { needOperator(query || "Вопрос в справке"); }));
    bubble.appendChild(grid);
    status("Это не отправлено оператору.");
  }
  function loadArticle(id) {
    var cached = articleById(id);
    if (demo || (cached && cached.steps)) {
      if (cached) showArticle(cached, 0);
      return;
    }
    fetch(api + "/api/support/kb/articles/" + encodeURIComponent(id), { credentials: "omit" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data || !data.article) { status("Инструкция сейчас недоступна."); return; }
        var article = data.article;
        var list = state.pack.articles || [];
        var i;
        for (i = 0; i < list.length; i++) {
          if (list[i].id === article.id) { list[i] = Object.assign({}, list[i], article); article = list[i]; break; }
        }
        showArticle(article, 0);
      })
      .catch(function () { status("Нет связи со справкой. Чат с оператором на месте."); });
  }
  function runSearch(query) {
    query = (query || "").trim();
    if (!query) { showMenu(); return; }
    if (demo) {
      showResults(demoSearch(query), query);
      return;
    }
    fetch(api + "/api/support/kb/search?q=" + encodeURIComponent(query), { credentials: "omit" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (data && data.confident && data.results && data.results.length === 1) loadArticle(data.results[0].id);
        else showResults(data || { results: [] }, query);
      })
      .catch(function () { status("Поиск справки недоступен. Сообщение оператору не отправлялось."); });
  }
  function demoSearch(query) {
    var q = query.toLowerCase().replace(/ё/g, "е");
    var results = [];
    (state.pack.articles || []).forEach(function (article) {
      var blob = (article.title + " " + (article.keywords || []).join(" ") + " " + (article.steps || []).map(function (s) { return s.text; }).join(" ")).toLowerCase();
      if (blob.indexOf(q) >= 0 || q.split(/\s+/).some(function (t) { return t.length > 2 && blob.indexOf(t) >= 0; })) results.push({ id: article.id, title: article.title });
    });
    return { results: results.slice(0, 5), confident: results.length === 1 };
  }
  function helpful(article) {
    status("Спасибо. Оператору это не отправляется.");
    if (demo) return;
    fetch(api + "/api/support/kb/feedback", {
      method: "POST",
      credentials: "omit",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ slug: article.id })
    }).catch(function () {});
  }
  function needOperator(title) {
    state.operator = true;
    var text = "Тема: " + title + "\n";
    if (input.value.indexOf(text) !== 0) input.value = (text + input.value).slice(0, 3000);
    input.focus();
    status("Черновик не отправлен. Проверьте текст и нажмите «Отправить».");
  }
  function intercept() {
    if (!state.ready || state.operator || humanActive()) return false;
    if (draft && !draft.hidden) return false;
    var text = input.value.trim();
    if (!text) return false;
    runSearch(text);
    return true;
  }
  function openZoom(src, alt, from) {
    closeZoom();
    state.zoomFrom = from || null;
    var box = el("div", "nyhelp-kblight");
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-modal", "true");
    box.setAttribute("aria-label", "Увеличенное изображение");
    var img = el("img");
    img.src = src;
    img.alt = alt || "";
    var close = el("button", "kbbtn", "Закрыть");
    close.type = "button";
    close.addEventListener("click", closeZoom);
    box.addEventListener("click", function (e) { if (e.target === box) closeZoom(); });
    box.appendChild(img);
    box.appendChild(close);
    root.appendChild(box);
    close.focus();
  }
  function closeZoom() {
    var box = root.querySelector(".nyhelp-kblight");
    if (box) box.remove();
    if (state.zoomFrom) { state.zoomFrom.focus(); state.zoomFrom = null; }
  }
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeZoom();
  });
  function arm(pack) {
    state.pack = pack;
    state.ready = true;
    if (opener) opener.hidden = false;
    if (!state.operator && !humanActive()) showMenu();
  }
  window.nyhelpKbIntercept = intercept;
  window.nyhelpKbDetach = detach;
  window.nyhelpKbRefresh = function () {
    if (!state.ready || state.operator || humanActive()) return;
    if (!log.querySelector(".kbcard")) showMenu();
  };
  if (opener) opener.addEventListener("click", function () { if (state.ready) showMenu(); });
  if (demo && demo.categories && demo.articles) { arm(demo); return; }
  if (!api) return;
  fetch(api + "/api/support/kb/categories", { credentials: "omit" })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (data) {
      if (!data || !data.published || !data.categories || !data.categories.length) return;
      return fetch(api + "/api/support/kb/articles", { credentials: "omit" })
        .then(function (r) { return r.json(); })
        .then(function (list) {
          arm({ categories: data.categories, articles: (list && list.articles) || [] });
        });
    })
    .catch(function () {});
})();
