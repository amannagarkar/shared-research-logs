
/* ── Shortcuts popup + feature requests ── */
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  localStorage.setItem('theme', t);
  var m = document.querySelector('meta[name=theme-color]');   // tints Safari's tab bar / title bar
  if (m && window.THEME_BG) m.content = THEME_BG[t] || m.content;
}
function setTimerFont(t) {
  document.documentElement.dataset.timer = t;
  localStorage.setItem('timerFont', t);
}
function openHelp() {
  document.getElementById('help').hidden = false;
  if (window.shareLoad) shareLoad();
  if (window.dataFolderLoad) dataFolderLoad();
  var fx = document.getElementById('fx-select'); if (fx) fx.value = document.documentElement.dataset.fx === 'off' ? 'off' : 'on';
  document.getElementById('timer-select').value = document.documentElement.dataset.timer || 'lines';
  document.getElementById('theme-select').value = document.documentElement.dataset.theme || 'crt';
  frLoad();
}
function closeHelp() { document.getElementById('help').hidden = true; }
function frLoad() {
  fetch('/api/requests').then(function(r){ return r.json(); }).then(function(rows){
    var ul = document.getElementById('fr-list'); ul.innerHTML = '';
    rows.forEach(function(r){
      var li = document.createElement('li'); li.className = r.status === 'done' ? 'done' : '';
      li.innerHTML = '<input type="checkbox"' + (r.status === 'done' ? ' checked' : '') + '><span></span><em></em><button type="button" title="Delete">✕</button>';
      li.querySelector('span').textContent = r.text;
      li.querySelector('em').textContent = r.status === 'done' ? 'done' : r.status === 'in-progress' ? 'in progress' : 'sent ' + r.created_at.slice(5, 10);
      li.querySelector('input').onchange = function(){ postJSON('/api/requests/' + r.id, { status: this.checked ? 'done' : 'open' }).then(frLoad); };
      li.querySelector('button').onclick = function(){ fetch('/api/requests/' + r.id, { method: 'DELETE' }).then(frLoad); };
      ul.appendChild(li);
    });
  });
}
function frSend() {
  var t = document.getElementById('fr-text'), v = t.value.trim();
  if (!v) return;
  postJSON('/api/requests', { text: v }).then(function(){ t.value = ''; frLoad(); });
}
document.addEventListener('keydown', function(e){
  var h = document.getElementById('help');
  if (h && !h.hidden) {
    if (isExitKey(e)) { e.preventDefault(); closeHelp(); }
    else if (e.key === 'Enter' && e.metaKey && e.target.id === 'fr-text') { e.preventDefault(); frSend(); }
    return;
  }
  var t = e.target, typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
  if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === '?') { e.preventDefault(); openHelp(); return; }
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    var a = document.querySelector('#page [data-nav="' + (e.key === 'ArrowLeft' ? 'prev' : 'next') + '"]');
    if (a) { e.preventDefault(); a.click(); }
  }
});

/* ── FAB: expands when the pointer comes within ~150px ── */
(function(){
  var fab = document.getElementById('fab'), pending = false, mx = 0, my = 0;
  function check() {
    pending = false;
    var near;
    if (fab.classList.contains('open')) {          // stay open while over the bar (+24px slack)
      var L = fab.querySelector('.fab-side.l').getBoundingClientRect(), R = fab.querySelector('.fab-side.r').getBoundingClientRect();
      near = mx > L.left - 24 && mx < R.right + 24 && my > L.top - 24 && my < L.bottom + 24;
    } else {                                       // open only when really close to the + button
      var b = fab.querySelector('.fab-main').getBoundingClientRect();
      near = Math.hypot(mx - (b.left + b.width/2), my - (b.top + b.height/2)) < b.width/2 + 20;
    }
    fab.classList.toggle('open', near || fab.contains(document.activeElement));
  }
  document.addEventListener('mousemove', function(e){ mx = e.clientX; my = e.clientY; if (!pending) { pending = true; requestAnimationFrame(check); } }, {passive:true});
  document.addEventListener('mouseleave', function(){ fab.classList.remove('open'); });
  fab.addEventListener('focusin', function(){ fab.classList.add('open'); });
  fab.addEventListener('focusout', function(){ setTimeout(check, 0); });
  window.markNav = function() {
    var p = location.pathname;
    // Remember where you were, so the to-dos page can offer "Back"
    try { if (p !== '/todos') sessionStorage.setItem('backTo', p + location.search); } catch (e) {}
    fab.querySelectorAll('.fab-link').forEach(function(a){
      var ap = a.dataset.path;
      a.classList.toggle('active', p === ap || (ap === '/entries' && p.indexOf('/entry/') === 0) || (ap === '/dashboard' && p === '/'));
    });
  };
  markNav();
  document.addEventListener('keydown', function(e){
    var t = e.target, typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
    if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === 'n' || e.key === '>') { e.preventDefault(); Nav.go('/log'); }
    if (e.key === '/') { e.preventDefault(); if (window.syncNow) syncNow(true); }                      // quick sync
    if (e.key === 'e') {                                                                                // entries, cursor in the search bar
      e.preventDefault();
      var s = location.pathname === '/entries' && document.querySelector('[data-hero-search]');
      if (s) s.focus(); else Nav.go('/entries').then(function(){ var q = document.querySelector('[data-hero-search]'); if (q) q.focus(); });
    }
  });
})();

