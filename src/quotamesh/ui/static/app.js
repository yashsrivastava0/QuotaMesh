'use strict';
// Page switching and live updates. Pages switch without a reload; the address stays shareable.
{
  const main = document.getElementById('main');
  const live = document.getElementById('live');
  let current = null;

  function badges() {
    const numbers = {home: QM.attention(QM.state).filter(item => !QM.canWait(item)).length, keys: QM.secrets().length, projects: QM.projects().length};
    for (const badge of document.querySelectorAll('[data-badge]')) {
      const value = numbers[badge.dataset.badge] || 0;
      badge.textContent = value;
      badge.hidden = !value;
      badge.classList.toggle('alert', badge.dataset.badge === 'home');
    }
  }

  QM.render = () => {
    if (current !== location.pathname) {
      current = QM.views[location.pathname] ? location.pathname : '/';
      main.replaceChildren();
      QM.views[current].mount(main);
      document.title = QM.views[current].title + ' · QuotaMesh';
      for (const link of document.querySelectorAll('nav a')) {
        if (link.pathname === current) link.setAttribute('aria-current', 'page');
        else link.removeAttribute('aria-current');
      }
    }
    QM.views[current].update();
    QM.updateDrawer();
    badges();
  };

  QM.go = path => {
    if (path !== location.pathname) history.pushState(null, '', path);
    current = null;
    QM.render();
    window.scrollTo(0, 0);
    main.focus({preventScroll: true});
  };

  document.addEventListener('click', event => {
    const link = event.target.closest('a');
    if (!link || link.target || link.hash || link.origin !== location.origin || !QM.views[link.pathname]) return;
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.button) return;
    event.preventDefault();
    closeAll();
    QM.go(link.pathname);
  });
  const closeAll = () => { for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close(); };
  // Typing in a saved field again makes it a new draft, which a redraw must not overwrite.
  document.addEventListener('input', event => { delete event.target.dataset.done; }, true);
  // Back leaves the page, so whatever is open above it goes as well.
  window.addEventListener('popstate', () => { closeAll(); QM.render(); });
  document.addEventListener('keydown', event => {
    if (event.key !== '/' || event.ctrlKey || event.metaKey || document.activeElement.matches('input:not([type=checkbox]),textarea,select') || document.querySelector('dialog[open]')) return;
    event.preventDefault();
    if (!document.getElementById('search')) QM.go('/keys');
    document.getElementById('search').focus();
  });

  // A scan reports progress only when asked, so ask while one is running.
  let following = false;
  QM.followScan = async () => {
    if (following) return;
    following = true;
    try {
      do {
        await new Promise(resolve => setTimeout(resolve, 500));
        await QM.refresh();
      } while (QM.state.scan);
    } catch {
      // The next live update retries.
    } finally {
      following = false;
    }
  };

  let timer;
  const feed = new EventSource('/events');
  feed.addEventListener('activity', () => {
    clearTimeout(timer);
    timer = setTimeout(() => QM.refresh().catch(() => {}), 200);
  });
  let lost = false;
  feed.onopen = () => {
    live.textContent = QM.state.demo ? 'Demo with made-up keys' : 'Only on this computer';
    live.classList.remove('bad');
    if (lost) QM.refresh().catch(() => {});
    lost = false;
  };
  feed.onerror = () => {
    lost = true;
    live.textContent = 'QuotaMesh is not running';
    live.classList.add('bad');
  };
  window.addEventListener('pagehide', () => feed.close());
  // Returning with the Back button can revive a page whose feed was closed.
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });

  QM.render();
  if (QM.state.scan) QM.followScan();
}
