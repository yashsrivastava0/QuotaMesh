'use strict';
{
  const {h, button, status, tile} = QM;
  let list, count, text = '';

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

  function usage(project) {
    if (!project.usage?.requests) return '';
    const {requests, cost_usd: cost, unknown_cost: unknown} = project.usage;
    return h('p', {class: 'muted small'}, `${QM.count(requests, 'request')} and ${QM.dollars(cost || 0)} in 30 days`, unknown ? ` (${QM.count(unknown, 'request')} without a known price)` : '');
  }

  function connection(project) {
    if (!project.connected_at) return '';
    const services = new Map(project.connections.map(item => [item.service, item]));
    return h('div', {class: 'linked'},
      h('p', null, h('strong', null, 'Connected. '), project.last_request_at
        ? ['Last request ', QM.time(project.last_request_at), '.']
        : 'No request yet: restart the app and use it once. If it stays like this, the app sets its own address in code.'),
      h('ul', null, [...services.values()].map(item => {
        const key = item.using && QM.key(item.using);
        return key && h('li', null, `${item.service_name}: using `, h('button', {type: 'button', class: 'link', onclick: () => QM.openKey(key.id)}, key.label));
      })));
  }

  function linkPill(project) {
    const [tone, words] = !project.connected_at ? ['info', 'Not connected']
      : project.last_request_at ? ['good', 'Connected'] : ['warn', 'Waiting for first request'];
    return h('span', {class: 'pill ' + tone}, words);
  }

  const HEALTH = [['working', 'good', 'working'], ['limited', 'warn', 'rate limited'], ['no_credit', 'bad', 'no credit'],
    ['rejected', 'bad', 'rejected'], ['blocked', 'bad', 'blocked'], ['unchecked', 'info', 'not checked'], ['off', 'info', 'turned off']];

  function health(project) {
    const keys = project.keys.map(entry => QM.key(entry.id)).filter(Boolean);
    const pills = HEALTH.map(([state, tone, words]) => {
      const number = keys.filter(key => key.state === state).length;
      return number > 0 && h('span', {class: 'pill ' + tone}, `${number} ${words}`);
    });
    return h('div', {class: 'inline'}, linkPill(project), pills);
  }

  function limits(project) {
    const rows = [['Daily spending limit', project.daily_limit_usd], ['Monthly spending limit', project.monthly_limit_usd]]
      .filter(row => row[1] !== null && row[1] !== undefined);
    return rows.map(([words, value]) => h('div', {class: 'meter'},
      h('div', {class: 'meter-head'}, h('span', null, words), h('span', {class: 'muted'}, QM.dollars(value)))));
  }

  function card(project) {
    const change = owner => QM.act(null, () => QM.api(`/api/projects/${project.id}`, {owner}, 'PATCH'), 'Saved');
    return h('section', {class: 'card project'},
      h('div', {class: 'card-head'},
        h('div', {class: 'key-name'}, h('h2', null, project.name), h('span', {class: 'muted small path'}, project.path)),
        h('div', {class: 'actions'}, QM.ownerSelect(project.owner, change, `Who pays for ${project.name}`),
          project.connected_at && button('Limit', () => QM.limitDialog(project), '', {'aria-label': `Spending limit for ${project.name}`}),
          project.connected_at && button('Undo Connect', event => QM.disconnect(project, event.currentTarget), '', {'aria-label': `Undo Connect for ${project.name}`}),
          QM.canConnect(project) && button('Connect', () => QM.connect(project), 'primary', {'aria-label': `Connect ${project.name}`}))),
      health(project), connection(project), usage(project), limits(project),
      fileGroups(project).map(([file, rows]) => h('div', {class: 'file'}, h('h3', null, file),
        h('ul', {class: 'rows'}, rows.sort((a, b) => a.place.line - b.place.line).map(({place, key}) => key && h('li', {class: 'key-row'},
          h('button', {type: 'button', class: 'key-main', onclick: () => QM.openKey(key.id)}, tile(key),
            h('span', {class: 'key-name'}, h('strong', null, key.label), h('code', {class: 'muted'}, place.name, place.commented && ' (commented out)')),
            h('span', {class: 'cell'}, place.connected ? h('span', {class: 'status working'}, 'Connected') : status(key)), h('span', {class: 'cell credit'}, QM.creditText(key.credit)))))))));
  }

  function draw() {
    const {projects} = QM.state;
    const words = text.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = projects.filter(project => {
      const content = [project.name, project.path, project.owner, ...project.keys.map(entry => QM.key(entry.id)?.label)].join(' ').toLowerCase();
      return words.every(word => content.includes(word));
    });
    count.textContent = shown.length === projects.length ? QM.count(projects.length, 'project') : `${shown.length} of ${QM.count(projects.length, 'project')}`;
    QM.fill(list, shown.length ? shown.map(card) : h('div', {class: 'empty'},
      h('h2', null, projects.length ? 'Nothing matches' : 'No projects yet'),
      !projects.length && h('p', null, 'A project shows up here once one of your folders contains a file with keys.'),
      !projects.length && h('div', {class: 'actions center'}, button('Choose a folder', () => QM.pickFolder(path => QM.addFolders([path])), 'primary'))));
  }

  QM.views['/projects'] = {
    title: 'Projects',
    mount(root) {
      const search = h('input', {type: 'search', value: text, placeholder: 'Search projects…', 'aria-label': 'Search projects', id: 'search', oninput: () => { text = search.value; draw(); }});
      count = h('p', {class: 'muted', role: 'status'});
      list = h('div', {class: 'stack'});
      root.append(h('div', {class: 'page-head'}, h('div', null, h('h1', null, 'Projects'), count)), h('div', {class: 'toolbar'}, search), list);
    },
    update() { if (!QM.busy(list)) draw(); },
  };
}