/* ── Instant navigation: prefetch on hover, swap the page without a reload ── */
(function(){
  var cache = new Map(), TTL = 20000, hoverT = null;
  var curPath = location.pathname;
  var pageListeners = [], pageIntervals = [];
  history.replaceState(Object.assign({}, history.state || {}, {pjax:1}), '');

  var SKIP = /^\/(static\/|clip|calendar\.ics|todos\/|focus\/|api\/|entry\/\d+\/(delete|images))/;
  function eligible(a) {
    if (!a || !a.href || a.hasAttribute('download') || a.hasAttribute('data-no-instant')) return false;
    if (a.target && a.target !== '_self') return false;
    if (a.getAttribute('href').charAt(0) === '#') return false;
    if (a.getAttribute('onclick')) return false;
    var u = new URL(a.href, location.href);
    if (u.origin !== location.origin || SKIP.test(u.pathname)) return false;
    return true;
  }
  function get(url) {
    var c = cache.get(url);
    if (c && Date.now() - c.t < TTL) return c.p;
    var p = fetch(url, { headers: {'X-Instant':'1'}, credentials:'same-origin' }).then(function(r){
      var ct = r.headers.get('content-type') || '';
      if (!r.ok || ct.indexOf('text/html') < 0) throw new Error('not html');
      return r.text().then(function(t){ return { html: t, url: r.url }; });
    });
    cache.set(url, { t: Date.now(), p: p });
    p.catch(function(){ cache.delete(url); });
    return p;
  }
  // Any write invalidates the prefetch cache
  var _fetch = window.fetch;
  window.fetch = function(input, init) {
    var m = (init && init.method || 'GET').toUpperCase();
    if (m !== 'GET' && m !== 'HEAD') cache.clear();
    return _fetch.apply(this, arguments);
  };

  function cleanupPage() {
    pageListeners.forEach(function(l){ l[0].removeEventListener(l[1], l[2], l[3]); });
    pageIntervals.forEach(function(id){ clearInterval(id); });
    pageListeners = []; pageIntervals = [];
    window.pageIntercept = null;
  }
  function runScripts(root) {
    var deferred = [];
    var wAdd = window.addEventListener, dAdd = document.addEventListener, sI = window.setInterval;
    function rec(target, orig) {
      return function(type, fn, opts) {
        if (type === 'DOMContentLoaded' || type === 'load') { deferred.push(fn); return; }
        pageListeners.push([target, type, fn, opts]);
        return orig.call(target, type, fn, opts);
      };
    }
    window.addEventListener = rec(window, wAdd);
    document.addEventListener = rec(document, dAdd);
    window.setInterval = function(){ var id = sI.apply(window, arguments); pageIntervals.push(id); return id; };
    try {
      root.querySelectorAll('script').forEach(function(old){
        var s = document.createElement('script');
        for (var i = 0; i < old.attributes.length; i++) s.setAttribute(old.attributes[i].name, old.attributes[i].value);
        s.textContent = old.textContent;
        old.replaceWith(s);
      });
    } finally {
      window.addEventListener = wAdd; document.addEventListener = dAdd; window.setInterval = sI;
    }
    deferred.forEach(function(fn){ try { fn.call(window, new Event('DOMContentLoaded')); } catch(e) { console.error(e); } });
  }
  function swap(html, url) {
    var doc = new DOMParser().parseFromString(html, 'text/html');
    var np = doc.getElementById('page');
    if (!np) { location.href = url; return false; }
    cleanupPage();
    document.title = doc.title;
    document.body.dataset.page = doc.body.dataset.page || '';
    var page = document.getElementById('page');
    np = document.importNode(np, true);
    page.replaceWith(np);
    runScripts(np);
    return true;
  }
  function go(url, push) {
    if (push && window.pageIntercept && window.pageIntercept(url)) return Promise.resolve();
    return get(url).then(function(res){
      cache.delete(url);
      if (push) history.pushState({pjax:1}, '', res.url);
      else if (res.url !== location.href) history.replaceState({pjax:1}, '', res.url);
      if (swap(res.html, res.url)) {
        curPath = location.pathname;
        window.scrollTo(0, 0);
        markNav();
        var af = document.querySelector('#page [autofocus]'); if (af) af.focus();
      }
    }).catch(function(){ location.href = url; });
  }
  window.Nav = {
    go: function(url){ return go(new URL(url, location.href).href, true); },
    prefetch: function(url){ get(new URL(url, location.href).href); },
    reload: function(){ var y = window.scrollY; cache.clear(); return go(location.href, false).then(function(){ window.scrollTo(0, y); }); }
  };

  document.addEventListener('mouseover', function(e){
    var a = e.target.closest && e.target.closest('a');
    if (!eligible(a)) return;
    clearTimeout(hoverT);
    hoverT = setTimeout(function(){ get(a.href); }, 40);
  }, {passive:true});
  document.addEventListener('mouseout', function(){ clearTimeout(hoverT); }, {passive:true});
  document.addEventListener('touchstart', function(e){
    var a = e.target.closest && e.target.closest('a'); if (eligible(a)) get(a.href);
  }, {passive:true});
  document.addEventListener('mousedown', function(e){
    var a = e.target.closest && e.target.closest('a'); if (e.button === 0 && eligible(a)) get(a.href);
  }, {passive:true});
  document.addEventListener('click', function(e){
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest && e.target.closest('a');
    if (!eligible(a)) return;
    e.preventDefault();
    go(a.href, true);
  });
  document.addEventListener('submit', function(e){
    var f = e.target;
    if (e.defaultPrevented || (f.method || 'get').toLowerCase() !== 'get' || f.hasAttribute('data-no-instant')) return;
    var u = new URL(f.action || location.href, location.href);
    if (u.origin !== location.origin) return;
    e.preventDefault();
    u.search = new URLSearchParams(new FormData(f)).toString();
    go(u.href, true);
  });
  window.addEventListener('popstate', function(e){
    if (location.pathname !== curPath || (e.state && e.state.pjax)) go(location.href, false);
  });
})();

