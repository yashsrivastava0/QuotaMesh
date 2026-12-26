'use strict';
// Page switching and live updates. Pages switch without a reload; the address stays shareable.
{
  const main = document.getElementById('main');
  const live = document.getElementById('live');
  let current = null;

  // Paired computers, and phones that stay connected.
  const devices = () => (QM.state.sharing?.devices.length || 0) + (QM.state.sharing?.phones?.length || 0);

  function badges() {
    const issues = QM.attention(QM.state).length;
    const numbers = {home: issues, keys: QM.state.keys.length, projects: QM.state.projects.length, devices: devices()};
    for (const badge of document.querySelectorAll('[data-badge]')) {
      const value = numbers[badge.dataset.badge] || 0;
      badge.textContent = value;
      badge.hidden = !value;
      badge.classList.toggle('alert', badge.dataset.badge === 'home');
    }
  }

  let lost = true;
  function note() {
    if (lost) return;
    const shared = devices();
    live.textContent = QM.state.demo ? 'Demo with made-up keys' : shared ? `Shared with ${QM.count(shared, 'device')}` : 'Only on this computer';
    live.classList.remove('bad');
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
    QM.updateDevices();
    badges();
    note();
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
    for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
    QM.go(link.pathname);
  });
  window.addEventListener('popstate', () => QM.render());
  document.addEventListener('keydown', event => {
    if (event.key !== '/' || event.ctrlKey || event.metaKey || document.activeElement.matches('input,textarea,select') || document.querySelector('dialog[open]')) return;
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
  let dropped = false;
  feed.onopen = () => {
    lost = false;
    note();
    if (dropped) QM.refresh().catch(() => {});
    dropped = false;
  };
  feed.onerror = () => {
    lost = dropped = true;
    live.textContent = 'QuotaMesh is not running';
    live.classList.add('bad');
  };
  window.addEventListener('pagehide', () => feed.close());
  // Returning with the Back button can revive a page whose feed was closed.
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });

  QM.render();
  if (QM.state.scan) QM.followScan();
}
