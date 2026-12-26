'use strict';
{
  const {h, button} = QM;
  let root;

  function folders() {
    const {state} = QM;
    return h('section', {class: 'card'},
      h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Folders'), h('p', {class: 'muted'}, 'Changed .env files are noticed within seconds, new projects within ten minutes.')),
        h('div', {class: 'actions'}, state.folders.length > 0 && button('Scan now', event => {
          QM.act(event.currentTarget, () => QM.api('/api/scan', {}), result => (result.new ? `${QM.count(result.new, 'new key')} found` : 'No new keys'));
          QM.followScan();
        }), button('Add folder', () => QM.pickFolder(path => QM.addFolders([path])), 'primary'))),
      state.scan && h('p', {class: 'notice busy', role: 'status'}, `Looking in ${state.scan.folder}…`),
      state.folders.length ? h('ul', {class: 'rows'}, state.folders.map(folder => h('li', {class: 'issue'},
        h('div', {class: 'key-name'}, h('strong', {class: 'path'}, folder.path),
          h('span', {class: folder.exists && !folder.problem ? 'muted' : 'warn'}, folder.exists && folder.problem ? folder.problem : folder.exists ? ['Scanned ', QM.time(folder.scanned_at), ` · ${QM.count(folder.files, 'file')} with settings`] : 'This folder no longer exists')),
        button('Stop watching', async event => {
          const sure = await QM.confirm('Stop watching this folder?', `${folder.path}. Its keys stay saved in QuotaMesh and its files are not changed.`, 'Stop watching', false);
          if (sure) QM.act(event.target, () => QM.api('/api/folders/' + folder.id, undefined, 'DELETE'), 'Done');
        }, 'quiet')))) : h('p', {class: 'muted'}, 'No folders yet.'));
  }

  QM.recoveryDialog = onsaved => {
    const {min_passphrase: least} = QM.state.settings;
    const first = h('input', {type: 'password', autocomplete: 'new-password', required: true, minlength: least});
    const second = h('input', {type: 'password', autocomplete: 'new-password', required: true, minlength: least});
    const dialog = QM.dialog('Save a recovery file', h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      if (first.value !== second.value) { QM.toast('The two passphrases are different.', true); return; }
      if (QM.state.desktop) {
        const done = await QM.act(event.submitter, () => QM.api('/api/desktop/recovery', {passphrase: first.value}), result => (result.saved ? 'Recovery file saved' : 'Nothing was saved'));
        if (!done?.saved) return;
        dialog.close();
        onsaved?.();
        return;
      }
      const file = await QM.act(event.submitter, async () => (await QM.request('/api/recovery', {passphrase: first.value})).blob(), 'Recovery file saved to your downloads');
      if (!file) return;
      const url = URL.createObjectURL(file);
      h('a', {href: url, download: `quotamesh-recovery-${new Date().toISOString().slice(0, 10)}.qmr`}).click();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      dialog.close();
      onsaved?.();
    }},
    h('p', null, 'One encrypted file with all your keys. Keep it somewhere other than this computer, such as a USB stick or your cloud drive.'),
    QM.field('Passphrase', first, `At least ${least} characters. Nobody can open the file without it, so write it down.`),
    QM.field('Passphrase again', second),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Save file'))));
    first.focus();
  };

  function recovery() {
    const {settings, keys} = QM.state;
    const saved = settings.recovery_saved_at;
    const newer = saved ? keys.filter(key => key.created_at > saved).length : 0;
    return h('section', {class: 'card'}, h('div', {class: 'card-head'},
      h('div', null, h('h2', null, 'Recovery file'), h('p', {class: 'muted'}, saved
        ? ['Last saved ', QM.time(saved), newer ? `. ${QM.count(newer, 'key')} added since then.` : '.']
        : 'Not saved yet. If this computer breaks, a recovery file brings your keys back.')),
      h('div', {class: 'actions'},
        QM.state.desktop && button('Restore from a file', event => QM.act(event.currentTarget, () => QM.api('/api/desktop/restore', {})), 'quiet'),
        button(saved ? 'Save a new one' : 'Save recovery file', () => QM.recoveryDialog(), saved ? '' : 'primary'))),
    h('p', {class: 'muted small'}, settings.vault === 'keychain'
      ? 'Keys are encrypted. The master key is kept by your operating system’s credential store.'
      : 'Keys are encrypted. The master key is a file that only your user account can read.'));
  }

  function checks() {
    const {settings} = QM.state;
    const option = (name, title, text) => h('label', {class: 'option'},
      h('input', {type: 'checkbox', name, checked: settings[name], onchange: event => QM.act(event.target, () => QM.api('/api/settings', {[name]: event.target.checked}), 'Saved')}),
      h('span', null, h('strong', null, title), h('span', {class: 'muted'}, text)));
    return h('section', {class: 'card'}, h('h2', null, 'Checking keys'),
      option('checks_enabled', 'Check keys automatically', 'New keys at once, empty ones every 30 minutes, the rest about once a day. Each key is sent only to its own service.'),
      option('paid_checks', 'Test credit on Claude and OpenAI', 'These two show an empty balance only when asked to write something. QuotaMesh asks for one token when it finds a key, when it retries an empty one and when you press Check. That costs a tiny fraction of a cent.'));
  }

  // How the desktop app starts when the person signs in to the computer.
  QM.quietStart = () => `It opens ${QM.state.desktop === 'mac' ? 'in the menu bar' : 'next to the clock'}, without a window.`;

  function startup() {
    const {autostart} = QM.state.settings;
    if (autostart === null) return '';
    const how = QM.state.desktop ? QM.quietStart() : 'It runs in the background, without a window. Open it with `quotamesh open` or your bookmark.';
    return h('section', {class: 'card'}, h('h2', null, QM.state.desktop === 'mac' ? 'Open at login' : 'Start with Windows'), h('label', {class: 'option'},
      h('input', {type: 'checkbox', name: 'autostart', checked: autostart, onchange: event => QM.act(event.target, () => QM.api('/api/settings', {autostart: event.target.checked}), 'Saved')}),
      h('span', null, h('strong', null, 'Start QuotaMesh when I sign in'), h('span', {class: 'muted'}, `Connected projects need it. ${how}`))));
  }

  const ACCENTS = [['blue', 'Blue'], ['purple', 'Purple'], ['pink', 'Pink'], ['orange', 'Orange'], ['green', 'Green'], ['graphite', 'Graphite']];

  function appearance() {
    const {settings} = QM.state;
    const accent = settings.accent || 'blue';
    return h('section', {class: 'card'}, h('h2', null, 'Appearance'),
      h('div', {class: 'field'}, h('span', null, 'Theme'),
        QM.segmented('Theme', [['system', 'System', 'monitor'], ['light', 'Light', 'sun'], ['dark', 'Dark', 'moon']],
          settings.theme || 'system', theme => QM.setting({theme}))),
      h('div', {class: 'field'}, h('span', null, 'Accent colour'),
        h('div', {class: 'swatches', role: 'group', 'aria-label': 'Accent colour'}, ACCENTS.map(([value, name]) => h('button', {
          type: 'button', class: 'swatch ' + value, 'aria-label': name, title: name, 'aria-pressed': String(value === accent),
          onclick: () => QM.setting({accent: value}),
        })))),
      h('label', {class: 'option'},
        h('input', {type: 'checkbox', name: 'reduce_glass', checked: Boolean(settings.reduce_glass), onchange: event => QM.setting({reduce_glass: event.target.checked})}),
        h('span', null, h('strong', null, 'Reduce transparency'), h('span', {class: 'muted'}, 'Solid backgrounds without blur. Easier to read, and lighter on older computers.'))));
  }

  function about() {
    const {version} = QM.state;
    return h('section', {class: 'card'}, h('div', {class: 'card-head'},
      h('div', null, h('h2', null, 'About'), h('p', {class: 'muted'}, version ? `QuotaMesh ${version}` : 'QuotaMesh'),
        h('p', {class: 'muted small'}, 'Press ', h('kbd', null, '?'), ' anywhere to see the keyboard shortcuts.')),
      h('div', {class: 'actions'}, button('Keyboard shortcuts', () => QM.showShortcuts()))));
  }

  // In display order.
  QM.settingsSections = [folders, checks, appearance, recovery, startup, about];

  QM.views['/settings'] = {
    title: 'Settings',
    mount(area) { root = h('div', {class: 'stack'}); area.append(h('div', {class: 'page-head'}, h('h1', null, 'Settings')), root); },
    update() {
      if (!QM.busy(root)) QM.fill(root, QM.settingsSections.map(section => section()));
    },
  };
}
