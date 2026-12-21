/* MailRouter – small helpers for the web UI (no external libraries) */
// =====================================================================================================================
// How this file is organised
//
// Vanilla JavaScript, no build step, no framework. base.html loads it at the end of <body> on every page, so the DOM
// of the page already exists when it runs. It has three parts:
//
// 1. Top-level helper functions (mrBlocks, mrInsertOrWrap) – plain function declarations, hoisted, so the MR module
//    and the global listeners at the end can use them.
// 2. const MR = (() => { … })() – one module (IIFE) holding everything else:
//      basics ............ csrf(), esc() (HTML-escape every server or user value put into innerHTML), post()
//      dashboard ......... pollStatus (worker state pill), dashIdle ("rules without hits")
//      rule form ......... ruleForm, search regex variables / chips (regexVars, regexVarChips, .rx-ins),
//                          regexChoice, actionTabs, regexTest, regexFile, ruleNumber, folderPickers, dedupForm, conditionEditor,
//                          ruleSummary, ruleSteps (wizard: one section at a time)
//      rules list ........ ruleTest (test dialog), ruleFilter (also reminders, templates, recipients, …)
//      log viewer ........ logViewer
//      settings .......... settingsPage, wordingForm
//      inbox check ....... senderDetails, tableSearch
//      reminders ......... reminderForm, scheduleCheck, recipientPicker, templateSelect
//      templates/previews  markdownHelp, templateForm, visibilityUsers, mailPreview (sandboxed iframe)
//      form layout ....... formNav, hintToggles, stickySave, tabs
//      page chrome ....... themeToggle, rowMenus, dialogs, toasts, navMenus
//      executors ......... execResult, executorsPage, executorForm, runResult
//    Functions that every page may need are called once inside the module (formNav(); … dashIdle();) and do
//    nothing when their elements are missing. Page-specific ones are returned in the object at the end and called
//    by the page itself: {% block scripts %}<script>MR.ruleForm(); MR.folderPickers();</script>{% endblock %}.
// 3. Global listeners after the module: placeholder chips (.ph-chip), data-confirm, data-confirm-click.
//
// How templates hook in – mostly by attributes, not by ids in this file:
//   data-confirm="…"        on a <form>: confirm() before it is submitted
//   data-confirm-click="…"  on a button / link: confirm() before the click goes through (capture phase)
//   .ph-chips data-field=…  a chip box for the form field of that name; each .ph-chip inserts data-ph at the cursor,
//                           a chip with data-wrap wraps the selection in [[ … ]] (conditional part)
//   .rx-ins data-ins=…      hint entry inserted into the last used text field (data-kind="keyword" -> keywords field)
//   data-rx-name / -rx-list examples in hints that follow the named groups of the search regex (event mr:regexvars)
//   data-nav="Label" + id   a section in the left navigation (formNav) or a wizard step (inside [data-steps])
//   data-tabs / data-tab    tab bar <nav class="tabs"> and its panels (several keys space-separated)
//   data-rowmenu            on a <table>: row buttons move into a "⋯" menu (data-keep / .primary stay visible)
//   data-table-search=sel   quick search over the rows of that table; data-table-filter chips filter data-filter-key
//   data-flash              on .flash.ok messages: shown as a toast that fades out
//   .sticky-bar             inside a form: "Unsaved changes" note and a warning before leaving the page
//
// Shared state on window: MR_REGEX_VARS (named groups of the current search regex), MR_LAST_FIELD (last text field
// the user typed in), MR_showTab(key) (set by tabs()). Server answers are JSON; POSTs send the CSRF token from
// <meta name="csrf-token"> as header X-CSRF-Token.
// =====================================================================================================================

// ------------------------------------------------------------------------------------- top-level helpers
/* conditional parts (3.34): [[Phone: {phone}]] – kept without the brackets if every placeholder in it has a value,
   otherwise removed (same rules as placeholder_fill.resolve_blocks on the server; [[…]] without a placeholder stays).
   Function declarations: usable everywhere in this file, also while the MR module below is being set up. */
function mrBlocks(text, hasValue) {
  const rx = /\[\[((?:(?!\[\[|\]\])[\s\S])*)\]\]/;
  let t = String(text || ''), m;
  while ((m = rx.exec(t)) !== null) {
    const names = [...m[1].matchAll(/\{(\w+(?:-\w+)*)(?::\d{1,6})?\}/g)].map((x) => x[1]);
    const inner = /[\ue002\ue003]/.test(m[1]);
    const rep = !names.length && !inner ? '\ue000' + m[1] + '\ue001'
      : (names.every(hasValue) && (names.length || m[1].includes('\ue002')) ? '\ue002' + m[1] : '\ue003');
    t = t.slice(0, m.index) + rep + t.slice(m.index + m[0].length);
  }
  return t.replace(/\ue000/g, '[[').replace(/\ue001/g, ']]').replace(/[\ue002\ue003]/g, '');
}
/* a chip inserts its placeholder at the cursor – the [[ … ]] chip wraps the selected text (or opens an empty part) */
function mrInsertOrWrap(field, chip, start, end) {
  if (chip.dataset.wrap !== undefined) {
    const sel = field.value.slice(start, end);
    field.setRangeText(`[[${sel}]]`, start, end, 'end');
    if (!sel) field.setSelectionRange(start + 2, start + 2);
  } else {
    field.setRangeText(chip.dataset.ph || chip.dataset.ins, start, end, 'end');
  }
  field.dispatchEvent(new Event('input', { bubbles: true }));
}

