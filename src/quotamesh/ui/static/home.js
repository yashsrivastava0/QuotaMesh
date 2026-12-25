'use strict';
{
  const {h, button, tile} = QM;
  let root;
  let chosen = null; // folders ticked during first run
  let eventsShown = false; // "Recent changes" stays as somebody left it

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
      const address = h('input', {type: 'text', value: data.path, spellcheck: 'false', 'aria-label': 'Folder path', 'data-done': 'true'});
      const open = item => h('li', null, h('button', {type: 'button', onclick: () => show(item.path)}, item.name));
      body.replaceChildren(
        h('form', {class: 'inline', onsubmit: event => { event.preventDefault(); show(address.value); }}, address, h('button', {class: 'button'}, 'Go')),
        h('ul', {class: 'browser'},
          data.parent ? h('li', null, h('button', {type: 'button', onclick: () => show(data.parent)}, '↑ Up one folder')) : data.drives.map(drive => open({name: drive, path: drive})),
          data.folders.map(open),
          !data.folders.length && h('li', {class: 'muted'}, 'No folders inside')),
        h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()),
          button('Use this folder', () => { dialog.close(); onpick(data.path); }, 'primary')));
      (body.querySelectorAll('.browser button')[data.parent ? 1 : 0] || body.querySelector('.primary')).focus();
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
      options.hidden = !paths.length;
      start.disabled = !chosen.size;
    };
    draw();
    area.append(options, h('div', {class: 'actions'}, start,
      button('Another folder…', () => QM.pickFolder(path => { chosen.add(path); draw(); })),
      button('Paste a key instead', QM.addKey, 'quiet'),
      !QM.state.demo && button('Get keys from my other device', QM.shareDevices, 'quiet')));
  }

  // --- Long lists ------------------------------------------------------------------------------------

  const whole = new Set(); // the lists that are shown in full
  // Five rows are enough to start with. The button stays after them, so it can also shorten the list.
  const rows = (name, items) => {
    const all = whole.has(name);
    return [h('ul', {class: 'rows'}, all ? items : items.slice(0, 5)),
      items.length > 5 && button(all ? 'Show fewer' : `Show all ${items.length}`, () => {
        whole[all ? 'delete' : 'add'](name);
        dashboard();
        document.activeElement.scrollIntoView({block: 'nearest'});
      }, 'quiet', {'data-id': 'more-' + name, 'aria-expanded': String(all)})];
  };

  // --- Who pays --------------------------------------------------------------------------------------

  // One click for every project. Keys follow their project, so taking it back gives the keys that
  // had this owner before their owner again.
  async function ownAll(projects, owner, control) {
    const ids = projects.map(project => project.id);
    const had = QM.state.keys.filter(key => key.owner === owner && QM.current(key).some(place => ids.includes(place.project_id))).map(key => key.id);
    if (!await QM.act(control, () => QM.api('/api/projects/owner', {projects: ids, owner}))) return;
    QM.toast(`${QM.count(ids.length, 'project')} set to ${owner}`, false, {label: 'Undo', run: () => QM.act(null, async () => {
      await QM.api('/api/projects/owner', {projects: ids, owner: null});
      if (had.length) await QM.api('/api/keys/change', {ids: had, owner});
    }, 'Taken back')});
  }

  function ownerCard(projects) {
    return h('section', {class: 'card'},
      h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Who pays for these projects?'),
        h('p', {class: 'muted'}, 'QuotaMesh never spends one owner’s key on another owner’s project.')),
      projects.length > 1 && h('div', {class: 'actions'}, h('span', {class: 'muted small'}, 'All of them:'),
        ['Company', 'Mine'].map(name => button(name, event => ownAll(projects, name, event.currentTarget))))),
      rows('owners', projects.map(project => h('li', {class: 'owner-row'},
        h('span', {class: 'key-name'}, h('strong', null, project.name), h('span', {class: 'muted'}, QM.count(project.keys.length, 'key'))),
        QM.ownerSelect(null, owner => QM.act(null, () => QM.api('/api/projects/owner', {projects: [project.id], owner}), 'Saved'), `Who pays for ${project.name}`)))));
  }

  // --- Needs you --------------------------------------------------------------------------------------

  const placeText = key => {
    const place = QM.current(key).find(item => !item.commented);
    return place && `${place.name} in ${place.file}. `;
  };
  const accountText = key => QM.account(key) && `Account: ${QM.account(key)}. `;
  const renew = (key, label) => key.manage_url && QM.external(label, key.manage_url, 'button');

  // Each row says where and what, and offers the best next step. The rest is in the key's panel.
  const ISSUES = {
    folder: ({folder}) => ({title: folder.exists ? 'A folder cannot be read' : 'A folder is missing',
      text: [folder.path, folder.exists && `. ${folder.problem}`], main: h('a', {class: 'button', href: '/settings'}, 'Settings')}),
    sync: () => ({title: 'Your other devices', text: QM.state.sync.problem, main: h('a', {class: 'button', href: '/settings'}, 'Settings')}),
    key: ({key}) => {
      const others = QM.working(key).length;
      const what = {rejected: 'was rejected', no_credit: 'has no credit', blocked: 'is blocked', expired: 'has expired'}[key.state];
      return {key, title: `${QM.name(key)} ${what}`,
        text: [placeText(key), accountText(key), others ? `${QM.count(others, 'other key')} for the same owner still ${others === 1 ? 'works' : 'work'}.` : 'No other key for the same owner works.'],
        main: others && QM.replaceable(key) ? button('Use another key', () => QM.replaceKey(key)) : renew(key, key.state === 'no_credit' ? 'Add credit' : 'Get a new key')};
    },
    ending: ({keys: [key, ...others], keys}) => (others.length
      ? {title: `${keys.length} keys expire soon`, text: `${QM.name(key)} ${QM.endText(key).toLowerCase()}. Then ${QM.names(others)}.`, main: button('Show', () => QM.showKeys({state: 'ending'}))}
      : {key, title: `${QM.name(key)} ${QM.endText(key).toLowerCase()}`, text: [placeText(key), accountText(key)], main: renew(key, 'Get a new key')}),
    ...QM.CARE_ROWS,
    unknown: ({keys}) => (keys.length === 1
      ? {title: `${QM.name(keys[0])} has no known service`, text: 'Say which service it belongs to, so that it can be checked.', main: button('Name it', () => QM.openKey(keys[0].id))}
      : {title: `${keys.length} keys have no known service`, text: QM.names(keys), main: button('Name them', () => QM.showKeys({text: 'unknown'}))}),
    habit: ({title, text, label, run}) => ({title, text, main: label && button(label, run, '', {'aria-label': `${label}: ${title}`})}),
  };
  // "It is fine as it is": gone until its cause changes.
  const hideButton = (subject, title) => subject && button('Hide', event => QM.hide(subject, event.currentTarget), 'quiet', {'aria-label': `Hide: ${title}`});
  // A row about no single key has a mark of its own, so that all rows line up.
  const mark = item => h('span', {class: QM.canWait(item) ? 'tile' : 'tile alert', 'aria-hidden': 'true'}, '!');
  const issue = item => {
    const {key, title, text, main} = ISSUES[item.kind](item);
    return h('li', {class: 'issue', 'data-id': key && `issue-${key.id}`}, key ? tile(key) : mark(item),
      h('div', {class: 'key-name'}, h('strong', null, QM.marked(title, key)), h('span', {class: 'muted wrap'}, text)),
      h('div', {class: 'actions'}, main, key && button('Details', () => QM.openKey(key.id), 'quiet', {'aria-label': `Details: ${title}`}), hideButton(item.subject, title)));
  };

  const EVENTS = {
    found: event => [event.label || 'A key', ' found in ', event.project || 'a project'],
    scanned: event => ['First scan: ', event.detail],
    added: event => [event.label || 'A key', ' added'],
    recharged: event => [event.label || 'A key', ' has credit again'],
    empty: event => [event.label || 'A key', ' has no credit'],
    blocked: event => [event.label || 'A key', ' is blocked'],
    synced: event => [event.detail],
    imported: event => [event.detail],
    ending: event => [event.label || 'A key', ` expires on ${QM.date(QM.lastDay(event.detail))}`],
    expired: event => [event.label || 'A key', ' has expired'],
    rejected: event => [event.label || 'A key', ' was rejected'],
    working: event => [event.label || 'A key', ' works again'],
    switched: event => [event.project || 'A project', ' switched to ', event.label || 'another key'],
    connected: event => [event.project || 'A project', ' connected'],
    disconnected: event => [event.project || 'A project', ' disconnected'],
    replaced: event => [event.label || 'A key', ' written to ', event.project || 'a project'],
    paid: event => [event.label || 'A key', ' has credit again'],
    retired: event => [event.label || 'A key', ' is off now, as you wanted'],
    lost: event => [event.project || 'A project', ': ', event.detail, ' lost some of its lines'],
  };

  // The name an event is told with: inside its project, only what the sentence does not say.
  const eventName = event => {
    const key = event.credential_id && QM.key(event.credential_id);
    if (!key) return event.label;
    const project = QM.state.projects.find(item => item.id === event.project_id);
    return QM.name(key, project && {parts: QM.namesIn(project, [key]).get(key.id)});
  };

  // Folded away: it is history, and nothing in it waits for anybody.
  const changes = () => h('section', {class: 'card fold-card'}, h('details', {open: eventsShown, ontoggle: event => { eventsShown = event.target.open; }},
    h('summary', null, h('h2', null, 'Recent changes')),
    QM.state.events.length ? h('ul', {class: 'events'}, QM.state.events.slice(0, 12).map(event => h('li', {class: event.kind},
      h('span', null, (EVENTS[event.kind] || (item => [item.detail || item.kind]))({...event, label: eventName(event)})), h('span', {class: 'muted'}, QM.time(event.ts)))))
      : h('p', {class: 'muted'}, 'New, empty and recharged keys will show up here.')));

  function dashboard() {
    const {state} = QM;
    const secrets = QM.secrets();
    const tally = name => secrets.filter(key => key.state === name).length;
    const chip = (name, label, filterBy = name) => tally(name) > 0 && h('button', {type: 'button', class: 'stat ' + name, onclick: () => QM.showKeys({state: filterBy})},
      h('strong', null, String(tally(name))), h('span', null, label));
    const money = QM.moneyLeft();
    const items = QM.needs(), urgent = items.filter(item => !QM.canWait(item)), later = items.filter(QM.canWait), projects = QM.projects(), unowned = projects.filter(project => !project.owner);
    QM.fill(root,
      h('div', {class: 'page-head'}, h('div', null, h('h1', null, 'Home'),
        h('p', {class: 'muted'}, `${QM.count(secrets.length, 'key')} in ${QM.count(projects.length, 'project')}`),
        money.total > 0 && h('p', {class: 'muted small'}, `${QM.dollars(money.total)} of credit left at ${QM.count(money.services, 'service')}, as far as known`)),
      button('Add key', QM.addKey, 'primary')),
      // One chip for every state, so that together they are all the keys.
      h('div', {class: 'stats'}, chip('working', 'working'), chip('no_credit', 'no credit'), chip('limited', 'rate limited'), chip('rejected', 'rejected'), chip('expired', 'expired'), chip('blocked', 'blocked'), chip('unchecked', 'not checked'),
        chip('stored', 'passwords and secrets'), chip('off', 'turned off')),
      scanning(),
      h('section', {class: 'card'}, h('h2', null, 'Needs you'),
        urgent.length ? rows('issues', urgent.map(issue)) : h('p', {class: 'muted'}, 'Nothing right now.')),
      !state.folders.length && folderCard(),
      state.settings.tool_files === null && !state.demo && toolsCard(),
      unowned.length > 0 && ownerCard(unowned),
      later.length > 0 && h('section', {class: 'card later'}, h('h2', null, 'When you have time'), rows('later', later.map(issue))),
      changes());
  }

  // Somebody who started with one pasted key, or stopped watching, still needs a way to the folders.
  const folderCard = () => h('section', {class: 'card'}, h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Find the keys in your projects'),
    h('p', {class: 'muted'}, 'No folder is watched. Choose the one with your projects, and QuotaMesh finds the keys in it.')),
  h('div', {class: 'actions'}, button('Add a project folder', () => QM.pickFolder(path => QM.addFolders([path])), 'primary'))));

  function toolsCard() {
    const answer = (yes, event) => QM.act(event.currentTarget, () => QM.api('/api/settings', {tool_files: yes}), yes ? 'Done' : 'You can change this in Settings.');
    return h('section', {class: 'card'}, h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Look at this computer’s tools too?'),
      h('p', {class: 'muted'}, 'AWS, Google Cloud, npm, Docker, Git, your shell profile and environment variables often hold keys as well. QuotaMesh would read those settings files, and never change them.')),
    h('div', {class: 'actions'}, button('No, thanks', event => answer(false, event), 'quiet'), button('Yes, look there', event => answer(true, event), 'primary'))));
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
