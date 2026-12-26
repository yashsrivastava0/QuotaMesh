'use strict';
// Projects: pick a folder on the left, see and change it on the right.
{
  const {h, button, status, tile} = QM;
  let split, list, detail, pane, empty, count, search, text = '';
  let selected = null; // kept across redraws and page changes
  let drawn = null; // the project now in the detail pane, so only a new choice animates
  let drawer = null;

  function fileGroups(project) {
    const files = new Map();
    for (const entry of project.keys) {
      for (const place of entry.places) {
        if (!files.has(place.file)) files.set(place.file, []);
        files.get(place.file).push({place, key: QM.key(entry.id)});
      }
    }
    return [...files.entries()].sort(([a], [b]) => a.localeCompare(b));
  }

  const linkState = project => (!project.connected_at ? ['off', 'Not connected']
    : project.last_request_at ? ['good', 'Connected'] : ['warn', 'Waiting for first request']);

  const section = (label, ...children) => h('div', {class: 'block'}, label && h('h3', {class: 'group-label'}, label), children);

  // --- The selected project ------------------------------------------------------------------------

  function header(project) {
    const name = project.name;
    return h('div', {class: 'project-head'},
      h('span', {class: 'folder big', 'aria-hidden': 'true'}, QM.icon('folder')),
      h('div', {class: 'project-title'}, h('h2', null, name), h('p', {class: 'muted small path'}, project.path)),
      h('div', {class: 'actions'},
        project.connected_at && button('Limit', () => QM.limitDialog(project), '', {'aria-label': `Spending limit for ${name}`}),
        project.connected_at && button('Undo Connect', event => QM.disconnect(project, event.currentTarget), '', {'aria-label': `Undo Connect for ${name}`}),
        QM.canConnect(project) && button('Connect', () => QM.connect(project), 'primary', {'aria-label': `Connect ${name}`})));
  }

  function owner(project) {
    const change = value => QM.act(null, () => QM.api(`/api/projects/${project.id}`, {owner: value}, 'PATCH'), 'Saved');
    return h('div', {class: 'group'}, h('div', {class: 'row'},
      h('div', {class: 'two-line'}, h('span', null, 'Who pays'),
        h('span', {class: 'small ' + (project.owner ? 'muted' : 'warn')}, project.owner
          ? 'Keys are only switched between this owner’s keys.'
          : 'Choose one before connecting. Without an owner the project gets no key.')),
      QM.ownerSelect(project.owner, change, `Who pays for ${project.name}`)));
  }

  function linked(project) {
    const services = [...new Map(project.connections.map(item => [item.service, item])).values()];
    const waiting = !project.last_request_at;
    return section('Connection', h('div', {class: 'group linked'},
      h('div', {class: 'row start'}, QM.badge(waiting ? 'clock' : 'check', waiting ? 'warn' : 'good'),
        h('div', {class: 'two-line grow'}, h('strong', null, waiting ? 'Connected, waiting for the first request' : 'Connected'),
          h('span', {class: 'muted small'}, waiting
            ? 'Restart the app and use it once. If it stays like this, the app sets its own address in code.'
            : ['Last request ', QM.time(project.last_request_at), '.']))),
      services.map(item => {
        const key = item.using && QM.key(item.using);
        return h('div', {class: 'row'}, h('span', {class: 'row-label'}, item.service_name),
          h('span', {class: 'row-value'}, key
            ? ['Using ', h('button', {type: 'button', class: 'link', onclick: () => QM.openKey(key.id)}, key.label)]
            : 'Picked at the first request'));
      })));
  }

  // What Connect will ask of the person, before they start it.
  function howItWorks(project) {
    const saved = QM.state.settings.recovery_saved_at;
    const covered = saved && !project.keys.some(entry => QM.key(entry.id)?.created_at > saved);
    const step = (number, title, words) => h('li', {class: 'row start'},
      h('span', {class: 'step-mark', 'aria-hidden': 'true'}, String(number)),
      h('div', {class: 'two-line'}, h('strong', null, title), h('span', {class: 'muted small'}, words)));
    return section('How Connect works', h('ol', {class: 'group'},
      step(1, 'Review the lines', 'You see every change to your .env files before anything is written.'),
      step(2, 'Save a recovery file', covered ? 'Already saved, so this step is skipped.' : 'Your own copy of the keys, in case this computer breaks.'),
      step(3, 'Restart your app', 'It then gets a working key from QuotaMesh, and switches when one runs out.')));
  }

  function spending(project) {
    const rows = [];
    const row = (label, value) => rows.push(h('div', {class: 'row'}, h('span', {class: 'row-label'}, label), h('span', {class: 'row-value'}, value)));
    if (project.usage?.requests) {
      const {requests, cost_usd: cost, unknown_cost: unknown} = project.usage;
      row('Last 30 days', `${QM.count(requests, 'request')} · ${QM.dollars(cost || 0)}${unknown ? ` · ${unknown.toLocaleString('en')} without a known price` : ''}`);
    }
    for (const [label, limit, spent, again] of [['Daily spending limit', project.daily_limit_usd, project.spent?.daily, 'tomorrow'],
      ['Monthly spending limit', project.monthly_limit_usd, project.spent?.monthly, 'next month']]) {
      if (limit === null || limit === undefined) continue;
      const used = `${QM.dollars(spent || 0)} of ${QM.dollars(limit)}`;
      const full = (spent || 0) >= limit;
      rows.push(h('div', {class: full ? 'row meter full' : 'row meter'},
        h('div', {class: 'meter-head'}, h('span', {class: 'row-label'}, label), h('span', {class: 'row-value'}, used)),
        h('progress', {max: limit || 1, value: limit ? Math.min(spent || 0, limit) : 1, 'aria-label': `${label}: ${used}`}),
        full && h('p', {class: 'small bad'}, `Limit reached. Paid keys stop answering this project until ${again}, or until you raise it.`)));
    }
    return rows.length > 0 && section('Usage', h('div', {class: 'group'}, rows));
  }

  function keyRow({place, key}) {
    return key && h('li', null, h('button', {type: 'button', class: 'project-key', 'data-focus': `use-${key.id}-${place.name}`, onclick: () => QM.openKey(key.id)}, tile(key),
      h('span', {class: 'key-name'}, h('strong', null, key.label),
        h('code', {class: 'muted'}, place.name, place.commented && ' (commented out)')),
      h('span', {class: 'project-key-state'},
        place.connected ? h('span', {class: 'status working'}, 'Connected') : status(key),
        h('span', {class: 'muted small'}, QM.creditText(key.credit))),
      QM.icon('chevron')));
  }

  function view(project) {
    return h('section', {class: 'project'},
      header(project),
      !project.exists && h('p', {class: 'notice bad'}, 'This folder is no longer there. Put it back, or stop watching it in Settings.'),
      owner(project),
      project.connected_at ? linked(project)
        : QM.canConnect(project) ? howItWorks(project)
          : h('p', {class: 'notice'}, 'None of these keys can be switched automatically, so there is nothing to connect. QuotaMesh still keeps and checks them.'),
      spending(project),
      fileGroups(project).map(([file, rows]) => section(h('code', null, file),
        h('ul', {class: 'group'}, rows.sort((a, b) => a.place.line - b.place.line).map(keyRow)))));
  }

  // --- The list ------------------------------------------------------------------------------------

  const words = () => text.toLowerCase().split(/\s+/).filter(Boolean);

  function matching() {
    const wanted = words();
    return QM.state.projects.filter(project => {
      const content = [project.name, project.path, project.owner, ...project.keys.map(entry => QM.key(entry.id)?.label)].join(' ').toLowerCase();
      return wanted.every(word => content.includes(word));
    });
  }

  function row(project) {
    const [tone, label] = linkState(project);
    const current = QM.wide() && project.id === selected;
    return h('li', null, h('button', {type: 'button', class: 'project-row', 'data-focus': `project-${project.id}`, 'aria-current': current ? 'true' : undefined, onclick: () => choose(project.id)},
      h('span', {class: 'folder', 'aria-hidden': 'true'}, QM.icon('folder')),
      h('span', {class: 'key-name'}, h('strong', null, project.name),
        h('span', null, `${QM.count(project.keys.length, 'key')} · ${project.owner || 'No owner'}`)),
      h('span', {class: 'dot ' + tone, title: label}),
      h('span', {class: 'visually-hidden'}, label)));
  }

  // --- Drawing -------------------------------------------------------------------------------------

  function drawDrawer() {
    if (!drawer) return;
    const project = QM.state.projects.find(item => item.id === selected);
    if (!project) { drawer.dialog.close(); return; }
    if (!QM.busy(drawer.body)) QM.fill(drawer.body, view(project));
  }

  function openDrawer() {
    drawer?.dialog.close();
    const body = h('div', {class: 'stack'});
    const dialog = QM.dialog('Project', body, 'drawer');
    drawer = {dialog, body};
    dialog.addEventListener('close', () => { if (drawer?.dialog === dialog) drawer = null; });
    drawDrawer();
    dialog.querySelector('.close').focus();
  }

  function choose(id) {
    selected = id;
    draw(true);
    if (!QM.wide()) openDrawer();
  }

  function draw(force) {
    const {projects} = QM.state;
    const shown = matching();
    count.textContent = shown.length === projects.length ? QM.count(projects.length, 'project') : `${shown.length} of ${QM.count(projects.length, 'project')}`;
    split.hidden = !projects.length;
    empty.hidden = projects.length > 0;
    if (!projects.length) {
      QM.fill(empty, h('div', {class: 'empty'}, h('span', {class: 'folder big', 'aria-hidden': 'true'}, QM.icon('folder')),
        h('h2', null, 'No projects yet'), h('p', null, 'A project shows up here once one of your folders contains a file with keys.'),
        h('div', {class: 'actions'}, button('Choose a folder', () => QM.pickFolder(path => QM.addFolders([path])), 'primary'))));
      return;
    }
    if (!projects.some(project => project.id === selected)) selected = QM.wide() ? shown[0]?.id ?? null : null;
    QM.fill(list, shown.length ? h('ul', {class: 'project-list'}, shown.map(row))
      : h('p', {class: 'list-none muted'}, 'Nothing matches. Try a project, a key or an owner.'));

    const project = QM.wide() && shown.find(item => item.id === selected);
    if (!force && QM.busy(detail)) return;
    if (!project) {
      drawn = null;
      QM.fill(detail, QM.wide() && h('div', {class: 'empty'}, h('p', null, 'No project selected.')));
      return;
    }
    const fresh = drawn !== project.id;
    drawn = project.id;
    const content = view(project);
    if (fresh) content.classList.add('appear');
    QM.fill(detail, content);
    if (fresh) pane.scrollTop = 0;
  }

  // Typing, or the command bar filling the box, moves the choice to the match.
  function filter(event) {
    text = search.value;
    const shown = matching();
    const named = shown.find(project => project.name.toLowerCase() === text.trim().toLowerCase());
    if (named) selected = named.id;
    else if (text && QM.wide() && !shown.some(project => project.id === selected)) selected = shown[0]?.id ?? selected;
    draw();
    if (named && !event.isTrusted && !QM.wide()) openDrawer();
  }

  function arrows(event) {
    const step = {ArrowDown: 1, ArrowUp: -1}[event.key];
    if (!step || !QM.wide()) return;
    const shown = matching();
    const next = shown[shown.findIndex(project => project.id === selected) + step];
    event.preventDefault();
    if (!next) return;
    choose(next.id);
    list.querySelector('[aria-current]')?.focus();
  }

  // Show one project, for actions started elsewhere such as the command bar.
  QM.selectProject = id => {
    selected = id;
    if (split?.isConnected) draw();
  };

  matchMedia('(min-width: 981px)').addEventListener('change', () => {
    drawer?.dialog.close();
    if (split?.isConnected) draw();
  });

  QM.views['/projects'] = {
    title: 'Projects',
    mount(root) {
      search = h('input', {type: 'search', value: text, placeholder: 'Search projects', 'aria-label': 'Search projects', id: 'search', autocomplete: 'off', oninput: filter});
      count = h('p', {role: 'status'});
      list = h('div', {class: 'list-body', onkeydown: arrows});
      detail = h('div');
      pane = h('div', {class: 'split-detail'}, detail);
      split = h('div', {class: 'split projects-split'},
        h('div', {class: 'split-list'}, h('div', {class: 'list-tools'}, search), list), pane);
      empty = h('div', {class: 'page-body'});
      drawn = null;
      root.append(QM.head('Projects', count), split, empty);
    },
    update() {
      draw();
      drawDrawer();
    },
  };
}