/* ── Settings → Sharing ── */
function shareFill(d) {
  ['name:my_name', 'hub:hub_url', 'key:hub_token'].forEach(function(p){ var a = p.split(':'), el = document.getElementById('share-' + a[0]); if (el && document.activeElement !== el) el.value = d[a[1]] || ''; });
  var st = document.getElementById('share-status'); if (st && d.sync) st.textContent = d.hub_url ? (d.sync.msg || '') + (d.sync.when ? ' at ' + d.sync.when : '') : 'Hub off: shared items stay on this computer.';
}
function shareLoad() { fetch('/settings/sharing').then(function(r){ return r.json(); }).then(shareFill).catch(function(){}); }
function shareSave() {
  var st = document.getElementById('share-status'); if (st) st.textContent = 'Saving…';
  fetch('/settings/sharing', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({
    my_name: document.getElementById('share-name').value, hub_url: document.getElementById('share-hub').value, hub_token: document.getElementById('share-key').value})})
    .then(function(r){ return r.json(); }).then(shareFill).catch(function(){ if (st) st.textContent = 'Could not save.'; });
}
document.addEventListener('DOMContentLoaded', shareLoad);

/* ── Centre button: sync shared items; after one good sync, keep syncing every minute ── */
(function(){
  var timer = null, busy = false, toastT = null;
  function btn() { return document.getElementById('fab-sync'); }
  function toast(msg) {
    var t = document.getElementById('sync-toast');
    if (!t) { t = document.createElement('div'); t.id = 'sync-toast'; t.setAttribute('role', 'status'); document.body.appendChild(t); }
    t.textContent = msg; t.hidden = false; clearTimeout(toastT); toastT = setTimeout(function(){ t.hidden = true; }, 3500);
  }
  function auto(on) {
    clearInterval(timer); timer = null;
    try { on ? localStorage.setItem('autoSync', '1') : localStorage.removeItem('autoSync'); } catch (e) {}
    if (on) timer = setInterval(function(){ if (!document.hidden) syncNow(false); }, 60000);
    var b = btn(); if (b) b.classList.toggle('auto', !!on);
  }
  window.syncNow = function(manual) {
    if (busy) return Promise.resolve();
    busy = true;
    var b = btn(); if (b) { b.classList.add('busy'); b.classList.remove('ok', 'bad'); }
    return fetch('/api/shared?sync=1').then(function(r){ return r.json(); }).then(function(d){
      var s = d.sync || {};
      if (!d.hub) { auto(false); if (manual) { toast('No hub set yet. Add its address under Settings → Sharing.'); openHelp(); } return; }
      if (s.ok) {
        if (b) { b.classList.add('ok'); b.title = 'Synced ' + (s.when || '') + ' · syncing every minute'; }
        if (manual) toast((s.msg || 'Synced') + ' · auto-sync every minute is on');
        if (!timer) auto(true);
      } else {
        if (b) { b.classList.add('bad'); b.title = s.msg || 'Sync failed'; }
        auto(false);
        if (manual) toast(s.msg || 'Sync failed'); else toast('Auto-sync stopped: ' + (s.msg || 'hub unreachable') + ' Press the sync button to retry.');
      }
      document.dispatchEvent(new CustomEvent('shared-synced', {detail: d}));
    }).catch(function(){ if (b) b.classList.add('bad'); auto(false); if (manual) toast('Sync failed.'); })
      .then(function(){ busy = false; var b2 = btn(); if (b2) b2.classList.remove('busy'); });
  };
  document.addEventListener('keydown', function(e){
    if (e.key !== 'y' || e.metaKey || e.ctrlKey || e.altKey) return;
    var t = e.target; if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    e.preventDefault(); syncNow(true);
  });
  // Auto-sync was on before this page loaded (it had synced successfully): carry on.
  document.addEventListener('DOMContentLoaded', function(){ var on = false; try { on = localStorage.getItem('autoSync') === '1'; } catch (e) {} if (on) syncNow(false); });
})();

