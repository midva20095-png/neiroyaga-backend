/* Копия переписки в архив v2. При выключенном флаге запрос получает 404 и чат остаётся прежним.
   В Telegram эта копия не отправляется: канал live здесь не ставится. */
(function () {
  var root = document.querySelector("#nyhelp");
  if (!root || root.getAttribute("data-demo") === "1") return;
  var api = root.getAttribute("data-api") || "";
  if (!api) return;
  var key = "nyhelp-v2";
  var state = { on: false, caseId: "", sessionId: "", secret: "", cursor: 0 };

  function read() {
    try { return JSON.parse(localStorage.getItem(key) || "null"); }
    catch (e) { return null; }
  }
  function write() {
    try {
      localStorage.setItem(key, JSON.stringify({
        caseId: state.caseId, sessionId: state.sessionId, secret: state.secret, cursor: state.cursor
      }));
    } catch (e) {}
  }
  function auth() {
    return "Guest " + state.sessionId + "." + state.secret;
  }
  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, function (c) {
      var n = Math.random() * 16 | 0;
      return (c === "x" ? n : (n & 3 | 8)).toString(16);
    });
  }
  function arm(saved) {
    state.on = true;
    state.caseId = saved.case_id || saved.caseId;
    state.sessionId = saved.session_id || saved.sessionId;
    state.secret = saved.secret;
    state.cursor = saved.cursor || 0;
    sync();
  }
  function boot() {
    var saved = read();
    if (saved && saved.sessionId && saved.secret && saved.caseId) {
      arm(saved);
      return;
    }
    fetch(api + "/api/support/v2/guest-session", { method: "POST", credentials: "omit" })
      .then(function (r) { return r.status === 404 ? null : r.json(); })
      .then(function (data) {
        if (!data || !data.ok) return;
        arm(data);
        write();
      })
      .catch(function () {});
  }
  window.nyhelpArchiveAck = function (pending) {
    if (!state.on || !pending) return;
    var id = pending.archiveId || uuid();
    pending.archiveId = id;
    var text = String(pending.text || "");
    var body = { case_id: state.caseId, client_message_id: id, body: pending.media ? "" : text.slice(0, 3000) };
    if (pending.media && text.indexOf("data:") === 0) body.attachment = text;
    if (!body.body && !body.attachment) return;
    fetch(api + "/api/support/v2/messages", {
      method: "POST",
      credentials: "omit",
      headers: { "content-type": "application/json", authorization: auth() },
      body: JSON.stringify(body)
    }).then(function (r) { return r.ok ? r.json() : null; }).then(function (data) {
      if (!data || !data.ok || !(data.message_id > state.cursor)) return;
      state.cursor = data.message_id;
      write();
    }).catch(function () {});
  };
  window.nyhelpArchiveClose = function () {
    if (!state.on) return;
    fetch(api + "/api/support/v2/close", {
      method: "POST",
      credentials: "omit",
      headers: { "content-type": "application/json", authorization: auth() },
      body: JSON.stringify({ case_id: state.caseId })
    }).catch(function () {});
  };
  function sync() {
    var url = api.replace(/^http/i, "ws") + "/support/v2/ws";
    var socket;
    try { socket = new WebSocket(url); }
    catch (e) { return; }
    socket.onopen = function () {
      socket.send(JSON.stringify({
        session_id: state.sessionId, secret: state.secret, cursor: state.cursor
      }));
    };
    socket.onmessage = function (event) {
      var data;
      try { data = JSON.parse(event.data); }
      catch (e) { return; }
      if (data.type !== "replay") return;
      var last = 0;
      (data.messages || []).forEach(function (message) {
        if (message.id > last) last = message.id;
      });
      if (last > state.cursor) state.cursor = last;
      write();
      try { socket.send(JSON.stringify({ type: "delivered", cursor: state.cursor })); }
      catch (e) { return; }
      if (data.next_cursor) {
        try { socket.send(JSON.stringify({ type: "sync", cursor: state.cursor })); }
        catch (e) {}
        return;
      }
      try { socket.close(); }
      catch (e) {}
    };
  }
  boot();
})();
