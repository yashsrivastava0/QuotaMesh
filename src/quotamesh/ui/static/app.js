'use strict';
// Page switching and live updates. Pages switch without a reload; the address stays shareable.
{
  const {h} = QM;
  const main = document.getElementById('main');
  const quick = document.getElementById('quick');
  let listed = '';
  const live = document.getElementById('live');
  let current = null;

  const devices = () => (QM.state.sharing?.devices || []).length + (QM.state.sharing?.phones || []).length;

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

  // Smart lists in the sidebar: the keys that need a person, and each owner's.
  function lists() {
    const {keys, owners} = QM.state;
    const count = test => keys.filter(test).length;
    const smart = [
      [h('span', {class: 'dot attention'}), 'Needs attention', {state: 'attention'}, count(key => ['rejected', 'no_credit', 'blocked'].includes(key.state))],
      [h('span', {class: 'dot working'}), 'Working', {state: 'working'}, count(key => key.state === 'working')],
      [QM.icon('pin'), 'Pinned', {pinned: true}, count(key => key.pinned)],
    ].filter(row => row[3] > 0);
    const projects = name => QM.count(QM.state.projects.filter(project => project.owner === name).length, 'project');
    const paid = owners.map(name => [QM.icon('user'), name, {owner: name}, count(key => key.owner === name), projects(name)]);
    const now = JSON.stringify([...smart, ...paid].map(row => [row[1], row[3], row[4]]));
    if (now === listed) return;
    listed = now;
    const row = ([mark, words, filters, number, title]) => h('button', {type: 'button', title, 'data-focus': `list-${words}`, onclick: () => QM.showKeys(filters)},
      mark, h('span', null, words), h('span', {class: 'count'}, String(number)));
    QM.fill(quick, smart.length > 0 && [h('h2', null, 'Smart lists'), smart.map(row)],
      paid.length > 0 && [h('h2', null, 'Paid by'), paid.map(row)]);
  }

  let lost = false;
  function note() {
    if (lost) return;
    const shared = devices();
    live.textContent = QM.state.demo ? 'Demo with made-up keys' : shared ? `Shared with ${QM.count(shared, 'device')}` : 'Only on this computer';
    live.classList.remove('bad');
  }

  QM.render = () => {
    QM.applyLook();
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
    QM.updateDrawer?.();
    QM.updateDevices?.();
    badges();
    lists();
    note();
  };

  // `animate` cross-fades between pages. Without it the page is drawn before this returns.
  QM.go = (path, animate) => {
    const changes = path !== location.pathname;
    if (changes) history.pushState(null, '', path);
    const show = () => {
      current = null;
      QM.render();
      window.scrollTo(0, 0);
      main.focus({preventScroll: true});
    };
    if (!animate || !changes || !document.startViewTransition || !QM.motion() || document.hidden) return show();
    try {
      const transition = document.startViewTransition(show);
      // A skipped transition still draws the page, so there is nothing to report.
      transition.ready.catch(() => {});
      transition.finished.catch(() => {});
    } catch {
      show();
    }
  };

  document.addEventListener('click', event => {
    const link = event.target.closest('a');
    if (!link || link.target || link.hash || link.origin !== location.origin || !QM.views[link.pathname]) return;
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.button) return;
    event.preventDefault();
    for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
    QM.go(link.pathname, true);
  });
  window.addEventListener('popstate', () => {
    for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
    QM.render();
  });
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
  feed.onopen = () => {
    const again = lost;
    lost = false;
    note();
    if (again) QM.refresh().catch(() => {});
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
