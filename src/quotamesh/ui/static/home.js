'use strict';
{
  const {h, button, tile} = QM;
  let root;
  let chosen = null; // folders ticked during first run
  let drawn = ''; // what the dashboard shows now, so an unchanged one is not rebuilt

  // --- Choosing folders ------------------------------------------------------------------------------

  QM.addFolders = (paths, control) => {
    const work = QM.act(control, () => QM.api('/api/folders', {paths}),
      result => `Found ${QM.count(result.keys, 'key')} in ${QM.count(result.files, 'file')}`);
    QM.followScan();
    return work;
  };

  QM.pickFolder = async onpick => {
    if (QM.state.desktop) {
      try {
        const {path} = await QM.api('/api/desktop/folder', {});
        if (path) onpick(path);
      } catch (error) { QM.toast(error.message, true); }
      return;
    }
    const body = h('div', {class: 'stack'});
    const dialog = QM.dialog('Choose a folder', body);
    const show = async path => {
      let data;
      try { data = await QM.api('/api/browse?path=' + encodeURIComponent(path)); } catch (error) { QM.toast(error.message, true); return; }
      const address = h('input', {type: 'text', value: data.path, spellcheck: 'false', 'aria-label': 'Folder path'});
      const open = item => h('li', null, h('button', {type: 'button', onclick: () => show(item.path)}, item.name));
      body.replaceChildren(
        h('form', {class: 'inline', onsubmit: event => { event.preventDefault(); show(address.value); }}, address, h('button', {class: 'button'}, 'Go')),
        h('ul', {class: 'browser'},
          data.parent ? h('li', null, h('button', {type: 'button', onclick: () => show(data.parent)}, '↑ Up one folder')) : data.drives.map(drive => open({name: drive, path: drive})),
          data.folders.map(open),
          !data.folders.length && h('li', {class: 'muted'}, 'No folders inside')),
        h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()),
          button('Use this folder', () => { dialog.close(); onpick(data.path); }, 'primary')));
    };
    await show('');
  };

  async function welcome() {
    const area = h('div', {class: 'welcome'}, h('h1', null, 'Where are your projects?'),
      h('p', {class: 'lead'}, 'QuotaMesh reads the .env files in these folders, works out what each key is, and keeps everything encrypted on this computer.'));
    root.replaceChildren(area);
    let suggestions = [];
    try { suggestions = (await QM.api('/api/browse')).suggestions; } catch (error) { QM.toast(error.message, true); }
    if (!area.isConnected) return;
    chosen = chosen || new Set();
    const options = h('ul', {class: 'choices'});
    const start = button('Find my keys', () => QM.addFolders([...chosen], start), 'primary large');
    const draw = () => {
      const paths = [...new Set([...suggestions.map(item => item.path), ...chosen])];
      options.replaceChildren(...paths.map(path => h('li', null, h('label', null,
        h('input', {type: 'checkbox', checked: chosen.has(path), onchange: event => { chosen[event.target.checked ? 'add' : 'delete'](path); start.disabled = !chosen.size; }}),
        h('span', null, h('strong', null, path.split(/[\\/]/).filter(Boolean).pop()), h('span', {class: 'muted'}, path))))));
      start.disabled = !chosen.size;
    };
    draw();
    area.append(options, h('div', {class: 'actions'}, start,
      button('Another folder…', () => QM.pickFolder(path => { chosen.add(path); draw(); })),
      button('Paste a key instead', QM.addKey, 'quiet')));
  }

  // --- Who pays --------------------------------------------------------------------------------------

  function ownerCard(projects) {
    const save = (ids, owner) => QM.act(null, () => QM.api('/api/projects/owner', {projects: ids, owner}), 'Saved');
    return h('section', {class: 'card', id: 'who-pays'},
      h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Who pays for these projects?'),
        h('p', {class: 'muted'}, 'QuotaMesh never spends one owner’s key on another owner’s project.')),
      projects.length > 1 && h('div', {class: 'actions'}, h('span', {class: 'muted small'}, 'All of them:'),
        ['Company', 'Mine'].map(name => button(name, () => save(projects.map(project => project.id), name))))),
      h('ul', {class: 'rows'}, projects.map(project => h('li', {class: 'owner-row'},
        h('span', {class: 'key-name'}, h('strong', null, project.name), h('span', {class: 'muted'}, QM.count(project.keys.length, 'key'))),
        QM.ownerSelect(null, owner => save([project.id], owner), `Who pays for ${project.name}`)))));
  }

  const askOwner = () => {
    const select = document.querySelector('#who-pays select');
    select?.scrollIntoView({block: 'center', behavior: QM.motion() ? 'smooth' : 'auto'});
    select?.focus({preventScroll: true});
  };

  // --- At a glance -----------------------------------------------------------------------------------

  const RING = [['working', 'working'], ['limited', 'rate limited'], ['no_credit', 'no credit'], ['blocked', 'blocked'],
    ['rejected', 'rejected'], ['unchecked', 'not checked'], ['off', 'turned off']];

  function ring(keys) {
    // Passwords and similar cannot be tested, so they are not part of anyone's health.
    const tested = keys.filter(key => key.state !== 'stored');
    const working = tested.filter(key => key.state === 'working').length;
    const parts = RING.map(([state, words]) => [state, words, tested.filter(key => key.state === state).length]).filter(part => part[2]);
    let start = 0;
    const segments = parts.map(([state, words, number]) => {
      const share = number / tested.length * 100;
      const gap = parts.length > 1 ? Math.min(1, share / 2) : 0;
      const segment = QM.svg('circle', {class: 'ring-seg ' + state, cx: 60, cy: 60, r: 50, fill: 'none', pathLength: 100,
        'stroke-dasharray': `${share - gap} ${100 - share + gap}`, 'stroke-dashoffset': -start, transform: 'rotate(-90 60 60)'},
      QM.svg('title', {}, `${number} ${words}`));
      start += share;
      return segment;
    });
    return QM.svg('svg', {class: 'ring', viewBox: '0 0 120 120', role: 'img',
      'aria-label': tested.length ? `${working} of ${tested.length} working: ${parts.map(part => `${part[2]} ${part[1]}`).join(', ')}` : 'Nothing to check yet'},
    QM.svg('circle', {class: 'ring-track', cx: 60, cy: 60, r: 50, fill: 'none'}),
    ...segments,
    QM.svg('text', {class: 'ring-total', x: 60, y: 62, 'text-anchor': 'middle'}, `${working}/${tested.length}`),
    QM.svg('text', {class: 'ring-label', x: 60, y: 80, 'text-anchor': 'middle'}, 'working'));
  }

  function hero(items) {
    const {keys} = QM.state;
    const needs = items.length;
    const troubled = keys.filter(key => ['rejected', 'no_credit', 'blocked', 'limited'].includes(key.state)).length;
    const summary = needs ? `${QM.count(needs, 'thing')} ${needs === 1 ? 'needs' : 'need'} you`
      : troubled || !keys.some(key => key.state === 'working') ? 'Nothing needs you right now' : 'Everything is working';
    const first = items[0];
    let text = troubled ? 'Connected projects have already moved on to a working key.' : 'QuotaMesh keeps an eye on your keys while it is open.';
    let action = button('Check all keys', event => QM.act(event.currentTarget, () => QM.api('/api/check', {}), result => `Checked ${QM.count(result.checked, 'key')}`));
    if (first?.kind === 'key') {
      text = `Start with ${first.key.label}.`;
      action = button('Look at it', () => QM.openKey(first.key.id), 'primary');
    } else if (first?.kind === 'folder') {
      text = 'One of your folders cannot be read.';
      action = h('a', {class: 'button primary', href: '/settings'}, 'Fix folders');
    } else if (first?.kind === 'unknown') {
      text = 'Some keys belong to a service QuotaMesh does not know yet.';
      action = button('Show them', () => QM.showKeys({text: 'unknown'}), 'primary');
    } else if (first?.kind === 'owner') {
      text = 'Say who pays, so keys are only shared where they should be.';
      action = button('Say who pays', askOwner, 'primary');
    }
    return h('section', {class: 'card hero'}, ring(keys), h('div', {class: 'hero-text'},
      h('h2', null, summary), h('p', {class: 'muted'}, text), h('div', {class: 'actions'}, action)));
  }

  const counts = new Map(); // the number each chip showed last time
  function countUp(element, name, value) {
    const from = counts.get(name) ?? 0;
    counts.set(name, value);
    if (from === value || !QM.motion()) return;
    const began = performance.now();
    const step = now => {
      const part = Math.min(1, (now - began) / 600);
      element.textContent = String(Math.round(from + (value - from) * (1 - (1 - part) ** 3)));
      if (part < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  function checklist() {
    const {folders, projects, settings} = QM.state;
    const steps = [
      ['Add a folder with your projects', folders.length > 0, button('Choose a folder', () => QM.pickFolder(path => QM.addFolders([path])))],
      ['Say who pays for each project', projects.length > 0 && projects.every(project => project.owner), projects.some(project => !project.owner) && button('Say who pays', askOwner)],
      ['Connect a project, so it switches keys by itself', projects.some(project => project.connected_at), button('Open Projects', () => QM.go('/projects', true))],
      ['Save a recovery file', Boolean(settings.recovery_saved_at), button('Save one', () => QM.recoveryDialog())],
    ];
    const done = steps.filter(step => step[1]).length;
    return done < steps.length && h('section', {class: 'card checklist'},
      h('div', {class: 'card-head'}, h('h2', null, 'Finish setting up'), h('span', {class: 'muted'}, `${done} of ${steps.length} done`)),
      h('ul', null, steps.map(([words, finished, action]) => h('li', {class: finished ? 'done' : ''},
        h('span', {class: 'check-mark', 'aria-hidden': 'true'}, finished && QM.icon('check')),
        h('div', {class: 'key-name'}, h('strong', null, words), finished && h('span', {class: 'visually-hidden'}, 'Done')),
        !finished && action))));
  }

  function sparkline() {
    const days = QM.state.spark || [];
    const requests = days.reduce((sum, day) => sum + day.requests, 0);
    const cost = days.reduce((sum, day) => sum + (day.cost_usd || 0), 0);
    const top = Math.max(1, ...days.map(day => day.requests));
    const points = days.map((day, index) => `${(index / Math.max(1, days.length - 1) * 300).toFixed(1)} ${(60 - day.requests / top * 54).toFixed(1)}`);
    return h('section', {class: 'card'},
      h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Last 14 days'),
        h('p', {class: 'muted'}, requests ? `${QM.count(requests, 'request')}, ${QM.dollars(cost)}` : 'No requests from connected projects yet.')),
      h('a', {class: 'button', href: '/activity'}, 'See activity')),
      requests > 0 && QM.svg('svg', {class: 'spark', viewBox: '0 0 300 64', preserveAspectRatio: 'none', role: 'img', 'aria-label': `Requests per day over 14 days, ${requests} in total`},
        QM.svg('path', {class: 'spark-area', d: `M0 64 L${points.join(' L')} L300 64 Z`}),
        QM.svg('path', {class: 'spark-line', d: `M${points.join(' L')}`, fill: 'none', 'vector-effect': 'non-scaling-stroke'})));
  }

  function payers() {
    const {keys, projects, owners} = QM.state;
    const rows = owners.map(name => ({name, keys: keys.filter(key => key.owner === name).length,
      projects: projects.filter(project => project.owner === name).length}));
    return h('section', {class: 'card'}, h('h2', null, 'Who pays'),
      rows.length ? h('ul', {class: 'rows'}, rows.map(row => h('li', {class: 'owner-row'},
        h('span', {class: 'key-name'}, h('strong', null, row.name), h('span', {class: 'muted'}, `${QM.count(row.keys, 'key')}, ${QM.count(row.projects, 'project')}`)),
        button('Show keys', () => QM.showKeys({owner: row.name}), 'quiet', {'aria-label': `Show keys paid by ${row.name}`}))))
        : h('p', {class: 'muted'}, 'Once you say who pays for a project, it shows up here.'));
  }

  // --- Attention ------------------------------------------------------------------------------------

  function keyIssue(key) {
    const working = QM.siblings(key).filter(other => other.state === 'working');
    const project = QM.canConnectKey(key);
    const direct = QM.current(key).some(place => !place.commented && !place.connected);
    const text = {rejected: 'was rejected by the service', no_credit: 'has no credit', blocked: 'does not work from your location'}[key.state];
    return h('li', {class: 'issue'}, tile(key),
      h('div', {class: 'key-name'}, h('strong', null, `${key.label} ${text}`),
        h('span', {class: 'muted'}, `Used in ${QM.usedIn(key).join(', ')}. `,
          working.length ? `${QM.count(working.length, 'other key')} for the same owner still ${working.length === 1 ? 'works' : 'work'}.` : 'No other key for the same owner works.')),
      h('div', {class: 'actions'},
        working.length > 0 && project && button(`Connect ${project.name}`, () => QM.connect(project), 'primary'),
        working.length > 0 && direct && button('Use another key', () => QM.replaceKey(key)),
        key.manage_url && h('a', {class: 'button', href: key.manage_url, target: '_blank', rel: 'noreferrer'}, key.state === 'no_credit' ? 'Add credit' : 'Replace it'),
        button('Details', () => QM.openKey(key.id))));
  }

  // --- Recent changes --------------------------------------------------------------------------------

  const EVENTS = {
    found: event => [event.label || 'A key', ' found in ', event.project || 'a project'],
    scanned: event => ['First scan: ', event.detail],
    added: event => [event.label || 'A key', ' added'],
    recharged: event => [event.label || 'A key', ' has credit again'],
    empty: event => [event.label || 'A key', ' has no credit'],
    blocked: event => [event.label || 'A key', ' does not work from your location'],
    rejected: event => [event.label || 'A key', ' was rejected'],
    working: event => [event.label || 'A key', ' works again'],
    switched: event => [event.project || 'A project', ' switched to ', event.label || 'another key'],
    connected: event => [event.project || 'A project', ' connected'],
    disconnected: event => [event.project || 'A project', ' disconnected'],
    replaced: event => [event.label || 'A key', ' written to ', event.project || 'a project'],
  };

  const LOOKS = {
    found: ['search', 'info'], scanned: ['folder', 'info'], added: ['plus', 'info'], recharged: ['check', 'good'],
    empty: ['empty', 'bad'], blocked: ['alert', 'bad'], rejected: ['x', 'bad'], working: ['check', 'good'],
    switched: ['swap', 'warn'], connected: ['link', 'good'], disconnected: ['unlink', 'info'], replaced: ['swap', 'info'],
  };

  const timeline = events => h('ul', {class: 'events'}, events.map(event => h('li', {class: event.kind},
    h('span', {class: 'event-icon'}, QM.badge(...(LOOKS[event.kind] || ['info', 'info']))),
    h('span', null, (EVENTS[event.kind] || (item => [item.detail || item.kind]))(event)),
    h('span', {class: 'muted'}, QM.time(event.ts)))));

  // --- The dashboard ---------------------------------------------------------------------------------

  function dashboard() {
    const {state} = QM;
    // Rebuilding only on a change keeps the page still; the minute keeps "5 minutes ago" true.
    const now = JSON.stringify([state, Math.floor(Date.now() / 60000)]);
    if (now === drawn && root.querySelector('.hero')) return;
    drawn = now;
    const tally = name => state.keys.filter(key => key.state === name).length;
    const chip = (name, label, filterBy = name) => {
      const number = tally(name);
      if (!number) { counts.delete(name); return false; }
      const figure = h('strong', null, String(number));
      countUp(figure, name, number);
      return h('button', {type: 'button', class: 'stat ' + name, onclick: () => QM.showKeys({state: filterBy})}, figure, h('span', null, label));
    };
    const items = QM.attention(state);
    const list = items.filter(item => item.kind !== 'owner');
    const unowned = items.find(item => item.kind === 'owner');
    QM.fill(root,
      h('div', {class: 'page-head'}, h('div', null, h('h1', null, 'Home'),
        h('p', {class: 'muted'}, `${QM.count(state.keys.length, 'key')} in ${QM.count(state.projects.length, 'project')}`)),
      button('Add key', QM.addKey, 'primary')),
      scanning(),
      hero(items),
      h('div', {class: 'stats'}, chip('working', 'working'), chip('no_credit', 'no credit'), chip('limited', 'rate limited'), chip('rejected', 'rejected'), chip('blocked', 'blocked'), chip('unchecked', 'not checked')),
      checklist(),
      unowned && ownerCard(unowned.projects),
      h('section', {class: 'card'}, h('h2', null, 'Needs attention'),
        list.length ? h('ul', {class: 'rows'}, list.map(item => {
          if (item.kind === 'key') return keyIssue(item.key);
          if (item.kind === 'folder') return h('li', {class: 'issue'}, h('div', {class: 'key-name'}, h('strong', null, item.folder.exists ? 'A folder cannot be read' : 'A folder is missing'), h('span', {class: 'muted'}, item.folder.path, item.folder.exists && `. ${item.folder.problem}`)), h('a', {class: 'button', href: '/settings'}, 'Settings'));
          return h('li', {class: 'issue'}, h('div', {class: 'key-name'}, h('strong', null, `${QM.count(item.keys.length, 'key')} without a known service`), h('span', {class: 'muted'}, item.keys.slice(0, 4).map(key => key.label).join(', '))),
            button(item.keys.length === 1 ? 'Name it' : 'Name them', () => (item.keys.length === 1 ? QM.openKey(item.keys[0].id) : QM.showKeys({text: 'unknown'}))));
        })) : h('p', {class: 'muted'}, 'Nothing right now.')),
      h('div', {class: 'grid-2'}, sparkline(), payers()),
      h('section', {class: 'card'}, h('h2', null, 'Recent changes'),
        state.events.length ? timeline(state.events.slice(0, 12)) : h('p', {class: 'muted'}, 'New, empty and recharged keys will show up here.')));
  }

  function scanning() {
    const {scan} = QM.state;
    return scan && h('p', {class: 'notice busy', role: 'status'}, `Looking in ${scan.folder}: ${QM.count(scan.keys, 'key')} in ${QM.count(scan.files, 'file')} so far…`);
  }

  QM.views['/'] = {
    title: 'Home',
    mount(area) { root = h('div', {class: 'stack'}); drawn = ''; area.append(root); },
    update() {
      const {folders, keys, scan} = QM.state;
      const empty = !folders.length && !keys.length;
      if (empty && root.querySelector('.welcome')) return; // Keep the ticked boxes.
      if (empty) welcome();
      else if (scan && !keys.length) root.replaceChildren(h('div', {class: 'welcome'}, h('h1', null, 'Looking for keys…'),
        QM.state.desktop && h('p', {class: 'lead'}, 'QuotaMesh reads the .env files in your project folders and keeps the keys encrypted on this computer. You can change the folders in Settings.'), scanning()));
      else if (!QM.busy(root)) dashboard();
    },
  };
}
