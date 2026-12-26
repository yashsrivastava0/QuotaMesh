'use strict';
// "Search or run": plain words find pages, keys, projects and actions. Matching happens here only.
{
  const {h, button} = QM;
  let dialog = null;

  // --- What can be found -------------------------------------------------------------------------

  const item = (group, icon, label, words, run, note = '') => ({group, icon, label, note, run, text: `${label} ${words}`.toLowerCase()});

  function commands() {
    const {state} = QM;
    const found = [];
    const add = (...parts) => found.push(item(...parts));
    const page = (path, label, icon, words) => add('Pages', icon, label, 'page go to ' + words, () => QM.go(path, true));

    add('Actions', 'plus', 'Add a key', 'add key new paste secret password env', () => QM.addKey(), 'Paste a key or .env file');
    add('Actions', 'folder', 'Add a folder', 'add folder project scan choose directory', () => QM.pickFolder(path => QM.addFolders([path])));
    add('Actions', 'refresh', 'Check all keys', 'check all keys test verify now', () => QM.act(null, () => QM.api('/api/check', {}), result => `Checked ${QM.count(result.checked, 'key')}`));
    add('Actions', 'download', 'Save recovery file', 'save recovery file backup export', () => QM.recoveryDialog());
    if (!state.demo) {
      add('Actions', 'devices', 'Connect a computer', 'connect pair computer mac windows sync devices', () => { QM.go('/devices'); QM.connectComputer(); });
      add('Actions', 'devices', 'Connect your phone', 'connect phone iphone android qr code scan devices', () => { QM.go('/devices'); QM.connectPhone(); });
      add('Actions', 'download', 'Open a share file', 'open share file receive airdrop bluetooth import', () => QM.openShare());
    }
    if (state.keys.length) add('Actions', 'external', 'Make a share file', 'make share file send airdrop bluetooth export', () => QM.shareFile());
    const theme = state.settings.theme || 'system';
    for (const [value, label, icon, words] of [['dark', 'Use dark theme', 'moon', 'dark mode theme appearance night'],
      ['light', 'Use light theme', 'sun', 'light mode theme appearance day bright'], ['system', 'Match the system theme', 'monitor', 'system auto theme mode appearance']]) {
      if (theme !== value) add('Actions', icon, label, words, () => QM.setting({theme: value}));
    }
    add('Actions', 'settings', state.settings.reduce_glass ? 'Turn transparency back on' : 'Reduce transparency', 'transparency glass blur solid appearance',
      () => QM.setting({reduce_glass: !state.settings.reduce_glass}));
    add('Actions', 'keyboard', 'Keyboard shortcuts', 'keyboard shortcuts help keys', () => QM.showShortcuts());

    page('/', 'Home', 'home', 'overview dashboard start attention');
    page('/keys', 'Keys', 'key', 'all keys list secrets');
    page('/projects', 'Projects', 'folder', 'folders apps');
    page('/activity', 'Activity', 'activity', 'usage cost spending requests history tokens money');
    page('/devices', 'Devices', 'devices', 'computers phone share sync airdrop bluetooth pair');
    page('/settings', 'Settings', 'settings', 'preferences options appearance folders recovery');

    // Ready-made lists of keys.
    const list = (label, words, filters, icon = 'list') => add('Key lists', icon, label, words, () => QM.showKeys(filters));
    for (const [name, label, words] of [['attention', 'Keys that need attention', 'need attention problem broken issue fix wrong'],
      ['no_credit', 'Keys with no credit', 'no credit empty out of money balance billing'], ['rejected', 'Rejected keys', 'rejected invalid revoked dead'],
      ['blocked', 'Blocked keys', 'blocked region location'], ['limited', 'Rate limited keys', 'rate limited slow quota'],
      ['working', 'Working keys', 'working good ok'], ['unchecked', 'Keys not checked yet', 'unchecked not checked untested']]) {
      const number = state.keys.filter(key => name === 'attention' ? ['rejected', 'no_credit', 'blocked'].includes(key.state) : key.state === name).length;
      // Listed even when empty, so the question "is any key rejected?" still gets an answer.
      add('Key lists', 'list', label, words, () => QM.showKeys({state: name}), number ? QM.count(number, 'key') : 'None right now');
    }
    for (const owner of state.owners) {
      list(`Keys paid by ${owner}`, `${owner} owner who pays`, {owner}, 'user');
    }
    const names = [...new Set(state.keys.map(key => key.service_name))];
    for (const service of names) {
      list(`All ${service} keys`, 'service', {text: service}, 'key');
      for (const owner of state.owners) {
        if (state.keys.some(key => key.owner === owner && key.service_name === service)) {
          list(`${owner}: ${service} keys`, 'owner service', {owner, text: service}, 'user');
        }
      }
    }

    for (const project of state.projects) {
      if (project.connected_at) add('Projects', 'unlink', `Undo Connect for ${project.name}`, 'disconnect undo restore project', () => { QM.go('/projects'); QM.disconnect(project); });
      else if (QM.canConnect(project)) add('Projects', 'link', `Connect ${project.name}`, 'connect link project switch', () => { QM.go('/projects'); QM.connect(project); });
      add('Projects', 'folder', project.name, `project open ${project.path} ${project.owner || ''}`, () => {
        QM.go('/projects');
        const box = document.getElementById('search');
        box.value = project.name;
        box.dispatchEvent(new Event('input'));
      }, project.owner || 'No owner');
    }

    for (const key of state.keys) {
      const words = [key.service_name, key.kind_name, key.owner, key.state_name, key.username, key.env_name, key.hint, 'key',
        ...key.places.flatMap(place => [place.project, place.name])].filter(Boolean).join(' ');
      add('Keys', 'key', key.label, words, () => QM.openKey(key.id), [key.service_name, key.state !== 'stored' && key.state_name].filter(Boolean).join(', '));
      add('Copy', 'copy', `Copy ${key.label}`, `${words} clipboard`, () => QM.copyKey(key, null), 'Value only');
      if (key.env_name) add('Copy', 'copy', `Copy ${key.label} as ${key.env_name}=value`, `${words} clipboard env line`, () => QM.copyKey(key, null, 'env'), 'For a .env file');
    }
    return found;
  }

  // Words that carry no meaning here, so "show me the claude keys" still finds them.
  const SKIP = new Set(['a', 'an', 'the', 'my', 'me', 'show', 'find', 'please', 'with', 'of', 'for']);

  function search(query) {
    const typed = query.toLowerCase().split(/[^\p{L}\p{N}_.-]+/u).filter(Boolean);
    const words = typed.filter(word => !SKIP.has(word));
    // Copy entries repeat every key, so they appear only once "cop…" is typed.
    const copying = words.some(word => word.length > 2 && 'copy'.startsWith(word));
    const all = commands().filter(entry => entry.group !== 'Copy' || copying);
    if (!words.length) return all.filter(entry => ['Actions', 'Pages'].includes(entry.group)).slice(0, 12);
    const scored = [];
    for (const entry of all) {
      const parts = entry.text.split(/[^\p{L}\p{N}]+/u);
      const label = entry.label.toLowerCase();
      let score = 0;
      const every = words.every(word => {
        // Very short words must start a word, or "no" would match "another".
        const starts = parts.some(part => part.startsWith(word));
        if (!starts && (word.length < 3 || !entry.text.includes(word))) return false;
        score += (label.includes(word) ? 3 : 1) + (starts ? 1 : 0);
        return true;
      });
      if (every) scored.push([score + (label.startsWith(words.join(' ')) ? 5 : 0), entry]);
    }
    scored.sort((a, b) => b[0] - a[0]);
    // Keep each group together, best group first.
    const groups = new Map();
    for (const [, entry] of scored.slice(0, 30)) {
      if (!groups.has(entry.group)) groups.set(entry.group, []);
      groups.get(entry.group).push(entry);
    }
    return [...groups.values()].flat();
  }

  // --- The window ----------------------------------------------------------------------------------

  QM.openPalette = () => {
    if (dialog) { dialog.close(); return; }
    for (const other of document.querySelectorAll('dialog[open]')) other.close();
    let shown = [];
    let selected = 0;
    const input = h('input', {type: 'text', class: 'palette-input', role: 'combobox', 'aria-expanded': 'true', 'aria-controls': 'palette-list',
      'aria-autocomplete': 'list', 'aria-label': 'Search or run a command', placeholder: 'Try “no credit” or “add key”', autocomplete: 'off', spellcheck: 'false'});
    const list = h('ul', {class: 'palette-list', id: 'palette-list', role: 'listbox', 'aria-label': 'Results'});
    const box = h('dialog', {class: 'palette', 'aria-label': 'Search or run'},
      h('div', {class: 'palette-field'}, QM.icon('search'), input), list,
      h('p', {class: 'palette-hint'}, h('kbd', null, '↑'), h('kbd', null, '↓'), ' to move, ', h('kbd', null, 'Enter'), ' to open, ', h('kbd', null, 'Esc'), ' to close'));
    dialog = box;

    const mark = (index, scroll) => {
      selected = index;
      const options = list.querySelectorAll('[role=option]');
      options.forEach((option, at) => option.setAttribute('aria-selected', String(at === index)));
      if (options[index]) {
        input.setAttribute('aria-activedescendant', options[index].id);
        if (scroll) options[index].scrollIntoView({block: 'nearest'});
      } else input.removeAttribute('aria-activedescendant');
    };
    const run = index => {
      const entry = shown[index];
      if (!entry) return;
      box.close();
      entry.run();
    };
    const draw = () => {
      shown = search(input.value);
      let group = '';
      list.replaceChildren(...shown.flatMap((entry, index) => {
        const heading = entry.group !== group && h('li', {class: 'palette-group', role: 'presentation'}, entry.group);
        group = entry.group;
        return QM.solid([heading, h('li', {role: 'option', id: `palette-option-${index}`, onclick: () => run(index),
          onpointermove: () => { if (selected !== index) mark(index); }, onmousedown: event => event.preventDefault()},
        QM.icon(entry.icon), h('div', {class: 'key-name'}, entry.label), entry.note && h('span', {class: 'muted'}, entry.note))]);
      }));
      if (!shown.length) list.append(h('li', {class: 'palette-group', role: 'presentation'}, 'Nothing matches. Try a key, a project or an action.'));
      list.scrollTop = 0;
      mark(0);
    };
    input.addEventListener('input', draw);
    input.addEventListener('keydown', event => {
      const step = {ArrowDown: 1, ArrowUp: -1}[event.key];
      if (step && shown.length) {
        event.preventDefault();
        mark((selected + step + shown.length) % shown.length, true);
      } else if (event.key === 'Enter' && !event.isComposing) {
        event.preventDefault();
        run(selected);
      } else if (event.key === 'Escape') {
        event.preventDefault();
        box.close();
      }
    });
    box.addEventListener('close', () => {
      if (box.contains(document.getElementById('toast'))) document.body.append(document.getElementById('toast'));
      box.remove();
      if (dialog === box) dialog = null;
    });
    // A click outside the content lands on the dialog element itself.
    box.addEventListener('click', event => { if (event.target === box) box.close(); });
    document.body.append(box);
    box.showModal();
    draw();
    input.focus();
  };

  // --- Keyboard shortcuts --------------------------------------------------------------------------

  const PAGE_KEYS = {h: ['/', 'Home'], k: ['/keys', 'Keys'], p: ['/projects', 'Projects'], a: ['/activity', 'Activity'], d: ['/devices', 'Devices'], s: ['/settings', 'Settings']};
  const command = QM.mac ? '⌘' : 'Ctrl';

  QM.showShortcuts = () => {
    if (document.querySelector('dialog[open]')) return;
    const row = (keys, words) => h('div', null, h('dt', null, keys.map(key => h('kbd', null, key))), h('dd', null, words));
    const shortcuts = QM.dialog('Keyboard shortcuts', h('dl', {class: 'shortcuts'},
      row([command, 'K'], 'Search or run a command'),
      row(['/'], 'Search keys or projects'),
      Object.entries(PAGE_KEYS).map(([key, [, name]]) => row(['g', key], `Go to ${name}`)),
      row(['?'], 'Show these shortcuts'),
      row(['Esc'], 'Close a window')), 'small');
    shortcuts.querySelector('.close').focus();
  };

  const typing = element => element?.matches('input:not([type=checkbox]):not([type=radio]),textarea,select,[contenteditable]');
  let waiting = 0; // when "g" was pressed

  document.addEventListener('keydown', event => {
    if (event.defaultPrevented) return;
    const active = document.activeElement;
    if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k') {
      // A search box is safe to leave; any other field may hold unsaved typing.
      if (typing(active) && active.type !== 'search' && !dialog) return;
      // A form in a window would lose what was typed, so it stays in front.
      if (!dialog && document.querySelector('dialog[open]:not(.drawer)')) return;
      event.preventDefault();
      QM.openPalette();
      return;
    }
    if (event.ctrlKey || event.metaKey || event.altKey || typing(active) || document.querySelector('dialog[open]')) return;
    if (event.key === '?') {
      event.preventDefault();
      QM.showShortcuts();
    } else if (event.key === 'g') {
      waiting = Date.now();
    } else if (PAGE_KEYS[event.key] && Date.now() - waiting < 1500) {
      event.preventDefault();
      waiting = 0;
      QM.go(PAGE_KEYS[event.key][0], true);
    } else waiting = 0;
  });

  const opener = document.getElementById('open-palette');
  if (opener) {
    opener.addEventListener('click', () => QM.openPalette());
    const hint = opener.querySelector('kbd');
    if (hint) hint.textContent = QM.mac || QM.state.desktop === 'mac' ? '⌘K' : 'Ctrl K';
  }
}
