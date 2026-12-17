function openLightbox(url) {
  document.getElementById('lightbox-img').src = url;
  document.getElementById('lightbox-overlay').style.display = 'flex';
}
function closeLightbox() {
  document.getElementById('lightbox-overlay').style.display = 'none';
}
/* Shift+Delete is the app's 'close / exit' key (Esc would also exit macOS full screen) */
function isExitKey(e) { return e.shiftKey && !e.metaKey && !e.ctrlKey && (e.key === 'Backspace' || e.key === 'Delete'); }
document.addEventListener('keydown', function(e){
  var lb = document.getElementById('lightbox-overlay');
  if (isExitKey(e) && lb && lb.style.display === 'flex') { e.preventDefault(); closeLightbox(); }
});
document.addEventListener('DOMContentLoaded', function(){ if (window.Focus) Focus.refresh(); });
/* Drag-to-reorder: makeSortable(root, {item, handle, list?, anchor?, onEnd(el, fromList, toList)}) */
function makeSortable(root, o) {
  if (!root) return;
  root.addEventListener('pointerdown', function(e){
    var h = e.target.closest(o.handle); if (!h || !root.contains(h)) return;
    var el = h.closest(o.item); if (!el) return;
    e.preventDefault();
    var from = el.parentNode, moved = false;
    el.classList.add('sort-dragging'); document.body.classList.add('sorting');
    function move(ev) {
      if (ev.clientY < 40) window.scrollBy(0, -20); else if (ev.clientY > innerHeight - 40) window.scrollBy(0, 20);
      var t = document.elementFromPoint(ev.clientX, ev.clientY); if (!t) return;
      var over = t.closest(o.item + (o.anchor ? ',' + o.anchor : ''));
      if (over && over !== el && root.contains(over)) {
        var r = over.getBoundingClientRect();
        var after = (o.anchor && over.matches(o.anchor)) || ev.clientY > r.top + r.height / 2;
        var ref = after ? over.nextSibling : over;
        if (ref !== el && el.nextSibling !== ref) { over.parentNode.insertBefore(el, ref); moved = true; }
      } else if (o.list) {
        var list = t.closest(o.list);
        if (list && root.contains(list) && el.parentNode !== list) { list.appendChild(el); moved = true; }
      }
    }
    function up() {
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerup', up);
      el.classList.remove('sort-dragging'); document.body.classList.remove('sorting');
      if (moved) o.onEnd(el, from, el.parentNode);
    }
    document.addEventListener('pointermove', move);
    document.addEventListener('pointerup', up);
  });
}
function todoCat(id, btn) {
  fetch('/todos/' + id + '/category', {method: 'POST'}).then(function(r){ return r.json(); }).then(function(res){
    btn.className = 'cat ' + res.category;
    btn.title = (res.category === 'personal' ? 'Personal' : 'Work') + ' · click to switch';
  });
}
/* Per-task notes: click a to-do's title to open; saved as you type, used by the weekly update draft */
function todoNotes(id, row) {
  var open = row.querySelector('.tnotes');
  if (open) { open.blur(); open.remove(); return; }
  var ta = document.createElement('textarea');
  ta.className = 'tnotes'; ta.placeholder = 'Notes for this task (one point per line, these go into the weekly update)';
  ta.value = row.dataset.notes || '';
  var t = null;
  function save() {
    clearTimeout(t);
    if (ta.value === (row.dataset.notes || '')) return;
    row.dataset.notes = ta.value;
    row.classList.toggle('has-notes', !!ta.value.trim());
    postJSON('/todos/' + id + '/notes', { notes: ta.value });
  }
  ta.addEventListener('input', function(){ clearTimeout(t); t = setTimeout(save, 600); ta.style.height = 'auto'; ta.style.height = ta.scrollHeight + 'px'; });
  ta.addEventListener('blur', save);
  ta.addEventListener('keydown', function(e){ if (isExitKey(e) || (e.key === 'Enter' && e.metaKey)) { e.preventDefault(); save(); ta.remove(); } });
  ta.addEventListener('pointerdown', function(e){ e.stopPropagation(); });
  row.appendChild(ta);
  ta.style.height = Math.max(54, ta.scrollHeight) + 'px';
  ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
}
function postJSON(url, body) {
  return fetch(url, { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body) });
}

