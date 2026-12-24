/* VidyaAI Frontend Application (Student & Teacher Modes, Multilingual, PWA) */
(() => {
  'use strict';

  const state = {
    mode: localStorage.getItem('vidya_mode') || 'student',
    lang: localStorage.getItem('vidya_lang') || 'en',
    theme: localStorage.getItem('vidya_theme') || 'light',
    view: 'chat',
    studioDocType: 'teaching_notes',
    libraryFilter: '',
    config: null,
    sources: [],
    chatHistory: [],
    currentQuiz: null,
    quizAnswers: {},
    quizSubmitted: false,
    quizTimerId: null,
    quizTimeLeft: 0,
    teacherPin: sessionStorage.getItem('vidya_pin') || '',
    deferredInstallPrompt: null,
    pickers: {
      quizSources: new Set(),
      studioSources: new Set(),
      diarySyllabus: new Set(),
      diaryTimetable: new Set(),
      diaryHolidays: new Set(),
    },
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));
  const t = (key) => (window.VIDYA_I18N[state.lang] && window.VIDYA_I18N[state.lang][key]) || window.VIDYA_I18N.en[key] || key;

  /* ---------- Utilities ---------- */
  function escHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function showToast(message, kind = '', durationMs = 3600) {
    const container = $('#toast-container');
    const el = document.createElement('div');
    el.className = `toast ${kind}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity 0.25s ease';
      setTimeout(() => el.remove(), 260);
    }, durationMs);
  }

  function formatBytes(bytes) {
    if (!bytes) return '—';
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  function downloadFile(filename, content, mime = 'text/markdown;charset=utf-8') {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  async function downloadWordDocx(title, markdown) {
    try {
      const resp = await fetch('/api/export/docx', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: title || 'VidyaAI Document', markdown: markdown || '' }),
      });
      if (!resp.ok) throw new Error(`Word export failed (${resp.status})`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${slugify(title)}.docx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showToast('Downloaded Word (.docx)!', 'success');
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  async function downloadExcelXlsx(title, markdown, docType = '') {
    try {
      const resp = await fetch('/api/export/xlsx', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title: title || 'VidyaAI Document',
          markdown: markdown || '',
          doc_type: docType || '',
        }),
      });
      if (!resp.ok) throw new Error(`Excel export failed (${resp.status})`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${slugify(title)}.xlsx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showToast('Downloaded Excel (.xlsx)!', 'success');
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  /* ---------- LaTeX Math → Printable HTML & Unicode ---------- */
  const LATEX_SYMBOLS = {
    times: '×', div: '÷', cdot: '·', pm: '±', mp: '∓',
    rightarrow: '→', to: '→', longrightarrow: '⟶',
    leftarrow: '←', longleftarrow: '⟵', leftrightarrow: '↔',
    Rightarrow: '⇒', Leftarrow: '⇐', Leftrightarrow: '⇔',
    implies: '⇒', iff: '⇔',
    leq: '≤', le: '≤', geq: '≥', ge: '≥', neq: '≠', ne: '≠',
    approx: '≈', equiv: '≡', sim: '∼', propto: '∝', infty: '∞',
    degree: '°', circ: '°', sum: '∑', prod: '∏', int: '∫',
    partial: '∂', nabla: '∇', forall: '∀', exists: '∃',
    in: '∈', notin: '∉', subset: '⊂', subseteq: '⊆', supset: '⊃', supseteq: '⊇',
    cup: '∪', cap: '∩', emptyset: '∅',
    land: '∧', wedge: '∧', lor: '∨', vee: '∨', neg: '¬', lnot: '¬',
    oplus: '⊕', otimes: '⊗', therefore: '∴', because: '∵',
    ldots: '…', cdots: '⋯', dots: '…', angle: '∠', perp: '⊥', parallel: '∥',
    alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', epsilon: 'ε', varepsilon: 'ε',
    theta: 'θ', lambda: 'λ', mu: 'μ', pi: 'π', rho: 'ρ', sigma: 'σ', tau: 'τ',
    phi: 'φ', omega: 'ω', Gamma: 'Γ', Delta: 'Δ', Theta: 'Θ', Lambda: 'Λ',
    Sigma: 'Σ', Phi: 'Φ', Omega: 'Ω', quad: '  ', qquad: '    ',
  };
  const SUB_MAP = { '0':'₀','1':'₁','2':'₂','3':'₃','4':'₄','5':'₅','6':'₆','7':'₇','8':'₈','9':'₉','+':'₊','-':'₋','=':'₌','(':'₍',')':'₎','a':'ₐ','e':'ₑ','i':'ᵢ','n':'ₙ','x':'ₓ' };
  const SUP_MAP = { '0':'⁰','1':'¹','2':'²','3':'³','4':'⁴','5':'⁵','6':'⁶','7':'⁷','8':'⁸','9':'⁹','+':'⁺','-':'⁻','=':'⁼','(':'⁽',')':'⁾','n':'ⁿ','i':'ⁱ' };

  function readBraced(str, pos) {
    if (str[pos] !== '{') return ['', pos];
    let depth = 0, i = pos;
    while (i < str.length) {
      if (str[i] === '{') depth++;
      else if (str[i] === '}') {
        depth--;
        if (depth === 0) return [str.slice(pos + 1, i), i + 1];
      }
      i++;
    }
    return [str.slice(pos + 1), str.length];
  }

  function replaceLatexCommands(expr) {
    let out = '';
    let i = 0;
    while (i < expr.length) {
      if (expr[i] === '\\') {
        const next = expr[i + 1];
        if (next === ' ' || next === ';' || next === ':') { out += ' '; i += 2; continue; }
        if (next === ',' || next === '!') { i += 2; continue; }
        if (next && '{}%$_#&'.includes(next)) { out += next; i += 2; continue; }
        const m = expr.slice(i).match(/^\\([a-zA-Z]+)/);
        if (m) {
          const cmd = m[1];
          let j = i + m[0].length;
          if (['text', 'mathrm', 'mathbf', 'mathit', 'textbf', 'textit', 'operatorname'].includes(cmd) && expr[j] === '{') {
            const [inner, endPos] = readBraced(expr, j);
            out += replaceLatexCommands(inner);
            i = endPos; continue;
          }
          if (cmd === 'frac' && expr[j] === '{') {
            const [num, afterNum] = readBraced(expr, j);
            let k = afterNum;
            while (expr[k] === ' ') k++;
            const [den, afterDen] = expr[k] === '{' ? readBraced(expr, k) : ['', k];
            out += `(${replaceLatexCommands(num)} / ${replaceLatexCommands(den)})`;
            i = afterDen; continue;
          }
          if (cmd === 'sqrt' && expr[j] === '{') {
            const [inner, endPos] = readBraced(expr, j);
            out += `√(${replaceLatexCommands(inner)})`;
            i = endPos; continue;
          }
          if (cmd === 'left' || cmd === 'right') { i = j; continue; }
          if (Object.prototype.hasOwnProperty.call(LATEX_SYMBOLS, cmd)) {
            out += LATEX_SYMBOLS[cmd];
            i = j; continue;
          }
          out += cmd; i = j; continue;
        }
        i++; continue;
      }
      out += expr[i++];
    }
    return out;
  }

  function latexExprToHtml(expr, isBlock = false) {
    const clean = replaceLatexCommands(expr);
    let html = '';
    let i = 0;
    while (i < clean.length) {
      const ch = clean[i];
      if ((ch === '_' || ch === '^') && i + 1 < clean.length) {
        const tag = ch === '_' ? 'sub' : 'sup';
        let inner = '', nextIdx = i + 1;
        if (clean[nextIdx] === '{') {
          [inner, nextIdx] = readBraced(clean, nextIdx);
        } else {
          inner = clean[nextIdx++];
        }
        html += `<${tag}>${escHtml(inner.trim())}</${tag}>`;
        i = nextIdx; continue;
      }
      if (ch === '{' || ch === '}') { i++; continue; }
      html += escHtml(ch);
      i++;
    }
    return isBlock ? `<span class="math-expr block">${html}</span>` : `<span class="math-expr">${html}</span>`;
  }

  function latexExprToPlain(expr) {
    const clean = replaceLatexCommands(expr);
    let out = '';
    let i = 0;
    while (i < clean.length) {
      const ch = clean[i];
      if ((ch === '_' || ch === '^') && i + 1 < clean.length) {
        const map = ch === '_' ? SUB_MAP : SUP_MAP;
        let inner = '', nextIdx = i + 1;
        if (clean[nextIdx] === '{') {
          [inner, nextIdx] = readBraced(clean, nextIdx);
        } else {
          inner = clean[nextIdx++];
        }
        const trimmed = inner.trim();
        const mapped = Array.from(trimmed).every((c) => map[c])
          ? Array.from(trimmed).map((c) => map[c]).join('')
          : `${ch}${trimmed}`;
        out += mapped;
        i = nextIdx; continue;
      }
      if (ch === '{' || ch === '}') { i++; continue; }
      out += ch; i++;
    }
    return out.replace(/[ \t]{2,}/g, ' ').trim();
  }

  const MATH_REGEX = /\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|(?<!\\)(?<!\$)\$(?!\s)((?:[^$\n\\]|\\.)+?)(?<!\s)\$(?!\d)/g;

  function convertLatexToPlain(raw) {
    const s = String(raw ?? '');
    if (!s.includes('$') && !s.includes('\\')) return s;
    return s.replace(MATH_REGEX, (_m, g1, g2, g3, g4) => latexExprToPlain(g1 ?? g2 ?? g3 ?? g4 ?? ''));
  }

  function renderTextWithMath(raw) {
    const s = String(raw ?? '');
    if (!s.includes('$') && !s.includes('\\')) return escHtml(s);
    let out = '';
    let last = 0;
    MATH_REGEX.lastIndex = 0;
    let m;
    while ((m = MATH_REGEX.exec(s)) !== null) {
      if (m.index > last) out += escHtml(s.slice(last, m.index));
      const isBlock = m[1] !== undefined || m[2] !== undefined;
      out += latexExprToHtml(m[1] ?? m[2] ?? m[3] ?? m[4] ?? '', isBlock);
      last = m.index + m[0].length;
    }
    if (last < s.length) out += escHtml(s.slice(last));
    return out;
  }

  async function apiFetch(path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (state.teacherPin) headers['X-Teacher-Pin'] = state.teacherPin;
    if (opts.body && !(opts.body instanceof FormData) && !headers['Content-Type']) {
      headers['Content-Type'] = 'application/json';
    }
    const resp = await fetch(path, Object.assign({}, opts, { headers }));
    let data = null;
    try { data = await resp.json(); } catch (_) { /* empty */ }
    if (!resp.ok) {
      const detail = (data && data.detail) || `Request failed (${resp.status})`;
      if (resp.status === 403 && String(detail).toLowerCase().includes('pin')) {
        const entered = window.prompt('Enter Teacher Settings PIN:');
        if (entered) {
          state.teacherPin = entered;
          sessionStorage.setItem('vidya_pin', entered);
          return apiFetch(path, opts);
        }
      }
      throw new Error(detail);
    }
    return data;
  }

  /* ---------- Safe Lightweight Markdown Renderer ---------- */
  function formatInline(raw) {
    // Protect inline code spans and math blocks before escaping/formatting Markdown
    const placeholders = [];
    const stash = (html) => {
      const id = `\u0000PH${placeholders.length}\u0000`;
      placeholders.push(html);
      return id;
    };
    let s = String(raw ?? '');
    s = s.replace(/`([^`]+)`/g, (_m, c) => stash(`<code>${escHtml(c)}</code>`));
    if (s.includes('$') || s.includes('\\')) {
      MATH_REGEX.lastIndex = 0;
      s = s.replace(MATH_REGEX, (_m, g1, g2, g3, g4) => {
        const isBlock = g1 !== undefined || g2 !== undefined;
        return stash(latexExprToHtml(g1 ?? g2 ?? g3 ?? g4 ?? '', isBlock));
      });
    }
    s = escHtml(s);
    // Bold + italic
    s = s.replace(/\*\*\*([^*]+)\*\*\*/g, '<strong><em>$1</em></strong>');
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/\*([^*\n]+)\*/g, '<em>$1</em>');
    // Inline source citations like [Unit-1.1.docx] or [CFOA-Syllabus.pdf]
    s = s.replace(/\[([^\]]+\.(?:docx|pdf|xlsx|csv|txt|md))\]/gi, '<span class="source-cite-inline">$1</span>');
    // Restore stashed HTML
    s = s.replace(/\u0000PH(\d+)\u0000/g, (_m, idx) => placeholders[Number(idx)] || '');
    return s;
  }

  function renderMarkdown(md) {
    const text = String(md || '').replace(/\r\n/g, '\n');
    const lines = text.split('\n');
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      // Fenced code block
      if (line.trim().startsWith('```')) {
        const codeLines = [];
        i++;
        while (i < lines.length && !lines[i].trim().startsWith('```')) {
          codeLines.push(lines[i]);
          i++;
        }
        i++;
        out.push(`<pre><code>${escHtml(codeLines.join('\n'))}</code></pre>`);
        continue;
      }

      // Blank line
      if (!line.trim()) {
        i++;
        continue;
      }

      // Horizontal rule
      if (/^\s*[-*_]{3,}\s*$/.test(line)) {
        out.push('<hr style="border:none;border-top:1px solid var(--border);margin:14px 0;">');
        i++;
        continue;
      }

      // Headings
      const hm = line.match(/^(#{1,4})\s+(.+)$/);
      if (hm) {
        const lvl = hm[1].length;
        out.push(`<h${lvl}>${formatInline(hm[2])}</h${lvl}>`);
        i++;
        continue;
      }

      // Markdown table
      if (line.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]+\s*$/.test(lines[i + 1])) {
        const parseRow = (r) => r.trim().replace(/^\||\|$/g, '').split('|').map((c) => formatInline(c.trim()));
        const headers = parseRow(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
          rows.push(parseRow(lines[i]));
          i++;
        }
        out.push(
          `<table><thead><tr>${headers.map((h) => `<th>${h}</th>`).join('')}</tr></thead>` +
          `<tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table>`
        );
        continue;
      }

      // Blockquote
      if (line.trim().startsWith('>')) {
        const bq = [];
        while (i < lines.length && lines[i].trim().startsWith('>')) {
          bq.push(lines[i].replace(/^\s*>\s?/, ''));
          i++;
        }
        out.push(`<blockquote>${bq.map(formatInline).join('<br>')}</blockquote>`);
        continue;
      }

      // Unordered list
      if (/^\s*[-*•]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
          items.push(formatInline(lines[i].replace(/^\s*[-*•]\s+/, '')));
          i++;
        }
        out.push(`<ul>${items.map((x) => `<li>${x}</li>`).join('')}</ul>`);
        continue;
      }

      // Ordered list
      if (/^\s*\d+[.)]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
          items.push(formatInline(lines[i].replace(/^\s*\d+[.)]\s+/, '')));
          i++;
        }
        out.push(`<ol>${items.map((x) => `<li>${x}</li>`).join('')}</ol>`);
        continue;
      }

      // Paragraph
      const pLines = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !lines[i].trim().startsWith('```') &&
        !lines[i].trim().startsWith('>') &&
        !/^(#{1,4})\s+/.test(lines[i]) &&
        !/^\s*[-*•]\s+/.test(lines[i]) &&
        !/^\s*\d+[.)]\s+/.test(lines[i]) &&
        !/^\s*[-*_]{3,}\s*$/.test(lines[i])
      ) {
        pLines.push(lines[i]);
        i++;
      }
      out.push(`<p>${pLines.map(formatInline).join('<br>')}</p>`);
    }

    return out.join('\n');
  }

  /* ---------- Theme, Language & Mode ---------- */
  function applyTheme(theme) {
    state.theme = theme;
    localStorage.setItem('vidya_theme', theme);
    document.documentElement.setAttribute('data-theme', theme);
    $('#theme-icon-moon').classList.toggle('hidden', theme === 'dark');
    $('#theme-icon-sun').classList.toggle('hidden', theme !== 'dark');
  }

  function applyTranslations() {
    $$('[data-i18n]').forEach((el) => {
      const key = el.getAttribute('data-i18n');
      el.textContent = t(key);
    });
    $$('[data-i18n-placeholder]').forEach((el) => {
      const key = el.getAttribute('data-i18n-placeholder');
      el.setAttribute('placeholder', t(key));
    });
    $('#chat-input').placeholder = state.mode === 'teacher' ? t('chatPlaceholderTeacher') : t('chatPlaceholder');
    $('#mobile-mode-label').textContent = state.mode === 'teacher' ? t('modeTeacher') : t('modeStudent');
    $('#studio-lang-hint').textContent = `${t('outputLangHint')}: ${t('langName')}`;
    $$('[data-msg-copy]').forEach((el) => { el.textContent = `⧉ ${t('copyBtn')}`; });
    $$('[data-msg-speak]').forEach((el) => { el.textContent = `🔊 ${t('speakBtn')}`; });
    populateSourceDropdowns();
    updateViewHeader();
    renderQuickPrompts();
    if (!state.chatHistory.length) renderChatEmptyState();
    updateStatusCard();
  }

  function applyMode(mode) {
    state.mode = mode;
    localStorage.setItem('vidya_mode', mode);
    document.body.setAttribute('data-mode', mode);
    $$('.mode-btn').forEach((btn) => {
      const active = btn.dataset.mode === mode;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-selected', String(active));
    });
    $('#mobile-mode-label').textContent = mode === 'teacher' ? t('modeTeacher') : t('modeStudent');
    // Leave teacher-only views if switching back to student mode
    if (mode === 'student' && (state.view === 'studio' || state.view === 'settings')) {
      switchView('chat');
    }
    applyTranslations();
  }

  function updateViewHeader() {
    const map = {
      chat: state.mode === 'teacher'
        ? [t('chatTitleTeacher'), t('chatSubtitleTeacher')]
        : [t('chatTitle'), t('chatSubtitle')],
      quiz: [t('quizTitle'), t('quizSubtitle')],
      studio: [t('studioTitle'), t('studioSubtitle')],
      library: [t('libraryTitle'), t('librarySubtitle')],
      settings: [t('settingsTitle'), t('settingsSubtitle')],
    };
    const [title, sub] = map[state.view] || map.chat;
    $('#view-title').textContent = title;
    $('#view-subtitle').textContent = sub;
  }

  function switchView(view) {
    state.view = view;
    $$('.view').forEach((v) => v.classList.toggle('active', v.id === `view-${view}`));
    $$('.nav-item, .bottom-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.view === view);
    });
    updateViewHeader();
    if (view === 'library') loadLibrary();
    if (view === 'settings') loadSources();
  }

  /* ---------- Config & Sources ---------- */
  async function loadConfig() {
    try {
      const cfg = await apiFetch('/api/config');
      state.config = cfg;
      $('#sidebar-course-name').textContent = cfg.course_title || 'Course Hub';
      $('#setting-course-title').value = cfg.course_title || '';
      $('#setting-drive-url').value = cfg.drive_folder_url || '';
      $('#drive-last-synced-label').textContent = cfg.drive_last_synced
        ? `Last synced: ${new Date(cfg.drive_last_synced).toLocaleString()}`
        : '';

      const prov = cfg.llm_provider || 'groq';
      $('#setting-provider').value = prov;
      populateModelOptions(prov, cfg.llm_model);

      updateKeyBadge('#groq-key-badge', cfg.groq_configured, cfg.groq_key_source);
      updateKeyBadge('#openrouter-key-badge', cfg.openrouter_configured, cfg.openrouter_key_source);
      const pinBadge = $('#pin-status-badge');
      pinBadge.textContent = cfg.teacher_pin_enabled ? 'Enabled' : 'Off';
      pinBadge.classList.toggle('ok', cfg.teacher_pin_enabled);

      updateStatusCard();
    } catch (err) {
      showToast(`Could not load settings: ${err.message}`, 'error');
    }
  }

  function updateKeyBadge(sel, configured, source) {
    const el = $(sel);
    if (!el) return;
    if (configured) {
      el.textContent = source === 'env' ? 'Set via env' : 'Configured';
      el.classList.add('ok');
    } else {
      el.textContent = 'Not set';
      el.classList.remove('ok');
    }
  }

  function populateModelOptions(provider, activeModel) {
    const sel = $('#setting-model');
    const provCfg = state.config && state.config.providers && state.config.providers[provider];
    const models = (provCfg && provCfg.models) || [];
    sel.innerHTML = models
      .map((m) => `<option value="${escHtml(m.id)}">${escHtml(m.label)}</option>`)
      .join('');
    const customInput = $('#setting-custom-model');
    if (activeModel && models.some((m) => m.id === activeModel)) {
      sel.value = activeModel;
      customInput.value = '';
    } else if (activeModel) {
      customInput.value = activeModel;
    }
  }

  function updateStatusCard() {
    if (!state.config) return;
    const stats = state.config.stats || { indexed_documents: 0, total_chunks: 0 };
    const dot = $('#source-status-dot');
    const label = $('#source-status-label');
    const ready = stats.indexed_documents > 0;
    dot.classList.toggle('ready', ready);
    label.textContent = ready
      ? (state.config.drive_folder_name || t('sourceReady'))
      : t('noSourceYet');
    $('#source-status-meta').textContent = `${stats.indexed_documents} docs · ${stats.total_chunks} passages`;

    const hasGroq = Boolean(state.config.groq_configured);
    const hasOR = Boolean(state.config.openrouter_configured);
    const primary = state.config.llm_provider === 'openrouter' ? 'OpenRouter' : 'Groq';
    let llmLabel = `${primary} · Key not set`;
    if (hasGroq && hasOR) llmLabel = `${primary} · Ready (+fallback)`;
    else if (hasGroq) llmLabel = 'Groq · Ready';
    else if (hasOR) llmLabel = 'OpenRouter · Ready';
    $('#llm-status-meta').textContent = llmLabel;
  }

  async function loadSources() {
    try {
      const data = await apiFetch('/api/sources');
      state.sources = data.documents || [];
      if (state.config) state.config.stats = data.stats;
      updateStatusCard();
      populateSourceDropdowns();
      renderSourcesTable();
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  function renderMultiPicker(containerSel, pickerKey, emptyLabel) {
    const container = $(containerSel);
    if (!container) return;
    const indexed = state.sources.filter((d) => d.status === 'indexed');
    const validIds = new Set(indexed.map((d) => d.id));
    const selected = state.pickers[pickerKey];
    for (const id of Array.from(selected)) {
      if (!validIds.has(id)) selected.delete(id);
    }

    const wasOpen = container.classList.contains('open');
    const selectedDocs = indexed.filter((d) => selected.has(d.id));
    const summaryText = selectedDocs.length === 0
      ? (emptyLabel || t('allSources'))
      : selectedDocs.length === 1
        ? selectedDocs[0].name
        : `${selectedDocs[0].name} + ${selectedDocs.length - 1} more`;

    container.innerHTML = `
      <button type="button" class="multi-picker-toggle" aria-expanded="${wasOpen ? 'true' : 'false'}">
        <span class="multi-picker-label">${escHtml(summaryText)}</span>
        ${selectedDocs.length ? `<span class="multi-picker-badge">${selectedDocs.length} selected</span>` : '<span class="hint-text">▾</span>'}
      </button>
      <div class="multi-picker-panel">
        ${indexed.length ? `
          <div class="multi-picker-actions">
            <button type="button" data-mp-all="1">Select All</button>
            <button type="button" data-mp-clear="1">Clear</button>
          </div>
          ${indexed.map((d) => {
            const checked = selected.has(d.id) ? 'checked' : '';
            const sub = d.unit_label && d.unit_label !== 'General' ? `${d.unit_label} · ${d.chunk_count || 0} passages` : `${d.chunk_count || 0} passages`;
            return `
              <label class="multi-picker-option">
                <input type="checkbox" value="${escHtml(d.id)}" ${checked} />
                <span>${escHtml(d.name)}<small>${escHtml(sub)}</small></span>
              </label>
            `;
          }).join('')}
        ` : `<span class="hint-text" style="padding:6px;">No indexed documents yet.</span>`}
      </div>
    `;
    if (wasOpen) container.classList.add('open');

    const toggle = container.querySelector('.multi-picker-toggle');
    toggle.addEventListener('click', (e) => {
      e.stopPropagation();
      const willOpen = !container.classList.contains('open');
      $$('.multi-picker.open').forEach((el) => {
        if (el !== container) el.classList.remove('open');
      });
      container.classList.toggle('open', willOpen);
      toggle.setAttribute('aria-expanded', String(willOpen));
    });

    container.querySelectorAll('.multi-picker-option input').forEach((cb) => {
      cb.addEventListener('change', () => {
        if (cb.checked) selected.add(cb.value);
        else selected.delete(cb.value);
        renderMultiPicker(containerSel, pickerKey, emptyLabel);
      });
    });

    container.querySelector('[data-mp-all]')?.addEventListener('click', (e) => {
      e.stopPropagation();
      indexed.forEach((d) => selected.add(d.id));
      renderMultiPicker(containerSel, pickerKey, emptyLabel);
    });
    container.querySelector('[data-mp-clear]')?.addEventListener('click', (e) => {
      e.stopPropagation();
      selected.clear();
      renderMultiPicker(containerSel, pickerKey, emptyLabel);
    });
  }

  function populateSourceDropdowns() {
    const indexed = state.sources.filter((d) => d.status === 'indexed');
    const chatSel = $('#chat-source-filter');
    if (chatSel) {
      const prev = chatSel.value;
      chatSel.innerHTML = `<option value="">${escHtml(t('allSources'))}</option>` +
        indexed.map((d) => {
          const label = d.unit_label && d.unit_label !== 'General' ? `${d.unit_label} — ${d.name}` : d.name;
          return `<option value="${escHtml(d.id)}">${escHtml(label)}</option>`;
        }).join('');
      if (indexed.some((d) => d.id === prev)) chatSel.value = prev;
    }

    renderMultiPicker('#quiz-sources-picker', 'quizSources', t('allSources'));
    renderMultiPicker('#studio-sources-picker', 'studioSources', t('allSources'));
    renderMultiPicker('#diary-syllabus-picker', 'diarySyllabus', 'Select syllabus file(s)...');
    renderMultiPicker('#diary-timetable-picker', 'diaryTimetable', 'Optional timetable file...');
    renderMultiPicker('#diary-holiday-picker', 'diaryHolidays', 'Optional holiday list...');
  }

  function renderSourcesTable() {
    const wrap = $('#sources-table-wrap');
    const indexedCount = state.sources.filter((d) => d.status === 'indexed').length;
    $('#indexed-summary-text').textContent = `${indexedCount} indexed / ${state.sources.length} total files`;

    if (!state.sources.length) {
      wrap.innerHTML = `<p class="hint-text" style="padding:12px 0;">${escHtml(t('noDocsYet'))}</p>`;
      return;
    }

    wrap.innerHTML = `
      <table class="sources-table">
        <thead>
          <tr>
            <th>File</th>
            <th>Unit</th>
            <th>Source</th>
            <th>Passages</th>
            <th>Status</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          ${state.sources.map((d) => `
            <tr>
              <td>
                ${d.source_url
                  ? `<a href="${escHtml(d.source_url)}" target="_blank" rel="noopener" style="color:var(--accent);text-decoration:none;font-weight:500;">${escHtml(d.name)}</a>`
                  : `<strong>${escHtml(d.name)}</strong>`}
                ${d.error_message ? `<div class="hint-text">${escHtml(d.error_message)}</div>` : ''}
              </td>
              <td>${escHtml(d.unit_label || '—')}</td>
              <td>${escHtml(d.source_type === 'drive' ? 'Drive' : 'Upload')} · ${formatBytes(d.size_bytes)}</td>
              <td>${d.chunk_count || 0}</td>
              <td><span class="status-badge ${escHtml(d.status)}">${escHtml(d.status)}</span></td>
              <td style="text-align:right;white-space:nowrap;">
                ${d.status === 'indexed' ? `<button class="ghost-btn sm" data-preview-doc="${escHtml(d.id)}" type="button">View</button>` : ''}
                <button class="danger-btn sm" data-delete-doc="${escHtml(d.id)}" type="button">✕</button>
              </td>
            </tr>
          `).join('')}
        </tbody>
      </table>
    `;

    wrap.querySelectorAll('[data-preview-doc]').forEach((btn) => {
      btn.addEventListener('click', () => openSourcePreview(btn.dataset.previewDoc));
    });
    wrap.querySelectorAll('[data-delete-doc]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        try {
          await apiFetch(`/api/sources/${btn.dataset.deleteDoc}`, { method: 'DELETE' });
          showToast('Removed source document', 'success');
          await loadSources();
        } catch (err) {
          showToast(err.message, 'error');
        }
      });
    });
  }

  async function openSourcePreview(docId) {
    try {
      const data = await apiFetch(`/api/sources/${docId}/preview`);
      $('#modal-title').textContent = data.document.name;
      $('#modal-body').textContent = data.preview || '(No text extracted)';
      $('#preview-modal').classList.remove('hidden');
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  /* ---------- Chat ---------- */
  function renderQuickPrompts() {
    const prompts = state.mode === 'teacher' ? t('quickPromptsTeacher') : t('quickPromptsStudent');
    const wrap = $('#quick-prompts');
    wrap.innerHTML = prompts
      .map((p) => `<button class="prompt-pill" type="button">${escHtml(p)}</button>`)
      .join('');
    wrap.querySelectorAll('.prompt-pill').forEach((btn) => {
      btn.addEventListener('click', () => {
        $('#chat-input').value = btn.textContent;
        $('#chat-form').requestSubmit();
      });
    });
  }

  function renderChatEmptyState() {
    const container = $('#chat-messages');
    const title = state.mode === 'teacher' ? t('welcomeTeacherTitle') : t('welcomeStudentTitle');
    const desc = state.mode === 'teacher' ? t('welcomeTeacherDesc') : t('welcomeStudentDesc');
    container.innerHTML = `
      <div class="chat-empty">
        <img src="/static/icons/icon-192.png" alt="VidyaAI" />
        <h2>${escHtml(title)}</h2>
        <p>${escHtml(desc)}</p>
      </div>
    `;
  }

  function appendMessage(role, content, extra = {}) {
    const container = $('#chat-messages');
    const empty = container.querySelector('.chat-empty');
    if (empty) empty.remove();

    const row = document.createElement('div');
    row.className = `msg-row ${role}`;

    const bubble = document.createElement('div');
    bubble.className = role === 'assistant' ? 'msg-bubble md-body' : 'msg-bubble';
    bubble.innerHTML = role === 'assistant' ? renderMarkdown(content) : escHtml(content).replace(/\n/g, '<br>');
    row.appendChild(bubble);

    if (role === 'assistant' && extra.citations && extra.citations.length) {
      const citBar = document.createElement('div');
      citBar.className = 'citations-bar';
      citBar.innerHTML = `<span class="hint-text" style="align-self:center;margin-right:4px;">${escHtml(t('sourcesUsed'))}:</span>` +
        extra.citations.map((c) => (
          c.source_url
            ? `<a class="citation-chip" href="${escHtml(c.source_url)}" target="_blank" rel="noopener" title="${escHtml(c.excerpt || '')}">${escHtml(c.name)}</a>`
            : `<span class="citation-chip" title="${escHtml(c.excerpt || '')}">${escHtml(c.name)}</span>`
        )).join('');
      bubble.appendChild(citBar);
    }

    if (role === 'assistant') {
      const actions = document.createElement('div');
      actions.className = 'msg-actions';
      const copyBtn = document.createElement('button');
      copyBtn.className = 'msg-action-btn';
      copyBtn.type = 'button';
      copyBtn.dataset.msgCopy = '1';
      copyBtn.textContent = `⧉ ${t('copyBtn')}`;
      copyBtn.addEventListener('click', () => {
        navigator.clipboard?.writeText(content);
        showToast('Copied to clipboard', 'success');
      });

      const speakBtn = document.createElement('button');
      speakBtn.className = 'msg-action-btn';
      speakBtn.type = 'button';
      speakBtn.dataset.msgSpeak = '1';
      speakBtn.textContent = `🔊 ${t('speakBtn')}`;
      speakBtn.addEventListener('click', () => speakText(content));

      actions.appendChild(copyBtn);
      actions.appendChild(speakBtn);
      if (extra.model) {
        const meta = document.createElement('span');
        meta.textContent = `${extra.provider || ''} · ${extra.model}`.trim();
        actions.appendChild(meta);
      }
      row.appendChild(actions);
    }

    container.appendChild(row);
    container.scrollTop = container.scrollHeight;
    return row;
  }

  function speakText(text) {
    if (!('speechSynthesis' in window)) {
      showToast('Speech playback not supported in this browser.', 'error');
      return;
    }
    window.speechSynthesis.cancel();
    const plain = String(text).replace(/[#*`>_~\[\]]/g, ' ').slice(0, 1800);
    const utt = new SpeechSynthesisUtterance(plain);
    utt.lang = t('speechCode') || 'en-IN';
    window.speechSynthesis.speak(utt);
  }

  async function handleChatSubmit(e) {
    e.preventDefault();
    const input = $('#chat-input');
    const msg = input.value.trim();
    if (!msg) return;
    input.value = '';
    input.style.height = 'auto';

    appendMessage('user', msg);
    const historySnapshot = state.chatHistory.slice(-6);
    state.chatHistory.push({ role: 'user', content: msg });

    const sendBtn = $('#chat-send-btn');
    sendBtn.disabled = true;

    const container = $('#chat-messages');
    const loader = document.createElement('div');
    loader.className = 'msg-row assistant';
    loader.innerHTML = `<div class="msg-bubble"><div class="typing-dots"><span></span><span></span><span></span></div> <span class="hint-text" style="margin-left:8px;">${escHtml(t('thinking'))}</span></div>`;
    container.appendChild(loader);
    container.scrollTop = container.scrollHeight;

    try {
      const sourceId = $('#chat-source-filter').value;
      const data = await apiFetch('/api/chat', {
        method: 'POST',
        body: JSON.stringify({
          message: msg,
          mode: state.mode,
          language: state.lang,
          source_doc_ids: sourceId ? [sourceId] : [],
          history: historySnapshot,
        }),
      });
      loader.remove();
      appendMessage('assistant', data.reply, {
        citations: data.citations || [],
        provider: data.provider,
        model: data.model,
      });
      state.chatHistory.push({ role: 'assistant', content: data.reply });
    } catch (err) {
      loader.remove();
      appendMessage('assistant', `**Error:** ${err.message}`);
      showToast(err.message, 'error');
    } finally {
      sendBtn.disabled = false;
    }
  }

  /* ---------- Voice Input ---------- */
  function setupVoiceInput() {
    const btn = $('#voice-input-btn');
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      btn.classList.add('hidden');
      return;
    }
    let rec = null;
    btn.addEventListener('click', () => {
      if (rec) {
        rec.stop();
        rec = null;
        btn.classList.remove('recording');
        return;
      }
      rec = new SpeechRec();
      rec.lang = t('speechCode') || 'en-IN';
      rec.interimResults = false;
      btn.classList.add('recording');
      rec.onresult = (ev) => {
        const transcript = ev.results?.[0]?.[0]?.transcript || '';
        if (transcript) {
          const input = $('#chat-input');
          input.value = (input.value ? `${input.value} ` : '') + transcript;
        }
      };
      rec.onerror = () => {
        btn.classList.remove('recording');
        rec = null;
      };
      rec.onend = () => {
        btn.classList.remove('recording');
        rec = null;
      };
      rec.start();
    });
  }

  /* ---------- Quiz Builder & Interactive Player ---------- */
  function stopQuizTimer() {
    if (state.quizTimerId) {
      clearInterval(state.quizTimerId);
      state.quizTimerId = null;
    }
  }

  function startQuizTimer(seconds) {
    stopQuizTimer();
    state.quizTimeLeft = seconds;
    const renderTick = () => {
      const el = $('#quiz-timer-badge');
      if (!el) return stopQuizTimer();
      const m = Math.floor(state.quizTimeLeft / 60);
      const s = state.quizTimeLeft % 60;
      el.textContent = `⏱ ${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
      if (state.quizTimeLeft <= 0) {
        stopQuizTimer();
        submitCurrentQuiz();
      }
      state.quizTimeLeft--;
    };
    renderTick();
    state.quizTimerId = setInterval(renderTick, 1000);
  }

  async function handleQuizSubmit(e) {
    e.preventDefault();
    const types = $$('#quiz-format-chips input:checked').map((i) => i.value);
    if (!types.length) {
      showToast('Select at least one question format.', 'error');
      return;
    }
    const btn = $('#generate-quiz-btn');
    const prevText = btn.textContent;
    btn.disabled = true;
    btn.textContent = t('generating');

    try {
      const sourceIds = Array.from(state.pickers.quizSources);
      const numQ = Math.min(30, Math.max(1, parseInt($('#quiz-count').value || '5', 10)));
      const data = await apiFetch('/api/generate/quiz', {
        method: 'POST',
        body: JSON.stringify({
          topic: $('#quiz-topic').value.trim(),
          question_types: types,
          num_questions: numQ,
          difficulty: $('#quiz-difficulty').value,
          bloom_level: $('#quiz-bloom').value,
          marks_per_question: Math.max(1, parseInt($('#quiz-marks').value || '1', 10)),
          language: state.lang,
          mode: state.mode,
          source_doc_ids: sourceIds,
          custom_instructions: $('#quiz-instructions').value.trim(),
          save_to_library: true,
        }),
      });
      openQuizInPlayer(data.quiz, data.markdown, $('#quiz-enable-timer').checked);
      showToast('Quiz generated & saved to library!', 'success');
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = prevText;
    }
  }

  function openQuizInPlayer(quiz, markdown, withTimer = false) {
    state.currentQuiz = { quiz, markdown: markdown || '' };
    state.quizAnswers = {};
    state.quizSubmitted = false;
    $('#quiz-builder-panel').classList.add('hidden');
    $('#quiz-player-container').classList.remove('hidden');
    renderQuizPlayer();
    if (withTimer) startQuizTimer(quiz.questions.length * 60);
    else stopQuizTimer();
  }

  function computeQuizScore() {
    const questions = state.currentQuiz.quiz.questions || [];
    let autoCorrect = 0;
    let autoTotal = 0;
    let marksEarned = 0;
    let marksAutoTotal = 0;
    questions.forEach((q) => {
      const isObj = (q.type === 'mcq' || q.type === 'true_false') && q.options && q.options.length > 0;
      if (isObj) {
        autoTotal++;
        marksAutoTotal += q.marks || 1;
        const picked = (state.quizAnswers[q.id] || '').trim().toLowerCase();
        const ans = (q.answer || '').trim().toLowerCase();
        if (picked && (picked === ans || ans.startsWith(picked) || picked.startsWith(ans))) {
          autoCorrect++;
          marksEarned += q.marks || 1;
        }
      }
    });
    return { autoCorrect, autoTotal, marksEarned, marksAutoTotal };
  }

  function renderQuizPlayer() {
    const wrap = $('#quiz-player-container');
    if (!state.currentQuiz) return;
    const quiz = state.currentQuiz.quiz;
    const questions = quiz.questions || [];
    const answeredCount = Object.values(state.quizAnswers).filter((v) => String(v).trim()).length;
    const pct = questions.length ? Math.round((answeredCount / questions.length) * 100) : 0;

    let scoreHtml = '';
    if (state.quizSubmitted) {
      const sc = computeQuizScore();
      const ratio = sc.autoTotal ? `${sc.autoCorrect} / ${sc.autoTotal} (${Math.round((sc.autoCorrect / sc.autoTotal) * 100)}%)` : 'Review model answers below';
      scoreHtml = `
        <div class="score-banner">
          <div>
            <div class="hint-text" style="font-weight:600;text-transform:uppercase;">${escHtml(t('scoreLabel'))}</div>
            <div class="score-big">${escHtml(ratio)}</div>
            ${sc.autoTotal < questions.length ? `<div class="hint-text">Subjective questions can be self-graded using the model answers below.</div>` : ''}
          </div>
          <div class="btn-row no-print">
            <button id="quiz-retake-btn" class="ghost-btn sm" type="button">${escHtml(t('retakeQuiz'))}</button>
            <button id="quiz-print-paper-btn" class="ghost-btn sm" type="button">${escHtml(t('printPaper'))}</button>
            <button id="quiz-print-ans-btn" class="primary-btn sm" type="button">${escHtml(t('printAnswers'))}</button>
          </div>
        </div>
      `;
    }

    wrap.innerHTML = `
      <div class="card">
        <div class="quiz-header-card">
          <div>
            <h2 style="margin:0 0 4px;font-family:var(--font-display);">${renderTextWithMath(quiz.title)}</h2>
            <p class="hint-text" style="margin:0;">${renderTextWithMath(quiz.subtitle || `${questions.length} questions · ${quiz.total_marks || questions.length} marks`)}</p>
            ${quiz.instructions ? `<p style="margin:8px 0 0;font-size:0.86rem;color:var(--text-secondary);">${renderTextWithMath(quiz.instructions)}</p>` : ''}
          </div>
          <div class="btn-row no-print" style="align-items:center;">
            ${state.quizTimerId ? '<span id="quiz-timer-badge" class="quiz-timer-badge">⏱</span>' : ''}
            <button id="quiz-download-docx-btn" class="primary-btn sm" type="button">Word (.docx)</button>
            <button id="quiz-download-md-btn" class="ghost-btn sm" type="button">${escHtml(t('downloadMd'))}</button>
            <button id="quiz-print-paper-top" class="ghost-btn sm" type="button">${escHtml(t('printPaper'))}</button>
            <button id="quiz-back-btn" class="ghost-btn sm" type="button">${escHtml(t('newQuiz'))}</button>
          </div>
        </div>
        <div class="quiz-progress-bar no-print"><div class="quiz-progress-fill" style="width:${pct}%"></div></div>
      </div>

      ${scoreHtml}

      ${questions.map((q) => {
        const isObj = (q.type === 'mcq' || q.type === 'true_false') && q.options && q.options.length > 0;
        const userAns = state.quizAnswers[q.id] || '';
        const isCorrect = state.quizSubmitted && isObj && userAns.trim().toLowerCase() === (q.answer || '').trim().toLowerCase();

        let inputHtml = '';
        if (isObj) {
          inputHtml = `<div class="options-list">${q.options.map((opt, idx) => {
            const selected = userAns === opt;
            let cls = 'option-btn';
            if (state.quizSubmitted) {
              const optIsAns = opt.trim().toLowerCase() === (q.answer || '').trim().toLowerCase();
              if (optIsAns) cls += ' correct';
              else if (selected && !isCorrect) cls += ' wrong';
            } else if (selected) {
              cls += ' selected';
            }
            return `
              <button type="button" class="${cls}" data-qid="${q.id}" data-opt="${escHtml(opt)}" ${state.quizSubmitted ? 'disabled' : ''}>
                <span class="opt-letter">${String.fromCharCode(65 + idx)}</span>
                <span>${renderTextWithMath(opt)}</span>
              </button>
            `;
          }).join('')}</div>`;
        } else {
          inputHtml = `<textarea class="subjective-input" data-qid="${q.id}" rows="${q.type === 'long_answer' ? 4 : 2}" placeholder="Write your answer..." ${state.quizSubmitted ? 'readonly' : ''}>${escHtml(userAns)}</textarea>`;
        }

        const revealHtml = state.quizSubmitted ? `
          <div class="answer-reveal">
            <strong>Answer:</strong> ${renderTextWithMath(q.answer)}
            ${q.explanation ? `<div style="margin-top:4px;color:var(--text-secondary);">${renderTextWithMath(q.explanation)}</div>` : ''}
            ${q.source ? `<div style="margin-top:5px;"><span class="source-cite-inline">${escHtml(q.source)}</span></div>` : ''}
          </div>
        ` : '';

        return `
          <div class="card quiz-q-card">
            <div class="q-meta-row">
              <span class="meta-pill accent">Q${q.id}</span>
              <span class="meta-pill">${escHtml(q.type.replace('_', ' '))}</span>
              <span class="meta-pill">${q.marks || 1} mark(s)</span>
              ${q.difficulty ? `<span class="meta-pill">${escHtml(q.difficulty)}</span>` : ''}
              ${q.bloom_level ? `<span class="meta-pill">${escHtml(q.bloom_level)}</span>` : ''}
            </div>
            <p class="q-text">${renderTextWithMath(q.question).replace(/\n/g, '<br>')}</p>
            ${inputHtml}
            ${revealHtml}
          </div>
        `;
      }).join('')}

      ${!state.quizSubmitted ? `
        <div class="form-actions no-print" style="justify-content:flex-end;">
          <button id="quiz-submit-btn" class="primary-btn" type="button">${escHtml(t('submitQuiz'))}</button>
        </div>
      ` : ''}
    `;

    // Wire events
    wrap.querySelectorAll('.option-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.quizAnswers[btn.dataset.qid] = btn.dataset.opt;
        renderQuizPlayer();
      });
    });
    wrap.querySelectorAll('.subjective-input').forEach((ta) => {
      ta.addEventListener('input', () => {
        state.quizAnswers[ta.dataset.qid] = ta.value;
      });
    });
    $('#quiz-submit-btn')?.addEventListener('click', submitCurrentQuiz);
    $('#quiz-retake-btn')?.addEventListener('click', () => {
      state.quizAnswers = {};
      state.quizSubmitted = false;
      renderQuizPlayer();
    });
    $('#quiz-back-btn')?.addEventListener('click', () => {
      stopQuizTimer();
      $('#quiz-player-container').classList.add('hidden');
      $('#quiz-builder-panel').classList.remove('hidden');
    });
    $('#quiz-download-docx-btn')?.addEventListener('click', () => {
      downloadWordDocx(quiz.title, state.currentQuiz.markdown);
    });
    $('#quiz-download-md-btn')?.addEventListener('click', () => {
      downloadFile(`${slugify(quiz.title)}.md`, convertLatexToPlain(state.currentQuiz.markdown));
    });
    const printWithoutAnswers = () => {
      document.body.classList.add('print-hide-answers');
      window.print();
      setTimeout(() => document.body.classList.remove('print-hide-answers'), 400);
    };
    $('#quiz-print-paper-top')?.addEventListener('click', printWithoutAnswers);
    $('#quiz-print-paper-btn')?.addEventListener('click', printWithoutAnswers);
    $('#quiz-print-ans-btn')?.addEventListener('click', () => window.print());
  }

  function submitCurrentQuiz() {
    stopQuizTimer();
    state.quizSubmitted = true;
    renderQuizPlayer();
    $('#quiz-player-container').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function slugify(s) {
    return String(s || 'vidyaai-document').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60) || 'vidyaai';
  }

  function getSelectedDiaryDays() {
    return $$('#diary-class-days input:checked').map((i) => i.value);
  }

  async function handleDiaryPreview() {
    const start = $('#diary-start-date').value;
    const end = $('#diary-end-date').value;
    const out = $('#diary-preview-result');
    const isCurricular = state.studioDocType === 'curricular_plan';
    if (!isCurricular && (!start || !end)) {
      out.textContent = 'Select a start date and end date first.';
      return;
    }
    out.textContent = isCurricular ? 'Calculating weekly schedule...' : 'Calculating working days...';
    try {
      const cal = await apiFetch('/api/schedule/preview', {
        method: 'POST',
        body: JSON.stringify({
          doc_type: state.studioDocType,
          start_date: start,
          end_date: end,
          class_days: getSelectedDiaryDays(),
          timetable_text: $('#diary-timetable-text').value.trim(),
          timetable_doc_ids: Array.from(state.pickers.diaryTimetable),
          non_working_days_text: $('#diary-nonworking-text').value.trim(),
          holiday_doc_ids: Array.from(state.pickers.diaryHolidays),
          num_weeks: parseInt($('#curricular-num-weeks')?.value || '16', 10),
          hours_per_week: Math.max(1, parseInt($('#curricular-hours-week')?.value || '4', 10)),
        }),
      });
      if (isCurricular) {
        out.textContent = `${cal.week_count} weeks · ${cal.total_hours} total hours available · ${cal.skipped_count} holiday/OD class days skipped`;
      } else {
        out.textContent = `${cal.session_count} valid teaching sessions · ${cal.skipped_count} holiday/OD days skipped`;
      }
    } catch (err) {
      out.textContent = err.message;
    }
  }

  /* ---------- Teacher Academic Studio ---------- */
  async function handleStudioSubmit(e) {
    e.preventDefault();
    const btn = $('#generate-doc-btn');
    const prev = btn.textContent;
    btn.disabled = true;
    btn.textContent = t('generating');

    try {
      const isScheduleDoc = state.studioDocType === 'teaching_diary' || state.studioDocType === 'curricular_plan';
      const body = {
        doc_type: state.studioDocType,
        title: $('#studio-title').value.trim(),
        topic: $('#studio-topic').value.trim(),
        custom_type_label: $('#studio-custom-type').value.trim(),
        audience_level: $('#studio-level').value.trim(),
        duration_or_length: $('#studio-duration').value.trim(),
        extra_instructions: $('#studio-instructions').value.trim(),
        language: state.lang,
        source_doc_ids: Array.from(state.pickers.studioSources),
        save_to_library: true,
      };
      if (isScheduleDoc) {
        body.syllabus_doc_ids = Array.from(state.pickers.diarySyllabus);
        body.timetable_doc_ids = Array.from(state.pickers.diaryTimetable);
        body.holiday_doc_ids = Array.from(state.pickers.diaryHolidays);
        body.start_date = $('#diary-start-date').value;
        body.end_date = $('#diary-end-date').value;
        body.class_days = getSelectedDiaryDays();
        body.timetable_text = $('#diary-timetable-text').value.trim();
        body.non_working_days_text = $('#diary-nonworking-text').value.trim();
        body.num_weeks = parseInt($('#curricular-num-weeks')?.value || '16', 10);
        body.hours_per_week = Math.max(1, parseInt($('#curricular-hours-week')?.value || '4', 10));
      }
      const data = await apiFetch('/api/generate/document', {
        method: 'POST',
        body: JSON.stringify(body),
      });
      renderDocumentOutput('#studio-output-card', data.title, data.markdown, data.citations, data.doc_type);
      showToast('Document generated & saved to library!', 'success');
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = prev;
    }
  }

  function renderDocumentOutput(containerSel, title, markdown, citations = [], docType = '') {
    const card = $(containerSel);
    const preferExcel = docType === 'teaching_diary' || docType === 'curricular_plan';
    card.classList.remove('hidden');
    card.innerHTML = `
      <div class="output-toolbar">
        <div>
          <h2 style="margin:0;font-family:var(--font-display);font-size:1.1rem;">${renderTextWithMath(title)}</h2>
        </div>
        <div class="btn-row no-print">
          <button class="ghost-btn sm" data-act="copy" type="button">${escHtml(t('copyBtn'))}</button>
          <button class="ghost-btn sm" data-act="speak" type="button">${escHtml(t('speakBtn'))}</button>
          ${preferExcel
            ? `<button class="primary-btn sm" data-act="xlsx" type="button">Excel (.xlsx)</button>
               <button class="ghost-btn sm" data-act="docx" type="button">Word (.docx)</button>`
            : `<button class="primary-btn sm" data-act="docx" type="button">Word (.docx)</button>
               <button class="ghost-btn sm" data-act="xlsx" type="button">Excel (.xlsx)</button>`}
          <button class="ghost-btn sm" data-act="md" type="button">${escHtml(t('downloadMd'))}</button>
          <button class="ghost-btn sm" data-act="print" type="button">${escHtml(t('printAnswers').replace(' w/ Answers', '').replace('సమాధానాలతో ', '').replace('उत्तर सहित ', ''))}</button>
        </div>
      </div>
      <div class="md-body">${renderMarkdown(markdown)}</div>
      ${citations && citations.length ? `
        <div class="citations-bar" style="margin-top:16px;">
          <span class="hint-text" style="align-self:center;margin-right:4px;">${escHtml(t('sourcesUsed'))}:</span>
          ${citations.map((c) => `<span class="citation-chip">${escHtml(c.name || c)}</span>`).join('')}
        </div>
      ` : ''}
    `;
    card.querySelector('[data-act="copy"]').addEventListener('click', () => {
      navigator.clipboard?.writeText(convertLatexToPlain(markdown));
      showToast('Copied formatted text to clipboard', 'success');
    });
    card.querySelector('[data-act="speak"]').addEventListener('click', () => speakText(convertLatexToPlain(markdown)));
    card.querySelector('[data-act="xlsx"]').addEventListener('click', () => downloadExcelXlsx(title, markdown, docType));
    card.querySelector('[data-act="docx"]').addEventListener('click', () => downloadWordDocx(title, markdown));
    card.querySelector('[data-act="md"]').addEventListener('click', () => downloadFile(`${slugify(title)}.md`, convertLatexToPlain(markdown)));
    card.querySelector('[data-act="print"]').addEventListener('click', () => window.print());
    card.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  /* ---------- Saved Library ---------- */
  async function loadLibrary() {
    const listEl = $('#library-list');
    $('#library-viewer').classList.add('hidden');
    try {
      const qs = state.libraryFilter ? `?doc_type=${encodeURIComponent(state.libraryFilter)}` : '';
      const data = await apiFetch(`/api/artifacts${qs}`);
      const items = data.artifacts || [];
      if (!items.length) {
        listEl.innerHTML = `<div class="card" style="grid-column:1/-1;text-align:center;color:var(--text-muted);">${escHtml(t('emptyLibrary'))}</div>`;
        return;
      }
      listEl.innerHTML = items.map((art) => `
        <div class="card library-item">
          <div>
            <div class="q-meta-row" style="margin-bottom:6px;">
              <span class="meta-pill accent">${escHtml(art.doc_type.replace('_', ' '))}</span>
              <span class="meta-pill">${escHtml(art.language.toUpperCase())}</span>
              <span class="meta-pill">${escHtml(art.mode)}</span>
            </div>
            <h3>${escHtml(art.title)}</h3>
            <p>${new Date(art.created_at).toLocaleString()}</p>
          </div>
          <div class="btn-row">
            <button class="primary-btn sm" data-open-art="${escHtml(art.id)}" type="button">${escHtml(t('openBtn'))}</button>
            <button class="danger-btn sm" data-del-art="${escHtml(art.id)}" type="button">${escHtml(t('deleteBtn'))}</button>
          </div>
        </div>
      `).join('');

      listEl.querySelectorAll('[data-open-art]').forEach((btn) => {
        btn.addEventListener('click', () => openArtifact(btn.dataset.openArt));
      });
      listEl.querySelectorAll('[data-del-art]').forEach((btn) => {
        btn.addEventListener('click', async () => {
          try {
            await apiFetch(`/api/artifacts/${btn.dataset.delArt}`, { method: 'DELETE' });
            showToast('Deleted item', 'success');
            loadLibrary();
          } catch (err) {
            showToast(err.message, 'error');
          }
        });
      });
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  async function openArtifact(id) {
    try {
      const data = await apiFetch(`/api/artifacts/${id}`);
      const art = data.artifact;
      if (art.doc_type === 'quiz' && art.content_json) {
        switchView('quiz');
        openQuizInPlayer(art.content_json, art.content_markdown, false);
        return;
      }
      renderDocumentOutput(
        '#library-viewer',
        art.title,
        art.content_markdown,
        (art.source_names || []).map((n) => ({ name: n })),
        art.doc_type
      );
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  /* ---------- Settings & Drive Sync ---------- */
  async function saveCourseBasic() {
    await apiFetch('/api/settings', {
      method: 'PUT',
      body: JSON.stringify({
        course_title: $('#setting-course-title').value.trim(),
        drive_folder_url: $('#setting-drive-url').value.trim(),
        drive_api_key: $('#setting-drive-key').value.trim() || undefined,
      }),
    });
    $('#setting-drive-key').value = '';
    await loadConfig();
    showToast('Course settings saved', 'success');
  }

  async function handleDriveSync(e) {
    e.preventDefault();
    const url = $('#setting-drive-url').value.trim();
    if (!url) {
      showToast('Paste a Google Drive folder URL or ID first.', 'error');
      return;
    }
    const btn = $('#sync-drive-btn');
    const prev = btn.textContent;
    btn.disabled = true;
    btn.textContent = 'Syncing Drive...';
    try {
      if ($('#setting-course-title').value.trim() || $('#setting-drive-key').value.trim()) {
        await apiFetch('/api/settings', {
          method: 'PUT',
          body: JSON.stringify({
            course_title: $('#setting-course-title').value.trim() || undefined,
            drive_api_key: $('#setting-drive-key').value.trim() || undefined,
          }),
        });
        $('#setting-drive-key').value = '';
      }
      const res = await apiFetch('/api/drive/sync', {
        method: 'POST',
        body: JSON.stringify({ folder_url: url }),
      });
      showToast(`Synced "${res.folder_name}": ${res.indexed_count} files (${res.total_chunks} passages)!`, 'success');
      if (res.truncated) {
        const cap = res.max_files || 250;
        showToast(
          `Folder exceeded ${cap} files — only the first ${cap} were scanned. Sync a single course subfolder or raise MAX_DRIVE_FILES.`,
          'warning',
          8500
        );
      }
      await loadConfig();
      await loadSources();
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = prev;
    }
  }

  async function uploadFiles(files) {
    for (const file of files) {
      const formData = new FormData();
      formData.append('file', file);
      try {
        await apiFetch('/api/sources/upload', { method: 'POST', body: formData });
        showToast(`Uploaded ${file.name}`, 'success');
      } catch (err) {
        showToast(`${file.name}: ${err.message}`, 'error');
      }
    }
    await loadSources();
  }

  async function handleSaveLLMSettings(e) {
    e.preventDefault();
    const provider = $('#setting-provider').value;
    const model = $('#setting-custom-model').value.trim() || $('#setting-model').value;
    const body = {
      llm_provider: provider,
      llm_model: model,
    };
    const gk = $('#setting-groq-key').value.trim();
    const ok = $('#setting-openrouter-key').value.trim();
    const pin = $('#setting-teacher-pin').value.trim();
    if (gk) body.groq_api_key = gk;
    if (ok) body.openrouter_api_key = ok;
    if (pin) {
      body.teacher_pin = pin;
      state.teacherPin = pin;
      sessionStorage.setItem('vidya_pin', pin);
    }

    try {
      await apiFetch('/api/settings', { method: 'PUT', body: JSON.stringify(body) });
      $('#setting-groq-key').value = '';
      $('#setting-openrouter-key').value = '';
      $('#setting-teacher-pin').value = '';
      await loadConfig();
      showToast('AI model settings saved!', 'success');
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  async function handleTestLLM() {
    const btn = $('#test-llm-btn');
    btn.disabled = true;
    btn.textContent = 'Testing...';
    const provider = $('#setting-provider').value;
    const model = $('#setting-custom-model').value.trim() || $('#setting-model').value;
    const apiKey = provider === 'groq'
      ? $('#setting-groq-key').value.trim()
      : $('#setting-openrouter-key').value.trim();
    try {
      const res = await apiFetch('/api/settings/test-llm', {
        method: 'POST',
        body: JSON.stringify({ provider, model, api_key: apiKey || undefined }),
      });
      showToast(`Connected to ${res.provider} (${res.model})!`, 'success');
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = t('testConnectionBtn');
    }
  }

  /* ---------- Initialization & Event Binding ---------- */
  function bindEvents() {
    // Mode switches
    $$('.mode-btn').forEach((btn) => btn.addEventListener('click', () => applyMode(btn.dataset.mode)));
    $('#mobile-mode-toggle').addEventListener('click', () => {
      applyMode(state.mode === 'student' ? 'teacher' : 'student');
    });

    // Navigation
    $$('.nav-item, .bottom-tab').forEach((btn) => {
      btn.addEventListener('click', () => switchView(btn.dataset.view));
    });

    // Language
    $('#language-select').value = state.lang;
    $('#language-select').addEventListener('change', (e) => {
      state.lang = e.target.value;
      localStorage.setItem('vidya_lang', state.lang);
      document.documentElement.lang = state.lang;
      applyTranslations();
    });

    // Theme
    $('#theme-toggle').addEventListener('click', () => {
      applyTheme(state.theme === 'dark' ? 'light' : 'dark');
    });

    // Chat
    $('#chat-form').addEventListener('submit', handleChatSubmit);
    $('#clear-chat-btn').addEventListener('click', () => {
      state.chatHistory = [];
      renderChatEmptyState();
    });
    const chatInput = $('#chat-input');
    chatInput.addEventListener('input', () => {
      chatInput.style.height = 'auto';
      const next = Math.min(chatInput.scrollHeight, 140);
      chatInput.style.height = `${next}px`;
      chatInput.style.overflowY = chatInput.scrollHeight > 140 ? 'auto' : 'hidden';
    });
    chatInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        $('#chat-form').requestSubmit();
      }
    });
    setupVoiceInput();

    // Quiz
    $('#quiz-form').addEventListener('submit', handleQuizSubmit);

    // Teacher Studio
    $$('#doc-type-grid .doc-type-card').forEach((card) => {
      card.addEventListener('click', () => {
        $$('#doc-type-grid .doc-type-card').forEach((c) => c.classList.remove('active'));
        card.classList.add('active');
        state.studioDocType = card.dataset.docType;
        const isDiary = state.studioDocType === 'teaching_diary';
        const isCurricular = state.studioDocType === 'curricular_plan';
        $('#custom-type-group').classList.toggle('hidden', state.studioDocType !== 'custom');
        $('#diary-schedule-panel').classList.toggle('hidden', !(isDiary || isCurricular));
        $('#curricular-weeks-row').classList.toggle('hidden', !isCurricular);
        $('#schedule-panel-title').textContent = isCurricular
          ? 'Curricular Plan Weekly Schedule (16–18 Weeks)'
          : 'Teaching Diary Schedule & Calendar';
        $('#schedule-panel-sub').textContent = isCurricular
          ? 'Generates exact 11-column template matching your college sample (Excel .xlsx with merged headers & totals)'
          : 'Select syllabus, timetable, class days & non-working / on-duty dates';
        $('#diary-preview-btn').textContent = isCurricular ? 'Preview 16–18 Week Schedule' : 'Preview Working Days';
        $('#diary-preview-result').textContent = '';
      });
    });
    $('#diary-preview-btn')?.addEventListener('click', handleDiaryPreview);
    $('#studio-form').addEventListener('submit', handleStudioSubmit);

    // Close open multi-source pickers when clicking outside
    document.addEventListener('click', (e) => {
      if (!e.target.closest('.multi-picker')) {
        $$('.multi-picker.open').forEach((el) => {
          el.classList.remove('open');
          el.querySelector('.multi-picker-toggle')?.setAttribute('aria-expanded', 'false');
        });
      }
    });

    // Library filters
    $$('#library-filter-tabs .filter-pill').forEach((pill) => {
      pill.addEventListener('click', () => {
        $$('#library-filter-tabs .filter-pill').forEach((p) => p.classList.remove('active'));
        pill.classList.add('active');
        state.libraryFilter = pill.dataset.filter;
        loadLibrary();
      });
    });

    // Settings
    $('#save-course-btn').addEventListener('click', () => saveCourseBasic().catch((e) => showToast(e.message, 'error')));
    $('#drive-sync-form').addEventListener('submit', handleDriveSync);
    $('#refresh-sources-btn').addEventListener('click', loadSources);
    $('#setting-provider').addEventListener('change', (e) => populateModelOptions(e.target.value, ''));
    $('#llm-settings-form').addEventListener('submit', handleSaveLLMSettings);
    $('#test-llm-btn').addEventListener('click', handleTestLLM);

    // Upload
    const dz = $('#upload-dropzone');
    const fi = $('#file-upload-input');
    $('#browse-files-btn').addEventListener('click', () => fi.click());
    fi.addEventListener('change', () => {
      if (fi.files.length) uploadFiles(Array.from(fi.files));
      fi.value = '';
    });
    dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.classList.add('dragover'); });
    dz.addEventListener('dragleave', () => dz.classList.remove('dragover'));
    dz.addEventListener('drop', (e) => {
      e.preventDefault();
      dz.classList.remove('dragover');
      if (e.dataTransfer.files.length) uploadFiles(Array.from(e.dataTransfer.files));
    });

    // Preview Modal
    $('#modal-close-btn').addEventListener('click', () => $('#preview-modal').classList.add('hidden'));
    $('#modal-backdrop').addEventListener('click', () => $('#preview-modal').classList.add('hidden'));

    // PWA Install Prompt
    window.addEventListener('beforeinstallprompt', (e) => {
      e.preventDefault();
      state.deferredInstallPrompt = e;
      $('#install-app-btn').classList.remove('hidden');
    });
    $('#install-app-btn').addEventListener('click', async () => {
      if (!state.deferredInstallPrompt) return;
      state.deferredInstallPrompt.prompt();
      await state.deferredInstallPrompt.userChoice;
      state.deferredInstallPrompt = null;
      $('#install-app-btn').classList.add('hidden');
    });

    // Register Service Worker
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }
  }

  async function init() {
    applyTheme(state.theme);
    const params = new URLSearchParams(window.location.search);
    if (params.get('mode') === 'teacher' || params.get('mode') === 'student') {
      state.mode = params.get('mode');
    }
    bindEvents();
    applyMode(state.mode);
    const reqView = params.get('view');
    if (reqView && ['chat', 'quiz', 'studio', 'library', 'settings'].includes(reqView)) {
      if (!(state.mode === 'student' && (reqView === 'studio' || reqView === 'settings'))) {
        switchView(reqView);
      }
    }
    await loadConfig();
    await loadSources();
  }

  document.addEventListener('DOMContentLoaded', init);
})();
