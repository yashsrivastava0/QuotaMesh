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
    // The key in use may come from another project of the same owner.
    const names = QM.namesIn(project, [...services.values()].map(item => item.using && QM.key(item.using)).filter(Boolean));
    return h('div', {class: 'linked'},
      h('p', null, h('strong', null, 'Connected. '), project.last_request_at
        ? ['Last request ', QM.time(project.last_request_at), '.']
        : 'No request yet: restart the app and use it once. If it stays like this, the app sets its own address in code.'),
      h('ul', null, [...services.values()].map(item => {
        const key = item.using && QM.key(item.using);
        if (!key) return null;
        // "Claude: using Claude" says nothing, so then the end of the value tells which one.
        const name = QM.name(key, {parts: names.get(key.id)}), shown = name === item.service_name && key.hint?.includes('…') ? `the key …${key.hint.split('…').pop()}` : name;
        return h('li', null, `${item.service_name}: using `, h('button', {type: 'button', class: 'link', onclick: () => QM.openKey(key.id)}, shown));
      })));
  }

  // --- Kept .env files -------------------------------------------------------------------------------

  // The copies QuotaMesh keeps of one file. A value is loaded only when somebody asks to see it.
  async function keptFile(file, title, where, control) {
    const {versions} = await QM.load(`/api/files/${file.id}/versions`, control) || {};
    if (!versions) return;
    const area = h('div', {class: 'stack'});
    const show = async (version, control) => {
      const kept = await QM.act(control, () => QM.api(`/api/files/${version.id}/reveal`, {}));
      if (kept) area.replaceChildren(h('pre', {class: 'text', tabindex: 0}, kept.content || '(empty)'), h('div', {class: 'actions'}, QM.copyButton('Copy all', kept.content, 'primary', true)));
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
      h('div', {class: 'actions'}, button('Show', event => keptFile(file, file.file, here, event.currentTarget), '', {'aria-label': `Show ${file.file} of ${project.name}`}),
        button(here.path ? 'Put it back' : 'Put it in…', event => place(file.id, here.path, event.currentTarget), 'primary', {'aria-label': `Put back ${file.file} of ${project.name}`})))));
  }

  function identifiers(project, names) {
    const ids = project.ids.map(QM.key).filter(Boolean);
    return ids.length > 0 && h('details', {class: 'ids', open: opened.has(project.id), ontoggle: event => { opened[event.target.open ? 'add' : 'delete'](project.id); }},
      h('summary', null, ids.length === 1 ? '1 ID or public key' : `${ids.length} IDs and public keys`),
      h('ul', {class: 'places'}, ids.map(key => h('li', null,
        h('button', {type: 'button', class: 'link', onclick: () => QM.openKey(key.id)}, QM.name(key, {parts: names.get(key.id)})), h('code', null, key.hint)))));
  }
  const opened = new Set();

  function limits(project) {
    const amounts = [['daily_limit_usd', 'day'], ['monthly_limit_usd', 'month']].filter(([name]) => project[name] !== null)
      .map(([name, unit]) => `${QM.dollars(project[name])} per ${unit}`);
    return project.connected_at && amounts.length > 0 && [h('p', {class: 'muted small'}, `Limit: ${amounts.join(', ')}`), h('p', {class: 'muted small'}, QM.COUNTED)];
  }

  // --- One project -----------------------------------------------------------------------------------

  // Many projects start closed, with only what tells them apart. What somebody opens stays open.
  const unfolded = new Map();
  const isOpen = project => unfolded.get(project.id) ?? (QM.state.projects.length <= 5 || Boolean(text) || Boolean(project.exists && missing(project).length));

  // A drive that is not connected comes back, a deleted folder does not.
  const away = project => !project.exists && h('span', {class: 'status rejected'}, project.gone ? 'Folder missing' : 'Folder cannot be reached');

  function summary(project) {
    const gone = missing(project).length;
    const broken = project.keys.filter(entry => QM.BROKEN.includes(QM.key(entry.id)?.state) && entry.places.some(place => !place.connected && !place.commented)).length;
    return h('div', {class: 'summary'}, project.connected_at && h('span', {class: 'status working'}, 'Connected'),
      away(project) || gone > 0 && h('span', {class: 'status rejected'}, gone === 1 ? 'File deleted' : `${gone} files deleted`),
      broken > 0 && h('span', {class: 'status rejected'}, QM.count(broken, 'broken key')),
      h('span', {class: 'muted'}, [project.owner, QM.count(project.keys.length, 'key')].filter(Boolean).join(' · ')));
  }

  // What a look at the files found, as a number that says whether opening it is worth it.
  const troubles = project => {
    const {lost = [], odd = [], missing = [], open = [], baked = [], mixed = [], overridden = [], unread = []} = project.checkup || {};
    return QM.lost(project.id, lost).length + odd.length + missing.filter(gap => gap.needed.length && (gap.exists || project.checkup.files.length)).length
      + [open, baked, mixed, overridden, unread].filter(rows => rows.length).length;
  };
  const checkupButton = project => {
    const found = troubles(project);
    return button(found ? `Check-up (${found})` : 'Check-up', event => QM.checkup(project, event.currentTarget), '', {'aria-label': `Check-up of ${project.name}${found ? `: ${found} to look at` : ''}`});
  };

  const forgetButton = project => button('Remove from the list', async event => {
    const sure = await QM.confirm(`Remove ${project.name} from the list?`, 'Its folder is gone. Its keys stay saved, and the kept copies of its .env files are deleted.', 'Remove');
    if (sure) QM.act(event.target, () => QM.api(`/api/projects/${project.id}`, undefined, 'DELETE'), 'Removed');
  }, 'quiet', {'aria-label': `Remove ${project.name} from the list`});

  function card(project) {
    const change = owner => QM.act(null, () => QM.api(`/api/projects/${project.id}`, {owner}, 'PATCH'), 'Saved');
    const open = isOpen(project), id = `project-${project.id}`;
    const fold = h('button', {type: 'button', class: 'fold', 'aria-expanded': String(open), 'aria-controls': id, onclick: () => { unfolded.set(project.id, !open); draw(); }}, project.name);
    return h('section', {class: 'card project', 'data-id': id},
      h('div', {class: 'card-head'},
        h('div', {class: 'key-name'}, h('h2', null, fold), h('span', {class: 'muted small path'}, project.computer ? 'Settings of the tools on this computer' : project.path),
          open && project.remote && h('span', {class: 'muted small path'}, project.remote)),
        open ? h('div', {class: 'actions'}, QM.ownerSelect(project.owner, change, `Who pays for ${project.name}`),
          project.connected_at && button('Limit', () => QM.limitDialog(project), '', {'aria-label': `Spending limit for ${project.name}`}),
          project.connected_at && button('Undo Connect', event => QM.disconnect(project, event.currentTarget), '', {'aria-label': `Undo Connect for ${project.name}`}),
          project.exists && !project.computer && checkupButton(project), away(project), project.gone && !project.computer && forgetButton(project),
          QM.canConnect(project) && button('Connect', event => QM.connect(project, event.currentTarget), 'primary', {'aria-label': `Connect ${project.name}`})) : summary(project)),
      h('div', {id, hidden: !open}, open && contents(project)));
  }

  // Inside its card a key needs no project and no payer in its name.
  const contents = project => {
    const names = QM.namesIn(project);
    return [connection(project), usage(project), limits(project), goneFiles(project),
      fileGroups(project).map(([file, rows]) => h('div', {class: 'file'}, h('h3', null, file, keptButton(project, file)),
        h('ul', {class: 'rows'}, rows.sort((a, b) => a.place.line - b.place.line).map(({place, key}) => key && h('li', {class: 'key-row'},
          h('button', {type: 'button', class: 'key-main', 'data-id': `key-${key.id}-${place.file}-${place.name}`, onclick: () => QM.openKey(key.id)}, tile(key),
            h('span', {class: 'key-name'}, h('strong', null, QM.nameNodes(names.get(key.id))), h('code', {class: 'muted'}, place.name, place.commented && ' (commented out)')),
            h('span', {class: 'cell state'}, place.connected ? h('span', {class: 'status working'}, 'Connected') : status(key)), h('span', {class: 'cell credit'}, QM.creditText(key.credit)))))))),
      identifiers(project, names)];
  };

  function keptButton(project, name) {
    const file = project.files.find(item => item.file === name && !item.missing);
    return file && button(file.versions > 1 ? `${file.versions} versions` : 'Kept copy', event => keptFile(file, name, null, event.currentTarget), 'quiet small', {'aria-label': `Kept copies of ${name} in ${project.name}`});
  }

  // --- Other devices ---------------------------------------------------------------------------------

  const STATES = {missing: '', same: 'Same as here', different: 'Different from the one here'};
  function remoteCard(project) {
    const here = {path: project.local};
    const secrets = project.keys.map(QM.key).filter(key => key && key.kind !== 'id');
    return h('section', {class: 'card project'},
      h('div', {class: 'key-name'}, h('h2', null, project.project), h('span', {class: 'muted small path'},
        [...(project.left ? [`Kept from ${project.device}, which no longer shares`] : [project.device && `On ${project.device}`, QM.count(secrets.length, 'key')]), project.remote].filter(Boolean).join(' · '))),
      h('ul', {class: 'rows'}, project.files.map(file => h('li', {class: 'issue'},
        h('div', {class: 'key-name'}, h('strong', null, file.file), h('span', {class: 'muted'}, STATES[file.state] || ['Saved ', QM.time(file.saved_at)])),
        h('div', {class: 'actions'}, button('Show', event => keptFile(file, `${file.file} from ${project.device}`, file.state === 'missing' && here, event.currentTarget), '', {'aria-label': `Show ${file.file} of ${project.project} from ${project.device}`}),
          file.state === 'missing' && button(project.local ? 'Create it here' : 'Create it in…', event => place(file.id, project.local, event.currentTarget), 'primary', {'aria-label': `Create ${file.file} of ${project.project} here`}))))));
  }

  function draw() {
    const words = text.toLowerCase().split(/\s+/).filter(Boolean);
    const found = (...parts) => words.every(word => parts.join(' ').toLowerCase().includes(word));
    const labels = ids => ids.map(id => QM.key(id)?.label);
    const projects = QM.projects();
    const deleted = QM.state.projects.filter(project => !projects.includes(project) && missing(project).length && found(project.name, project.path));
    const remote = QM.state.elsewhere.filter(item => item.files.length && found(item.project, item.device, item.remote, ...labels(item.keys)));
    const waiting = QM.state.waiting.filter(folder => found(folder.name, folder.path));
    const shown = projects.filter(project => found(project.name, project.path, project.owner, project.remote, ...labels([...project.keys.map(entry => entry.id), ...project.ids])));
    count.textContent = shown.length === projects.length ? QM.count(projects.length, 'project') : `${shown.length} of ${QM.count(projects.length, 'project')}`;
    QM.fill(list, shown.length ? shown.map(card) : !deleted.length && !remote.length && !waiting.length && h('div', {class: 'empty'},
      h('h2', null, projects.length ? 'Nothing matches' : 'No projects yet'),
      !projects.length && h('p', null, 'A project shows up here once one of your folders contains a file with keys.'),
      !projects.length && h('div', {class: 'actions center'}, button('Choose a folder', () => QM.pickFolder(path => QM.addFolders([path])), 'primary'))),
    waiting.length > 0 && h('h2', {class: 'section'}, 'Folders without a .env file yet'),
    waiting.length > 0 && h('section', {class: 'card'}, h('ul', {class: 'rows'}, waiting.map(folder => h('li', {class: 'issue'},
      h('div', {class: 'key-name'}, h('strong', null, folder.name), h('span', {class: 'muted wrap'}, folder.source
        ? `The same project ${folder.source.device ? `on ${folder.source.device}` : `in ${folder.source.path}`} has ${QM.count(folder.source.files.length, 'file')} to take over.`
        : `Its example file asks for ${QM.count(folder.missing.reduce((sum, gap) => sum + gap.needed.length + gap.preset.length, 0), 'variable')}.`)),
      button('Set up', event => QM.checkup(folder, event.currentTarget), 'primary', {'aria-label': `Set up ${folder.name}`}))))),
    remote.length > 0 && h('h2', {class: 'section'}, 'On your other devices'), remote.map(remoteCard),
    deleted.length > 0 && h('h2', {class: 'section'}, 'Deleted from this computer'), deleted.map(project => h('section', {class: 'card project'},
      h('div', {class: 'card-head'}, h('div', {class: 'key-name'}, h('h2', null, project.name), h('span', {class: 'muted small path'}, project.path)), h('div', {class: 'actions'}, project.gone && forgetButton(project))), goneFiles(project))));
  }

  QM.views['/projects'] = {
    title: 'Projects',
    mount(root) {
      const search = h('input', {type: 'search', value: text, placeholder: 'Search projects…', 'aria-label': 'Search projects', id: 'search', oninput: () => {
        text = search.value;
        for (const [id, open] of unfolded) if (!open) unfolded.delete(id); // a search shows what it finds
        draw();
      }});
      count = h('p', {class: 'muted', role: 'status'});
      list = h('div', {class: 'stack'});
      root.append(h('div', {class: 'page-head'}, h('div', null, h('h1', null, 'Projects'), count)), h('div', {class: 'toolbar'}, search), list);
    },
    update() { if (!QM.busy(list)) draw(); },
  };
}
