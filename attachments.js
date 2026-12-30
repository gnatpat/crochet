// Files attached to patterns: the list, the offline copies, and the viewer that
// opens over the counting screen. The server decides what is attached (its list
// arrives with every sync); this only remembers the last answer.
window.createAttachments = function (deps) {
  'use strict';
  const { el, clear, makeScrim, loadSyncCfg, syncEnabled, syncNow, navigate } = deps;
  const PDFJS = 'vendor/pdfjs-6.5.438/';
  const LIST_KEY = 'wooble:files';        // { projectId: [{ id, name, type, size }] }
  const PLACE_KEY = 'wooble:filePlaces';  // { fileId: where it was last looked at }
  const LAST_KEY = 'wooble:lastFile';     // { projectId: fileId }
  const CACHE = 'crochet-files';
  const MAX_BYTES = 30 * 1024 * 1024;

  function read(key) {
    try { return JSON.parse(localStorage.getItem(key)) || {}; } catch (e) { return {}; }
  }
  function write(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* storage full */ }
  }
  function remember(key, id, value) { const all = read(key); all[id] = value; write(key, all); }

  // ---- The list ----
  let version = 0;  // bumped by a change made here, so an older sync reply can't undo it
  const listeners = new Set();
  function list(projectId) { return read(LIST_KEY)[projectId] || []; }
  function setList(projectId, files) {
    version++;
    remember(LIST_KEY, projectId, files);
    listeners.forEach(fn => fn());
  }
  function receive(all, versionWhenAsked) {
    if (!all || versionWhenAsked !== version) return;
    write(LIST_KEY, all);
    listeners.forEach(fn => fn());
    prune(all);
  }

  // ---- Server and offline copies ----
  function api(path) { return loadSyncCfg().server.replace(/\/$/, '') + '/api/' + path; }
  function fileUrl(file) { return api('files/' + file.id + '/' + encodeURIComponent(file.name)); }
  function cacheKey(id) { return new URL('offline-file/' + id, document.baseURI).href; }
  function openCache() {
    return 'caches' in window ? caches.open(CACHE).catch(() => null) : Promise.resolve(null);
  }
  async function keep(file, blob) {
    const cache = await openCache();
    if (cache) await cache.put(cacheKey(file.id), new Response(blob)).catch(() => {});
  }
  async function prune(all) {
    const cache = await openCache();
    if (!cache) return;
    const wanted = new Set(Object.values(all).flat().map(f => cacheKey(f.id)));
    for (const req of await cache.keys()) if (!wanted.has(req.url)) cache.delete(req);
  }
  async function problem(res) {
    const body = await res.json().catch(() => null);
    return new Error((body && typeof body.detail === 'string' && body.detail) || 'the server said ' + res.status);
  }
  async function load(file, onProgress) {
    const cache = await openCache();
    const kept = cache && await cache.match(cacheKey(file.id));
    if (kept) return new Blob([await kept.blob()], { type: file.type });
    const res = await fetch(fileUrl(file));
    if (!res.ok) throw await problem(res);
    const parts = [], reader = res.body.getReader();
    for (let got = 0; ;) {
      const { done, value } = await reader.read();
      if (done) break;
      parts.push(value);
      onProgress(got += value.length);
    }
    const blob = new Blob(parts, { type: file.type });
    keep(file, blob);
    return blob;
  }
  async function upload(projectId, file) {
    if (file.size > MAX_BYTES) throw new Error('it is over 30 MB');
    // A pattern made just now may not have reached the server yet.
    const synced = await syncNow();
    if (!synced.ok) throw new Error(synced.error || 'sync is off');
    const res = await fetch(api('projects/' + encodeURIComponent(projectId) + '/files?name=' + encodeURIComponent(file.name)), {
      method: 'POST',
      headers: { 'X-Sync-Key': loadSyncCfg().key, 'Content-Type': 'application/octet-stream' },
      body: file,
    });
    if (!res.ok) throw await problem(res);
    const reply = await res.json();
    await keep(reply.added, file);
    setList(projectId, reply.attachments);
  }
  async function remove(projectId, file) {
    const res = await fetch(api('files/' + file.id), {
      method: 'DELETE', headers: { 'X-Sync-Key': loadSyncCfg().key },
    });
    if (!res.ok && res.status !== 404) throw await problem(res);
    setList(projectId, list(projectId).filter(f => f.id !== file.id));
    const cache = await openCache();
    if (cache) cache.delete(cacheKey(file.id));
  }

  function sizeLabel(bytes) {
    return bytes < 1024 * 1024 ? Math.max(1, Math.round(bytes / 1024)) + ' KB' : (bytes / 1024 / 1024).toFixed(1) + ' MB';
  }

  // ---- The list drawer ----
  function openDrawer(projectId) {
    const scrim = makeScrim();
    const close = () => scrim.remove();
    const items = el('div', { class: 'stack' });
    const status = el('div', { class: 'muted', style: 'font-size:13px;min-height:1.2em', role: 'status' });
    const input = el('input', {
      type: 'file', multiple: '', style: 'display:none',
      accept: 'application/pdf,image/jpeg,image/png,image/webp,image/gif',
    });
    const addBtn = el('button', { class: 'btn', onclick: () => input.click() }, '＋ Add PDF or photo');
    input.addEventListener('change', async () => {
      addBtn.disabled = true;
      const failed = [];
      for (const file of [...input.files]) {
        status.textContent = 'Uploading ' + file.name + '…';
        try { await upload(projectId, file); } catch (e) { failed.push(file.name + ' was not added: ' + e.message); }
        paint();
      }
      input.value = '';
      addBtn.disabled = false;
      status.textContent = failed.join('\n');
    });
    function paint() {
      clear(items);
      const files = list(projectId);
      if (!files.length) items.appendChild(el('div', { class: 'muted' }, 'Nothing attached yet.'));
      for (const file of files) {
        items.appendChild(el('div', { class: 'row' },
          el('button', { class: 'btn secondary file-item', onclick: () => { close(); openViewer(projectId, file); } },
            file.name, el('span', { class: 'muted' }, ' ' + sizeLabel(file.size))),
          el('button', { class: 'icon-btn', title: 'Remove ' + file.name, onclick: async () => {
            if (!confirm('Remove "' + file.name + '"?')) return;
            try { await remove(projectId, file); status.textContent = ''; }
            catch (e) { status.textContent = 'Not removed: ' + e.message; }
            paint();
          } }, '🗑')));
      }
    }
    paint();
    const on = syncEnabled(loadSyncCfg());
    scrim.appendChild(el('div', { class: 'drawer' },
      el('h3', null, '📎 Attachments'),
      items,
      on ? addBtn : el('div', { class: 'muted' }, 'Attachments are kept on the sync server, so they need sync turned on.'),
      on ? null : el('button', { class: 'btn', onclick: () => { close(); navigate('#/sync'); } }, 'Sync settings'),
      input, status,
      el('button', { class: 'btn secondary', onclick: close }, 'Close')));
    document.body.appendChild(scrim);
  }

  // 📎 for the counting screen: straight to the file last looked at.
  function button(projectId) {
    const btn = el('button', { class: 'icon-btn', title: 'Attachments', onclick: () => {
      const files = list(projectId);
      if (!files.length) return openDrawer(projectId);
      const last = read(LAST_KEY)[projectId];
      openViewer(projectId, files.find(f => f.id === last) || files[0]);
    } }, '📎');
    const paint = () => { btn.style.opacity = list(projectId).length ? '' : '0.45'; };
    paint();
    listeners.add(paint);
    return { el: btn, cleanup: () => listeners.delete(paint) };
  }

  // ---- The viewer ----
  let pdfjs = null;
  function loadPdfjs() {
    if (!pdfjs) pdfjs = (async () => {
      const base = new URL(PDFJS, document.baseURI).href;
      const lib = await import(base + 'pdf.min.mjs');
      globalThis.pdfjsLib = lib;  // where pdf_viewer.mjs looks for it
      const viewer = await import(base + 'pdf_viewer.mjs');
      lib.GlobalWorkerOptions.workerSrc = base + 'pdf.worker.min.mjs';
      await new Promise((resolve, reject) => {
        document.head.appendChild(el('link', {
          rel: 'stylesheet', href: base + 'pdf_viewer.css', onload: resolve, onerror: reject,
        }));
      });
      return { base, lib, viewer };
    })().catch(e => { pdfjs = null; throw e; });
    return pdfjs;
  }

  // Both kinds of file give the viewer: zoom(factor, origin), and optionally
  // find(text, again, backwards) and destroy().
  async function showPdf(blob, body, { place, savePlace, setPage, setFound }) {
    const { base, lib, viewer: V } = await loadPdfjs();
    const pages = el('div', { class: 'pdfViewer' });
    const scroll = el('div', { class: 'viewer-scroll', tabindex: '0' }, pages);
    const task = lib.getDocument({
      data: await blob.arrayBuffer(), isEvalSupported: false,
      cMapUrl: base + 'cmaps/', cMapPacked: true, standardFontDataUrl: base + 'standard_fonts/',
      wasmUrl: base + 'wasm/', iccUrl: base + 'iccs/',
    });
    let doc;
    try { doc = await task.promise; } catch (e) {
      throw new Error(e && e.name === 'PasswordException' ? 'It is password protected. Try ↗ to open it outside the app.' : 'It could not be read as a PDF.');
    }
    clear(body);
    body.appendChild(scroll);
    const eventBus = new V.EventBus();
    const linkService = new V.PDFLinkService({ eventBus, externalLinkTarget: V.LinkTarget.BLANK });
    const findController = new V.PDFFindController({ eventBus, linkService });
    const pdf = new V.PDFViewer({
      container: scroll, viewer: pages, eventBus, linkService, findController,
      removePageBorders: true, imageResourcesPath: base + 'images/',
      annotationMode: lib.AnnotationMode.ENABLE,
    });
    linkService.setViewer(pdf);
    let settled = false;
    eventBus.on('pagesinit', () => {
      pdf.currentScaleValue = 'page-width';
      if (place && place.page <= doc.numPages) {
        if (place.scale !== 'page-width') pdf.currentScale = place.scale;
        pdf.scrollPageIntoView({
          pageNumber: place.page, destArray: [null, { name: 'XYZ' }, place.left, place.top, null], allowNegativeOffset: true,
        });
      }
      settled = true;
      setPage((place && place.page) || 1, doc.numPages);
    });
    eventBus.on('updateviewarea', ({ location: at }) => {
      if (!settled) return;
      setPage(pdf.currentPageNumber, doc.numPages);
      savePlace({
        page: at.pageNumber, left: at.left, top: at.top,
        scale: pdf.currentScaleValue === 'page-width' ? 'page-width' : pdf.currentScale,
      });
    });
    const showFound = ({ matchesCount }) => setFound(matchesCount);
    eventBus.on('updatefindmatchescount', showFound);
    eventBus.on('updatefindcontrolstate', showFound);
    const refit = () => { if (pdf.currentScaleValue === 'page-width') pdf.currentScaleValue = 'page-width'; };
    window.addEventListener('resize', refit);
    pdf.setDocument(doc);
    linkService.setDocument(doc, null);
    return {
      scroll,
      zoom(factor, origin) {
        const to = Math.min(8, Math.max(0.25, pdf.currentScale * factor));
        const before = pdf.currentScale;
        pdf.updateScale({ scaleFactor: to / before, drawingDelay: 300, origin });
        return pdf.currentScale !== before;
      },
      find(query, again, backwards) {
        eventBus.dispatch('find', {
          source: window, type: again ? 'again' : '', query, caseSensitive: false,
          entireWord: false, highlightAll: true, findPrevious: !!backwards, matchDiacritics: false,
        });
      },
      destroy() { window.removeEventListener('resize', refit); pdf.setDocument(null); task.destroy(); },
    };
  }

  async function showImage(blob, body, { place, savePlace }) {
    const src = URL.createObjectURL(blob);
    const img = el('img', { src, alt: '', class: 'viewer-image' });
    const scroll = el('div', { class: 'viewer-scroll', tabindex: '0' }, img);
    try { await img.decode(); } catch (e) { URL.revokeObjectURL(src); throw new Error('It could not be shown as a picture.'); }
    clear(body);
    body.appendChild(scroll);
    let width = (place && place.width) || 1;
    const size = () => { img.style.width = width * 100 + '%'; };
    size();
    if (place) { scroll.scrollLeft = place.x * scroll.scrollWidth; scroll.scrollTop = place.y * scroll.scrollHeight; }
    const save = () => savePlace({ width, x: scroll.scrollLeft / scroll.scrollWidth, y: scroll.scrollTop / scroll.scrollHeight });
    scroll.addEventListener('scroll', save);
    return {
      scroll,
      zoom(factor, origin) {
        const before = width;
        width = Math.min(8, Math.max(0.5, width * factor));
        const [x, y] = origin || [scroll.clientWidth / 2, scroll.clientHeight / 2];
        const left = (scroll.scrollLeft + x) * width / before - x, top = (scroll.scrollTop + y) * width / before - y;
        size();
        scroll.scrollLeft = left; scroll.scrollTop = top;
        save();
        return width !== before;
      },
      destroy() { URL.revokeObjectURL(src); },
    };
  }

  // Pinch, and ctrl + wheel, zoom the page rather than the whole app.
  function zoomGestures(shown) {
    const { scroll } = shown;
    const at = (x, y) => { const r = scroll.getBoundingClientRect(); return [x - r.left, y - r.top]; };
    const spread = ([a, b]) => Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
    let last = 0;
    scroll.addEventListener('touchstart', (e) => { last = e.touches.length === 2 ? spread(e.touches) : 0; }, { passive: true });
    scroll.addEventListener('touchmove', (e) => {
      if (e.touches.length !== 2 || !last) return;
      e.preventDefault();
      const [a, b] = e.touches, now = spread(e.touches);
      // Keep the old spread while the change is too small to show, so slow pinches add up.
      if (shown.zoom(now / last, at((a.clientX + b.clientX) / 2, (a.clientY + b.clientY) / 2))) last = now;
    }, { passive: false });
    scroll.addEventListener('wheel', (e) => {
      if (!e.ctrlKey) return;
      e.preventDefault();
      shown.zoom(e.deltaY < 0 ? 1.1 : 1 / 1.1, at(e.clientX, e.clientY));
    }, { passive: false });
  }

  let teardown = null;  // set while the viewer is open
  window.addEventListener('popstate', () => { if (teardown) teardown(); });

  function openViewer(projectId, first) {
    if (teardown) return;
    const app = document.getElementById('app');
    let shown = null, opening = 0;
    const close = () => history.back();  // the popstate above does the closing

    const body = el('div', { class: 'viewer-body' });
    const pageLabel = el('div', { class: 'viewer-page' });
    const picker = el('select', { class: 'viewer-name', title: 'File' });
    const files = list(projectId);
    for (const f of files) picker.appendChild(el('option', { value: f.id }, f.name));
    picker.addEventListener('change', () => show(files.find(f => f.id === picker.value)));
    const native = el('a', { class: 'icon-btn', target: '_blank', rel: 'noopener', title: 'Open outside the app' }, '↗');
    const zoomOut = el('button', { class: 'icon-btn', title: 'Zoom out', onclick: () => shown && shown.zoom(1 / 1.25) }, '−');
    const zoomIn = el('button', { class: 'icon-btn', title: 'Zoom in', onclick: () => shown && shown.zoom(1.25) }, '+');

    const findInput = el('input', { type: 'search', placeholder: 'Find in PDF', enterkeyhint: 'search' });
    const findCount = el('span', { class: 'muted', role: 'status' });
    const find = (again, backwards) => {
      if (!shown || !shown.find) return;
      if (!findInput.value) findCount.textContent = '';
      shown.find(findInput.value, again, backwards);
    };
    findInput.addEventListener('input', () => find(false));
    findInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') find(true, e.shiftKey); });
    const findBar = el('div', { class: 'viewer-find hidden' }, findInput, findCount,
      el('button', { class: 'icon-btn', title: 'Previous match', onclick: () => find(true, true) }, '↑'),
      el('button', { class: 'icon-btn', title: 'Next match', onclick: () => find(true) }, '↓'));
    const findBtn = el('button', { class: 'icon-btn', title: 'Find', onclick: () => {
      findBar.classList.toggle('hidden');
      if (!findBar.classList.contains('hidden')) return findInput.focus();
      findInput.value = '';
      find(false);
    } }, '🔍');

    const overlay = el('div', { class: 'viewer', role: 'dialog', 'aria-label': 'Attachment' },
      el('div', { class: 'viewer-bar' },
        el('button', { class: 'icon-btn', title: 'Back to counting', onclick: close }, '✕'),
        picker, findBtn, zoomOut, zoomIn, native),
      findBar, body, pageLabel);

    async function show(file) {
      const turn = ++opening;
      if (shown) { shown.destroy(); shown = null; }
      picker.value = file.id;
      native.href = fileUrl(file);
      remember(LAST_KEY, projectId, file.id);
      pageLabel.textContent = '';
      findInput.value = ''; findCount.textContent = '';
      findBar.classList.add('hidden');
      const isPdf = file.type === 'application/pdf';
      findBtn.classList.toggle('hidden', !isPdf);
      const message = (text) => { clear(body); body.appendChild(el('div', { class: 'viewer-message' }, text)); };
      message('Opening…');
      try {
        const blob = await load(file, (got) => {
          if (turn === opening) message('Downloading ' + sizeLabel(got) + ' of ' + sizeLabel(file.size) + '…');
        });
        if (turn !== opening) return;
        const result = await (isPdf ? showPdf : showImage)(blob, body, {
          place: read(PLACE_KEY)[file.id],
          savePlace: (p) => { if (turn === opening) remember(PLACE_KEY, file.id, p); },
          setPage: (n, of) => { if (turn === opening) pageLabel.textContent = n + ' / ' + of; },
          setFound: (m) => { findCount.textContent = !findInput.value ? '' : m && m.total ? m.current + '/' + m.total : 'none'; },
        });
        if (turn !== opening) { result.destroy(); return; }
        shown = result;
        zoomGestures(shown);
        shown.scroll.focus({ preventScroll: true });
      } catch (e) {
        if (turn !== opening) return;
        message(e instanceof TypeError
          ? "Couldn't reach the server, and this file hasn't been opened on this device before."
          : "Couldn't open this file. " + e.message);
      }
    }

    const onEscape = (e) => { if (e.key === 'Escape') close(); };
    teardown = () => {
      teardown = null;
      opening++;
      if (shown) shown.destroy();
      document.removeEventListener('keydown', onEscape);
      overlay.remove();
      app.inert = false;
    };
    document.addEventListener('keydown', onEscape);
    app.inert = true;  // or Space would still press the big button behind
    history.pushState({ viewer: true }, '');
    document.body.appendChild(overlay);
    show(first);
  }

  return { list, receive, version: () => version, button, openDrawer };
};