/* Timer + to-do keys (outside text boxes): s start · p pause · r reset · +/- focus ±5 min · b then +/- break ±1 min · t add to-do */
var _breakKey = 0;   // time of the last 'b' press (or held)
document.addEventListener('keyup', function(e){ if (e.key === 'b') _breakKey = Date.now(); });
document.addEventListener('keydown', function(e){
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  var t = e.target, typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
  var help = document.getElementById('help');
  if (typing || (help && !help.hidden) || !window.Focus) return;
  var k = e.key;
  if (k === 's') { e.preventDefault(); Focus.start(); }
  else if (k === 'p') { e.preventDefault(); Focus.pause(); }
  else if (k === 'r') { e.preventDefault(); Focus.reset(); }
  else if (k === 'b') { e.preventDefault(); _breakKey = Infinity; }      // held, or pressed just before +/-
  else if (k === '+' || k === '=' || e.code === 'Equal' || e.code === 'NumpadAdd' ||
           k === '-' || k === '_' || e.code === 'Minus' || e.code === 'NumpadSubtract') {
    e.preventDefault();
    var up = (k === '+' || k === '=' || e.code === 'Equal' || e.code === 'NumpadAdd');
    if (Date.now() - _breakKey < 1500 || _breakKey === Infinity) { Focus.adjustBreak(up ? 1 : -1); _breakKey = Date.now(); }
    else Focus.adjustFocus(up ? 5 : -5);
  }
  else if (k === 't') {
    e.preventDefault();
    var box = document.getElementById('dash-tadd');
    if (!box) { var d = new Date(), iso = d.getFullYear() + '-' + String(d.getMonth()+1).padStart(2,'0') + '-' + String(d.getDate()).padStart(2,'0');
                box = document.querySelector('.tadd[data-date="' + iso + '"]'); }
    if (box) {
      var wrap = document.getElementById('rest-wrap');
      if (wrap && wrap.classList.contains('collapsed') && window.dashToggleRest) dashToggleRest(false);
      box.scrollIntoView({block: 'center'}); box.focus();
    } else if (window.Nav) {
      Nav.go('/dashboard').then(function(){ var b = document.getElementById('dash-tadd'); if (b) { if (window.dashToggleRest) dashToggleRest(false); b.focus(); } });
    }
  }
});

/* 1–5 (outside text boxes): Home, Entries, Calendar, Gallery, Search. ⌘1–4 belongs to Safari. */
document.addEventListener('keydown', function(e){
  if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
  var t = e.target, typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
  if (typing) return;
  var help = document.getElementById('help'); if (help && !help.hidden) return;
  var to = { '1': '/dashboard', '2': '/entries', '3': '/calendar', '4': '/gallery'}[e.key];
  if (!to) return;
  e.preventDefault(); e.stopPropagation();
  if (window.Nav) Nav.go(to); else location.href = to;
}, true);
/* Cmd/Ctrl+R always reloads, even in hosts that swallow the shortcut */
document.addEventListener('keydown', function(e){
  if ((e.metaKey || e.ctrlKey) && !e.altKey && (e.key === 'r' || e.key === 'R')) { e.preventDefault(); location.reload(); }
}, true);

