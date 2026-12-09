const categories = {
  '3d': ['Spatial', '空间场景'],
  lab: ['Experiments', '交互实验'],
  photo: ['Image × code', '图像 × 代码'],
  story: ['Stories', '视觉叙事'],
};

const element = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
};

/** Six bilingual topics per page; cache that page and animate only visible decks. */
export function createShowcaseGallery(container, { onOpen, onPlayingChange, warmupReady = Promise.resolve() } = {}) {
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const active = new Map();
  const previews = new Map();
  const failures = new Map();
  const topicsPerPage = 6;
  const paginationTop = element('nav', 'gallery-pagination gallery-pagination-top');
  const paginationBottom = element('nav', 'gallery-pagination gallery-pagination-bottom');
  container.before(paginationTop);
  container.after(paginationBottom);
  let currentPage = 1;
  let pageCount = 1;
  let renderOptions = { items: [], language: 'en', deckLanguage: 'all' };
  let playing = !reducedMotion.matches;
  let explicitPreference = false;
  let pending = null;
  let retryWake = null;
  let cardObserver;
  let previewObserver;
  let canWarm = false;
  warmupReady.finally(() => { canWarm = true; schedulePreviews(); });

  const modalOpen = () => Boolean(document.querySelector('dialog[open]'));
  const canPreview = () => playing && !document.hidden && !modalOpen();
  const previewUrl = item => item.previewUrl || item.url;
  const capacity = 12;
  const visibleTop = () => Math.min(window.innerHeight, Math.max(0, document.querySelector('.site-header')?.getBoundingClientRect().bottom || 0));
  const state = (preview, value, reason = '') => {
    preview.dataset.previewState = value;
    preview.dataset.previewReason = reason;
  };
  const viewportMetrics = (node, topBoundary = visibleTop()) => {
    const bounds = node.getBoundingClientRect();
    const width = Math.max(0, Math.min(bounds.right, window.innerWidth) - Math.max(bounds.left, 0));
    const height = Math.max(0, Math.min(bounds.bottom, window.innerHeight) - Math.max(bounds.top, topBoundary));
    const area = bounds.width * bounds.height;
    return {
      ratio: area > 0 ? width * height / area : 0,
      distance: Math.abs((bounds.top + bounds.bottom) / 2 - (topBoundary + window.innerHeight) / 2),
      warm: width > 0 && area > 0 && bounds.bottom > topBoundary - window.innerHeight / 2 && bounds.top < 1.5 * window.innerHeight,
      gap: Math.max(0, bounds.top - window.innerHeight, -bounds.bottom),
      top: bounds.top,
    };
  };

  function updateCounts() {
    container.dataset.previewActive = String(active.size);
    container.dataset.previewRunning = String([...active.values()].filter(session => session.ready && session.visible).length);
    container.dataset.previewCapacity = String(capacity);
  }

  function setVisibility(preview, session, value, force = false) {
    const visible = Boolean(value);
    const changed = session.visible !== visible;
    session.visible = visible;
    preview.dataset.previewRendering = session.ready ? (visible ? 'running' : 'paused') : 'initializing';
    if (changed || force) {
      session.frame.contentWindow?.postMessage({ type: 'code-to-live:preview-visibility', active: visible }, '*');
    }
  }

  function removePreview(preview, reason = 'outside-warm-range') {
    const session = active.get(preview);
    if (!session) return;
    active.delete(preview);
    clearTimeout(session.timeout);
    if (session.readyFrame !== null) cancelAnimationFrame(session.readyFrame);
    session.resizeObserver?.disconnect();
    preview.classList.remove('is-live', 'is-loading');
    state(preview, 'idle', reason);
    preview.dataset.previewRendering = 'paused';
    // Removing the browsing context releases its animation loops and WebGL scene.
    session.frame.remove();
  }

  function cancelScheduledWork() {
    if (pending !== null) cancelAnimationFrame(pending);
    pending = null;
    clearTimeout(retryWake);
    retryWake = null;
  }

  // A temporary pause retains the page's loaded scenes and their animation state.
  function stopPreview() {
    cancelScheduledWork();
    for (const [preview, session] of active) setVisibility(preview, session, false);
    updateCounts();
  }

  // Only page/render changes and failed loads dispose of browsing contexts.
  function destroyPreviews() {
    cancelScheduledWork();
    for (const preview of active.keys()) removePreview(preview, 'page-change');
    updateCounts();
  }

  function schedulePreviews() {
    if (!canPreview()) {
      stopPreview();
      return;
    }
    // Coalesce events without restarting the clock: continuous scrolling must
    // still create upcoming contexts on the next animation frame.
    if (pending === null) pending = requestAnimationFrame(reconcilePreviews);
  }

  function reconcilePreviews() {
    if (pending !== null) cancelAnimationFrame(pending);
    pending = null;
    if (!canPreview()) {
      stopPreview();
      return;
    }
    clearTimeout(retryWake);
    retryWake = null;
    let nextRetryAt = Infinity;
    let visibleCount = 0;
    const now = Date.now();
    const topBoundary = visibleTop();
    const candidates = [];
    for (const [preview, record] of previews) {
      if (!preview.isConnected) continue;
      const metrics = viewportMetrics(preview, topBoundary);
      if (metrics.ratio > 0) visibleCount += 1;
      const session = active.get(preview);
      if (session) {
        setVisibility(preview, session, metrics.ratio > 0);
        continue;
      }
      const failure = failures.get(previewUrl(record.item));
      if (failure?.blocked) {
        if (metrics.ratio === 0) failure.leftViewport = true;
        if (metrics.ratio > 0 && failure.attempts < 3 && (failure.leftViewport || now >= failure.retryAt)) {
          failure.blocked = false;
          failure.leftViewport = false;
        } else {
          state(preview, failure.reason, failure.attempts >= 3 ? 'retry-budget' : metrics.ratio > 0 ? 'backoff' : 'await-viewport');
          preview.dataset.previewFailures = String(failure.attempts);
          if (metrics.ratio > 0 && failure.attempts < 3) nextRetryAt = Math.min(nextRetryAt, failure.retryAt);
          continue;
        }
      }
      if (metrics.ratio > 0 || canWarm && (metrics.warm || record.priority)) candidates.push({ preview, ...record, ...metrics });
      else state(preview, 'idle', 'outside-warm-range');
    }
    const pairOrder = (a, b) =>
      a.pairId.localeCompare(b.pairId, 'en', { numeric: true }) ||
      (a.item.language === 'en' ? 0 : 1) - (b.item.language === 'en' ? 0 : 1);
    candidates.sort((a, b) => Number(b.ratio > 0) - Number(a.ratio > 0) || Number(b.priority) - Number(a.priority) ||
      (a.priority && b.priority ? pairOrder(a, b) : 0) ||
      Number(b.ratio > 0) - Number(a.ratio > 0) || a.gap - b.gap || pairOrder(a, b));
    for (const candidate of candidates) {
      if (active.size >= capacity) { state(candidate.preview, 'queued', 'capacity'); continue; }
      if (candidate.ratio === 0 && [...active.values()].filter(session => !session.ready).length >= 2) {
        state(candidate.preview, 'queued', 'preparing');
        continue;
      }
      startPreview(candidate.preview, candidate.item, candidate.ratio > 0);
    }
    updateCounts();
    container.dataset.previewVisible = String(visibleCount);
    container.dataset.previewReconciledAt = String(Date.now());
    if (Number.isFinite(nextRetryAt)) {
      // One bounded wake-up for visible failed loads; scrolling does not reset
      // their deadlines, and offscreen failures do not create a polling loop.
      retryWake = setTimeout(() => { retryWake = null; schedulePreviews(); }, Math.max(0, nextRetryAt - Date.now()));
    }
  }

  function markReady(preview, session) {
    if (active.get(preview) !== session) return;
    session.ready = true;
    clearTimeout(session.timeout);
    if (session.readyFrame !== null) cancelAnimationFrame(session.readyFrame);
    session.readyFrame = null;
    failures.delete(session.url);
    state(preview, 'live');
    preview.dataset.previewReadyAt = String(Date.now());
    preview.dataset.previewFailures = '0';
    preview.classList.remove('is-loading');
    preview.classList.add('is-live');
    setVisibility(preview, session, session.visible && canPreview(), true);
    updateCounts();
    schedulePreviews();
  }

  function startPreview(preview, item, visible) {
    const url = previewUrl(item);
    if (!canPreview() || active.has(preview) || active.size >= capacity || failures.get(url)?.blocked) return;
    const frame = element('iframe', 'deck-preview-frame');
    frame.setAttribute('sandbox', 'allow-scripts');
    frame.setAttribute('aria-hidden', 'true');
    frame.setAttribute('inert', '');
    frame.inert = true;
    frame.tabIndex = -1;
    frame.title = `${item.title || item.titleZh} — live preview`;
    frame.referrerPolicy = 'no-referrer';
    frame.style.pointerEvents = 'none';
    // Run the deck at its authored desktop size, then shrink the whole viewport.
    // A narrow iframe can trigger the deck's own responsive/canvas sizing twice.
    frame.width = '1280';
    frame.height = '720';
    frame.style.width = '1280px';
    frame.style.height = '720px';
    frame.style.transformOrigin = '0 0';
    frame.setAttribute('allow', "autoplay 'none'");

    const session = { preview, frame, url, visible, ready: false, loaded: false, readyFrame: null, timeout: null, resizeObserver: null };
    active.set(preview, session);
    state(preview, 'start', 'loading');
    preview.dataset.previewRendering = 'initializing';
    preview.dataset.previewStartedAt = String(Date.now());
    preview.dataset.previewFailures = String(failures.get(url)?.attempts || 0);
    delete preview.dataset.previewLoadedAt;
    delete preview.dataset.previewReadyAt;
    delete preview.dataset.runtimePaused;
    delete preview.dataset.runtimeFrameCount;
    const updateScale = () => {
      if (active.get(preview) !== session) return;
      frame.style.transform = `scale(${preview.clientWidth / 1280})`;
    };
    updateScale();
    if ('ResizeObserver' in window) {
      session.resizeObserver = new ResizeObserver(updateScale);
      session.resizeObserver.observe(preview);
    }
    preview.classList.add('is-loading');
    // Generated previews reveal only after their runtime confirms warmup. Older
    // full-deck exports without that bridge retain the two-frame load fallback.
    frame.addEventListener('load', () => {
      if (active.get(preview) !== session || session.ready) return;
      session.loaded = true;
      // The load deadline has been met. Busy rendering must not turn the
      // following two paint frames into a false network timeout.
      clearTimeout(session.timeout);
      preview.dataset.previewLoadedAt = String(Date.now());
      state(preview, 'start', item.previewUrl ? 'await-runtime-ready' : 'await-first-frame');
      setVisibility(preview, session, session.visible && canPreview(), true);
      if (item.previewUrl) {
        session.timeout = setTimeout(() => fail('warmup-timeout'), 15000);
        return;
      }
      session.readyFrame = requestAnimationFrame(() => {
        session.readyFrame = null;
        if (active.get(preview) !== session || session.ready) return;
        session.readyFrame = requestAnimationFrame(() => {
          session.readyFrame = null;
          markReady(preview, session);
        });
      });
    }, { once: true });
    const fail = reason => {
      if (active.get(preview) !== session || session.ready || (reason === 'timeout' && session.loaded)) return;
      const attempts = (failures.get(url)?.attempts || 0) + 1;
      failures.set(url, { attempts, reason, blocked: true, leftViewport: viewportMetrics(preview).ratio === 0, retryAt: Date.now() + (attempts === 1 ? 2000 : 5000) });
      removePreview(preview);
      state(preview, reason, attempts >= 3 ? 'retry-budget' : 'backoff');
      preview.dataset.previewFailures = String(attempts);
      preview.dataset.previewFailedAt = String(Date.now());
      schedulePreviews();
    };
    frame.addEventListener('error', () => fail('error'), { once: true });
    session.timeout = setTimeout(() => fail('timeout'), 30000);
    const src = new URL(url, document.baseURI);
    src.searchParams.set('preview', '1');
    if (item.previewSha256) src.searchParams.set('v', item.previewSha256.slice(0, 12));
    frame.src = src.href;
    preview.insertBefore(frame, preview.querySelector('.deck-open'));
    setVisibility(preview, session, visible, true);
  }

  function updatePlaying(value) {
    const next = Boolean(value);
    const changed = playing !== next;
    playing = next;
    if (playing) schedulePreviews();
    else stopPreview();
    if (changed) onPlayingChange?.(playing);
  }

  function setPlaying(value) {
    explicitPreference = true;
    if (value) failures.clear();
    updatePlaying(value);
  }

  function changePage(nextPage) {
    if (nextPage === currentPage || nextPage < 1 || nextPage > pageCount) return;
    currentPage = nextPage;
    render(renderOptions);
    // Keep navigation in the collection, never at the page's hero. Instant
    // scrolling also avoids the global smooth-scroll rule delaying playback.
    const toolbar = document.querySelector('.collection-toolbar') || paginationTop;
    toolbar.scrollIntoView({ behavior: 'instant', block: 'start' });
    paginationTop.querySelector('[aria-current="page"]')?.focus({ preventScroll: true });
    schedulePreviews();
  }

  function renderPagination(language) {
    const chinese = language === 'zh';
    for (const [nav, position] of [[paginationTop, 'top'], [paginationBottom, 'bottom']]) {
      nav.hidden = pageCount <= 1;
      nav.setAttribute('aria-label', chinese ? `案例分页，${position === 'top' ? '上方' : '下方'}` : `Showcase pages, ${position}`);
      const button = (page, text, className, disabled = false) => {
        const node = element('button', className, text);
        node.type = 'button';
        node.dataset.galleryPage = String(page);
        node.disabled = disabled;
        node.addEventListener('click', () => changePage(page));
        return node;
      };
      const pages = element('div', 'gallery-pagination-pages');
      for (let page = 1; page <= pageCount; page += 1) {
        const node = button(page, String(page), 'gallery-pagination-page');
        node.setAttribute('aria-label', chinese ? `第${page}页` : `Page ${page}`);
        if (page === currentPage) node.setAttribute('aria-current', 'page');
        pages.append(node);
      }
      nav.replaceChildren(
        button(Math.max(1, currentPage - 1), chinese ? '上一页' : 'Prev', 'gallery-pagination-prev', currentPage === 1),
        pages,
        button(Math.min(pageCount, currentPage + 1), chinese ? '下一页' : 'Next', 'gallery-pagination-next', currentPage === pageCount),
      );
    }
  }

  function render({ items = [], language = 'en', deckLanguage = 'all' } = {}) {
    renderOptions = { items, language, deckLanguage };
    destroyPreviews();
    cardObserver?.disconnect();
    previewObserver?.disconnect();
    previews.clear();
    const isChinese = language === 'zh';
    const tr = (en, zh) => isChinese ? zh : en;
    const pairs = new Map();
    for (const item of items) {
      const pairId = item.pairId || item.id.replace(/_(en|zh)$/, '');
      if (!pairs.has(pairId)) pairs.set(pairId, []);
      pairs.get(pairId).push(item);
    }
    const collection = [...pairs]
      .sort(([a], [b]) => a.localeCompare(b, 'en', { numeric: true }))
      .map(([pairId, versions]) => [pairId, versions
        .filter(item => deckLanguage === 'all' || item.language === deckLanguage)
        .sort((a, b) => (a.language === 'en' ? 0 : 1) - (b.language === 'en' ? 0 : 1))])
      .filter(([, versions]) => versions.length);
    const topicCount = collection.length;
    const deckCount = collection.reduce((count, [, versions]) => count + versions.length, 0);
    pageCount = Math.max(1, Math.ceil(topicCount / topicsPerPage));
    currentPage = Math.min(currentPage, pageCount);
    const pagePairs = collection.slice((currentPage - 1) * topicsPerPage, currentPage * topicsPerPage);
    const fragment = document.createDocumentFragment();
    for (const [topicIndex, [pairId, visible]] of pagePairs.entries()) {
      const shared = visible[0];
      const title = (isChinese ? shared.titleZh : shared.title) || shared.title || shared.titleZh;
      const description = (isChinese ? shared.descriptionZh : shared.description) || shared.description || '';
      const card = element('article', 'pair-card');
      card.dataset.pairId = pairId;
      const header = element('div', 'pair-card-header');
      const meta = element('div', 'pair-card-meta');
      meta.append(
        element('span', 'pair-card-category', categories[shared.category]?.[isChinese ? 1 : 0] || shared.category),
        element('span', 'pair-card-versions', tr(`${visible.length} ${visible.length === 1 ? 'VERSION' : 'VERSIONS'}`, `${visible.length} 个版本`)),
      );
      header.append(meta, element('h3', 'pair-card-title', title), element('p', 'pair-card-description', description));
      const pair = element('div', `deck-pair${visible.length === 1 ? ' single-version' : ''}`);
      for (const item of visible) {
        const preview = element('div', 'deck-preview');
        preview.dataset.id = item.id;
        preview.dataset.language = item.language;
        state(preview, 'idle', 'not-selected');
        preview.dataset.previewRendering = 'paused';
        const cover = element('img', 'deck-cover');
        cover.src = new URL(item.cover, document.baseURI).href;
        cover.alt = tr(`Actual ${item.language === 'zh' ? 'Chinese' : 'English'} slide from ${title}`, `${title}的${item.language === 'zh' ? '中文' : '英文'}演示截图`);
        cover.width = item.coverWidth || 1280;
        cover.height = item.coverHeight || 720;
        cover.loading = 'lazy';
        cover.decoding = 'async';
        const live = element('span', 'deck-live-label', tr('LIVE PREVIEW', '实时预览'));
        live.setAttribute('aria-hidden', 'true');
        const button = element('button', 'deck-open');
        button.type = 'button';
        button.dataset.id = item.id;
        button.setAttribute('aria-label', tr(`Open ${title}, ${item.language === 'zh' ? 'Chinese' : 'English'}, ${item.pages} interactive slides`, `打开${title}，${item.language === 'zh' ? '中文' : '英文'}，${item.pages}页交互演示`));
        const play = element('span', 'deck-play', '↗');
        play.setAttribute('aria-hidden', 'true');
        button.append(play, element('span', 'deck-open-label', tr('Explore deck', '打开演示')));
        button.addEventListener('click', () => {
          stopPreview();
          onOpen?.(item, button);
        });
        preview.append(cover, element('span', 'deck-language', item.language === 'zh' ? '中文' : 'EN'), element('span', 'deck-pages', tr(`${String(item.pages).padStart(2, '0')} SLIDES`, `${item.pages} 页`)), live, button);
        // The first four themes, beginning with the star and black-hole pair,
        // load at data render even while the visitor is still at the hero.
        previews.set(preview, { item, pairId, priority: currentPage === 1 && topicIndex < 4 });
        pair.append(preview);
      }
      card.append(header, pair);
      fragment.append(card);
    }
    if (!topicCount) fragment.append(element('p', 'empty-state', tr('No presentations are available in this language.', '当前语言下暂无演示。')));
    container.replaceChildren(fragment);
    container.dataset.galleryPage = String(currentPage);
    container.dataset.galleryPageCount = String(pageCount);
    renderPagination(language);
    if ('IntersectionObserver' in window) {
      cardObserver = new IntersectionObserver(entries => {
        for (const entry of entries) {
          if (entry.isIntersecting) entry.target.classList.add('is-visible');
        }
      }, { threshold: 0.05 });
      previewObserver = new IntersectionObserver(schedulePreviews, {
        rootMargin: `${window.innerHeight / 2}px 0px`, threshold: [0, 0.25, 1],
      });
      container.querySelectorAll('.pair-card').forEach(card => cardObserver.observe(card));
      container.querySelectorAll('.deck-preview').forEach(preview => previewObserver.observe(preview));
    } else {
      container.querySelectorAll('.pair-card').forEach(card => card.classList.add('is-visible'));
    }
    reconcilePreviews();
    return { deckCount, topicCount };
  }

  window.addEventListener('scroll', schedulePreviews, { passive: true });
  window.addEventListener('resize', schedulePreviews, { passive: true });
  document.addEventListener('visibilitychange', schedulePreviews);
  reducedMotion.addEventListener('change', event => {
    if (!explicitPreference) updatePlaying(!event.matches);
  });
  // Both opening and closing any dialog suspend/resume eligible visible previews.
  const modalObserver = new MutationObserver(schedulePreviews);
  modalObserver.observe(document.documentElement, { subtree: true, attributes: true, attributeFilter: ['open'] });

  window.addEventListener('message', event => {
    const message = event.data;
    if (message?.type !== 'code-to-live:preview-ready' && message?.type !== 'code-to-live:preview-state') return;
    for (const [preview, session] of active) {
      // Sandboxed decks have an opaque origin; trust the exact current window,
      // never a wildcard origin or a message from a previously removed iframe.
      if (event.source === session.frame.contentWindow) {
        if (message.type === 'code-to-live:preview-ready') markReady(preview, session);
        else if (typeof message.paused === 'boolean' && Number.isFinite(message.frameCount) && message.frameCount >= 0) {
          // Runtime acknowledgements are diagnostics, not playback instructions.
          preview.dataset.runtimePaused = String(message.paused);
          preview.dataset.runtimeFrameCount = String(message.frameCount);
        }
        break;
      }
    }
  });

  return { render, stopPreview, setPlaying, isPlaying: () => playing };
}
