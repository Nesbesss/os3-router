/* OS3 Router bridge. Runs in your own signed-in OS3 tab and lets the OS3 Router Agents page (__ROUTER__) read and
   change your agents through it, with the same requests the OS3 web app makes. It uses this tab's own OS3 sign-in and
   never sends it anywhere: the router gets only the agent list, the model keys and the answers to the changes you make
   on the Agents page. It never reads cookies or browser storage. Stop it with the Stop button or by closing the tab. */
(function () {
  "use strict";
  var ROUTER = "__ROUTER__", OS3 = "__OS3__", CODE = "__CODE__", INTERVAL = 2500;
  if (location.origin !== OS3) {
    alert("OS3 Router bridge: run this in your " + OS3 + " tab (this one is " + location.origin + ").");
    return;
  }
  var old = window.__os3RouterBridge;
  if (old && old.stop) old.stop("restarted");
  var ID = "[A-Za-z0-9_-]{1,64}";
  // the only OS3 requests this bridge makes (the router holds the same list)
  var ALLOWED = [
    ["GET", "/api/os3/rabbits"], ["GET", "/api/model-connections"],
    ["POST", "/api/model-connections/" + ID + "/models"], ["POST", "/api/os3/rabbits"],
    ["PATCH", "/api/os3/rabbits/" + ID], ["DELETE", "/api/os3/rabbits/" + ID],
    ["POST", "/api/os3/rabbits/" + ID + "/restore"]];
  function allowed(method, path) {
    return typeof path === "string" && ALLOWED.some(function (a) {
      return a[0] === method && new RegExp("^" + a[1] + "$").test(path);
    });
  }
  var token = null, tokenAt = 0, session = null, peer = null, popup = null, mode = null, stopped = false;
  var busy = false, lastSync = 0, results = [], timer = null, waiting = {}, seq = 0, ui = null, hi = null, text = "";

  // -- this tab's own OS3 sign-in: it stays inside this function -----------------------------------------
  function getToken(force) {
    if (!force && token && Date.now() - tokenAt < 240000) return Promise.resolve(token);
    return fetch("/api/auth/token", {credentials: "same-origin", redirect: "manual", headers: {accept: "application/json"}})
      .then(function (r) { return r.ok ? r.json() : {}; })
      .catch(function () { return {}; })
      .then(function (j) {
        token = j && typeof j.accessToken === "string" && j.accessToken ? j.accessToken : null;
        tokenAt = Date.now();
        return token;
      });
  }

  function os3(method, path, body, again) {
    if (!allowed(method, path)) {
      return Promise.resolve({status: 400, body: {code: "NOT_ALLOWED", message: "the bridge does not do that request"}});
    }
    return getToken(again).then(function (t) {
      if (!t) return {status: 401, body: {code: "SIGNED_OUT", message: "signed out of OS3 in this tab"}};
      var h = {accept: "application/json", authorization: "Bearer " + t};
      var init = {method: method, headers: h, credentials: "same-origin", redirect: "manual"};
      if (body !== undefined && body !== null && method !== "GET") {
        h["content-type"] = "application/json";
        init.body = JSON.stringify(body);
      }
      return fetch(path, init).then(function (r) {
        if (r.status === 401 && !again) return os3(method, path, body, true);  // a fresh sign-in token, once
        return r.json().catch(function () { return null; }).then(function (j) {
          return {status: r.type === "opaqueredirect" ? 0 : r.status, body: j};
        });
      }, function () { return {status: 502, body: {code: "UNREACHABLE", message: "this tab could not reach OS3"}}; });
    });
  }

  // -- the router: through the Agents page (postMessage), or straight (fetch) as a fallback ------------------
  function call(route, body) {
    if (mode === "fetch") {
      return fetch(ROUTER + "/api/agents/bridge/" + route, {
        method: "POST", mode: "cors", credentials: "omit", keepalive: route === "bye",
        headers: {"content-type": "application/json", "x-codex-os3": "1"}, body: JSON.stringify(body)
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) { return {status: r.status, body: j}; });
      });
    }
    return new Promise(function (resolve, reject) {
      if (!peer || peer.closed) { reject(new Error("the Agents page was closed")); return; }
      var id = "c" + (++seq);
      waiting[id] = resolve;
      setTimeout(function () {
        if (waiting[id]) { delete waiting[id]; reject(new Error("the Agents page did not answer")); }
      }, 15000);
      try { peer.postMessage({os3bridge: 1, type: "call", id: id, route: route, body: body}, ROUTER); }
      catch (e) { delete waiting[id]; reject(e); }
    });
  }

  function onMessage(e) {
    // only the Agents page, at exactly the router's address, and only the window this bridge knows
    if (e.origin !== ROUTER || !e.data || e.data.os3bridge !== 1) return;
    if (!e.source || (e.source !== window.opener && e.source !== popup)) return;
    var d = e.data;
    if (d.type === "hi" && hi) { peer = e.source; hi(); return; }
    if (e.source !== peer) return;
    if (d.type === "reply" && waiting[d.id]) {
      var f = waiting[d.id];
      delete waiting[d.id];
      f({status: d.status, body: d.body});
    } else if (d.type === "tick") {
      sync(false);
    }
  }

  function findPeer() {
    // 1) this tab was opened by the Agents page (Open OS3 there): talk to it;
    // 2) otherwise open the Agents page from here and talk to that window;
    // 3) no answer: call the router straight from this tab (only https://os3.rabbit.tech is allowed there).
    return new Promise(function (resolve) {
      var done = false;
      function finish(m) { if (!done) { done = true; hi = null; mode = m; resolve(m); } }
      hi = function () { finish("postMessage"); };
      function openPage() {
        if (done) return;
        try { popup = window.open(ROUTER + "/agents?bridge=1", "os3-router-agents"); } catch (e) { popup = null; }
        setTimeout(function () { finish("fetch"); }, popup ? 10000 : 0);
      }
      if (window.opener) {
        try { window.opener.postMessage({os3bridge: 1, type: "hello"}, ROUTER); } catch (e) { /* not the router */ }
        setTimeout(openPage, 1500);
      } else {
        openPage();  // right away: a browser allows a new window only straight after your click
      }
    });
  }

  function sync(force) {
    if (stopped || busy || !session) return;
    if (!force && Date.now() - lastSync < INTERVAL - 300) return;
    if (mode === "postMessage" && (!peer || peer.closed)) {
      stop("the Agents page was closed: open it and run the bridge again");
      return;
    }
    busy = true;
    var again = false, rabbits = null, sent = results;
    results = [];
    os3("GET", "/api/os3/rabbits").then(function (r) {
      rabbits = r;
      return os3("GET", "/api/model-connections");
    }).then(function (conns) {
      var out = rabbits.status === 401 || rabbits.status === 0;
      return call("sync", {session: session, rabbits: rabbits, connections: conns, results: sent, signed_out: out})
        .then(function (r) {
          if (r.status === 401) {
            stop("not paired any more (the router restarted, or another tab was connected): copy the bridge again");
            return;
          }
          if (r.status !== 200) throw new Error((r.body && r.body.error) || "HTTP " + r.status);
          sent = [];
          lastSync = Date.now();
          var b = rabbits.body, n = b && b.rabbits ? b.rabbits.length + 1 : null;
          badge(out ? "signed out of OS3 in this tab: sign in again" : "connected to " + ROUTER.replace(/^https?:\/\//, "") + (n ? " \u00b7 " + n + " agents" : ""), out);
          var work = ((r.body && r.body.writes) || []).slice(0, 20);
          again = work.length > 0;
          return work.reduce(function (p, w) {
            return p.then(function () {
              return os3(w.method, w.path, w.body).then(function (x) {
                results.push({id: w.id, status: x.status, body: x.body});
              });
            });
          }, Promise.resolve());
        });
    }).catch(function (e) {
      results = sent.concat(results);  // answers not delivered yet go with the next sync
      badge("the router is not answering (" + e.message + ")", true);
    }).then(function () {
      busy = false;
      if (again) sync(true);  // answer the changes right away
    });
  }

  // -- a small status pill in the corner of this tab ------------------------------------------------
  function badge(t, warn) {
    text = t;
    if (!ui) {
      var host = document.createElement("div");
      host.id = "os3-router-bridge";
      host.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:2147483647";
      var root = host.attachShadow ? host.attachShadow({mode: "open"}) : host;
      var box = document.createElement("div");
      box.style.cssText = "font:13px/1.4 system-ui,sans-serif;background:#131516;color:#ebebeb;border:1px solid #2a2a2a;" +
        "border-radius:24px;padding:6px 6px 6px 14px;display:flex;gap:10px;align-items:center;" +
        "box-shadow:0 4px 20px rgba(0,0,0,.4);max-width:420px";
      var dot = document.createElement("span");
      dot.style.cssText = "width:8px;height:8px;border-radius:50%;flex:none";
      var label = document.createElement("span");
      var btn = document.createElement("button");
      btn.textContent = "Stop";
      btn.style.cssText = "font:inherit;color:#ebebeb;background:transparent;border:1px solid #8a8e99;" +
        "border-radius:24px;padding:2px 12px;cursor:pointer";
      btn.onclick = function () { stop("stopped"); };
      box.appendChild(dot); box.appendChild(label); box.appendChild(btn);
      root.appendChild(box);
      document.documentElement.appendChild(host);
      ui = {host: host, label: label, dot: dot, btn: btn};
    }
    ui.label.textContent = "OS3 Router bridge: " + t;
    ui.dot.style.background = warn ? "#ff4612" : "#3ecf8e";
  }

  function stop(why) {
    if (stopped) return;
    if (session) { try { call("bye", {session: session}).catch(function () {}); } catch (e) { /* closing */ } }
    stopped = true;
    clearInterval(timer);
    window.removeEventListener("message", onMessage);
    window.removeEventListener("pagehide", onHide);
    token = null;
    session = null;
    text = why;
    if (ui) {
      ui.label.textContent = "OS3 Router bridge: " + why;
      ui.dot.style.background = "#8a8e99";
      ui.btn.style.display = "none";
      setTimeout(function () { ui.host.remove(); }, 8000);
    }
    if (window.__os3RouterBridge === api) window.__os3RouterBridge = null;
  }

  function onHide() { stop("tab closed"); }

  var api = {stop: stop, status: function () { return {text: text, mode: mode, paired: !!session}; }};
  window.__os3RouterBridge = api;
  var code = CODE && CODE.charAt(0) !== "_" ? CODE : (prompt("OS3 Router bridge for " + ROUTER + "/agents: the pairing code shown on that page") || "").trim();
  if (!code) { window.__os3RouterBridge = null; return; }
  window.addEventListener("message", onMessage);
  window.addEventListener("pagehide", onHide);
  badge("connecting to " + ROUTER + "\u2026", true);  // the router this bridge (or bookmark) was made for
  findPeer().then(function () {
    return call("pair", {code: code}).catch(function (e) {
      throw new Error(mode === "fetch" ? "this tab could not reach the router. Open " + ROUTER + "/agents, press Open OS3 " +
        "there and run the bridge in the tab it opens" : e.message);
    });
  }).then(function (r) {
    if (r.status !== 200 || !r.body || !r.body.session) {
      throw new Error("the router at " + ROUTER + " says: " + ((r.body && r.body.error) || "pairing refused (HTTP " + r.status + ")"));
    }
    session = r.body.session;
    timer = setInterval(function () { sync(false); }, INTERVAL);
    sync(true);
  }).catch(function (e) {
    stop(e.message);
  });
})();