// ------------------------------------------------------------------------------------- MR module
const MR = (() => {
  /* ---- basics: CSRF token, HTML escaping, JSON POST ------------------------------------------------------------- */
  const csrf = () => document.querySelector('meta[name=csrf-token]').content;
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  /* form-encoded POST with the CSRF header; the answer is expected as JSON */
  async function post(url, data) {
    const body = new URLSearchParams(data);
    const r = await fetch(url, { method: 'POST', body, headers: { 'X-CSRF-Token': csrf() } });
    return r.json();
  }

  /* ---- dashboard: worker state ---------------------------------------------------------------------------------- */
  /* asks /api/status every 3 s and updates the state pill and "next run"; reloads the page once a run has finished */
  function pollStatus() {
    const tick = async () => {
      try {
        const s = await (await fetch('/api/status')).json();
        const el = document.getElementById('st-state');
        const wasBusy = el.dataset.busy === '1';
        let pill = !s.running ? '<span class="pill err">stopped</span>'
          : s.busy ? '<span class="pill warn">running …</span>'
          : s.paused ? '<span class="pill warn">paused</span>' : '<span class="pill ok">active</span>';
        el.innerHTML = pill;
        el.dataset.busy = s.busy ? '1' : '0';
        document.getElementById('st-next').textContent = s.next_run || '–';
        if (wasBusy && !s.busy) location.reload(); // run finished -> show results
      } catch (e) { /* ignore – the next tick tries again */ }
    };
    tick();
    setInterval(tick, 3000);
  }

  /* ---- rule form ------------------------------------------------------------------------------------------------ */
  /* entry point of the rule form (rule_form.html): actions -> target folder / "delete" note and the action panels,
     plus the search regex tools. The condition editor and the folder pickers are started by the page separately. */
  function ruleForm() {
    const boxes = [...document.querySelectorAll('input[name=actions]')];
    const update = () => {
      const deletes = boxes.some((b) => b.checked && b.value === 'delete');
      const tw = document.getElementById('target-wrap');
      tw.classList.toggle('hidden', deletes);
      tw.dataset.required = deletes ? '0' : '1';
      tw.querySelector('.fp-select').required = !deletes && !tw.querySelector('.fp-select').classList.contains('hidden');
      document.getElementById('delete-note').classList.toggle('hidden', !deletes);
      tabs();
    };
    const tabs = actionTabs(boxes);
    boxes.forEach((b) => b.addEventListener('change', () => { if (b.checked) tabs.show(b.value); update(); }));
    update();
    regexTest();
    regexFile();
    regexChoice();
    watchForm();
    defaultTexts();
  }

  /* rule form (4.14): an empty subject / message field gets its default text (Settings → Default texts) as real
     text as soon as its action is switched on – data-default holds the text, data-owner what switches it on:
     "action:<name>", "watch:<name>" (watch on + alert action) or "back" (watch on + “back again”) */
  function defaultTexts() {
    const fields = [...document.querySelectorAll('[data-default]')].filter((f) => f.dataset.default);
    if (!fields.length) return;
    const ticked = (sel) => { const b = document.querySelector(sel); return !!(b && b.checked); };
    const active = (owner) => {
      const [kind, name] = owner.split(':');
      if (kind === 'action') return ticked(`input[name=actions][value="${name}"]`);
      if (kind === 'watch') return ticked('#watch-enabled') && ticked(`input[name=watch_actions][value="${name}"]`);
      if (kind === 'back') return ticked('#watch-enabled') && ticked('#watch-back');
      return false;
    };
    const fill = () => fields.forEach((f) => {
      if (!f.value && !f.dataset.filled && active(f.dataset.owner || '')) {
        f.value = f.dataset.default;
        f.dataset.filled = '1';           // once – a field the user empties stays empty
      }
    });
    document.querySelectorAll('input[name=actions], input[name=watch_actions], #watch-enabled, #watch-back')
      .forEach((b) => b.addEventListener('change', fill));
    fill();
  }

  /* rule form (4.11): the step "Watch" – its settings only while switched on, each alert action's fields only while
     the action is ticked, the "back again" texts only while that is ticked */
  function watchForm() {
    const on = document.getElementById('watch-enabled');
    if (!on) return;
    const body = document.getElementById('watch-body');
    const back = document.getElementById('watch-back');
    const backFields = document.getElementById('watch-back-fields');
    const acts = [...document.querySelectorAll('input[name=watch_actions]')];
    const sync = () => {
      body.classList.toggle('hidden', !on.checked);
      if (back) backFields.classList.toggle('hidden', !back.checked);
      acts.forEach((b) => {
        const p = document.querySelector(`[data-watch-panel="${b.value}"]`);
        if (p) p.classList.toggle('hidden', !b.checked);
      });
    };
    [on, back, ...acts].forEach((el) => el && el.addEventListener('change', sync));
    sync();
  }

  /* Rule form (3.27): the "variables" of the search regex – its named groups (?P<name>…). Shown as chips at the
     keywords ({name}= is inserted) and in the hints; updated on every change of the pattern or of the chosen regex. */
  function regexVars(pattern) {
    const p = String(pattern || '').replace(/[\r\n]+/g, '');
    return [...new Set([...p.matchAll(/\(\?P<([A-Za-z_]\w*)>/g)].map((m) => m[1]))];
  }
  function setRegexVars(vars) {
    const prev = window.MR_REGEX_VARS || [];
    window.MR_REGEX_VARS = vars;
    if (prev.join() !== vars.join() || !window.MR_REGEX_VARS_SENT) {
      window.MR_REGEX_VARS_SENT = true;
      document.dispatchEvent(new CustomEvent('mr:regexvars', { detail: vars }));
    }
  }
  /* chips "{name}=" below a keywords field: a click inserts the keyword start on its own line at the cursor */
  function regexVarChips(textarea) {
    const box = document.createElement('div');
    box.className = 'ph-chips rx-chips';
    const render = (vars) => {
      box.innerHTML = '';
      box.classList.toggle('hidden', !vars.length);
      if (!vars.length) return;
      box.insertAdjacentHTML('beforeend', '<span class="muted small">Values of the search regex:</span>');
      vars.forEach((v) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'rx-chip';
        b.textContent = `{${v}}=`;
        b.title = `Insert a keyword that compares {${v}} – e.g. {${v}}=Hermanns`;
        b.addEventListener('mousedown', (ev) => ev.preventDefault());       // keep the cursor in the field
        b.addEventListener('click', () => {
          if (textarea.readOnly || textarea.disabled) return;
          const start = textarea.selectionStart ?? textarea.value.length;
          const end = textarea.selectionEnd ?? start;
          const before = textarea.value.slice(0, start);
          textarea.focus();
          textarea.setRangeText((before && !before.endsWith('\n') ? '\n' : '') + `{${v}}=`, start, end, 'end');
          textarea.dispatchEvent(new Event('input', { bubbles: true }));
        });
        box.appendChild(b);
      });
    };
    render(window.MR_REGEX_VARS || []);
    document.addEventListener('mr:regexvars', (ev) => { if (box.isConnected) render(ev.detail); });
    return box;
  }
  /* examples in the hints take the variables of the search regex in turn (the 1st example the 1st variable, the 2nd
     the 2nd …, then again from the start); lists show all of them */
  document.addEventListener('mr:regexvars', (ev) => {
    const vars = ev.detail;
    const groups = new Map();                       // examples next to each other (same hint) count together
    document.querySelectorAll('[data-rx-name]').forEach((s) => {
      const box = s.closest('small, p, li') || document.body;
      const i = groups.get(box) || 0;
      groups.set(box, i + 1);
      s.textContent = vars.length ? vars[i % vars.length] : s.dataset.rxName;
    });
    document.querySelectorAll('[data-rx-list]').forEach((s) => {
      s.classList.toggle('hidden', !vars.length);
      const out = s.querySelector('.rx-list');
      if (!out) return;
      const kw = s.dataset.rxList !== 'placeholder';
      out.innerHTML = vars.map((v) => {
        const text = kw ? `{${v}}=` : `{regex-${v}}`;
        const tip = kw ? 'Insert as a keyword at the cursor of the keywords field' : 'Insert at the cursor of the last used text field';
        return `<button type="button" class="rx-chip rx-ins" data-ins="${esc(text)}" data-kind="${kw ? 'keyword' : 'text'}" title="${tip}">${esc(text)}</button>`;
      }).join(' ');
    });
  });

  /* Rule form (3.28): clickable entries in the hints – inserted at the cursor of the last used text field (keywords
     "{name}=" on their own line, placeholders "{regex-name}" / "{subject}" … anywhere). Without a last field a keyword
     goes into the visible keywords field. */
  const insertable = (el) => el && el.matches && el.matches('textarea, input:not([type]), input[type="text"], input[type="email"], input[type="search"], input[type="url"]')
    && !el.readOnly && !el.disabled && !el.matches('.regex-field, #regex-sample, #regex-sample-subject');
  const remember = (ev) => { if (insertable(ev.target) && ev.target.closest('form')) window.MR_LAST_FIELD = ev.target; };
  ['focusin', 'input', 'click', 'keyup'].forEach((t) => document.addEventListener(t, remember));
  document.addEventListener('mousedown', (ev) => { if (ev.target.closest && ev.target.closest('.rx-ins')) ev.preventDefault(); });
  // the "i" in a placeholder bar (rule form, 4.3.1) folds its help text in and out
  document.addEventListener('click', (ev) => {
    const btn = ev.target.closest && ev.target.closest('.ph-help-btn');
    if (!btn) return;
    const help = btn.parentElement.querySelector('.ph-help');
    const open = help.classList.toggle('hidden') === false;
    btn.classList.toggle('open', open);
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  });
  document.addEventListener('click', (ev) => {
    const b = ev.target.closest && ev.target.closest('.rx-ins');
    if (!b) return;
    const keyword = b.dataset.kind === 'keyword';
    let field = insertable(document.activeElement) ? document.activeElement : window.MR_LAST_FIELD;   // focus stays (mousedown)
    const visible = (el) => el && el.isConnected && el.offsetParent !== null;
    // the bar under an action (4.3.0): into a field of that action – the one used last, else its first text area
    const panel = b.closest('.action-panel');
    if (panel && !(field && panel.contains(field))) {
      const own = [...panel.querySelectorAll('textarea, input')].filter((el) => insertable(el) && visible(el));
      const pick = own.find((el) => el.tagName === 'TEXTAREA') || own[0];
      if (pick) { field = pick; field.setSelectionRange(field.value.length, field.value.length); }   // not used yet: at the end
    }
    if (keyword && !(visible(field) && field.tagName === 'TEXTAREA' && (field.name || field.dataset.field) === 'keywords')) {
      field = [...document.querySelectorAll('textarea[name="keywords"], textarea[data-field="keywords"]')].find(visible) || field;
    }
    if (!visible(field) || !insertable(field)) {
      b.title = 'Click into a text field first – the value is inserted at its cursor';
      b.classList.add('rx-ins-miss');
      setTimeout(() => b.classList.remove('rx-ins-miss'), 900);
      return;
    }
    const start = field.selectionStart ?? field.value.length;
    const end = field.selectionEnd ?? start;
    const before = field.value.slice(0, start);
    const nl = keyword && field.tagName === 'TEXTAREA' && before && !before.endsWith('\n') ? '\n' : '';
    field.focus();
    if (b.dataset.wrap !== undefined) { mrInsertOrWrap(field, b, start, end); return; }
    field.setRangeText(nl + b.dataset.ins, start, end, 'end');
    field.dispatchEvent(new Event('input', { bubbles: true }));
  });

  /* Rule form (3.25): search regex from the library, an own regex (administrators) or none. A library regex shows its
     pattern read-only; switching back to "own" restores what was typed. */
  function regexChoice() {
    const sel = document.getElementById('regex-choice');
    if (!sel) return;
    const field = document.querySelector('.regex-field');
    const wrap = document.getElementById('regex-pattern-wrap');
    const desc = document.getElementById('regex-description');
    const toLib = document.getElementById('regex-to-library');
    const admin = !field.hasAttribute('readonly');
    let own = field.dataset.own || '';
    const update = () => {
      const opt = sel.selectedOptions[0];
      const v = sel.value;
      wrap.classList.toggle('hidden', !v);
      if (v === '_own') {
        field.value = own;
        field.readOnly = !admin;
      } else if (v) {
        field.value = opt.dataset.pattern || '';
        field.readOnly = true;
      }
      desc.textContent = v && v !== '_own' ? (opt.dataset.description || '') : '';
      if (toLib) toLib.parentElement.classList.toggle('hidden', v !== '_own');
      field.dispatchEvent(new Event('input'));          // -> publish: the variables follow every change
    };
    // the variables of the regex follow typing in the pattern and every change of the choice (library / own / none)
    const publish = () => setRegexVars(sel.value ? regexVars(field.value) : []);
    field.addEventListener('input', () => { if (sel.value === '_own' && admin) own = field.value; publish(); });
    sel.addEventListener('change', update);
    const kw = document.querySelector('textarea[name=keywords]');
    if (kw) kw.closest('label').after(regexVarChips(kw));
    if (toLib) toLib.addEventListener('click', () => {
      toLib.href = `${toLib.dataset.base}?pattern=${encodeURIComponent(field.value.replace(/[\r\n]+/g, ''))}`;
    });
    update();
  }

  /* Rule form (3.30): the settings of each chosen action open right below its card (its own recipients / subject /
     message and its limit). Filled fields no chosen action needs stay reachable under "Not used". */
  function actionTabs(boxes) {
    const pool = document.getElementById('field-pool');
    if (!pool) { const f = () => {}; f.show = f; return f; }
    const limitPool = document.getElementById('limit-pool');
    const orphanBox = document.getElementById('action-orphans');
    const orphanPanel = orphanBox && orphanBox.querySelector('.action-panel');
    const els = {};
    pool.querySelectorAll(':scope > [data-field]').forEach((el) => { els[el.dataset.field] = el; });
    const limits = {};
    document.querySelectorAll('[data-limit-action]').forEach((el) => { limits[el.dataset.limitAction] = el; });
    const panels = {};
    document.querySelectorAll('.action-panel[data-panel-for]').forEach((el) => { panels[el.dataset.panelFor] = el; });
    const filled = (el) => {
      const inp = el.querySelector('input:not([type=hidden]),textarea');
      if (!inp) return false;
      if (inp.type === 'checkbox') return inp.checked;
      if (inp.type === 'number') return !['', '0'].includes(inp.value.trim());     // 0 = default (display time)
      return inp.value.trim() !== '';
    };
    const note = (el, text) => {
      let n = el.querySelector(':scope > .shared-note');
      if (!n) { n = document.createElement('small'); n.className = 'shared-note muted'; el.appendChild(n); }
      n.textContent = text;
      n.classList.toggle('hidden', !text);
    };
    const render = () => {
      const chosen = boxes.filter((b) => b.checked);
      const fieldsOf = (b) => b.dataset.fields.split(',').filter(Boolean);
      const users = {};
      chosen.forEach((b) => fieldsOf(b).forEach((f) => { (users[f] = users[f] || []).push(b.value); }));
      const focused = document.activeElement;
      Object.values(els).forEach((el) => { if (el.parentElement !== pool) pool.appendChild(el); });
      Object.values(limits).forEach((el) => { if (limitPool && el.parentElement !== limitPool) limitPool.appendChild(el); });
      const placed = new Set();
      Object.entries(panels).forEach(([key, panel]) => {
        const b = boxes.find((x) => x.value === key);
        const on = !!(b && b.checked);
        let any = false;
        if (on) {
          fieldsOf(b).forEach((f) => {
            const el = els[f];
            if (!el || placed.has(f)) return;
            placed.add(f);
            panel.appendChild(el);
            any = true;
            const others = (users[f] || []).filter((x) => x !== key);
            note(el, others.length ? `also used by ${others.join(', ')} – one value for all of them` : '');
          });
          const bar = panel.querySelector(':scope > .ph-bar');            // the placeholder bar: right under the fields
          if (bar) panel.appendChild(bar);
          if (limits[key]) { panel.appendChild(limits[key]); any = true; }
        }
        panel.classList.toggle('hidden', !any);
      });
      const orphans = Object.keys(els).filter((f) => !users[f] && filled(els[f]));
      if (orphanBox) {
        orphans.forEach((f) => { orphanPanel.appendChild(els[f]); note(els[f], ''); });
        orphanBox.classList.toggle('hidden', !orphans.length);
      }
      if (focused && focused.isConnected && document.activeElement !== focused) focused.focus();
    };
    render.show = () => {};
    return render;
  }

  /* Processed mails (4.17.1): "Text" shows the mail's text as the rules see it and what the search regex of its rule
     finds in it – to find out why {regex-…} values stay empty although the regex test with a sample works. */
  function mailText() {
    const dlg = document.getElementById('mail-text-dialog');
    if (!dlg) return;
    const out = document.getElementById('mail-text-out');
    document.addEventListener('click', async (ev) => {
      const btn = ev.target.closest('[data-mail-text]');
      if (!btn) return;
      ev.preventDefault();
      out.textContent = 'Reading the mail …';
      dlg.showModal();
      try {
        const r = await (await fetch(btn.dataset.mailText, { headers: { Accept: 'application/json' } })).json();
        if (r.error) { out.innerHTML = `<span class="pill err">error</span> ${esc(r.error)}`; return; }
        let html = '';
        if (r.regex) {
          const g = r.regex;
          const state = g.timeout ? `<span class="pill err">stopped</span> ${esc(g.timeout)}`
            : g.matched ? `<span class="pill ok">found</span> in ${Math.round(g.seconds * 1000)} ms`
            : '<span class="pill warn">no match</span> the search regex finds nothing in this text – all {regex-…} stay empty';
          const row = ([n, v]) => `<tr><td><code>{regex-${esc(n)}}</code></td><td>${v === '' ? '<em class="muted">empty</em>' : esc(v)}</td></tr>`;
          html += `<h3>Search regex of the rule “${esc(r.rule || '')}” <span class="muted small">(searched in: ${esc(g.where)})</span></h3>`
            + `<p>${state}</p>` + (g.values.length ? `<table class="regex-result">${g.values.map(row).join('')}</table>` : '');
        } else if (r.rule) {
          html += `<p class="muted">The rule “${esc(r.rule)}” has no search regex.</p>`;
        }
        // control characters made visible: tabs and line ends decide whether patterns like [>\n] or \t match
        const shown = esc(r.body || '').replace(/\t/g, '<span class="ws">⇥</span>\t').replace(/\r/g, '<span class="ws">␍</span>');
        html += `<h3>Text <span class="muted small">(${(r.body || '').length} characters; ⇥ = tab, ␍ = carriage return)</span>`
          + ' <button type="button" class="btn small ghost" id="mail-text-copy">Copy</button></h3>'
          + `<div class="muted small">Subject: ${esc(r.subject || '')}</div><pre class="mail-text-body">${shown}</pre>`;
        out.innerHTML = html;
        document.getElementById('mail-text-copy').addEventListener('click', (e) => {
          navigator.clipboard.writeText(r.body || '').then(() => { e.target.textContent = 'Copied'; });
        });
      } catch (e) { out.textContent = 'Not possible: ' + e; }
    });
  }

  /* Rule form: try the search regex on a sample text – shows what {regex-name} (named groups)
     would contain */
  function regexTest() {
    const btn = document.getElementById('regex-test-btn');
    if (!btn) return;
    const field = document.querySelector('.regex-field');
    const count = document.getElementById('regex-count');
    const grow = () => {                      // the field grows with the pattern (up to ~12 lines), count shown below
      field.style.height = 'auto';
      field.style.height = Math.min(field.scrollHeight + 2, 260) + 'px';
      if (count) count.textContent = field.value.replace(/[\r\n]/g, '').length;
    };
    field.addEventListener('input', grow);
    setTimeout(grow, 0);
    const out = document.getElementById('regex-test-out');
    btn.addEventListener('click', async () => {
      const pattern = field.value;
      const text = document.getElementById('regex-sample').value;
      const subject = document.getElementById('regex-sample-subject').value;
      const where = document.querySelector('select.regex-where').value;
      out.textContent = '…';
      try {
        const r = await post(btn.dataset.url, { pattern, text, subject, where });
        if (r.error) { out.innerHTML = `<span class="pill err">error</span> ${esc(r.error)}`; return; }
        // 4.17: fast on the sample, but slow on an incomplete mail – shown below the result
        const warn = r.warning ? `<div class="regex-slow"><span class="pill warn">slow</span> ${esc(r.warning)}</div>` : '';
        if (!r.matched) { out.innerHTML = '<span class="pill warn">no match</span> all placeholders stay empty' + warn; return; }
        if (!(r.named || []).length) {
          out.innerHTML = '<span class="pill warn">match, but no named group</span> only named groups '
            + '<code>(?P&lt;name&gt;…)</code> fill placeholders <code>{regex-name}</code>' + warn;
          return;
        }
        const row = (name, v) => `<tr><td><code>{${esc(name)}}</code></td><td>${v === '' ? '<em class="muted">empty</em>' : esc(v)}</td></tr>`;
        out.innerHTML = '<table class="regex-result">' + r.named.map(([n, v]) => row(`regex-${n}`, v)).join('') + '</table>' + warn;
      } catch (e) { out.textContent = 'Test failed: ' + e; }
    });
  }

  /* Rule form: drop / choose a mail file (.eml, .msg, text) – the server returns subject and text (as MailRouter
     would see them), which fill the sample fields; the test runs right away if a search regex is entered. */
  function regexFile() {
    const zone = document.getElementById('regex-drop');
    if (!zone) return;
    const input = document.getElementById('regex-file');
    const info = document.getElementById('regex-drop-info');
    const load = async (file) => {
      if (!file) return;
      info.textContent = `reading ${file.name} …`;
      const fd = new FormData();
      fd.append('file', file);
      try {
        const r = await (await fetch(zone.dataset.url, { method: 'POST', body: fd, headers: { 'X-CSRF-Token': csrf() } })).json();
        if (r.error) { info.innerHTML = `<span class="pill err">error</span> ${esc(r.error)}`; return; }
        document.getElementById('regex-sample-subject').value = r.subject || '';
        document.getElementById('regex-sample').value = r.text || '';
        const what = { msg: 'Outlook .msg', eml: 'mail file', text: 'text file' }[r.format] || r.format;
        const body = { 'text/plain': 'text part', 'text/html': 'HTML part as text', none: 'no text found' }[r.source] || r.source;
        info.innerHTML = `<span class="pill ok">loaded</span> ${esc(r.name)} – ${what}, ${body}`
          + (r.sender ? `, from ${esc(r.sender)}` : '') + (r.truncated ? ' <span class="muted">(text cut at 100,000 characters)</span>' : '');
        if (document.querySelector('.regex-field').value.trim()) document.getElementById('regex-test-btn').click();
      } catch (e) { info.textContent = 'Reading the file failed: ' + e; }
    };
    zone.addEventListener('click', (e) => { if (e.target !== input) input.click(); });
    zone.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
    input.addEventListener('change', () => { load(input.files[0]); input.value = ''; });
    ['dragenter', 'dragover'].forEach((t) => zone.addEventListener(t, (e) => { e.preventDefault(); zone.classList.add('over'); }));
    ['dragleave', 'drop'].forEach((t) => zone.addEventListener(t, (e) => { e.preventDefault(); zone.classList.remove('over'); }));
    zone.addEventListener('drop', (e) => load(e.dataTransfer.files[0]));
  }

  /* New rule / clean-up folder: the number follows the chosen mailbox (numbers count per mailbox) – until it is
     typed in by hand. */
  function ruleNumber() {
    const inp = document.querySelector('input[data-next]');
    const sel = document.getElementById('mailbox-select');
    if (!inp || !sel) return;
    let next = {};
    try { next = JSON.parse(inp.dataset.next); } catch (e) { return; }
    let typed = false;
    inp.addEventListener('input', () => { typed = true; });
    sel.addEventListener('change', () => { if (!typed && next[sel.value]) inp.value = next[sel.value]; });
  }

  /* Folder pickers (rule form, clean-up and dedup forms): a select with the folders of the selected mailbox, plus
     "New folder …" – then a second select "under" (the parent folder, default: the inbox) and a field for the name.
     The real form value lives in a hidden input. Falls back to a text field if the list cannot be loaded.
     4.5: the server also sends `aliases` – the real names of Inbox, Archive, Sent Items … in the language of the
     mailbox; a saved "Inbox/Invoices" is shown (and saved again) as "Posteingang/Invoices" in a German mailbox.
     Markup: .folder-picker[data-required][data-existing-only][data-empty] with .fp-select, .fp-input, .fp-status. */
  // 4.15.1: folder pickers made by scripts (own target folder of a sub-rule) – set by folderPickers()
  let fpApi = null;

  function folderPickers() {
    const mailboxSel = document.getElementById('mailbox-select');
    const fixed = [...document.querySelectorAll('.folder-picker')];
    const dyn = [];                                  // made later by fpApi.make – only those still on the page count
    const all = () => [...fixed, ...dyn.filter((p) => p.isConnected)];
    let last = null;                                 // the last folder list: [folders, error, aliases, inbox]
    const NEW = '__new__';
    const localize = (path, aliases) => {           // "Inbox/X" -> "Posteingang/X" (see graph.localize_path)
      const parts = (path || '').replace(/^\/+|\/+$/g, '').split('/');
      const real = aliases && aliases[parts[0].trim().toLowerCase()];
      if (real) parts[0] = real;
      return parts.join('/');
    };

    const setup = (p) => {
      const sel = p.querySelector('.fp-select');
      const inp = p.querySelector('.fp-input');
      const hidden = p.querySelector('input[type=hidden]');
      // "New folder …": parent folder + name (created on first use)
      const under = document.createElement('label');
      under.className = 'fp-under hidden';
      under.innerHTML = '<span class="small muted">Create the new folder under</span><select class="fp-parent"></select>';
      inp.before(under);
      const parent = under.querySelector('.fp-parent');
      const sync = () => {
        const free = sel.classList.contains('hidden');          // no folder list: the whole path is typed
        const isNew = sel.value === NEW || free;
        inp.classList.toggle('hidden', !isNew);
        under.classList.toggle('hidden', !isNew || free);
        inp.required = isNew && p.dataset.required === '1';
        inp.placeholder = free ? 'folder path, e.g. Inbox/Invoices' : 'name of the new folder, e.g. Invoices';
        const name = inp.value.trim().replace(/^\/+|\/+$/g, '');
        if (!isNew) hidden.value = sel.value;
        else if (free) hidden.value = inp.value.trim();
        else hidden.value = name ? (parent.value ? `${parent.value}/${name}` : name) : '';
        if (p._onChange) p._onChange(hidden.value);
      };
      sel.addEventListener('change', () => { if (sel.value === NEW) { inp.value = ''; inp.focus(); } sync(); });
      inp.addEventListener('input', sync);
      parent.addEventListener('change', sync);
      p._sync = sync;
      // set the value from a script (dedup form: the target follows the folder to check); a folder that does not
      // exist yet gets its own option "… will be created" (one at a time)
      p._set = (value) => {
        if (sel.classList.contains('hidden')) { inp.value = value; sync(); return; }
        sel.querySelectorAll('option[data-auto]').forEach((o) => o.remove());
        let opt = [...sel.options].find((o) => o.value !== NEW && o.value.toLowerCase() === value.toLowerCase());
        if (!opt) {
          opt = new Option(`${value} (does not exist yet – will be created)`, value);
          opt.dataset.auto = '1';
          sel.insertBefore(opt, sel.options[1] || null);
        }
        sel.value = opt.value;
        sync();
        hidden.dispatchEvent(new Event('input', { bubbles: true }));     // dirty-state of the form
      };
    };

    const fill = (p, folders, keepValue, error, aliases, inbox) => {
      const sel = p.querySelector('.fp-select');
      const inp = p.querySelector('.fp-input');
      const status = p.querySelector('.fp-status');
      const current = keepValue ? localize(p.querySelector('input[type=hidden]').value, aliases) : '';
      if (error) {                                   // list not available -> free text
        sel.classList.add('hidden'); sel.required = false;
        inp.classList.remove('hidden'); inp.value = current;
        status.textContent = `Folder list not available (${error}) – enter the path.`;
        status.classList.add('err-text');
        p._sync(); return;
      }
      const parent = p.querySelector('.fp-parent');
      if (parent) {
        parent.innerHTML = ['<option value="">– top level (next to the inbox) –</option>',
          ...folders.map((f) => `<option value="${esc(f)}">${esc(f)}</option>`)].join('');
        const inboxOpt = [...parent.options].find((o) => o.value.toLowerCase() === (inbox || '').toLowerCase());
        parent.value = inboxOpt ? inboxOpt.value : '';
      }
      sel.classList.remove('hidden'); status.classList.remove('err-text');
      const opts = [`<option value="">${esc(p.dataset.empty || '– choose a folder –')}</option>`];
      const known = new Set(folders.map((f) => f.toLowerCase()));
      const existingOnly = p.dataset.existingOnly === '1';   // e.g. clean-up: only folders that exist
      if (current && !known.has(current.toLowerCase())) {
        opts.push(`<option value="${esc(current)}">${esc(current)} (${existingOnly ? 'not found in this mailbox' : 'does not exist yet – will be created'})</option>`);
      }
      folders.forEach((f) => opts.push(`<option value="${esc(f)}">${esc(f)}</option>`));
      if (!existingOnly) opts.push(`<option value="${NEW}">+ New folder …</option>`);
      sel.innerHTML = opts.join('');
      const match = [...sel.options].find((o) => o.value.toLowerCase() === current.toLowerCase());
      sel.value = match ? match.value : '';
      sel.required = p.dataset.required === '1';
      inp.value = '';
      p._sync();
    };

    const load = async (keepValue, refresh = false) => {
      const mbx = mailboxSel.value;
      if (!mbx) {
        last = null;
        all().forEach((p) => {
          const sel = p.querySelector('.fp-select');
          sel.classList.remove('hidden');
          sel.innerHTML = '<option value="">– choose a mailbox first –</option>';
          p.querySelector('.fp-input').classList.add('hidden');
          if (!keepValue) p.querySelector('input[type=hidden]').value = '';
        });
        return;
      }
      all().forEach((p) => { p.querySelector('.fp-select').innerHTML = '<option value="">loading folders …</option>'; });
      let folders = [], error = null, aliases = {}, inbox = '';
      try {
        const r = await (await fetch(`/api/folders?mailbox=${encodeURIComponent(mbx)}${refresh ? '&refresh=1' : ''}`)).json();
        folders = r.folders || [];
        aliases = r.aliases || {};
        inbox = r.inbox || '';
        if (r.error || !folders.length) error = r.error || 'no folders returned';
      } catch (e) { error = 'connection problem'; }
      last = [folders, error, aliases, inbox];
      all().forEach((p) => fill(p, folders, keepValue, error, aliases, inbox));
    };

    fixed.forEach(setup);
    // a picker like "Target folder on success", made by a script: value = the saved folder, onChange(folder) on every
    // change; empty choice = emptyText (e.g. "the folder of the rule"). Never required, posts nothing itself.
    fpApi = {
      make(value, onChange, emptyText) {
        const p = document.createElement('div');
        p.className = 'folder-picker';
        p.dataset.required = '0';
        if (emptyText) p.dataset.empty = emptyText;
        p.innerHTML = '<select class="fp-select"><option value="">– choose a mailbox first –</option></select>'
          + '<input class="fp-input hidden" placeholder="name of the new folder, e.g. Invoices"><input type="hidden">'
          + '<small class="fp-status muted hidden"></small>';
        p.querySelector('input[type=hidden]').value = value || '';
        setup(p);
        if (last) fill(p, ...last.slice(0, 1), true, ...last.slice(1));
        p._onChange = onChange;                      // after the first fill: loading the list is no change
        dyn.push(p);
        return p;
      },
    };
    // first load keeps the saved folder; switching the mailbox resets the choice (folders differ per mailbox)
    mailboxSel.addEventListener('change', () => load(false));
    const btn = document.getElementById('reload-folders');
    if (btn) btn.addEventListener('click', async () => {
      // keep what is currently chosen (also a just typed new folder) while re-reading the list
      all().forEach((p) => p._sync && p._sync());
      btn.disabled = true; btn.textContent = '↻ Reading …';
      await load(true, true);
      btn.disabled = false; btn.textContent = '↻ Reload folders';
    });
    load(true);
  }

  /* dedup form: choosing another "folder to check" sets "move duplicates to" to <folder>/<subfolder>
     (subfolder name from Settings → Processing, data-subfolder on the form). Call after folderPickers(). */
  function dedupForm() {
    const form = document.getElementById('dedupform');
    const src = form && form.querySelector('.folder-picker[data-name=folder]');
    const dst = form && form.querySelector('.folder-picker[data-name=target]');
    if (!src || !dst) return;
    const sub = form.dataset.subfolder || 'Duplicates';
    src.querySelector('.fp-select').addEventListener('change', () => {
      const folder = src.querySelector('input[type=hidden]').value;
      if (folder && dst._set) dst._set(`${folder}/${sub}`);
    });
  }

  /* settings page: folder suggestions (<datalist id=listId>) of the default mailbox */
  async function loadFolders(listId) {
    const dl = document.getElementById(listId);
    if (!dl) return;
    try {
      const r = await (await fetch('/api/folders')).json();
      dl.innerHTML = (r.folders || []).map((f) => `<option value="${esc(f)}">`).join('');
    } catch (e) { /* offline */ }
  }

  /* ---- rules list: test dialog ---------------------------------------------------------------------------------- */
  /* "Test rules": sender / subject / text are checked on the server (/rules/test); shows the first matching rule */
  function ruleTest() {
    const form = document.getElementById('testform');
    const out = document.getElementById('testresult');
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const r = await post('/rules/test', Object.fromEntries(new FormData(form)));
      if (r.first) {
        out.innerHTML = `<div class="result ok">✓ Match: <a href="/rules/${esc(r.first.id)}"><strong>${esc(r.first.name)}</strong></a>
          → ${r.first.actions.map((a) => `<span class="tag">${esc(a)}</span>`).join('')} → <code>${esc(r.first.target)}</code>
          ${r.others.length ? `<div class="small muted">Would also match (lower priority): ${r.others.map(esc).join(', ')}</div>` : ''}</div>`;
      } else {
        out.innerHTML = '<div class="result none">No active rule matches – the mail would stay where it is.</div>';
      }
    });
  }

  /* ---- log viewer ----------------------------------------------------------------------------------------------- */
  /* logs page: loads /api/logs with level and search text (debounced), optionally every 5 s ("auto"); the server
     already restricts non-administrators to the entries of their mailboxes */
  function logViewer() {
    const bar = document.getElementById('logfilter');
    const body = document.getElementById('logbody');
    const count = document.getElementById('logcount');
    let timer;
    const load = async () => {
      const level = bar.querySelector('[name=level]').value;
      const q = bar.querySelector('[name=q]').value;
      const r = await (await fetch(`/api/logs?level=${encodeURIComponent(level)}&q=${encodeURIComponent(q)}`)).json();
      body.innerHTML = r.entries.length ? r.entries.map((e) => `<tr class="row-${esc(e.level)}">
          <td class="nowrap">${esc(e.time)}</td><td class="lvl lvl-${esc(e.level)}">${esc(e.level)}</td>
          <td class="nowrap muted">${esc(e.logger.replace('mailrouter.', ''))}</td><td class="msg">${esc(e.message)}</td></tr>`).join('')
        : '<tr><td class="empty">No entries.</td></tr>';
      count.textContent = `${r.entries.length} entries (newest first)`;
    };
    const schedule = () => { clearInterval(timer); if (bar.querySelector('[name=auto]').checked) timer = setInterval(load, 5000); };
    bar.querySelector('[name=level]').addEventListener('change', load);
    let deb; bar.querySelector('[name=q]').addEventListener('input', () => { clearTimeout(deb); deb = setTimeout(load, 300); });
    bar.querySelector('[name=auto]').addEventListener('change', schedule);
    load(); schedule();
  }

  /* ---- settings page -------------------------------------------------------------------------------------------- */
  /* mailbox rows and Teams / webhook rows (add with data-add="mbx|teams|…", remove with data-remove), folder
     suggestions per mailbox, test buttons for the notifications (data-test-notify) and Teams webhooks */
  function settingsPage() {
    const nextNo = () => Math.max(0, ...[...document.querySelectorAll('#mbx-rows [name=mbx_no]')].map((i) => parseInt(i.value, 10) || 0)) + 1;
    const tpl = (kind) => kind === 'mbx' ? `<div class="kvrow mbx"><input name="mbx_no" type="number" min="1" max="9999" step="1" value="${nextNo()}" title="Group number – order of the mailboxes" aria-label="Number">
        <input name="mbx_address" placeholder="mailbox@company.com" required>
        <input name="mbx_source" placeholder="default"><input name="mbx_error" placeholder="default">
        <input name="mbx_unmatched" placeholder="default">
        <input name="mbx_start" type="number" min="0" max="99999" step="1" value="10" title="Numbering: first number" aria-label="Start number">
        <input name="mbx_step" type="number" min="1" max="1000" step="1" value="10" title="Numbering: step" aria-label="Step">
        <input type="checkbox" name="mbx_active" checked title="active">
        <button type="button" class="btn small danger" data-remove>✕</button></div>`
      : `<div class="kvrow"><input name="${kind}_name" placeholder="Name"><input name="${kind}_url" placeholder="https://…">
      ${kind === 'teams' ? '<button type="button" class="btn small ghost" data-test-teams>Test</button>' : ''}
      <button type="button" class="btn small danger" data-remove>✕</button></div>`;
    // folder suggestions per mailbox row: only folders that exist in that mailbox
    document.querySelectorAll('#mbx-rows .kvrow.mbx').forEach(async (row, i) => {
      const addr = row.querySelector('[name=mbx_address]').value.trim();
      if (!addr) return;
      const id = `folders-mbx-${i}`;
      row.insertAdjacentHTML('beforeend', `<datalist id="${id}"></datalist>`);
      ['mbx_source', 'mbx_error', 'mbx_unmatched'].forEach((n) => row.querySelector(`[name=${n}]`).setAttribute('list', id));
      try {
        const r = await (await fetch(`/api/folders?mailbox=${encodeURIComponent(addr)}`)).json();
        document.getElementById(id).innerHTML = (r.folders || []).map((f) => `<option value="${esc(f)}">`).join('');
      } catch (e) { /* no suggestions */ }
    });
    const form = document.getElementById('settingsform');
    if (form) form.addEventListener('submit', () => {
      // checkbox value = row index, so the server can match it to the right row
      document.querySelectorAll('#mbx-rows .kvrow').forEach((row, i) => { row.querySelector('[name=mbx_active]').value = i; });
    });
    document.addEventListener('click', async (ev) => {
      const t = ev.target;
      if (t.matches('[data-add]')) {
        document.getElementById(`${t.dataset.add}-rows`).insertAdjacentHTML('beforeend', tpl(t.dataset.add));
      } else if (t.matches('[data-remove]')) {
        t.closest('.kvrow').remove();
      } else if (t.matches('[data-test-notify]')) {
        const which = t.dataset.testNotify;
        const out = document.querySelector(`[data-test-result="${which}"]`);
        t.disabled = true; out.textContent = 'sending …'; out.className = 'small muted';
        try {
          const r = await post('/settings/test-notification', { which });
          out.textContent = r.message; out.className = `small ${r.ok ? 'ok-text' : 'err-text'}`;
        } catch (e) { out.textContent = String(e); out.className = 'small err-text'; }
        t.disabled = false;
      } else if (t.matches('[data-test-teams]')) {
        const url = t.closest('.kvrow').querySelector('input[name=teams_url]').value;
        t.disabled = true; t.textContent = '…';
        const r = await post('/settings/test-teams', { url });
        t.disabled = false; t.textContent = r.ok ? '✓ sent' : '✗ error';
        if (!r.ok) alert(r.message);
      }
    });
  }

  /* ---- inbox check: sender details ------------------------------------------------------------------------------ */
  /* a click on [data-sender-details=<message id>] opens #sender-dialog with what MailRouter takes as the sender,
     the Graph from / sender / replyTo fields and the sender-related internet headers (/api/message-sender) */
  function senderDetails(mailbox) {
    const dlg = document.getElementById('sender-dialog');
    if (!dlg) return;
    const body = document.getElementById('sender-body');
    const fmt = (ea) => (ea && (ea.name || ea.address))
      ? `${esc(ea.name || '')} <code>${esc(ea.address || '(empty)')}</code>` : '<span class="err-text">(empty)</span>';
    document.addEventListener('click', async (ev) => {
      const btn = ev.target.closest && ev.target.closest('[data-sender-details]');   // the click may land on the icon
      const id = btn && btn.dataset.senderDetails;
      if (!id) return;
      body.innerHTML = 'Loading …';
      dlg.showModal();
      try {
        const r = await (await fetch(`/api/message-sender?mailbox=${encodeURIComponent(mailbox)}&id=${encodeURIComponent(id)}`)).json();
        if (r.error) { body.innerHTML = `<div class="flash err">${esc(r.error)}</div>`; return; }
        const res = r.result;
        body.innerHTML = `
          <p><strong>${esc(r.subject || '(no subject)')}</strong></p>
          <div class="result ${res.address ? 'ok' : 'none'}">MailRouter uses:
            ${res.address ? `<code>${esc(res.address)}</code>` : '<span class="err-text">no address</span>'}
            ${res.name ? ` – name “${esc(res.name)}”` : ''} <span class="muted">(source: ${esc(res.source)})</span></div>
          <p class="small">Newsletter: ${r.newsletter && r.newsletter.length
            ? `<strong>yes</strong> <span class="muted">– ${r.newsletter.map(esc).join('; ')}</span>`
            : '<strong>no</strong> <span class="muted">– rules with “Only process if newsletter detected” would not apply</span>'}</p>
          <h3>Graph fields</h3>
          <table class="table compact">
            <tr><td class="nowrap">from</td><td>${fmt(r.graph_from)}</td></tr>
            <tr><td class="nowrap">sender</td><td>${fmt(r.graph_sender)}</td></tr>
            <tr><td class="nowrap">replyTo</td><td>${r.graph_reply_to.length ? r.graph_reply_to.map(fmt).join('<br>') : '–'}</td></tr>
          </table>
          <h3>Internet headers</h3>
          ${r.has_headers ? `<table class="table compact">${r.headers.map((h) =>
            `<tr><td class="nowrap">${esc(h.name)}</td><td class="mono pre">${esc(h.value)}</td></tr>`).join('') || '<tr><td>none of the sender headers present</td></tr>'}</table>`
          : '<p class="muted">No internet headers – typical for mails sent inside your own organisation (Exchange-internal).</p>'}`;
      } catch (e) { body.innerHTML = '<div class="flash err">Could not load the details.</div>'; }
    });
  }

  /* ---- list filters --------------------------------------------------------------------------------------------- */
  /* Rules page: show only selected mailboxes, search text, state filter. The mailbox choice is remembered
     in this browser; search and state are not (so nobody wonders later why rules are "missing"). */
  function ruleFilter() {
    const box = document.getElementById('rule-filter');
    if (!box) return;
    // also used on the reminders page: storage key and wording come from the filter card
    const KEY = box.dataset.key || 'mailrouter.rules.mailboxes';
    const [one, many] = (box.dataset.noun || 'rule|rules').split('|');
    const noun = (n) => (n === 1 ? one : many);
    const chips = [...document.querySelectorAll('#mbx-chips input[type=checkbox]')];
    const search = document.getElementById('rule-search');
    const state = document.getElementById('rule-state');
    const count = document.getElementById('rule-count');
    const customer = document.getElementById('rule-customer');       // reminders page only
    const actChips = [...document.querySelectorAll('#action-chips input[type=checkbox]')];   // rules page only
    const actMode = document.getElementById('action-mode');
    const groups = [...document.querySelectorAll('.rule-group')];
    const noneMsg = document.getElementById('no-mailbox-selected');
    const exportLink = document.getElementById('export-link');
    const newLink = document.getElementById('new-rule-link');
    const total = document.querySelectorAll('.rule-row').length;

    try {                                            // restore the remembered mailbox selection
      const saved = JSON.parse(localStorage.getItem(KEY) || 'null');
      if (Array.isArray(saved) && saved.some((m) => chips.some((c) => c.value === m))) {
        chips.forEach((c) => { c.checked = saved.includes(c.value); });
      }
    } catch (e) { /* storage blocked – show all */ }
    // 3.28.1: search, state, customer and action filter stay while the tab is open (open a rule, come back – still set)
    const FKEY = KEY + '.filter';
    try {
      const f = JSON.parse(sessionStorage.getItem(FKEY) || 'null');
      if (f) {
        search.value = f.search || '';
        if ([...state.options].some((o) => o.value === f.state)) state.value = f.state;
        if (customer && [...customer.options].some((o) => o.value === f.customer)) customer.value = f.customer;
        actChips.forEach((c) => { c.checked = (f.acts || []).includes(c.value); });
        if (actMode && [...actMode.options].some((o) => o.value === f.actMode)) actMode.value = f.actMode;
      }
    } catch (e) { /* storage blocked – start unfiltered */ }
    // 3.33.1: ?customer=<name> (link from the customer list) shows exactly that customer's reminders
    const wanted = customer && new URLSearchParams(location.search).get('customer');
    if (wanted) {
      const key = wanted.trim().toLowerCase();
      search.value = ''; state.value = '';
      actChips.forEach((c) => { c.checked = false; });
      chips.forEach((c) => { c.checked = true; });                // in every mailbox
      customer.value = [...customer.options].some((o) => o.value === key) ? key : '';
      history.replaceState(null, '', location.pathname + location.hash);   // reload / later visits: normal filter
    }

    const apply = () => {
      const selected = chips.length ? chips.filter((c) => c.checked).map((c) => c.value) : null;
      const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
      const want = state.value;
      const cust = customer ? customer.value : '';
      const acts = actChips.filter((c) => c.checked).map((c) => c.value);
      const hasActs = (r) => {
        if (!acts.length) return true;
        const mine = (r.dataset.actions || '').split(' ');
        return actMode && actMode.value === 'all' ? acts.every((a) => mine.includes(a)) : acts.some((a) => mine.includes(a));
      };
      let shown = 0;
      groups.forEach((g) => {
        const visible = !selected || selected.includes(g.dataset.mailbox);
        g.classList.toggle('hidden', !visible);
        if (!visible) return;
        let inGroup = 0;
        const rows = [...g.querySelectorAll('.rule-row')];
        rows.forEach((r) => {
          const matches = () => {
            if (!want) return true;
            if (want === 'error') return r.dataset.error === '1';
            if (want.startsWith('tag:')) return (r.dataset.tags || '').split(' ').includes(want.slice(4));
            return r.dataset.state === want;
          };
          const ok = words.every((w) => r.dataset.search.includes(w)) && matches()
            && (!cust || r.dataset.customer === cust) && hasActs(r);
          r.classList.toggle('hidden', !ok);
          if (ok) inGroup += 1;
        });
        // customer sub-headings: hide the ones without a visible reminder, show "n of m"
        g.querySelectorAll('.sub-head').forEach((h) => {
          const mine = rows.filter((r) => r.dataset.customer === h.dataset.customer);
          const vis = mine.filter((r) => !r.classList.contains('hidden')).length;
          h.classList.toggle('hidden', !vis);
          h.querySelector('.sub-count').textContent = vis === mine.length
            ? `${mine.length} ${noun(mine.length)}` : `${vis} of ${mine.length} ${many}`;
        });
        shown += inGroup;
        const filtering = words.length || want || cust || acts.length;
        const empty = g.querySelector('.filter-empty');
        if (empty) empty.classList.toggle('hidden', !(rows.length && !inGroup));
        g.querySelector('.group-count').textContent = filtering && rows.length
          ? `${inGroup} of ${rows.length} ${many}` : `${rows.length} ${noun(rows.length)}`;
        // while searching, hide mailboxes without hits entirely
        if (filtering && !inGroup) g.classList.add('hidden');
      });
      noneMsg.classList.toggle('hidden', !(selected && !selected.length));
      count.textContent = shown === total ? `${total} ${noun(total)}` : `${shown} of ${total} ${many} shown`;
      // export the selected mailboxes; "+ New rule" preselects the mailbox if exactly one is selected
      const params = new URLSearchParams();
      if (selected && selected.length < chips.length) selected.forEach((m) => params.append('mailbox', m));
      if (exportLink && exportLink.hasAttribute('data-export-rows') && shown < total) {
        // 3.33.2: a filter is active – export exactly the reminders shown
        params.delete('mailbox');
        const ids = [...document.querySelectorAll('.rule-group:not(.hidden) .rule-row:not(.hidden)')].map((r) => r.dataset.id);
        if (ids.length) ids.forEach((i) => params.append('id', i)); else params.append('id', '-');
      }
      if (exportLink) exportLink.href = exportLink.dataset.base + (params.toString() ? `?${params}` : '');
      if (newLink) newLink.href = newLink.dataset.base + (selected && selected.length === 1 ? `?mailbox=${encodeURIComponent(selected[0])}` : '');
      if (chips.length) {
        try { localStorage.setItem(KEY, JSON.stringify(selected)); } catch (e) { /* ignore */ }
      }
      // 3.30: counts on the drop-downs and the active filters as removable chips
      const mbxCount = document.getElementById('mbx-count');
      if (mbxCount) mbxCount.textContent = selected && selected.length < chips.length ? `${selected.length}/${chips.length}` : '';
      const actCount = document.getElementById('act-count');
      if (actCount) actCount.textContent = acts.length ? String(acts.length) : '';
      const chipBox = document.getElementById('filter-chips');
      if (chipBox) {
        const list = [];
        if (search.value.trim()) list.push([`“${search.value.trim()}”`, () => { search.value = ''; }]);
        if (want) list.push([state.selectedOptions[0].textContent, () => { state.value = ''; }]);
        if (cust) list.push([customer.selectedOptions[0].textContent, () => { customer.value = ''; }]);
        if (selected && selected.length < chips.length) {
          chips.filter((c) => c.checked).forEach((c) => list.push([c.value || 'no mailbox', () => { c.checked = false; }]));
          if (!selected.length) list.push(['no mailbox', () => { chips.forEach((c) => { c.checked = true; }); }]);
        }
        actChips.filter((c) => c.checked).forEach((c) => list.push([(c.closest('label').querySelector('.grow') || c.closest('label')).textContent.trim(), () => { c.checked = false; }]));
        chipBox.innerHTML = '';
        list.forEach(([label, clear]) => {
          const chip = document.createElement('span');
          chip.className = 'filter-chip';
          chip.textContent = label;
          const x = document.createElement('button');
          x.type = 'button';
          x.setAttribute('aria-label', `Remove filter ${label}`);
          x.textContent = '×';
          x.addEventListener('click', () => { clear(); apply(); });
          chip.appendChild(x);
          chipBox.appendChild(chip);
        });
        if (list.length > 1) {
          const all = document.createElement('button');
          all.type = 'button';
          all.className = 'filter-clear';
          all.textContent = 'Clear all';
          all.addEventListener('click', () => {
            search.value = ''; state.value = ''; if (customer) customer.value = '';
            actChips.forEach((c) => { c.checked = false; }); chips.forEach((c) => { c.checked = true; });
            apply();
          });
          chipBox.appendChild(all);
        }
      }
      try {
        sessionStorage.setItem(FKEY, JSON.stringify({ search: search.value, state: state.value, customer: cust, acts,
          actMode: actMode ? actMode.value : '' }));
      } catch (e) { /* ignore */ }
    };
    chips.forEach((c) => c.addEventListener('change', apply));
    search.addEventListener('input', apply);
    state.addEventListener('change', apply);
    if (customer) customer.addEventListener('change', apply);
    actChips.forEach((c) => c.addEventListener('change', apply));
    if (actMode) actMode.addEventListener('change', apply);
    box.querySelectorAll('[data-act]').forEach((a) => a.addEventListener('click', (ev) => {
      ev.preventDefault();
      actChips.forEach((c) => { c.checked = false; });
      apply();
    }));
    box.querySelectorAll('[data-mbx]').forEach((a) => a.addEventListener('click', (ev) => {
      ev.preventDefault();
      chips.forEach((c) => { c.checked = a.dataset.mbx === 'all'; });
      apply();
    }));
    search.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') { search.value = ''; apply(); } });
    apply();
  }

  /* ---- reminders ------------------------------------------------------------------------------------------------ */
  /* settings → wording of the days left: "Fill in English" only fills the fields, saving stays a separate click */
  function wordingForm() {
    const form = document.getElementById('wordingform');
    const btn = document.getElementById('wording-english');
    if (!form || !btn) return;
    btn.addEventListener('click', () => {
      let en = {};
      try { en = JSON.parse(form.dataset.english || '{}'); } catch (e) { return; }
      Object.entries(en).forEach(([k, v]) => {
        const el = form.querySelector(`input[name="${k}"]`);
        if (el) { el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); }
      });
    });
  }

  /* reminder form: info line and subject preview for the due date (3.32.0: due date and interval are independent) */
  function reminderForm() {
    const box = document.getElementById('due-fields');
    if (!box) return;
    const target = document.getElementById('target');
    const span = document.getElementById('span');
    const info = document.getElementById('due-info');
    const name = document.querySelector('input[name=name]');
    const preview = document.getElementById('subject-preview');
    const DAY = 86400000;
    const parse = (s) => { const [y, m, d] = s.split('-').map(Number); return Date.UTC(y, m - 1, d); };
    const fmt = (t) => new Date(t).toISOString().slice(0, 10);
    const today = parse(box.dataset.today);
    const left = () => (target.value ? Math.round((parse(target.value) - today) / DAY) : null);
    let words = {};                                   // wording of the days left (Settings → Reminder defaults)
    try { words = JSON.parse(box.dataset.wording || '{}'); } catch (e) { words = {}; }
    const worded = (kind, n) => {
      const c = n > 1 ? 'days' : n === 1 ? 'day' : n === 0 ? 'today' : n === -1 ? 'overdue_day' : 'overdue_days';
      return String(words[`${kind}_${c}`] || '').split('{n}').join(String(Math.abs(n)));
    };
    const tag = (n) => worded('subject', n);
    const tplSel = document.getElementById('template-select');
    let tpls = [];
    try { tpls = JSON.parse((document.getElementById('tpl-data') || {}).textContent || '[]'); } catch (e) { tpls = []; }
    const tplSubject = () => { const t = tplSel && tpls.find((x) => x.id === tplSel.value); return t ? (t.subject || '') : ''; };
    const show = () => {
      const n = left();
      if (n === null) { info.textContent = ''; return; }
      const de = target.value.split('-').reverse().join('.');
      const startEl = document.getElementById('sched-start');
      const s = Number(startEl ? startEl.value : span.value) || 0;
      info.textContent = n < 0 ? `Overdue since ${-n} day(s).`
        : `Due on ${de} – ${n} day(s) from today. ` +
          (n <= s ? 'Reminders start at the next send time.' : `Reminders start on ${fmt(parse(target.value) - s * DAY).split('-').reverse().join('.')}.`);
      if (preview) {
        const own = tplSubject().trim();
        const status = worded('status', n);
        const [yy, mm, dd] = target.value.split('-');
        const shown = String(words.date_format || '%d.%m.%Y').replace('%Y', yy).replace('%m', mm).replace('%d', dd);
        const values = { name: name.value || 'Name', customer: cust ? cust.value : '', days: String(n), target: shown, status };
        const cut = (v, n) => (n === undefined || v.length <= +n ? v : (+n <= 1 ? v.slice(0, +n) : v.slice(0, +n - 1).trimEnd() + '…'));
        values.appinstance = (document.title.split(' · ').pop() || '').trim();
        const filled = mrBlocks(own, (k) => String(values[k] ?? '').trim() !== '');
        preview.textContent = own ? filled.replace(/\{(\w+)(?::(\d{1,6}))?\}/g, (m, k, n) => (k in values ? cut(values[k], n) : m))
          : `${name.value || 'Name'} [${tag(n)}]`;
      }
    };
    const cust = document.querySelector('input[name=customer]');
    if (tplSel) tplSel.addEventListener('change', show);
    if (cust) cust.addEventListener('input', show);
    target.addEventListener('input', show);
    span.addEventListener('input', show);
    name.addEventListener('input', show);

    markdownHelp();
    mailPreview(document.getElementById('reminderform'));
    templateSelect(tpls);
    recipientPicker();
    scheduleCheck(show);
    show();
  }

  /* reminder form: "start sending" + up to 5 rows "from X days before: every Y days" – each row needs fewer days
     than the row above, the first row not more than "start sending". Wrong fields are marked and block saving. */
  function scheduleCheck(onChange) {
    const box = document.getElementById('schedule');
    if (!box) return;
    const start = document.getElementById('sched-start');
    const out = document.getElementById('sched-problems');
    const rows = [...box.querySelectorAll('tr[data-step]')];
    const check = () => {
      const problems = [];
      const all = [start, ...box.querySelectorAll('input[name=step_before], input[name=step_every]')];
      all.forEach((el) => { el.classList.remove('bad'); el.setCustomValidity(''); });
      const bad = (el, msg) => { el.classList.add('bad'); el.setCustomValidity(msg); problems.push(msg); };
      const st = parseInt(start.value, 10);
      if (!(st >= 1)) bad(start, '“Start sending” must be at least 1 day before the due date.');
      let prev = null;
      let used = 0;
      rows.forEach((tr) => {
        const n = tr.dataset.step;
        const b = tr.querySelector('input[name=step_before]');
        const e = tr.querySelector('input[name=step_every]');
        if (b.value === '' && e.value === '') return;
        used += 1;
        const bv = parseInt(b.value, 10);
        const ev = parseInt(e.value, 10);
        if (b.value === '' || !(bv >= 0)) { bad(b, `Row ${n}: enter the days before the due date.`); return; }
        if (e.value === '' || !(ev >= 1)) bad(e, `Row ${n}: send every … days must be at least 1.`);
        if (prev === null && st >= 1 && bv > st) bad(b, `Row ${n}: ${bv} days is earlier than “start sending” (${st} days).`);
        if (prev !== null && bv >= prev) bad(b, `Row ${n}: ${bv} days must be fewer than the row above (${prev} days).`);
        prev = bv;
      });
      if (!used) {
        const first = rows[0].querySelector('input[name=step_before]');
        bad(first, 'Enter at least one send interval.');
      }
      out.textContent = problems.join(' ');
      out.classList.toggle('hidden', !problems.length);
      if (onChange) onChange();
    };
    box.addEventListener('input', check);
    check();
  }

  /* reminder form: recipient list with search and a counter */
  function recipientPicker() {
    const list = document.getElementById('rcpt-list');
    if (!list) return;
    const count = document.getElementById('rcpt-count');
    const search = document.getElementById('rcpt-search');
    const boxes = [...list.querySelectorAll('input[type=checkbox]')];
    const upd = () => {
      const n = boxes.filter((b) => b.checked).length;
      count.textContent = n ? `– ${n} selected` : '– none selected';
    };
    boxes.forEach((b) => b.addEventListener('change', upd));
    if (search) search.addEventListener('input', () => {
      const w = search.value.toLowerCase().trim();
      list.querySelectorAll('label[data-search]').forEach((l) => l.classList.toggle('hidden', !!w && !l.dataset.search.includes(w)));
    });
    upd();
  }

  /* ---- rule form: condition editor ------------------------------------------------------------------------------ */
  /* Rule form, mode "Detailed": tree of brackets (AND/OR) and sub-rules (senders + keywords). The tree is kept as
     JSON in the hidden field "condition"; the formula ((1 OR 2) AND 3) is shown live. */
  function conditionEditor() {
    const tree = document.getElementById('cond-tree');
    if (!tree) return;
    const hidden = document.getElementById('cond-json');
    const formula = document.getElementById('cond-formula');
    const labels = JSON.parse(document.getElementById('cond-labels').textContent);
    const maxDepth = Number(tree.dataset.maxDepth) || 4;
    const maxLeaves = Number(tree.dataset.maxLeaves) || 50;
    const simple = document.getElementById('cond-simple');
    const detailed = document.getElementById('cond-detailed');
    const form = tree.closest('form');
    const field = (name) => form.querySelector(`[name="${name}"]`);
    const lines = (s) => String(s || '').split('\n').map((x) => x.trim()).filter(Boolean);
    const leaf = (o = {}) => ({ type: 'cond', senders: [], keywords: [], search_in: 'subject+body', keyword_logic: 'ANY',
      attachment: 'any', attachment_names: [], label: '', watch_hours: 0, target_folder: '', ...o });
    const flagSel = document.getElementById('flag-select');
    const flagDays = document.getElementById('flag-days-wrap');
    if (flagSel && flagDays) flagSel.addEventListener('change', () => flagDays.classList.toggle('hidden', flagSel.value !== 'due'));
    const group = (op = 'or', items = []) => ({ type: 'group', op, items });
    let root = null;
    try { root = JSON.parse(hidden.value || 'null'); } catch (e) { root = null; }
    if (root && root.type !== 'group') root = group('or', [root]);
    // 4.13: sub-rules can be collapsed (kept per sub-rule object, not saved); with more than 3 they start collapsed
    const closed = new WeakSet();
    const allLeaves = (n) => (!n ? [] : n.type === 'group' ? n.items.flatMap(allLeaves) : [n]);
    if (allLeaves(root).length > 3) allLeaves(root).forEach((x) => closed.add(x));
    const brief = (n) => {
      const who = (n.senders || []).join(', ') || 'anyone';
      const kw = (n.keywords || []).length ? ` · ${(n.keywords || []).join(', ')}` : '';
      const to = n.target_folder ? ` · → ${n.target_folder}` : '';
      return `From: ${who}${kw}${to}`;
    };

    const countLeaves = (n) => (n.type === 'group' ? n.items.reduce((s, i) => s + countLeaves(i), 0) : 1);
    const describe = (n) => {
      let k = 0;
      const walk = (x, top) => {
        if (x.type !== 'group') { k += 1; return String(k); }
        const parts = x.items.map((i) => walk(i, false));
        const text = parts.join(` ${x.op.toUpperCase()} `) || '(empty)';
        return top || parts.length === 1 ? text : `(${text})`;
      };
      return n ? walk(n, true) : '–';
    };
    const sync = () => {
      hidden.value = root ? JSON.stringify(root) : '';
      formula.textContent = describe(root);
    };

    const el = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
    const select = (options, value, onChange) => {
      const s = el('select');
      Object.entries(options).forEach(([k, v]) => { const o = el('option', null, esc(v)); o.value = k; o.selected = k === value; s.appendChild(o); });
      s.addEventListener('change', () => onChange(s.value));
      return s;
    };
    const button = (text, title, onClick, cls = 'btn small ghost') => {
      const b = el('button', cls, text); b.type = 'button'; b.title = title;
      b.addEventListener('click', onClick);
      return b;
    };

    let counter = 0;
    const renderLeaf = (n, parent) => {
      counter += 1;
      const box = el('div', 'cl');
      box.classList.toggle('collapsed', closed.has(n));
      const head = el('div', 'cl-head');
      // the label is the heading of the sub-rule (else "Sub-rule N"); a click on the heading folds it
      const tog = el('button', 'cl-toggle');
      tog.type = 'button';
      tog.title = 'Show / hide the details of this sub-rule';
      const num = el('span', 'cl-num', String(counter));
      const title = el('strong', 'cl-title');
      const sum = el('span', 'cl-brief muted small');
      const fillHead = () => {
        title.textContent = n.label || `Sub-rule ${num.textContent}`;
        title.classList.toggle('muted', !n.label);
        sum.textContent = brief(n);
      };
      tog.append(el('span', 'cl-caret', '▸'), num, title, sum);
      tog.setAttribute('aria-expanded', String(!closed.has(n)));
      tog.addEventListener('click', () => {
        if (closed.has(n)) closed.delete(n); else closed.add(n);
        box.classList.toggle('collapsed', closed.has(n));
        tog.setAttribute('aria-expanded', String(!closed.has(n)));
      });
      head.appendChild(tog);
      head.appendChild(button('✕', 'Remove this sub-rule', () => { parent.items.splice(parent.items.indexOf(n), 1); render(); }, 'btn small danger'));
      box.appendChild(head);
      const grid = el('div', 'grid cols2 cl-body');
      // 4.13: label – heading of the sub-rule, {match_label} in the actions, watched on its own by the watch
      const l0 = el('label', 'span2', 'Label <span class="muted">(optional) – heading of this sub-rule, <code>{match_label}</code> in the actions</span>');
      l0.title = 'E.g. the customer system. Shown as heading, available as {match_label} in the texts of the actions, and the watch watches every label on its own.';
      const lb = el('input'); lb.placeholder = 'e.g. ACME – file server'; lb.maxLength = 100; lb.value = n.label || '';
      lb.addEventListener('input', () => { n.label = lb.value; fillHead(); sync(); });
      l0.appendChild(lb);
      grid.appendChild(l0);
      const ta = (label, key, ph) => {
        const l = el('label', null, esc(label));
        const t = el('textarea'); t.rows = 3; t.placeholder = ph; t.dataset.field = key; t.value = (n[key] || []).join('\n');
        t.addEventListener('input', () => { n[key] = lines(t.value); fillHead(); sync(); });
        l.appendChild(t);
        return l;
      };
      grid.appendChild(ta('Senders', 'senders', 'one pattern per line – empty = any'));
      const kwl = ta('Keywords', 'keywords', 'one keyword per line – empty = any');
      kwl.appendChild(regexVarChips(kwl.querySelector('textarea')));
      grid.appendChild(kwl);
      const l1 = el('label', null, 'Search keywords in');
      l1.appendChild(select(labels.search_in, n.search_in, (v) => { n.search_in = v; sync(); }));
      const l2 = el('label', null, 'Keyword logic');
      l2.appendChild(select(labels.logic, n.keyword_logic, (v) => { n.keyword_logic = v; sync(); }));
      grid.appendChild(l1);
      grid.appendChild(l2);
      const l3 = el('label', null, 'Attachments');
      l3.appendChild(select(labels.attachment, n.attachment || 'any', (v) => { n.attachment = v; sync(); }));
      const l4 = el('label', null, 'Attachment file names <span class="muted">(optional)</span>');
      const names = el('input'); names.placeholder = '*.pdf; re:^INV-\\d+'; names.value = (n.attachment_names || []).join('; ');
      names.addEventListener('input', () => { n.attachment_names = names.value.split(/[;\n]/).map((x) => x.trim()).filter(Boolean); sync(); });
      l4.appendChild(names);
      grid.appendChild(l3);
      grid.appendChild(l4);
      // 4.15: own target folder on success – empty = the rule's; hidden while the rule deletes (CSS .cl-target)
      const l7 = el('label', 'cl-target', 'Target folder on success <span class="muted">(optional – empty = the folder of the rule)</span>');
      l7.title = 'If this sub-rule matches, the mail goes to this folder instead of the target folder of the rule. With several matching sub-rules the first one with a folder counts. A folder that does not exist yet is created on first use.';
      // the same folder picker as “Then: file the mail” (folders of the mailbox, + New folder …)
      const onFolder = (v) => { const t = (v || '').trim(); if (t !== (n.target_folder || '')) { n.target_folder = t; fillHead(); sync(); } };
      if (fpApi) {
        const l7w = el('div', 'cl-target');
        l7w.title = l7.title;
        l7w.append(el('span', 'field-label', l7.innerHTML), fpApi.make(n.target_folder || '', onFolder, '– the folder of the rule –'));
        grid.appendChild(l7w);
      } else {                                       // no folder pickers on this page: type the path
        const tf = el('input'); tf.placeholder = 'e.g. Inbox/Backups/ACME'; tf.maxLength = 255;
        tf.value = n.target_folder || '';
        tf.addEventListener('input', () => onFolder(tf.value));
        l7.appendChild(tf);
        grid.appendChild(l7);
      }
      // own hours of the watch – only shown while the watch of the rule is switched on (CSS .cl-watch)
      const l6 = el('label', 'cl-watch', '<span>Watch: own hours <span class="muted">(empty = “Alert after” of the rule)</span></span>');
      l6.title = 'Alert after this many hours for this sub-rule – empty: “Alert after” of the rule';
      const wh = el('input'); wh.type = 'number'; wh.min = '0'; wh.max = '8760'; wh.className = 'inline-num';
      wh.value = n.watch_hours ? String(n.watch_hours) : '';
      wh.addEventListener('input', () => { n.watch_hours = Number(wh.value) || 0; sync(); });
      l6.appendChild(wh);
      grid.appendChild(l6);
      box.appendChild(grid);
      fillHead();
      return box;
    };

    const renderGroup = (g, depth, parent) => {
      const box = el('div', `cg depth-${Math.min(depth, 4)}`);
      const head = el('div', 'cg-head');
      head.appendChild(el('span', 'cg-title', parent ? 'Bracket' : 'Rule matches if'));
      head.appendChild(select({ or: 'OR – one of them matches', and: 'AND – all of them match' }, g.op,
        (v) => { g.op = v; render(); }));
      const full = countLeaves(root) >= maxLeaves;
      const add = button('+ Sub-rule', 'Add a sub-rule here', () => { g.items.push(leaf()); render(); }, 'btn small');
      add.title = `Add a sub-rule here (at most ${maxLeaves})`;
      add.disabled = full;
      head.appendChild(add);
      if (depth < maxDepth) {
        const br = button('+ Bracket', 'Add a bracket (group) here', () => { g.items.push(group(g.op === 'or' ? 'and' : 'or', [leaf()])); render(); }, 'btn small');
        br.disabled = full;
        head.appendChild(br);
      }
      if (!parent && allLeaves(root).length > 1) {
        // 4.13: fold / unfold every sub-rule at once
        head.appendChild(button('Collapse all', 'Show only the headings of all sub-rules',
          () => { allLeaves(root).forEach((x) => closed.add(x)); render(); }));
        head.appendChild(button('Expand all', 'Show the details of all sub-rules',
          () => { allLeaves(root).forEach((x) => closed.delete(x)); render(); }));
      }
      if (parent) {
        head.appendChild(button('✕ Remove bracket', 'Remove this bracket with everything in it',
          () => { parent.items.splice(parent.items.indexOf(g), 1); render(); }, 'btn small danger'));
        if (g.items.length) {
          head.appendChild(button('Unwrap', 'Remove the bracket but keep its sub-rules',
            () => { parent.items.splice(parent.items.indexOf(g), 1, ...g.items); render(); }));
        }
      }
      box.appendChild(head);
      const body = el('div', 'cg-body');
      if (!g.items.length) body.appendChild(el('p', 'muted small', 'Empty – add a sub-rule or a bracket.'));
      g.items.forEach((item, i) => {
        if (i > 0) body.appendChild(el('div', `cg-op op-${g.op}`, g.op.toUpperCase()));
        body.appendChild(item.type === 'group' ? renderGroup(item, depth + 1, g) : renderLeaf(item, g));
      });
      box.appendChild(body);
      return box;
    };

    function render() {
      counter = 0;
      tree.innerHTML = '';
      if (root) tree.appendChild(renderGroup(root, 1, null));
      sync();
    }

    // Simple <-> Detailed: a new detailed rule starts with the simple condition as its first sub-rule
    const modes = [...form.querySelectorAll('input[name=mode]')];
    const applyMode = () => {
      const isDetailed = modes.some((m) => m.checked && m.value === 'detailed');
      if (isDetailed && (!root || !countLeaves(root))) {
        root = group('or', [leaf({
          senders: lines(field('senders').value), keywords: lines(field('keywords').value),
          search_in: field('search_in').value, keyword_logic: field('keyword_logic').value,
          attachment: field('attachment').value,
          attachment_names: field('attachment_names').value.split(/[;\n]/).map((x) => x.trim()).filter(Boolean) })]);
        render();
      }
      simple.classList.toggle('hidden', isDetailed);
      detailed.classList.toggle('hidden', !isDetailed);
    };
    modes.forEach((m) => m.addEventListener('change', applyMode));
    render();
    applyMode();
  }

  /* ---- templates and mail previews ------------------------------------------------------------------------------ */
  /* text format select: the Markdown help is only shown for Markdown */
  function markdownHelp() {
    const formatSel = document.getElementById('body-format');
    const help = document.getElementById('md-help');
    if (formatSel && help) formatSel.addEventListener('change', () => help.classList.toggle('hidden', formatSel.value !== 'markdown'));
  }

  /* reminder form: the template the mail comes from – link to it, hint when it has no {instructions}, Markdown help
     for Markdown templates; "Copy into the instructions" takes the text from before 3.0 */
  function templateSelect(tpls) {
    const sel = document.getElementById('template-select');
    if (!sel) return;
    const open = document.getElementById('tpl-open');
    const noInstr = document.getElementById('tpl-no-instr');
    const help = document.getElementById('md-help');
    const update = () => {
      const t = tpls.find((x) => x.id === sel.value);
      if (open) { open.classList.toggle('hidden', !t); if (t) open.href = open.dataset.base + t.id; }
      if (noInstr) noInstr.classList.toggle('hidden', !t || t.instructions);
      if (help) help.classList.toggle('hidden', !t || t.format !== 'markdown');
    };
    sel.addEventListener('change', update);
    update();
    const copy = document.getElementById('legacy-copy');
    if (copy) copy.addEventListener('click', () => {
      const ta = document.querySelector('textarea[name=instructions]');
      const old = document.getElementById('legacy-body').textContent.trim();
      if (ta.value.trim() && !window.confirm('Replace the current instructions with the former text?')) return;
      ta.value = old;
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    });
  }

  /* template form: Markdown help, mail preview and the user list for "only chosen users" */
  function templateForm() {
    markdownHelp();
    const form = document.getElementById('templateform');
    mailPreview(form);
    visibilityUsers();
  }

  /* "only chosen users": show the user list (with a search) only for that choice – templates and recipients */
  function visibilityUsers() {
    const box = document.getElementById('tpl-users');
    if (!box) return;
    const radios = [...document.querySelectorAll('input[name=visibility]')];
    radios.forEach((r) => r.addEventListener('change', () => box.classList.toggle('hidden', !radios.some((x) => x.checked && x.value === 'users'))));
    const q = document.getElementById('tpl-user-search');
    if (q) q.addEventListener('input', () => {
      const w = q.value.toLowerCase().trim();
      document.querySelectorAll('#tpl-user-list [data-user]').forEach((l) => l.classList.toggle('hidden', !!w && !l.dataset.user.includes(w)));
    });
  }

  /* preview: render the unsaved form on the server, show HTML in a sandboxed frame (no scripts, no same origin) */
  function mailPreview(form) {
    const btn = document.getElementById('preview-btn');
    const dlg = document.getElementById('preview-dialog');
    if (form && btn && dlg) {
      btn.addEventListener('click', async () => {
        const fd = new FormData();
        fd.append('_csrf', csrf());
        fd.append('id', btn.dataset.id || '');
        for (const el of form.elements) {
          if (!el.name || el.name === '_csrf') continue;
          if ((el.type === 'checkbox' || el.type === 'radio') && !el.checked) continue;
          fd.append(el.name, el.value);
        }
        btn.disabled = true;
        try {
          const r = await fetch(btn.dataset.url, { method: 'POST', body: fd, headers: { 'X-CSRF-Token': csrf() } });
          const d = await r.json();
          if (!r.ok) { alert(d.error || 'Preview failed'); return; }
          document.getElementById('pv-from').textContent = d.sender;
          document.getElementById('pv-to').textContent = d.to;
          document.getElementById('pv-subject').textContent = d.subject;
          const note = document.getElementById('pv-note');
          note.textContent = d.link_note || '';
          note.classList.toggle('hidden', !d.link_note);
          const pre = document.getElementById('pv-text');
          pre.classList.toggle('hidden', d.html);
          pre.textContent = d.html ? '' : d.body;
          if (!dlg.open) dlg.showModal();
          // a fresh frame every time, filled while the dialog is visible – a reused frame whose content was
          // changed while the dialog was closed stays blank in Chrome/Edge
          const old = document.getElementById('pv-html');
          const frame = document.createElement('iframe');
          frame.id = 'pv-html';
          frame.className = 'mail-preview' + (d.html ? '' : ' hidden');
          frame.title = 'Mail preview';
          frame.setAttribute('sandbox', '');               // no scripts, no access to MailRouter
          old.replaceWith(frame);
          if (d.html) frame.srcdoc = d.body;
        } catch (err) {
          alert('Preview failed: ' + err);
        } finally {
          btn.disabled = false;
        }
      });
    }
  }

  /* ---- form layout (2.21) ---------------------------------------------------------------------------------- */

  /* section navigation on the left: built from every element with data-nav="Label" and an id, marks the current one */
  function formNav() {
    const nav = document.querySelector('.form-nav');
    if (!nav || nav.closest('[data-steps]')) return;              // the rule form has steps instead (ruleSteps)
    const items = [...document.querySelectorAll('[data-nav][id]')];
    if (!items.length) return;
    nav.innerHTML = '<div class="nav-title">On this page</div>' +
      items.map((el) => `<a href="#${esc(el.id)}" data-for="${esc(el.id)}">${esc(el.dataset.nav)}</a>`).join('');
    const links = [...nav.querySelectorAll('a')];
    let queued = false;
    const mark = () => {
      queued = false;
      const visible = items.filter((el) => el.offsetParent !== null);
      let cur = visible[0];
      for (const el of visible) if (el.getBoundingClientRect().top <= 140) cur = el;
      if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4) cur = visible[visible.length - 1];
      links.forEach((a) => {
        a.classList.toggle('current', !!cur && a.dataset.for === cur.id);
        a.classList.toggle('hidden', !items.find((el) => el.id === a.dataset.for).offsetParent);
      });
    };
    window.addEventListener('scroll', () => { if (!queued) { queued = true; requestAnimationFrame(mark); } }, { passive: true });
    window.addEventListener('resize', mark);
    nav.addEventListener('click', () => setTimeout(mark, 400));
    mark();
  }

  /* Rule form (3.30): one section at a time. The steps on the left show what each section holds; Back / Next in the
     save bar; "Show all sections" (remembered in the browser) shows the long form again. All fields stay in the form,
     so saving always sends everything; a required field that is empty opens its step. */
  function ruleSteps() {
    const layout = document.querySelector('[data-steps]');
    if (!layout) return;
    const nav = layout.querySelector('.step-nav');
    const steps = [...layout.querySelectorAll('.form-main [data-nav][id]')];
    if (!nav || !steps.length) return;
    const form = layout.querySelector('form.rule-form') || layout.querySelector('form');
    const KEY = `mailrouter.${form && form.id ? form.id : 'form'}.allSections`;
    let all = false;
    try { all = localStorage.getItem(KEY) === '1'; } catch (e) { /* ignore */ }
    const val = (sel) => { const el = form && form.querySelector(sel); return el ? el.value.trim() : ''; };
    const lines = (sel) => val(sel).split('\n').map((x) => x.trim()).filter(Boolean).length;
    const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
    const subs = {
      general: () => { const m = form.querySelector('[name=mailbox]'); return m && m.value ? m.selectedOptions[0].textContent : 'no mailbox yet'; },
      'condition-card': () => (form.querySelector('[name=mode]:checked') || {}).value === 'detailed'
        ? 'detailed (AND / OR)' : `${plural(lines('[name=senders]'), 'sender')} · ${plural(lines('[name=keywords]'), 'keyword')}`,
      'regex-card': () => { const r = form.querySelector('#regex-choice'); return r && r.value ? r.selectedOptions[0].textContent.trim() : 'none'; },
      'actions-card': () => {
        const a = [...form.querySelectorAll('input[name=actions]:checked')].map((x) => x.value).filter((x) => x !== 'delete' && x !== 'move');
        const end = form.querySelector('input[name=actions][value=delete]:checked') ? 'delete' : `→ ${val('[name=target_folder]') || 'no target folder yet'}`;
        return [...a, end].join(', ');
      },
      advanced: () => (val('[name=extra]') ? 'Extra JSON set' : 'nothing set'),
      history: () => { const c = document.querySelector('#history .group-count'); return c ? c.textContent.trim() : ''; },
      // reminder form
      'reminder-main': () => { const m = form.querySelector('[name=mailbox]'); return val('[name=name]') || (m && m.value) || ''; },
      due: () => { const t = form.querySelector('[name=target]'); return t && t.value ? t.value.split('-').reverse().join('.') : 'no date yet'; },
      message: () => { const t = form.querySelector('[name=template_id]'); return t && t.value ? t.selectedOptions[0].textContent.trim() : ''; },
      schedule: () => '',
      escalation: () => (val('[name=escalate_after]') && val('[name=escalate_after]') !== '0' ? `after ${val('[name=escalate_after]')} days` : 'off'),
      'done-notify': () => { const n = form.querySelectorAll('input[name=done_notify_ids]:checked').length; return n ? `${n} recipient(s)` : 'off'; },
      done: () => '',
    };
    let cur = steps.findIndex((el) => `#${el.id}` === location.hash);
    if (cur < 0) cur = 0;
    nav.innerHTML = '';
    const btns = steps.map((el, i) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'step';
      b.innerHTML = `<span class="step-no">${i + 1}</span><span class="step-txt"><span class="step-label">${esc(el.dataset.nav)}</span><span class="step-sub"></span></span>`;
      b.addEventListener('click', () => go(i, true));
      nav.appendChild(b);
      return b;
    });
    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'step-all';
    nav.appendChild(toggle);
    const bar = form && form.querySelector('.sticky-bar');
    let back = null, next = null;
    if (bar) {
      back = document.createElement('button'); back.type = 'button'; back.className = 'btn ghost step-btn'; back.textContent = '‹ Back';
      next = document.createElement('button'); next.type = 'button'; next.className = 'btn step-btn'; next.textContent = 'Next step ›';
      const note = bar.querySelector('.dirty-note');
      bar.insertBefore(next, note ? note.nextSibling : bar.firstChild);
      bar.insertBefore(back, next);
      back.addEventListener('click', () => go(cur - 1, true));
      next.addEventListener('click', () => go(cur + 1, true));
    }
    const refresh = () => {
      steps.forEach((el, i) => {
        const f = subs[el.id];
        btns[i].querySelector('.step-sub').textContent = f ? f() : '';
        btns[i].classList.toggle('current', i === cur);
        btns[i].setAttribute('aria-current', i === cur ? 'step' : 'false');
        el.classList.toggle('step-hidden', !all && i !== cur);
      });
      layout.classList.toggle('all-sections', all);
      toggle.textContent = all ? 'Show one step at a time' : 'Show all sections';
      if (back) { back.classList.toggle('hidden', all); back.disabled = cur === 0; }
      if (next) { next.classList.toggle('hidden', all); next.disabled = cur === steps.length - 1; }
    };
    const go = (i, scroll) => {
      cur = Math.max(0, Math.min(steps.length - 1, i));
      const el = steps[cur];
      if (el.tagName === 'DETAILS') el.open = true;
      refresh();
      history.replaceState(null, '', `#${el.id}`);
      if (scroll) (all ? el : layout).scrollIntoView({ behavior: 'smooth', block: 'start' });
    };
    toggle.addEventListener('click', () => {
      all = !all;
      try { localStorage.setItem(KEY, all ? '1' : '0'); } catch (e) { /* ignore */ }
      refresh();
    });
    if (form) {
      ['input', 'change'].forEach((t) => form.addEventListener(t, () => setTimeout(refresh, 0)));
      let jumped = false;
      form.addEventListener('invalid', (ev) => {               // an empty required field in a hidden step: open it
        if (jumped) return;
        const i = steps.findIndex((el) => el.contains(ev.target));
        if (i >= 0 && !all && i !== cur) { jumped = true; go(i, false); setTimeout(() => { jumped = false; }, 0); }
      }, true);
    }
    // links to a part of the form (<a href="#id" data-go-step>), e.g. the "move" panel → "Then: file the mail":
    // open the step that contains it, then scroll to it
    layout.addEventListener('click', (ev) => {
      const a = ev.target.closest && ev.target.closest('a[data-go-step]');
      if (!a) return;
      const target = document.getElementById(a.getAttribute('href').slice(1));
      const i = target ? steps.findIndex((el) => el.contains(target)) : -1;
      if (i < 0) return;
      ev.preventDefault();
      if (i !== cur) go(i, false);
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    setTimeout(refresh, 600);                                  // folder pickers & co. fill their fields after loading
    go(cur, false);
  }

  /* Rule form (3.30): long help texts below a field fold away behind a small "ⓘ" next to its name */
  function hintToggles() {
    const CONTROLS = 'input, select, textarea, .inline-field, details, .chips';
    document.querySelectorAll('main label > small, .search-regex > small').forEach((sm, i) => {
      const text = sm.textContent.replace(/\s+/g, ' ').trim();
      if (text.length < 100 || sm.querySelector('[data-rx-list], a') || sm.matches('.regex-count, .fp-status, #regex-description, #regex-choice-hint, .shared-note')) return;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'hint-btn';
      btn.setAttribute('aria-expanded', 'false');
      btn.setAttribute('aria-controls', sm.id || (sm.id = `hint-${i}`));
      btn.title = 'Show help';
      btn.innerHTML = '<span aria-hidden="true">i</span><span class="sr-only">Help</span>';
      sm.classList.add('hint-folded');
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        const open = sm.classList.toggle('hint-folded') === false;
        btn.setAttribute('aria-expanded', open ? 'true' : 'false');
        btn.classList.toggle('open', open);
      });
      const label = sm.parentElement;
      if (label.tagName === 'LABEL') {
        // put the button on the line of the field name: wrap everything before the field into one line
        const lead = [];
        for (const n of [...label.childNodes]) {
          if (n.nodeType === 1 && n.matches(CONTROLS)) break;
          if (n === sm) break;
          lead.push(n);
        }
        const line = document.createElement('span');
        line.className = 'label-line';
        label.insertBefore(line, lead[0] || label.firstChild);
        lead.forEach((n) => line.appendChild(n));
        line.appendChild(btn);
      } else {
        sm.before(btn);
      }
    });
  }

  /* sticky save bar: "Unsaved changes" as soon as the form differs from how it was loaded, warning before leaving */
  function stickySave() {
    document.querySelectorAll('form .sticky-bar').forEach((bar) => {
      const form = bar.closest('form');
      const note = bar.querySelector('.dirty-note');
      const snap = () => new URLSearchParams(new FormData(form)).toString();
      let initial = snap();
      let submitting = false;
      const check = () => {
        const dirty = snap() !== initial;
        bar.classList.toggle('dirty', dirty);
        if (note) note.textContent = dirty ? 'Unsaved changes' : 'No unsaved changes';
        return dirty;
      };
      // other scripts (folder pickers, condition editor …) fill fields right after loading – take that as the start
      setTimeout(() => { initial = snap(); check(); }, 1500);
      ['input', 'change', 'click'].forEach((t) => form.addEventListener(t, () => setTimeout(check, 0)));
      form.addEventListener('submit', () => { submitting = true; });
      window.addEventListener('beforeunload', (ev) => {
        if (!submitting && !form.querySelector('fieldset[disabled]') && check()) { ev.preventDefault(); ev.returnValue = ''; }
      });
      check();
    });
  }

  /* a required field inside a closed <details> or a hidden tab: open it, so the browser can show the message */
  document.addEventListener('invalid', (ev) => {
    const d = ev.target.closest && ev.target.closest('details');
    if (d && !d.open) d.open = true;
    const panel = ev.target.closest && ev.target.closest('[data-tab]');
    if (panel && !panel.classList.contains('tab-on') && window.MR_showTab) window.MR_showTab(panel.dataset.tab.split(' ')[0]);
  }, true);

  /* tabs: <nav class="tabs"> with links href="#key", panels anywhere with data-tab="key" (several keys: space-separated) */
  function tabs() {
    const root = document.querySelector('[data-tabs]');
    if (!root) return;
    const links = [...root.querySelectorAll('.tabs a[href^="#"]')];
    const keys = links.map((a) => a.getAttribute('href').slice(1));
    const store = 'mr-tab-' + location.pathname;
    const show = (key, scrollTo) => {
      if (!keys.includes(key)) key = keys[0];
      root.querySelectorAll('[data-tab]').forEach((el) => el.classList.toggle('tab-on', el.dataset.tab.split(' ').includes(key)));
      links.forEach((a) => a.classList.toggle('current', a.getAttribute('href') === '#' + key));
      try { sessionStorage.setItem(store, key); } catch (e) { /* private mode */ }
      if (scrollTo) setTimeout(() => scrollTo.scrollIntoView({ block: 'start' }), 0);
    };
    window.MR_showTab = (key) => show(key);
    const fromHash = () => {
      const h = decodeURIComponent(location.hash.slice(1));
      if (keys.includes(h)) { show(h); return true; }
      const el = h && document.getElementById(h);
      const panel = el && el.closest('[data-tab]');
      if (panel) { show(panel.dataset.tab.split(' ')[0], el); return true; }
      return false;
    };
    links.forEach((a) => a.addEventListener('click', (ev) => {
      ev.preventDefault();
      const key = a.getAttribute('href').slice(1);
      show(key);
      history.replaceState(null, '', '#' + key);
    }));
    window.addEventListener('hashchange', fromHash);
    root.classList.add('has-tabs');
    if (!fromHash()) {
      let saved = null;
      try { saved = sessionStorage.getItem(store); } catch (e) { /* private mode */ }
      show(saved || keys[0]);
    }
  }

  /* rule form: one readable summary of what the rule does, updated while typing */
  function ruleSummary() {
    const box = document.getElementById('summary');
    const form = document.getElementById('ruleform');
    if (!box || !form) return;
    const val = (n) => (form.querySelector(`[name="${n}"]`) || {}).value || '';
    const lines = (n) => val(n).split(/\r?\n|;/).map((s) => s.trim()).filter(Boolean);
    const optText = (n) => { const s = form.querySelector(`select[name="${n}"]`); return s && s.selectedIndex >= 0 ? s.options[s.selectedIndex].text : ''; };
    const checked = (n) => [...form.querySelectorAll(`input[name="${n}"]:checked`)].map((i) => i.value);
    const b = (s) => `<b>${esc(s)}</b>`;
    const list = (arr, word) => arr.map(b).join(` ${word} `);
    const render = () => {
      const out = [];
      if (!form.querySelector('input[name=active]').checked) out.push('<div class="sum-line sum-off">The rule is switched off – it is not applied.</div>');
      // condition
      let cond = [];
      if ((checked('mode')[0] || 'simple') === 'detailed') {
        const f = (document.getElementById('cond-formula') || {}).textContent || '–';
        cond.push(`the detailed condition ${b(f)} matches`);
      } else {
        const snd = lines('senders');
        cond.push(snd.length && !(snd.length === 1 && snd[0] === '*') ? `the sender is ${list(snd, 'or')}` : 'a mail from <b>any sender</b>');
        const kw = lines('keywords');
        if (kw.length) {
          const where = { subject: 'the subject', body: 'the body' }[val('search_in')] || 'subject or body';
          cond.push(`${where} contains ${list(kw, val('keyword_logic') === 'ALL' ? 'and' : 'or')}`);
        }
        if (val('attachment') && val('attachment') !== 'any') cond.push(esc(optText('attachment')));
        if (val('attachment_names')) cond.push(`an attachment is named ${list(lines('attachment_names'), 'or')}`);
      }
      const days = checked('days');
      if (days.length && days.length < 7) cond.push('it arrives on ' + days.map((d) => b(d[0].toUpperCase() + d.slice(1))).join(', '));
      if (val('time_from') || val('time_to')) cond.push(`it arrives between ${b(val('time_from') || '00:00')} and ${b(val('time_to') || '24:00')}`);
      if (val('inbox_tab') && val('inbox_tab') !== 'any') cond.push(`it is in ${b(optText('inbox_tab'))}`);
      if (form.querySelector('input[name=newsletter_only]').checked) cond.push('it is a <b>newsletter</b>');
      out.push(`<div class="sum-line"><span class="sum-key">If</span> ${cond.join(' <span class="muted">and</span> ')}</div>`);
      // actions
      const acts = checked('actions');
      const shown = acts.filter((a) => a !== 'delete' && a !== 'move').map((a) => {
        if (['forward', 'send_mail'].includes(a) && val(a + '_recipients')) return `${b(a)} to ${esc(val(a + '_recipients'))}`;
        if (a === 'teams' && val('teams_webhook')) return `${b('teams')} → ${esc(val('teams_webhook'))}`;
        if (a === 'webhook' && val('webhook_url')) return `${b('webhook')} → ${esc(val('webhook_url'))}`;
        if (a === 'messagerouter' && val('messagerouter_recipients')) return `${b('pop-up')} to ${esc(val('messagerouter_recipients'))}`
          + ` <span class="muted">(${esc(val('messagerouter_severity') || 'LOW').toLowerCase()})</span>`;
        if (a === 'executor' && val('executor')) return `${b('executor')} → ${esc(val('executor'))}: ${esc(val('executor_command'))}`
          + (form.querySelector('input[name=executor_ignore_errors]').checked ? ' <span class="muted">(errors ignored)</span>' : '');
        return b(a);
      });
      if (shown.length) out.push(`<div class="sum-line"><span class="sum-key">Then</span> ${shown.join(', ')}</div>`);
      const lims = acts.filter((a) => form.querySelector(`input[name=limit_${a}_on]`)?.checked).map((a) =>
        `${b(a)} max. ${esc(val(`limit_${a}_max`))} per ${esc(val(`limit_${a}_minutes`))} min`);
      if (lims.length) out.push(`<div class="sum-line small"><span class="sum-key">Limit</span> ${lims.join(', ')}</div>`);
      // where the mail ends up
      let fin;
      if (acts.includes('delete')) fin = `<b>delete</b> the mail (${esc(optText('delete_mode'))})`;
      else {
        const t = val('target_folder');
        fin = t ? `move to ${b(t)}` : '<span class="err-text">choose a target folder</span>';
        const extra = [];
        if (form.querySelector('input[name=mark_read]').checked) extra.push('mark as read');
        if (val('categories')) extra.push('category ' + list(lines('categories'), '+'));
        if (val('flag')) extra.push(esc(optText('flag')) + (val('flag') === 'due' ? ` (+${esc(val('flag_days') || '0')} d)` : ''));
        if (val('importance')) extra.push('importance ' + esc(val('importance')));
        if (extra.length) fin += ', ' + extra.join(', ');
      }
      out.push(`<div class="sum-line"><span class="sum-key">Finally</span> ${fin}</div>`);
      out.push(`<div class="sum-line small muted"><span class="sum-key">On error</span> move to ${esc(val('error_folder') || 'the default error folder')}</div>`);
      const wOn = form.querySelector('input[name=watch_enabled]');
      if (wOn && wOn.checked) {
        const wa = checked('watch_actions');
        const rep = Number(val('watch_repeat_hours')) > 0 ? `, again every ${b(val('watch_repeat_hours') + ' h')}` : '';
        const wd = checked('watch_days');
        const win = (wd.length && wd.length < 7 ? ' on ' + wd.map((d) => b(d[0].toUpperCase() + d.slice(1))).join(', ') : '')
          + (val('watch_time_from') || val('watch_time_to') ? ` between ${b(val('watch_time_from') || '00:00')} and ${b(val('watch_time_to') || '24:00')}` : '');
        let labelled = 0;
        if ((checked('mode')[0] || 'simple') === 'detailed') {
          try {
            const walk = (x) => (x.type === 'group' ? x.items.reduce((s, i) => s + walk(i), 0) : (String(x.label || '').trim() ? 1 : 0));
            labelled = walk(JSON.parse(val('condition') || 'null') || { type: 'group', items: [] });
          } catch (e) { labelled = 0; }
        }
        const per = labelled ? ` <span class="muted">(each label of the sub-rules on its own)</span>` : '';
        out.push(`<div class="sum-line"><span class="sum-key">Watch</span> no mail for ${b((val('watch_hours') || '?') + ' h')}${per}: `
          + (wa.length ? wa.map(b).join(', ') : '<span class="err-text">choose an alert action</span>')
          + rep + (win ? ` <span class="muted">(only${win})</span>` : '')
          + (form.querySelector('input[name=watch_back]').checked ? ' · “back again” when mail arrives' : '') + '</div>');
      }
      box.querySelector('.sum-body').innerHTML = out.join('');
    };
    ['input', 'change', 'click'].forEach((t) => form.addEventListener(t, () => setTimeout(render, 0)));
    const f = document.getElementById('cond-formula');
    if (f) new MutationObserver(render).observe(f, { childList: true, characterData: true, subtree: true });
    setTimeout(render, 0);
    setTimeout(render, 1500);   // after the folder pickers have loaded
  }

  // form layout: runs on every page – each function returns early if the page has none of its elements
  formNav();
  hintToggles();
  ruleSteps();
  stickySave();
  tabs();
  ruleSummary();

  /* ---- page chrome: theme, row menus, quick search, dialogs, toasts, side menu ---------------------------------- */
  /* light / dark / automatic: the topbar button cycles and stores the choice with the user */
  function themeToggle() {
    const form = document.getElementById('theme-form');
    if (!form) return;
    const order = ['auto', 'light', 'dark'];
    form.addEventListener('submit', () => {
      const cur = document.documentElement.dataset.theme || 'auto';
      const next = order[(order.indexOf(cur) + 1) % order.length];
      form.querySelector('input[name=theme]').value = next;
      document.documentElement.dataset.theme = next;
    });
  }
  themeToggle();

  /* 3.31: list rows – rows with a state get a dot. 4.8: the buttons of a row (except the main one: .primary /
     data-keep) become small icon buttons instead of a ⋯ menu; the label moves into the tooltip. Opt-in per table with
     data-rowmenu; the forms stay as they are, so confirmations keep working. Same paths as _icons.html. */
  const ROW_ICONS = {
    edit: 'M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4',
    trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
    pause: 'M9 5v14M15 5v14',
    power: 'M12 3v9M6.3 6.3a8 8 0 1 0 11.4 0',
    play: 'M7 4l13 8-13 8z',
    eye: 'M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z',
    copy: 'M9 9h11v11H9zM5 15H4V4h11v1',
    send: 'M22 2L11 13M22 2l-7 20-4-9-9-4z',
    refresh: 'M20 11a8 8 0 0 0-14.9-3M4 4v4h4M4 13a8 8 0 0 0 14.9 3M20 20v-4h-4',
    check: 'M5 12l5 5L20 7',
    test: 'M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3',
    external: 'M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5',
  };
  const ROW_ICON_RULES = [            // first match on the button text (or its title, for symbol-only buttons)
    [/^done\b/, 'check'], [/^send/, 'send'], [/process again|reprocess/, 'refresh'], [/^link test/, 'test'],
    [/^test\b/, 'test'], [/duplicate|copy/, 'copy'], [/preview|count only/, 'eye'], [/^open\b/, 'external'],
    [/^(disable|deactivate)/, 'pause'], [/^(enable|activate)/, 'power'], [/run/, 'play'], [/^edit/, 'edit'],
    [/delete|remove/, 'trash'],
  ];
  const svgIcon = (path, size = 16) => `<svg class="ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>`;
  function rowMenus() {
    document.querySelectorAll('table[data-rowmenu]').forEach((table) => {
      table.querySelectorAll('tbody > tr').forEach((tr) => {
        if (tr.dataset.state && tr.cells.length > 1 && !tr.querySelector('.state-dot')) {
          const dot = document.createElement('span');
          const cls = tr.dataset.error ? 'err' : (tr.dataset.state === 'active' ? 'ok' : 'off');
          dot.className = `state-dot ${cls}`;
          dot.title = { err: 'has problems', ok: 'active', off: 'disabled' }[cls];
          tr.cells[0].prepend(dot);
        }
        const cell = tr.querySelector(':scope > td.right.fit');
        if (!cell || cell.querySelector('details.menu-more')) return;
        const holder = cell.children.length === 1 && cell.firstElementChild.matches('div, span') ? cell.firstElementChild : cell;
        const items = [...holder.children].filter((el) => el.matches('form, a, button'));
        const ctl = (el) => (el.matches('form') ? el.querySelector('button, [type=submit]') : el);
        const keep = items.filter((el) => { const c = ctl(el); return c && (c.classList.contains('primary') || el.hasAttribute('data-keep') || c.hasAttribute('data-keep')); });
        const move = items.filter((el) => !keep.includes(el) && ctl(el));
        if (!move.length) return;
        cell.classList.add('row-actions');
        const name = ((tr.querySelector('td a strong, td strong') || {}).textContent || '').trim();
        const box = document.createElement('span');          // icons in one row, two per row when space is short
        box.className = 'row-icons';
        move.forEach((el) => {
          const c = ctl(el);
          const text = c.textContent.replace(/\s+/g, ' ').trim().replace(/^[^A-Za-zÄÖÜäöü]+/, '').replace(/[\s…↗]+$/, '');
          const label = /[A-Za-zÄÖÜäöü]{2}/.test(text) ? text : (c.title || '');
          const key = label.toLowerCase();
          const hit = ROW_ICON_RULES.find(([re]) => re.test(key));
          if (!hit) return;                                   // unknown action: stays a text button
          const tip = c.title && c.title.toLowerCase() !== key && !c.title.toLowerCase().startsWith(key)
            ? (label === c.title ? label : `${label} – ${c.title}`) : label;
          c.classList.remove('btn', 'ghost');
          c.classList.add('icon-btn', 'small', 'row-ico');
          c.innerHTML = svgIcon(ROW_ICONS[hit[1]]);
          c.title = tip;
          c.setAttribute('aria-label', name ? `${label} – ${name}` : label);
          box.appendChild(el);
        });
        if (box.children.length) holder.appendChild(box);
      });
    });
  }

  /* 3.31.1: quick search in a table on the page (inbox check) – hides rows that don't contain all words;
     the state chips above it filter by "tab state" (a second click shows all again) */
  function tableSearch() {
    document.querySelectorAll('input[data-table-search]').forEach((input) => {
      const table = document.querySelector(input.dataset.tableSearch);
      if (!table) return;
      const rows = [...table.querySelectorAll('tbody > tr[data-filter-key]')];
      const empty = table.querySelector('tr.filter-empty');
      const count = document.getElementById('inbox-count');
      const chips = [...document.querySelectorAll('[data-table-filter]')];
      let key = '';
      const apply = () => {
        const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
        let shown = 0;
        rows.forEach((tr) => {
          const text = tr.textContent.toLowerCase();
          const ok = words.every((w) => text.includes(w)) && (!key || tr.dataset.filterKey === key);
          tr.classList.toggle('hidden', !ok);
          if (ok) shown += 1;
        });
        if (empty) empty.classList.toggle('hidden', shown > 0 || !rows.length);
        if (count) count.textContent = shown === rows.length ? `${rows.length} mails` : `${shown} of ${rows.length} mails shown`;
        chips.forEach((c) => c.classList.toggle('on', c.dataset.tableFilter === key));
      };
      input.addEventListener('input', apply);
      input.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') ev.preventDefault(); });
      chips.forEach((c) => c.addEventListener('click', () => { key = key === c.dataset.tableFilter ? '' : c.dataset.tableFilter; apply(); }));
    });
  }

  /* 3.31: every dialog gets a ✕ in the corner and closes on a click beside it */
  function dialogs() {
    document.querySelectorAll('dialog').forEach((d) => {
      if (!d.querySelector('.dlg-x')) {
        const x = document.createElement('button');
        x.type = 'button';
        x.className = 'icon-btn small dlg-x';
        x.setAttribute('aria-label', 'Close');
        x.textContent = '✕';
        x.addEventListener('click', () => d.close());
        d.prepend(x);
      }
      d.addEventListener('mousedown', (ev) => {
        if (ev.target !== d) return;
        const r = d.getBoundingClientRect();
        const inside = ev.clientX >= r.left && ev.clientX <= r.right && ev.clientY >= r.top && ev.clientY <= r.bottom;
        if (!inside) d.close();
      });
    });
  }

  /* 3.31: short confirmations ("Rule saved.") as a note at the bottom right that fades away; warnings stay on the page */
  function toasts() {
    const msgs = [...document.querySelectorAll('.flash.ok[data-flash]')];
    if (!msgs.length) return;
    const box = document.createElement('div');
    box.className = 'toasts';
    box.setAttribute('role', 'status');
    document.body.appendChild(box);
    msgs.forEach((m, i) => {
      const x = document.createElement('button');
      x.type = 'button'; x.setAttribute('aria-label', 'Close'); x.textContent = '×';
      const gone = () => { m.classList.add('out'); setTimeout(() => m.remove(), 300); };
      x.addEventListener('click', gone);
      m.appendChild(x);
      box.appendChild(m);
      let t = setTimeout(gone, 6000 + i * 800);
      m.addEventListener('mouseenter', () => clearTimeout(t));
      m.addEventListener('mouseleave', () => { t = setTimeout(gone, 2500); });
    });
  }

  /* 3.29: side menu – ☰ opens it on small screens (backdrop or Escape closes it); "⋯" and user menus
     (<details class="menu-more">) close on a click outside, on Escape and when another one opens */
  function navMenus() {
    const toggle = document.getElementById('nav-toggle');
    const setNav = (open) => {
      document.body.classList.toggle('nav-open', open);
      if (toggle) toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    };
    if (toggle) toggle.addEventListener('click', () => setNav(!document.body.classList.contains('nav-open')));
    const backdrop = document.getElementById('sidebar-backdrop');
    if (backdrop) backdrop.addEventListener('click', () => setNav(false));
    const menus = () => [...document.querySelectorAll('details.menu-more[open]')];
    document.addEventListener('click', (ev) => {
      menus().forEach((d) => { if (!d.contains(ev.target)) d.open = false; });
    });
    const place = (d) => {                       // a menu inside a scrolling table: fixed, so the table does not cut it
      const flex = d.querySelector(':scope > .menu-pop:not(.fixed)');
      if (flex) {                                // 3.31.4: open to the left when there is no room on the right (and vice versa)
        if (!flex.dataset.side) flex.dataset.side = flex.classList.contains('right') ? 'right' : 'left';
        flex.classList.toggle('right', flex.dataset.side === 'right');
        const r = flex.getBoundingClientRect();
        if (flex.dataset.side === 'left' && r.right > window.innerWidth - 8) flex.classList.add('right');
        if (flex.dataset.side === 'right' && r.left < 8) flex.classList.remove('right');
        return;
      }
      const pop = d.querySelector(':scope > .menu-pop.fixed');
      if (!pop) return;
      const r = d.querySelector('summary').getBoundingClientRect();
      pop.style.position = 'fixed';
      pop.style.left = 'auto';
      pop.style.right = `${Math.max(8, window.innerWidth - r.right)}px`;
      const below = r.bottom + 6 + pop.offsetHeight <= window.innerHeight;
      pop.style.top = below ? `${r.bottom + 6}px` : `${Math.max(8, r.top - 6 - pop.offsetHeight)}px`;
    };
    document.addEventListener('toggle', (ev) => {
      const d = ev.target;
      if (d.matches && d.matches('details.menu-more') && d.open) {
        menus().forEach((o) => { if (o !== d) o.open = false; });
        place(d);
      }
    }, true);
    window.addEventListener('scroll', () => menus().forEach((d) => { if (d.querySelector(':scope > .menu-pop.fixed')) d.open = false; }), { passive: true });
    document.addEventListener('keydown', (ev) => {
      if (ev.key !== 'Escape') return;
      menus().forEach((d) => { d.open = false; d.querySelector('summary').focus(); });
      setNav(false);
    });
    /* a menu entry that opens a dialog: close the menu first */
    document.querySelectorAll('.menu-pop button[onclick]').forEach((b) => b.addEventListener('click', () => {
      const d = b.closest('details'); if (d) d.open = false;
    }));
  }
  /* ---- executors ------------------------------------------------------------------------------------------------ */
  /* Executors: connection test – result as HTML (version, allowed commands) */
  function execResult(r) {
    if (!r.ok) return `<span class="pill err">failed</span> ${esc(r.message || 'unknown error')}`;
    const cmds = (r.commands || []).map((c) => `<code>${esc(c)}</code>`).join(' ') || '<em>none – allow commands for this client on the executor</em>';
    return `<span class="pill ok">reachable</span> executor ${esc(r.version || '?')}`
      + (r.pinned ? ' · certificate fingerprint OK' : ' · <span class="pill warn">certificate not pinned</span>')
      + ` · signature and clock OK<div class="exec-cmds mt">Commands this MailRouter may run: ${cmds}`
      + (r.inline ? ' · own command lines (inline) allowed' : '') + '</div>';
  }

  /* executors list: "Test" per executor (data-exec-test=<name>), result in the row data-exec-result=<name> */
  function executorsPage() {
    document.querySelectorAll('[data-exec-test]').forEach((btn) => btn.addEventListener('click', async () => {
      const row = document.querySelector(`[data-exec-result="${CSS.escape(btn.dataset.execTest)}"]`);
      row.classList.remove('hidden');
      row.firstElementChild.textContent = 'testing …';
      btn.disabled = true;
      try { row.firstElementChild.innerHTML = execResult(await post(btn.dataset.url, { name: btn.dataset.execTest })); }
      catch (e) { row.firstElementChild.textContent = 'Test failed: ' + e; }
      finally { btn.disabled = false; }
    }));
  }

  /* executor form: paste the block from "add-client", read the certificate fingerprint (warns if it changed),
     test the connection with the unsaved values, run a test command with a dummy mail (after confirm()) */
  function executorForm() {
    const form = document.getElementById('executorform');
    if (!form) return;
    const f = (n) => form.elements[n];
    const pbtn = document.getElementById('exec-paste-btn');
    if (pbtn) pbtn.addEventListener('click', () => {
      /* the block printed by "python -m executor add-client": executors: / <name>: / url: … */
      const out = document.getElementById('exec-paste-result');
      const text = document.getElementById('exec-paste').value;
      const val = (k) => { const m = text.match(new RegExp('^\\s*' + k + '\\s*:\\s*(.+?)\\s*$', 'mi')); return m ? m[1].replace(/^["']|["']$/g, '') : ''; };
      const name = (text.match(/^\s*executors\s*:\s*\n\s+([A-Za-z0-9._-]+)\s*:/mi) || [])[1] || '';
      const found = { name, url: val('url'), client_id: val('client_id'), secret: val('secret'), fingerprint: val('fingerprint') };
      let n = 0;
      for (const [k, v] of Object.entries(found)) {
        if (v && !v.startsWith('${')) { f(k).value = v; n += 1; }
      }
      const envSecret = val('secret').startsWith('${');
      out.innerHTML = n ? `<span class="pill ok">${n} field(s) filled in</span>` + (envSecret ? ' – the secret is a ${…} reference: enter the value itself' : '')
        : '<span class="pill err">nothing found</span> – paste the block starting with “executors:”';
    });
    const fpBtn = document.getElementById('exec-fp-btn');
    fpBtn.addEventListener('click', async () => {
      const out = document.getElementById('exec-fp-result');
      out.textContent = 'reading …';
      fpBtn.disabled = true;
      try {
        const r = await post(fpBtn.dataset.url, { url: f('url').value });
        if (!r.ok) { out.innerHTML = `<span class="pill err">failed</span> ${esc(r.message)}`; return; }
        const old = f('fingerprint').value.replace(/[\s:]/g, '').toUpperCase();
        const now = r.fingerprint.replace(/:/g, '');
        if (old && old !== now) {
          out.innerHTML = `<span class="pill err">different!</span> The server now presents <code>${esc(r.fingerprint)}</code> – `
            + 'only take it over if the certificate was renewed on purpose (compare on the executor).';
          if (!window.confirm('The server presents a DIFFERENT certificate than the one entered. Take over the new fingerprint?')) return;
        } else {
          out.innerHTML = old ? '<span class="pill ok">same as entered</span>'
            : '<span class="pill warn">read</span> compare it with <code>python -m executor fingerprint</code> on that machine';
        }
        f('fingerprint').value = r.fingerprint;
      } catch (e) { out.textContent = 'Failed: ' + e; } finally { fpBtn.disabled = false; }
    });
    const tBtn = document.getElementById('exec-test-btn');
    tBtn.addEventListener('click', async () => {
      const out = document.getElementById('exec-test-result');
      out.textContent = 'testing …';
      tBtn.disabled = true;
      const data = {};
      ['orig', 'name', 'url', 'client_id', 'secret', 'fingerprint', 'timeout'].forEach((k) => { data[k] = f(k).value; });
      try {
        const r = await post(tBtn.dataset.url, data);
        out.innerHTML = execResult(r);
        const dl = document.getElementById('exec-test-commands');
        if (dl && r.ok) dl.innerHTML = (r.commands || []).map((c) => `<option value="${esc(c)}">`).join('');
      } catch (e) { out.textContent = 'Test failed: ' + e; } finally { tBtn.disabled = false; }
    });
    const rBtn = document.getElementById('exec-run-btn');
    if (rBtn) rBtn.addEventListener('click', async () => {
      const out = document.getElementById('exec-run-result');
      const cmd = f('test_command').value.trim();
      if (!cmd) { out.innerHTML = '<span class="pill err">missing</span> Enter a command.'; f('test_command').focus(); return; }
      if (!window.confirm(`Really run the command “${cmd}” on the executor now (with a dummy mail)?`)) return;
      const data = {};
      ['orig', 'name', 'url', 'client_id', 'secret', 'fingerprint', 'timeout'].forEach((k) => { data[k] = f(k).value; });
      ['command', 'params', 'subject', 'sender', 'body', 'link', 'message'].forEach((k) => { data[k] = f('test_' + k).value; });
      if (f('test_send_eml').checked) data.send_eml = 'on';
      out.textContent = `running “${cmd}” … (waits up to the timeout)`;
      rBtn.disabled = true;
      try { out.innerHTML = runResult(await post(rBtn.dataset.url, data)); }
      catch (e) { out.textContent = 'Test failed: ' + e; } finally { rBtn.disabled = false; }
    });
  }

  /* result of a test command as HTML: state, exit code, parameters, stdout / stderr (all values escaped) */
  function runResult(r) {
    if (!r.done) return `<span class="pill err">failed</span> ${esc(r.message || 'unknown error')}`;
    const secs = r.seconds != null ? ` · ${Number(r.seconds).toFixed(1)} s` : '';
    let head;
    if (r.status === 'started') head = '<span class="pill ok">started</span> runs in the background (wait: false)';
    else if (r.ok) head = '<span class="pill ok">OK</span> finished, exit code 0';
    else if (r.status === 'timeout') head = '<span class="pill err">timeout</span> the command did not finish in time';
    else head = `<span class="pill err">failed</span> ${esc(r.status || '?')}, exit code ${esc(String(r.exit_code ?? '?'))}`;
    const params = Object.entries(r.params || {}).map(([k, v]) => `<code>${esc(k)}=${esc(v)}</code>`).join(' ');
    const block = (title, text) => text ? `<div class="mt"><strong>${title}</strong><pre class="exec-out">${esc(text)}</pre></div>` : '';
    return head + secs + (r.job_id ? ` · job <code>${esc(r.job_id)}</code>` : '')
      + (params ? `<div class="mt">Parameters: ${params}</div>` : '')
      + (r.link ? `<div class="mt">Link: <code>${esc(r.link)}</code>${r.message ? ` · Message: <code>${esc(r.message)}</code>` : ''}</div>` : '')
      + block('Output (stdout)', r.stdout) + block('Errors (stderr)', r.stderr)
      + (!r.stdout && !r.stderr && r.status !== 'started' ? '<div class="mt muted">No output.</div>' : '');
  }

  // page chrome and small helpers: also run on every page
  rowMenus();
  navMenus();
  dialogs();
  toasts();
  wordingForm();
  ruleNumber();

  /* ---- dashboard ------------------------------------------------------------------------------------------------ */
  /* dashboard: "rules without hits" for 30 / 60 / 90 days */
  function dashIdle() {
    const btns = document.querySelectorAll('[data-idle]');
    const rows = document.querySelectorAll('#idle-table tr[data-days]');
    const empty = document.getElementById('idle-empty');
    if (!btns.length) return;
    const apply = (days) => {
      let shown = 0;
      rows.forEach(r => { const on = Number(r.dataset.days) >= days; r.hidden = !on; if (on) shown++; });
      btns.forEach(b => { const cur = Number(b.dataset.idle) === days; b.classList.toggle('primary', cur); b.classList.toggle('ghost', !cur); });
      if (empty) empty.hidden = shown > 0;
    };
    btns.forEach(b => b.addEventListener('click', () => apply(Number(b.dataset.idle))));
    apply(Number(btns[0].dataset.idle));
  }
  dashIdle();

  // the page-specific entry points, called by the templates as MR.<name>(…)
  return { senderDetails, pollStatus, ruleForm, folderPickers, dedupForm, loadFolders, ruleTest, logViewer, settingsPage,
           ruleFilter, regexTest, regexFile, mailText, reminderForm, templateForm, visibilityUsers, conditionEditor, executorsPage, executorForm, tableSearch };
})();

// ------------------------------------------------------------------------------------- global listeners
/* clickable placeholders: insert "{name}" etc. at the cursor position of the field they belong to */
document.addEventListener('mousedown', (ev) => {
  if (ev.target.closest && ev.target.closest('.ph-chip')) ev.preventDefault();   // keep the cursor in the field
});
document.addEventListener('click', (ev) => {
  const chip = ev.target.closest && ev.target.closest('.ph-chip');
  if (!chip || chip.disabled) return;
  const bar = chip.closest('.ph-chips');                  // a chip outside a chip bar has no field to fill
  if (!bar || !bar.dataset.field) return;
  const scope = chip.closest('form') || document;
  const field = scope.querySelector(`[name="${bar.dataset.field}"]`);
  if (!field || field.disabled || field.readOnly) return;
  const start = field.selectionStart ?? field.value.length;
  const end = field.selectionEnd ?? start;
  field.focus();
  mrInsertOrWrap(field, chip, start, end);
});

/* forms with data-confirm="…" ask before submitting (text is HTML-escaped by the template, so quotes are safe) */
document.addEventListener('submit', (ev) => {
  const msg = ev.target.dataset && ev.target.dataset.confirm;
  if (msg && !window.confirm(msg)) ev.preventDefault();
});
/* buttons with data-confirm-click="…" ask before they submit (e.g. "Reset to built-in …", "Save and update …") */
document.addEventListener('click', (ev) => {
  const b = ev.target.closest && ev.target.closest('[data-confirm-click]');
  if (b && !window.confirm(b.dataset.confirmClick)) { ev.preventDefault(); ev.stopImmediatePropagation(); }
}, true);
