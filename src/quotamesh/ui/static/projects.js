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

  // --- Kept .env files -------------------------------------------------------------------------------

  // The copies QuotaMesh keeps of one file. A value is loaded only when somebody asks to see it.
  async function keptFile(file, title, where) {
    let versions;
    try { ({versions} = await QM.api(`/api/files/${file.id}/versions`)); } catch (error) { QM.toast(error.message, true); return; }
    const area = h('div', {class: 'stack'});
    const show = async (version, control) => {
      const kept = await QM.act(control, () => QM.api(`/api/files/${version.id}/reveal`, {}));
      if (kept) area.replaceChildren(h('pre', {class: 'text', tabindex: 0}, kept.content || '(empty)'), h('div', {class: 'actions'}, QM.copyButton('Copy all', kept.content, 'primary')));
    };
    const dialog = QM.dialog(title, h('div', {class: 'stack'},
      h('p', {class: 'muted'}, 'QuotaMesh keeps the last ten versions, encrypted.'),
      h('ul', {class: 'rows'}, versions.map((version, index) => h('li', {class: 'issue'},
        h('div', {class: 'key-name'}, h('strong', null, index ? 'Earlier version' : 'Newest version'), h('span', {class: 'muted'}, QM.time(version.saved_at))),
        h('div', {class: 'actions'}, button('Show', event => show(version, event.currentTarget)),
          where && button(where.path ? 'Put it back' : 'Put it in…', event => place(version.id, where.path, event.currentTarget, () => dialog.close())))))),
      area), 'wide');
  }

  const place = (id, here, control, done) => {
    const create = folder => QM.act(control, () => QM.api(`/api/files/${id}/create`, {folder}), result => `Created ${result.path}.${result.disconnected ? ' It has your own keys again, so the project is no longer connected.' : ''}`).then(result => result && done?.());
    if (here) create(null); else QM.pickFolder(create);
  };

  const missing = project => project.files.filter(file => file.missing);
  function goneFiles(project) {
    const files = missing(project), here = {path: project.exists};
    return files.length > 0 && h('ul', {class: 'rows kept'}, files.map(file => h('li', {class: 'issue'},
      h('div', {class: 'key-name'}, h('strong', null, file.file), h('span', {class: 'muted'}, 'Deleted. QuotaMesh kept a copy from ', QM.time(file.saved_at), '.')),
      h('div', {class: 'actions'}, button('Show', () => keptFile(file, file.file, here), '', {'aria-label': `Show ${file.file} of ${project.name}`}),
        button(here.path ? 'Put it back' : 'Put it in…', event => place(file.id, here.path, event.currentTarget), 'primary', {'aria-label': `Put back ${file.file} of ${project.name}`})))));
  }

  function identifiers(project) {
    const ids = project.ids.map(QM.key).filter(Boolean);
    return ids.length > 0 && h('details', {class: 'ids', open: opened.has(project.id), ontoggle: event => { opened[event.target.open ? 'add' : 'delete'](project.id); }},
      h('summary', null, `${QM.count(ids.length, 'ID')} and public keys`),
      h('ul', {class: 'places'}, ids.map(key => h('li', null,
        h('button', {type: 'button', class: 'link', onclick: () => QM.openKey(key.id)}, key.label), h('code', null, key.hint)))));
  }
  const opened = new Set();

  function card(project) {
    const change = owner => QM.act(null, () => QM.api(`/api/projects/${project.id}`, {owner}, 'PATCH'), 'Saved');
    return h('section', {class: 'card project'},
      h('div', {class: 'card-head'},
        h('div', {class: 'key-name'}, h('h2', null, project.name), h('span', {class: 'muted small path'}, project.computer ? 'Settings of the tools on this computer' : project.path),
          project.remote && h('span', {class: 'muted small path'}, project.remote)),
        h('div', {class: 'actions'}, QM.ownerSelect(project.owner, change, `Who pays for ${project.name}`),
          project.connected_at && button('Limit', () => QM.limitDialog(project), '', {'aria-label': `Spending limit for ${project.name}`}),
          project.connected_at && button('Undo Connect', event => QM.disconnect(project, event.currentTarget), '', {'aria-label': `Undo Connect for ${project.name}`}),
          QM.canConnect(project) && button('Connect', () => QM.connect(project), 'primary', {'aria-label': `Connect ${project.name}`}))),
      connection(project), usage(project), goneFiles(project),
      fileGroups(project).map(([file, rows]) => h('div', {class: 'file'}, h('h3', null, file, keptButton(project, file)),
        h('ul', {class: 'rows'}, rows.sort((a, b) => a.place.line - b.place.line).map(({place, key}) => key && h('li', {class: 'key-row'},
          h('button', {type: 'button', class: 'key-main', onclick: () => QM.openKey(key.id)}, tile(key),
            h('span', {class: 'key-name'}, h('strong', null, key.label), h('code', {class: 'muted'}, place.name, place.commented && ' (commented out)')),
            h('span', {class: 'cell'}, place.connected ? h('span', {class: 'status working'}, 'Connected') : status(key)), h('span', {class: 'cell credit'}, QM.creditText(key.credit)))))))),
      identifiers(project));
  }

  function keptButton(project, name) {
    const file = project.files.find(item => item.file === name && !item.missing);
    return file && button(file.versions > 1 ? `${file.versions} versions` : 'Kept copy', () => keptFile(file, name), 'quiet small', {'aria-label': `Kept copies of ${name} in ${project.name}`});
  }

  // --- Other devices ---------------------------------------------------------------------------------

  const STATES = {missing: '', same: 'Same as here', different: 'Different from the one here'};
  function remoteCard(project) {
    const here = {path: project.local};
    const secrets = project.keys.map(QM.key).filter(key => key && key.kind !== 'id');
    return h('section', {class: 'card project'},
      h('div', {class: 'key-name'}, h('h2', null, project.project), h('span', {class: 'muted small path'},
        [project.device && `On ${project.device}`, QM.count(secrets.length, 'key'), project.remote].filter(Boolean).join(' · '))),
      h('ul', {class: 'rows'}, project.files.map(file => h('li', {class: 'issue'},
        h('div', {class: 'key-name'}, h('strong', null, file.file), h('span', {class: 'muted'}, STATES[file.state] || ['Saved ', QM.time(file.saved_at)])),
        h('div', {class: 'actions'}, button('Show', () => keptFile(file, `${file.file} from ${project.device}`, file.state === 'missing' && here), '', {'aria-label': `Show ${file.file} of ${project.project} from ${project.device}`}),
          file.state === 'missing' && button(project.local ? 'Create it here' : 'Create it in…', event => place(file.id, project.local, event.currentTarget), 'primary', {'aria-label': `Create ${file.file} of ${project.project} here`}))))));
  }

  function draw() {
    const words = text.toLowerCase().split(/\s+/).filter(Boolean);
    const found = (...parts) => words.every(word => parts.join(' ').toLowerCase().includes(word));
    const labels = ids => ids.map(id => QM.key(id)?.label);
    // A deleted project without copies of its files has nothing left to offer.
    const projects = QM.state.projects.filter(project => project.exists || project.connected_at || project.keys.length);
    const deleted = QM.state.projects.filter(project => !projects.includes(project) && missing(project).length && found(project.name, project.path));
    const remote = QM.state.elsewhere.filter(item => item.files.length && found(item.project, item.device, item.remote, ...labels(item.keys)));
    const shown = projects.filter(project => found(project.name, project.path, project.owner, project.remote, ...labels([...project.keys.map(entry => entry.id), ...project.ids])));
    count.textContent = shown.length === projects.length ? QM.count(projects.length, 'project') : `${shown.length} of ${QM.count(projects.length, 'project')}`;
    QM.fill(list, shown.length ? shown.map(card) : !deleted.length && !remote.length && h('div', {class: 'empty'},
      h('h2', null, projects.length ? 'Nothing matches' : 'No projects yet'),
      !projects.length && h('p', null, 'A project shows up here once one of your folders contains a file with keys.'),
      !projects.length && h('div', {class: 'actions center'}, button('Choose a folder', () => QM.pickFolder(path => QM.addFolders([path])), 'primary'))),
    remote.length > 0 && h('h2', {class: 'section'}, 'On your other devices'), remote.map(remoteCard),
    deleted.length > 0 && h('h2', {class: 'section'}, 'Deleted from this computer'), deleted.map(project => h('section', {class: 'card project'},
      h('div', {class: 'key-name'}, h('h2', null, project.name), h('span', {class: 'muted small path'}, project.path)), goneFiles(project))));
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
