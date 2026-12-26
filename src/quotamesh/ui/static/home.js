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

  // The app's own glyph, copied from the sidebar.
  const glyph = () => {
    const logo = document.querySelector('.logo');
    const mark = logo ? logo.cloneNode(true) : h('span', {class: 'logo'}, QM.icon('key'));
    mark.setAttribute('aria-hidden', 'true');
    return mark;
  };

  async function welcome() {
    const area = h('div', {class: 'welcome'}, glyph(), h('h1', null, 'Where are your projects?'),
      h('p', {class: 'lead'}, 'QuotaMesh finds the keys in your .env files and keeps them encrypted on this computer.'));
    root.replaceChildren(area);
    let suggestions = [];
    try { suggestions = (await QM.api('/api/browse')).suggestions; } catch (error) { QM.toast(error.message, true); }
    if (!area.isConnected) return;
    chosen = chosen || new Set();
    const options = h('ul', {class: 'group choices'});
    const start = button('Find my keys', () => QM.addFolders([...chosen], start), 'primary large');
    const draw = () => {
      const paths = [...new Set([...suggestions.map(item => item.path), ...chosen])];
      options.hidden = !paths.length;
      options.replaceChildren(...paths.map(path => h('li', null, h('label', null,
        h('span', {class: 'tile', 'aria-hidden': 'true'}, QM.icon('folder')),
        h('span', {class: 'choice-name'}, h('strong', null, path.split(/[\\/]/).filter(Boolean).pop()), h('span', {class: 'muted path'}, path)),
        h('input', {type: 'checkbox', checked: chosen.has(path), onchange: event => { chosen[event.target.checked ? 'add' : 'delete'](path); start.disabled = !chosen.size; }})))));
      start.disabled = !chosen.size;
    };
    draw();
    area.append(options, start, h('div', {class: 'actions center'},
      button('Another folder…', () => QM.pickFolder(path => { chosen.add(path); draw(); }), 'quiet'),
      button('Paste a key instead', QM.addKey, 'quiet')));
  }

  // --- Health ----------------------------------------------------------------------------------------

  const STATES = [['working', 'working'], ['limited', 'rate limited'], ['no_credit', 'no credit'], ['blocked', 'blocked'],
    ['rejected', 'rejected'], ['unchecked', 'not checked'], ['off', 'turned off']];

  const askOwner = () => {
    const select = root.querySelector('select.owner');
    select?.scrollIntoView({block: 'center', behavior: QM.motion() ? 'smooth' : 'auto'});
    select?.focus({preventScroll: true});
  };

  const checkAll = event => QM.act(event.currentTarget, () => QM.api('/api/check', {}), result => `Checked ${QM.count(result.checked, 'key')}`);

  // Passwords and similar cannot be tested, so they are not part of anyone's health.
  function storage(keys) {
    const tested = keys.filter(key => key.state !== 'stored');
    const parts = STATES.map(([state, words]) => [state, words, tested.filter(key => key.state === state).length]).filter(part => part[2]);
    if (!parts.length) return false;
    let start = 0;
    const bars = [];
    const gaps = [];
    for (const [state, words, number] of parts) {
      const share = number / tested.length * 100;
      if (start) gaps.push(QM.svg('line', {class: 'gap', x1: `${start}%`, x2: `${start}%`, y1: 0, y2: 8}));
      bars.push(QM.svg('rect', {class: 'seg ' + state, x: `${start}%`, y: 0, width: `${share}%`, height: 8}, QM.svg('title', {}, `${number} ${words}`)));
      start += share;
    }
    return h('div', {class: 'storage'},
      h('div', {class: 'storage-bar'}, QM.svg('svg', {width: '100%', height: 8, role: 'img',
        'aria-label': `Keys that can be checked: ${parts.map(part => `${part[2]} ${part[1]}`).join(', ')}`}, ...bars, ...gaps)),
      h('ul', {class: 'legend'}, parts.map(([state, words, number]) => h('li', null,
        h('button', {type: 'button', class: 'stat ' + state, 'data-focus': `stat-${state}`, onclick: () => QM.showKeys({state})},
          h('span', {class: 'dot ' + state, 'aria-hidden': 'true'}), h('span', null, words), h('strong', null, String(number)))))));
  }

  function health(items, current) {
    const {keys} = QM.state;
    const needs = items.length;
    const troubled = keys.some(key => ['rejected', 'no_credit', 'blocked', 'limited'].includes(key.state));
    const working = keys.some(key => key.state === 'working');
    let title = needs ? `${QM.count(needs, 'thing')} ${needs === 1 ? 'needs' : 'need'} you`
      : !keys.length ? 'No keys yet' : troubled || !working ? 'Nothing needs you right now' : 'Everything is working';
    let text = !keys.length ? 'Add a folder or paste a key to get started.'
      : troubled ? 'Connected projects have already moved on to a working key.'
        : working ? 'QuotaMesh keeps checking your keys while it is open.' : 'Use Check all to test your keys.';
    let action = false;
    const first = items[0];
    if (first?.kind === 'key') {
      text = `Start with ${first.key.label}.`;
      action = button('Review key', () => QM.openKey(first.key.id));
    } else if (first?.kind === 'folder') {
      text = 'One of your folders cannot be read.';
      action = h('a', {class: 'button', href: '/settings'}, 'Fix folders');
    } else if (first?.kind === 'unknown') {
      text = 'Some keys belong to a service QuotaMesh does not know yet.';
      action = button('Show them', () => QM.showKeys({text: 'unknown'}));
    } else if (first?.kind === 'owner') {
      text = 'Say who pays, so keys are only shared where they should be.';
      // The setup steps already offer this when it is the current step.
      action = current !== 1 && button('Say who pays', askOwner);
    }
    const tone = needs ? 'warn' : working && !troubled ? 'good' : 'info';
    return h('section', {class: 'group health'},
      h('div', {class: 'health-top'}, QM.badge(needs ? 'alert' : tone === 'good' ? 'check' : 'info', tone),
        h('div', {class: 'health-words'}, h('h2', null, title), h('p', {class: 'muted'}, text)),
        action),
      storage(keys));
  }

  // --- Setting up ------------------------------------------------------------------------------------

  function steps() {
    const {folders, projects, settings} = QM.state;
    const list = [
      ['Find keys', folders.length > 0, () => button('Choose a folder', () => QM.pickFolder(path => QM.addFolders([path])))],
      ['Say who pays', projects.length > 0 && projects.every(project => project.owner), () => projects.length > 0 && button('Say who pays', askOwner)],
      ['Connect a project', projects.some(project => project.connected_at), () => button('Open Projects', () => QM.go('/projects', true))],
      ['Save a recovery file', Boolean(settings.recovery_saved_at), () => button('Save recovery file', () => QM.recoveryDialog())],
    ];
    return {list, current: list.findIndex(step => !step[1])};
  }

  const stepper = ({list, current}) => current >= 0 && h('section', {class: 'group setup', 'aria-label': 'Finish setting up'},
    h('ol', null, list.map(([words, done], index) => h('li', {class: done ? 'done' : index === current ? 'current' : '', 'aria-current': index === current && 'step'},
      h('span', {class: 'step-mark', 'aria-hidden': 'true'}, done ? QM.icon('check') : String(index + 1)),
      h('span', null, words), done && h('span', {class: 'visually-hidden'}, ', done')))),
    list[current][2]());

  // --- Attention -------------------------------------------------------------------------------------

  const issue = (mark, title, detail, ...actions) => h('li', {class: 'issue'}, mark,
    h('div', {class: 'key-name'}, h('strong', null, title), h('span', {class: 'muted small path'}, detail)),
    h('div', {class: 'actions'}, actions));

  function keyIssue(key) {
    const working = QM.siblings(key).filter(other => other.state === 'working');
    const project = QM.canConnectKey(key);
    const direct = QM.current(key).some(place => !place.commented && !place.connected);
    const text = {rejected: 'was rejected by the service', no_credit: 'has no credit', blocked: 'does not work from your location'}[key.state];
    return issue(tile(key), `${key.label} ${text}`,
      [`Used in ${QM.usedIn(key).join(', ')}. `,
        working.length ? `${QM.count(working.length, 'other key')} for the same owner still ${working.length === 1 ? 'works' : 'work'}.` : 'No other key for the same owner works.'],
      working.length > 0 && project && button(`Connect ${project.name}`, () => QM.connect(project)),
      working.length > 0 && direct && button('Use another key', () => QM.replaceKey(key)),
      key.manage_url && h('a', {class: 'button', href: key.manage_url, target: '_blank', rel: 'noreferrer'}, key.state === 'no_credit' ? 'Add credit' : 'Replace it'),
      button('Details', () => QM.openKey(key.id), 'quiet'));
  }

  const mark = name => h('span', {class: 'tile plain', 'aria-hidden': 'true'}, QM.icon(name));

  function attention(items) {
    const save = (projects, owner) => QM.act(null, () => QM.api('/api/projects/owner', {projects, owner}), 'Saved');
    const rows = items.flatMap(item => {
      if (item.kind === 'key') return [keyIssue(item.key)];
      if (item.kind === 'folder') {
        return [issue(mark('folder'), item.folder.exists ? 'A folder cannot be read' : 'A folder is missing',
          [item.folder.path, item.folder.exists && `. ${item.folder.problem}`], h('a', {class: 'button', href: '/settings'}, 'Settings'))];
      }
      if (item.kind === 'unknown') {
        const one = item.keys.length === 1;
        return [issue(mark('key'), `${QM.count(item.keys.length, 'key')} without a known service`, item.keys.slice(0, 4).map(key => key.label).join(', '),
          button(one ? 'Name it' : 'Name them', () => (one ? QM.openKey(item.keys[0].id) : QM.showKeys({text: 'unknown'}))))];
      }
      const all = item.projects.map(project => project.id);
      return [
        ...item.projects.map(project => issue(mark('folder'), project.name, `${QM.count(project.keys.length, 'key')}. No one is set to pay yet.`,
          QM.ownerSelect(null, owner => save([project.id], owner), `Who pays for ${project.name}`))),
        item.projects.length > 1 && h('li', {class: 'issue bulk'},
          h('span', {class: 'muted small'}, `Same owner for all ${item.projects.length} projects`),
          h('div', {class: 'actions'}, ['Company', 'Mine'].map(name => button(name, () => save(all, name))))),
      ];
    });
    return rows.length > 0 && h('section', null, h('h2', {class: 'group-label'}, 'Needs attention'), h('ul', {class: 'group'}, rows));
  }

  // --- Usage and changes -----------------------------------------------------------------------------

  const dayName = day => new Date(`${day}T00:00:00`).toLocaleDateString('en', {month: 'short', day: 'numeric'});

  function usage() {
    const days = QM.state.spark || [];
    const requests = days.reduce((sum, day) => sum + day.requests, 0);
    const cost = days.reduce((sum, day) => sum + (day.cost_usd || 0), 0);
    const top = Math.max(1, ...days.map(day => day.requests));
    const step = 100 / Math.max(1, days.length);
    const bars = days.map((day, index) => {
      const height = day.requests ? Math.max(3, Math.round(day.requests / top * 92)) : 2;
      return QM.svg('g', {class: day.requests ? 'day' : 'day none'},
        QM.svg('title', {}, `${dayName(day.day)}: ${QM.count(day.requests, 'request')}, ${QM.dollars(day.cost_usd || 0)}`),
        QM.svg('rect', {class: 'hit', x: `${index * step}%`, y: 0, width: `${step}%`, height: 96}),
        QM.svg('rect', {class: 'column', x: `${(index + .2) * step}%`, y: 96 - height, width: `${step * .6}%`, height, rx: day.requests ? 3 : 1}));
    });
    return h('section', null,
      h('div', {class: 'section-head'}, h('h2', {class: 'group-label'}, 'Last 14 days'), h('a', {href: '/activity'}, 'See activity')),
      h('div', {class: 'group usage'}, requests ? [
        h('p', {class: 'totals'}, h('strong', null, QM.count(requests, 'request')), h('span', {class: 'muted'}, `${QM.dollars(cost)} estimated`)),
        h('div', null,
          QM.svg('svg', {class: 'chart', width: '100%', height: 96, role: 'img', 'aria-label': `Requests per day over 14 days, ${requests} in total`}, ...bars),
          h('p', {class: 'axis'}, h('span', null, dayName(days[0].day)), h('span', null, dayName(days[days.length - 1].day)))),
      ] : h('p', {class: 'muted'}, 'No requests from connected projects yet. Connect a project to see its use here.')));
  }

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

  const timeline = events => h('ul', {class: 'group events'}, events.map(event => h('li', {'data-kind': event.kind},
    QM.badge(...(LOOKS[event.kind] || ['info', 'info'])),
    h('span', {class: 'event-text'}, (EVENTS[event.kind] || (item => [item.detail || item.kind]))(event)),
    h('span', {class: 'muted small'}, QM.time(event.ts)))));

  // The sidebar lists owners on wide screens; a phone has no sidebar, so Home carries them there.
  function payers() {
    const {keys, projects, owners} = QM.state;
    return owners.length > 0 && h('section', {class: 'payers'}, h('h2', {class: 'group-label'}, 'Who pays'),
      h('ul', {class: 'group'}, owners.map(name => h('li', null,
        h('button', {type: 'button', class: 'row', 'data-focus': `owner-${name}`, onclick: () => QM.showKeys({owner: name})},
          h('span', {class: 'row-label'}, name),
          h('span', {class: 'row-value'}, `${QM.count(projects.filter(project => project.owner === name).length, 'project')}, ${QM.count(keys.filter(key => key.owner === name).length, 'key')}`))))));
  }

  // --- The dashboard ---------------------------------------------------------------------------------

  function dashboard() {
    const {state} = QM;
    // Rebuilding only on a change keeps the page still; the minute keeps "5 minutes ago" true.
    const now = JSON.stringify([state, Math.floor(Date.now() / 60000)]);
    if (now === drawn && root.querySelector('.health')) return;
    drawn = now;
    const items = QM.attention(state);
    const setup = steps();
    QM.fill(root,
      QM.head('Home', `${QM.count(state.keys.length, 'key')} in ${QM.count(state.projects.length, 'project')}`,
        state.keys.length > 0 && button('Check all', checkAll), button('Add key', QM.addKey, 'primary')),
      h('div', {class: 'page-body'},
        scanning(),
        health(items, setup.current),
        stepper(setup),
        attention(items),
        payers(),
        h('div', {class: 'home-columns'}, usage(),
          h('section', null, h('h2', {class: 'group-label'}, 'Recent changes'),
            state.events.length ? timeline(state.events.slice(0, 12)) : h('div', {class: 'group usage'}, h('p', {class: 'muted'}, 'New, empty and recharged keys will show up here.'))))));
  }

  function scanning() {
    const {scan} = QM.state;
    return scan && h('p', {class: 'notice busy', role: 'status'}, `Looking in ${scan.folder}: ${QM.count(scan.keys, 'key')} in ${QM.count(scan.files, 'file')} so far…`);
  }

  QM.views['/'] = {
    title: 'Home',
    mount(area) { root = h('div', {class: 'home'}); drawn = ''; area.append(root); },
    update() {
      const {folders, keys, scan} = QM.state;
      const empty = !folders.length && !keys.length;
      if (empty && root.querySelector('.welcome')) return; // Keep the ticked boxes.
      if (empty) welcome();
      else if (scan && !keys.length) root.replaceChildren(h('div', {class: 'welcome'}, h('span', {class: 'spinner', 'aria-hidden': 'true'}), h('h1', null, 'Looking for keys…'),
        QM.state.desktop && h('p', {class: 'lead'}, 'QuotaMesh reads the .env files in your project folders and keeps the keys encrypted on this computer. You can change the folders in Settings.'), scanning()));
      else if (!QM.busy(root)) dashboard();
    },
  };
}