/* ── Focus timer engine (shared by the corner widget and the dashboard) ── */
(function(){
  var SKEY = 'focusTimer2', CKEY = 'focusSettings';
  var subs = [];
  var lastShown = -1;

  function load(k, d) { try { return JSON.parse(localStorage.getItem(k) || 'null') || d; } catch(e) { return d; } }
  var cfg = load(CKEY, { focusMin: 52, breakMin: 17 });
  function fresh() { return { phase:'idle', running:false, endAt:0, remaining: cfg.focusMin*60, entryId:null, entryTitle:'', focusSec:0 }; }
  var st = load(SKEY, null) || fresh();
  function save() { localStorage.setItem(SKEY, JSON.stringify(st)); }

  function remaining() { return st.running ? Math.max(0, Math.ceil((st.endAt - Date.now())/1000)) : st.remaining; }
  function fmt(s) { var h=Math.floor(s/3600), m=Math.floor(s%3600/60), x=s%60; return (h? h+':' : '') + (m<10?'0':'')+m+':'+(x<10?'0':'')+x; }
  function phaseLen() { return (st.phase === 'break' ? cfg.breakMin : cfg.focusMin) * 60; }

  function logFocus(sec, min) {
    if (sec < (min === undefined ? 5*60 : min)) return;
    fetch('/focus/log', { method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ entry_id: st.entryId, todo_id: st.todoId || null, duration_min: Math.round(sec/60),
                             completed_at: new Date().toISOString() }) });
  }
  // Focus seconds not yet logged for the current to-do
  function unlogged() { return st.phase === 'focus' ? st.focusSec + (st.running ? st.remaining - remaining() : 0) : 0; }
  function beep() {
    try {
      var ctx = new (window.AudioContext || window.webkitAudioContext)();
      var o = ctx.createOscillator(), g = ctx.createGain();
      o.connect(g); g.connect(ctx.destination); o.frequency.value = 880;
      g.gain.setValueAtTime(0.3, ctx.currentTime);
      g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.8);
      o.start(ctx.currentTime); o.stop(ctx.currentTime + 0.8);
    } catch(e) {}
  }

  function finishPhase(silent) {
    if (st.phase === 'focus') { logFocus(st.focusSec + st.remaining, 60); st.focusSec = 0; st.phase = 'break'; }
    else { st.phase = 'focus'; }
    st.running = false; st.remaining = phaseLen(); save();
    if (!silent) beep();
  }

  function render(force) {
    var r = remaining();
    if (!force && r === lastShown) return;
    lastShown = r;
    var label = st.phase === 'focus' ? 'FOCUS' : st.phase === 'break' ? 'BREAK' : 'IDLE';
    var view = { phase: label, time: fmt(r), running: st.running, remaining: r, cfg: cfg, entryId: st.entryId,
                 todoId: st.todoId || null, todoTitle: st.todoTitle || '' };
    var el = document.getElementById('focus-phase'); if (el) el.textContent = label;
    el = document.getElementById('focus-countdown'); if (el) el.textContent = view.time;
    el = document.getElementById('focus-status-text');
    if (el) el.textContent = st.running ? label + ' ' + view.time : (label === 'IDLE' ? 'IDLE' : label + ' PAUSED');
    subs = subs.filter(function(fn){ return fn(view) !== false; });
  }

  function loop() {
    if (st.running && remaining() === 0) { finishPhase(false); render(true); }
    render(false);
  }
  setInterval(loop, 250);
  if (st.running && remaining() === 0) finishPhase(true);

  window.Focus = {
    start: function() {
      if (st.running) return;
      if (st.phase === 'idle') st.phase = 'focus';
      st.running = true; st.endAt = Date.now() + st.remaining*1000; save(); render(true);
    },
    pause: function() {
      if (!st.running) return;
      var r = remaining();
      if (st.phase === 'focus') st.focusSec += st.remaining - r;
      st.remaining = r; st.running = false; save(); render(true);
    },
    reset: function() {
      if (st.phase === 'focus') { Focus.pause(); logFocus(st.focusSec, st.todoId ? 60 : 300); }
      var keep = { entryId: st.entryId, entryTitle: st.entryTitle, todoId: st.todoId, todoTitle: st.todoTitle };
      st = fresh(); Object.assign(st, keep); save(); render(true);
    },
    setEntry: function(id, title) { st.entryId = id ? parseInt(id) : null; st.entryTitle = title || ''; save(); },
    // Attach focus time to a to-do; time already spent goes to the previous one
    setTodo: function(id, title) {
      id = id ? parseInt(id) : null;
      if (id === (st.todoId || null)) return;
      var sec = unlogged();
      if (sec >= 60) logFocus(sec, 60);
      if (st.running) { var r = remaining(); st.remaining = r; st.endAt = Date.now() + r*1000; }
      st.focusSec = 0; st.todoId = id; st.todoTitle = title || ''; save(); render(true);
    },
    setDurations: function(focusMin, breakMin) {
      cfg.focusMin = Math.max(1, Math.min(240, focusMin|0));
      cfg.breakMin = Math.max(1, Math.min(120, breakMin|0));
      localStorage.setItem(CKEY, JSON.stringify(cfg));
      if (!st.running) { st.remaining = phaseLen(); save(); }
      render(true);
    },
    // +/- minutes on the focus length; also moves the running/paused focus countdown
    adjustFocus: function(delta) {
      var nf = Math.max(1, Math.min(240, cfg.focusMin + delta));
      delta = nf - cfg.focusMin; if (!delta) return;
      cfg.focusMin = nf; localStorage.setItem(CKEY, JSON.stringify(cfg));
      if (st.phase !== 'break') {
        if (st.running) { st.endAt = Math.max(Date.now() + 60000, st.endAt + delta * 60000); }
        else { st.remaining = Math.max(60, st.remaining + delta * 60); }
        save();
      }
      var f = document.getElementById('adj-f'); if (f) f.value = cfg.focusMin;
      render(true);
    },
    // +/- minutes on the break length; also moves a running/paused break countdown
    adjustBreak: function(delta) {
      var nb = Math.max(1, Math.min(120, cfg.breakMin + delta));
      delta = nb - cfg.breakMin; if (!delta) return;
      cfg.breakMin = nb; localStorage.setItem(CKEY, JSON.stringify(cfg));
      if (st.phase === 'break') {
        if (st.running) { st.endAt = Math.max(Date.now() + 60000, st.endAt + delta * 60000); }
        else { st.remaining = Math.max(60, st.remaining + delta * 60); }
        save();
      }
      var b = document.getElementById('adj-b'); if (b) b.value = cfg.breakMin;
      render(true);
    },
    config: function() { return { focusMin: cfg.focusMin, breakMin: cfg.breakMin }; },
    subscribe: function(fn) { subs.push(fn); render(true); },
    refresh: function() { render(true); }
  };

  window.focusToggle = function() {
    var exp = document.getElementById('focus-expanded');
    exp.classList.toggle('open');
    if (exp.classList.contains('open')) {
      fetch('/api/entries').then(function(r){return r.json();}).then(function(data){
        var sel = document.getElementById('focus-entry-select');
        sel.innerHTML = '<option value="">— none —</option>';
        data.forEach(function(e){
          var o = document.createElement('option');
          o.value = e.id; o.textContent = '[' + e.type + '] ' + e.title.substring(0,40);
          if (st.entryId && e.id == st.entryId) o.selected = true;
          sel.appendChild(o);
        });
      }).catch(function(){});
    }
  };
  render(true);
})();
