'use strict';
{
  const {h, button, tile} = QM;
  let root;
  let chosen = null; // folders ticked during first run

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
      h('p', {class: 'lead'}, 'QuotaMesh reads the .env files, settings and code in these folders, works out what each key is, and keeps everything encrypted on this computer.'));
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
      button('Paste a key instead', QM.addKey, 'quiet'),
      !QM.state.demo && button('Get keys from my other device', QM.shareDevices, 'quiet')));
  }

  // --- Who pays --------------------------------------------------------------------------------------

  function ownerCard(projects) {
    const save = (ids, owner) => QM.act(null, () => QM.api('/api/projects/owner', {projects: ids, owner}), 'Saved');
    return h('section', {class: 'card'},
      h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Who pays for these projects?'),
        h('p', {class: 'muted'}, 'QuotaMesh never spends one owner’s key on another owner’s project.')),
      projects.length > 1 && h('div', {class: 'actions'}, h('span', {class: 'muted small'}, 'All of them:'),
        ['Company', 'Mine'].map(name => button(name, () => save(projects.map(project => project.id), name))))),
      h('ul', {class: 'rows'}, projects.map(project => h('li', {class: 'owner-row'},
        h('span', {class: 'key-name'}, h('strong', null, project.name), h('span', {class: 'muted'}, QM.count(project.keys.length, 'key'))),
        QM.ownerSelect(null, owner => save([project.id], owner), `Who pays for ${project.name}`)))));
  }

  // --- Attention ------------------------------------------------------------------------------------

  function keyIssue(key) {
    const working = QM.siblings(key).filter(other => other.state === 'working');
    const project = QM.canConnectKey(key);
    const direct = QM.current(key).some(place => !place.commented && !place.connected && !place.code);
    const text = {rejected: 'was rejected by the service', no_credit: 'has no credit', blocked: 'is blocked', expired: 'has expired'}[key.state];
    return h('li', {class: 'issue'}, tile(key),
      h('div', {class: 'key-name'}, h('strong', null, `${key.label} ${text}`),
        h('span', {class: 'muted'}, `Used in ${QM.usedIn(key).join(', ')}. `, QM.account(key) && `Account: ${QM.account(key)}. `,
          working.length ? `${QM.count(working.length, 'other key')} for the same owner still ${working.length === 1 ? 'works' : 'work'}.` : 'No other key for the same owner works.')),
      h('div', {class: 'actions'},
        working.length > 0 && project && button(`Connect ${project.name}`, () => QM.connect(project), 'primary'),
        working.length > 0 && direct && button('Use another key', () => QM.replaceKey(key)),
        key.manage_url && h('a', {class: 'button', href: key.manage_url, target: '_blank', rel: 'noreferrer'}, key.state === 'no_credit' ? 'Add credit' : 'Replace it'),
        button('Details', () => QM.openKey(key.id))));
  }

  const EVENTS = {
    found: event => [event.label || 'A key', ' found in ', event.project || 'a project'],
    scanned: event => ['First scan: ', event.detail],
    added: event => [event.label || 'A key', ' added'],
    recharged: event => [event.label || 'A key', ' has credit again'],
    empty: event => [event.label || 'A key', ' has no credit'],
    blocked: event => [event.label || 'A key', ' is blocked'],
    synced: event => [event.detail],
    imported: event => [event.detail],
    ending: event => [event.label || 'A key', ` expires on ${QM.date(event.detail)}`],
    expired: event => [event.label || 'A key', ' has expired'],
    rejected: event => [event.label || 'A key', ' was rejected'],
    working: event => [event.label || 'A key', ' works again'],
    switched: event => [event.project || 'A project', ' switched to ', event.label || 'another key'],
    connected: event => [event.project || 'A project', ' connected'],
    disconnected: event => [event.project || 'A project', ' disconnected'],
    replaced: event => [event.label || 'A key', ' written to ', event.project || 'a project'],
  };

  function dashboard() {
    const {state} = QM;
    const secrets = QM.secrets();
    const tally = name => secrets.filter(key => key.state === name).length;
    const chip = (name, label, filterBy = name) => tally(name) > 0 && h('button', {type: 'button', class: 'stat ' + name, onclick: () => QM.showKeys({state: filterBy})},
      h('strong', null, String(tally(name))), h('span', null, label));
    const items = QM.attention(state);
    const list = items.filter(item => item.kind !== 'owner');
    const unowned = items.find(item => item.kind === 'owner');
    QM.fill(root,
      h('div', {class: 'page-head'}, h('div', null, h('h1', null, 'Home'),
        h('p', {class: 'muted'}, `${QM.count(secrets.length, 'key')} in ${QM.count(state.projects.length, 'project')}`)),
      button('Add key', QM.addKey, 'primary')),
      scanning(),
      h('div', {class: 'stats'}, chip('working', 'working'), chip('no_credit', 'no credit'), chip('limited', 'rate limited'), chip('rejected', 'rejected'), chip('expired', 'expired'), chip('blocked', 'blocked'), chip('unchecked', 'not checked')),
      state.settings.tool_files === null && !state.demo && toolsCard(),
      unowned && ownerCard(unowned.projects),
      h('section', {class: 'card'}, h('h2', null, 'Needs attention'),
        list.length ? h('ul', {class: 'rows'}, list.map(item => {
          if (item.kind === 'key') return keyIssue(item.key);
          if (item.kind === 'folder') return h('li', {class: 'issue'}, h('div', {class: 'key-name'}, h('strong', null, item.folder.exists ? 'A folder cannot be read' : 'A folder is missing'), h('span', {class: 'muted'}, item.folder.path, item.folder.exists && `. ${item.folder.problem}`)), h('a', {class: 'button', href: '/settings'}, 'Settings'));
          if (item.kind === 'sync') return h('li', {class: 'issue'}, h('div', {class: 'key-name'}, h('strong', null, 'Your other devices'), h('span', {class: 'muted'}, state.sync.problem)), h('a', {class: 'button', href: '/settings'}, 'Settings'));
          if (item.kind === 'ending') return h('li', {class: 'issue'}, h('div', {class: 'key-name'}, h('strong', null, item.keys.length === 1 ? `${item.keys[0].label}: ${QM.endText(item.keys[0]).toLowerCase()}` : `${item.keys.length} keys expire soon`), h('span', {class: 'muted'}, item.keys.length === 1 ? `Used in ${QM.usedIn(item.keys[0]).join(', ')}` : names(item.keys))),
            button('Show', () => (item.keys.length === 1 ? QM.openKey(item.keys[0].id) : QM.showKeys({state: 'ending'}))));
          return h('li', {class: 'issue'}, h('div', {class: 'key-name'}, h('strong', null, `${QM.count(item.keys.length, 'key')} without a known service`), h('span', {class: 'muted'}, names(item.keys))),
            button(item.keys.length === 1 ? 'Name it' : 'Name them', () => (item.keys.length === 1 ? QM.openKey(item.keys[0].id) : QM.showKeys({text: 'unknown'}))));
        })) : h('p', {class: 'muted'}, 'Nothing right now.')),
      safety(),
      h('section', {class: 'card'}, h('h2', null, 'Recent changes'),
        state.events.length ? h('ul', {class: 'events'}, state.events.slice(0, 12).map(event => h('li', {class: event.kind},
          h('span', null, (EVENTS[event.kind] || (item => [item.detail || item.kind]))(event)), h('span', {class: 'muted'}, QM.time(event.ts))))) : h('p', {class: 'muted'}, 'New, empty and recharged keys will show up here.')));
  }

  const names = keys => keys.slice(0, 4).map(key => key.label).join(', ') + (keys.length > 4 ? ` and ${keys.length - 4} more` : '');

  function toolsCard() {
    const answer = (yes, event) => QM.act(event.currentTarget, () => QM.api('/api/settings', {tool_files: yes}), yes ? 'Done' : 'You can change this in Settings.');
    return h('section', {class: 'card'}, h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Look at this computer’s tools too?'),
      h('p', {class: 'muted'}, 'AWS, Google Cloud, npm, Docker, Git, your shell profile and environment variables often hold keys as well. QuotaMesh would read those settings files, and never change them.')),
    h('div', {class: 'actions'}, button('No, thanks', event => answer(false, event), 'quiet'), button('Yes, look there', event => answer(true, event), 'primary'))));
  }

  // Habits that make a leak likely. Nothing is broken, so they stay out of the list above.
  const ADVICE = {
    code: 'Keys belong in a .env file, so they do not travel with the code.',
    git: 'Everyone who can see the repository can read it. Replace the key, then keep the file out of Git.',
    browser: 'Every visitor of the website can read it. Allow the key only for your address, or call the service from a server.',
    reused: 'One leak opens every account with that password.',
  };
  function safety() {
    const risks = QM.risks();
    return risks.length > 0 && h('section', {class: 'card'}, h('h2', null, 'Worth making safer'),
      h('ul', {class: 'rows'}, risks.map(({kind, name, keys}) => h('li', {class: 'issue'},
        h('div', {class: 'key-name'}, h('strong', null, `${name}: ${QM.count(keys.length, kind === 'reused' ? 'login' : 'key')}`), h('span', {class: 'muted wrap'}, ADVICE[kind])),
        button('Show', () => (keys.length === 1 ? QM.openKey(keys[0].id) : QM.showKeys({state: kind})), '', {'aria-label': `Show: ${name}`})))));
  }

  function scanning() {
    const {scan} = QM.state;
    return scan && h('p', {class: 'notice busy', role: 'status'}, `Looking in ${scan.folder}: ${QM.count(scan.keys, 'key')} in ${QM.count(scan.files, 'file')} so far…`);
  }

  QM.views['/'] = {
    title: 'Home',
    mount(area) { root = h('div'); area.append(root); },
    update() {
      const {folders, keys, scan} = QM.state;
      const empty = !folders.length && !keys.length;
      if (empty && root.querySelector('.welcome')) return; // Keep the ticked boxes.
      if (empty) welcome();
      else if (scan && !keys.length) root.replaceChildren(h('div', {class: 'welcome'}, h('h1', null, 'Looking for keys…'),
        QM.state.desktop && h('p', {class: 'lead'}, 'QuotaMesh reads the .env files, settings and code in your project folders and keeps the keys encrypted on this computer. You can change the folders in Settings.'), scanning()));
      else if (!QM.busy(root)) dashboard();
    },
  };
}