/* Settings → Effects: turn off the glow, scanline overlay and blur (the costly parts to draw) */
function setFx(v) {
  try { v === 'off' ? localStorage.setItem('fx', 'off') : localStorage.removeItem('fx'); } catch (e) {}
  if (v === 'off') document.documentElement.dataset.fx = 'off'; else delete document.documentElement.dataset.fx;
}

/* ── Settings → Data folder ── */
function dataFolderShow(d) {
  var i = document.getElementById('data-path'), s = document.getElementById('data-status'); if (!i || !s) return;
  if (document.activeElement !== i) i.value = d.path || '';
  i.disabled = !!d.locked;
  s.textContent = d.error ? d.error : (d.msg ? d.msg + ' ' : '') + 'Using: ' + d.path + (d.path === d.default ? ' (default)' : '');
  s.style.color = d.error ? 'var(--red)' : '';
}
function dataFolderLoad() { fetch('/settings/data-folder').then(function(r){ return r.json(); }).then(dataFolderShow).catch(function(){}); }
function dataFolderSave() {
  var s = document.getElementById('data-status'); if (s) s.textContent = 'Working…';
  fetch('/settings/data-folder', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({path: document.getElementById('data-path').value})})
    .then(function(r){ return r.json(); }).then(function(d){ dataFolderShow(d); if (d.msg && !d.error && d.msg.indexOf('Already') !== 0) setTimeout(function(){ location.reload(); }, 1800); })
    .catch(function(){ if (s) s.textContent = 'Could not change the folder.'; });
}
