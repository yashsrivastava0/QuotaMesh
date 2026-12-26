'use strict';
// Preferences as short labelled groups, in the manner of System Settings.
{
  const {h, button} = QM;
  let root;

  const section = (title, rows, note) => h('section', {class: 'pref'},
    h('h2', {class: 'group-label'}, title), h('div', {class: 'group'}, rows), note && h('p', {class: 'hint'}, note));
  const words = (title, ...detail) => h('span', {class: 'text'}, h('strong', null, title), detail.length > 0 && h('span', null, detail));

  // A whole row that switches one setting.
  const toggle = (name, title, detail, checked, onchange) => h('label', {class: 'row switch'},
    h('span', {class: 'text'}, h('strong', {id: `set-${name}`}, title), h('span', {id: `set-${name}-about`}, detail)),
    h('input', {type: 'checkbox', name, checked: Boolean(checked), onchange, 'aria-labelledby': `set-${name}`, 'aria-describedby': `set-${name}-about`}));
  const save = name => event => QM.act(event.target, () => QM.api('/api/settings', {[name]: event.target.checked}), 'Saved');

  function folders() {
    const {state} = QM;
    const none = state.folders.length === 0;
    return section('Folders', [
      state.folders.map(folder => {
        const trouble = !folder.exists || folder.problem;
        return h('div', {class: 'row'},
          h('span', {class: 'glyph'}, QM.icon('folder')),
          h('span', {class: 'text'}, h('strong', {class: 'path'}, folder.path),
            h('span', {class: trouble ? 'warn' : undefined}, !folder.exists ? 'This folder no longer exists'
              : folder.problem || ['Scanned ', QM.time(folder.scanned_at), ` · ${QM.count(folder.files, 'file')} with settings`])),
          button('Stop watching', async event => {
            const sure = await QM.confirm('Stop watching this folder?', `${folder.path}. Its keys stay saved in QuotaMesh and its files are not changed.`, 'Stop watching', false);
            if (sure) QM.act(event.target, () => QM.api('/api/folders/' + folder.id, undefined, 'DELETE'), 'Done');
          }, 'quiet'));
      }),
      none && h('div', {class: 'row'}, words('No folders yet', 'Add the folder that holds your projects to find their keys.')),
      state.scan && h('div', {class: 'row'}, h('p', {class: 'notice busy', role: 'status'}, `Looking in ${state.scan.folder}…`)),
      h('div', {class: 'row foot'},
        button('Add folder', () => QM.pickFolder(path => QM.addFolders([path])), none ? 'primary' : ''),
        !none && button('Scan now', event => {
          QM.act(event.currentTarget, () => QM.api('/api/scan', {}), result => (result.new ? `${QM.count(result.new, 'new key')} found` : 'No new keys'));
          QM.followScan();
        })),
    ], 'Changed .env files are noticed within seconds, new projects within ten minutes.');
  }

  QM.recoveryDialog = onsaved => {
    const {min_passphrase: least} = QM.state.settings;
    const first = h('input', {type: 'password', autocomplete: 'new-password', required: true, minlength: least});
    const second = h('input', {type: 'password', autocomplete: 'new-password', required: true, minlength: least});
    const dialog = QM.dialog('Save a recovery file', h('form', {class: 'stack recovery-form', onsubmit: async event => {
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
    h('p', {class: 'muted'}, 'One encrypted file with all your keys. Keep it somewhere other than this computer, such as a USB stick or your cloud drive.'),
    QM.field('Passphrase', first, `At least ${least} characters. Nobody can open the file without it, so write it down.`),
    QM.field('Passphrase again', second),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Save file'))));
    first.focus();
  };

  function recovery() {
    const {settings, keys} = QM.state;
    const saved = settings.recovery_saved_at;
    const newer = saved ? keys.filter(key => key.created_at > saved).length : 0;
    return section('Recovery file', h('div', {class: 'row wrap'},
      h('span', {class: 'glyph'}, QM.icon('shield')),
      saved ? words('Last saved', QM.time(saved), newer ? ` · ${QM.count(newer, 'key')} added since then` : '')
        : words('Not saved yet', 'If this computer breaks, a recovery file brings your keys back.'),
      h('span', {class: 'actions'},
        QM.state.desktop && button('Restore from a file', event => QM.act(event.currentTarget, () => QM.api('/api/desktop/restore', {}))),
        button(saved ? 'Save a new one' : 'Save recovery file', () => QM.recoveryDialog(), saved ? '' : 'primary'))),
    settings.vault === 'keychain'
      ? 'Keys are encrypted. The master key is kept by your operating system’s credential store.'
      : 'Keys are encrypted. The master key is a file that only your user account can read.');
  }

  function checks() {
    const {settings} = QM.state;
    return section('Checking keys', [
      toggle('checks_enabled', 'Check keys automatically', 'New keys at once, empty ones every 30 minutes, the rest about once a day.', settings.checks_enabled, save('checks_enabled')),
      toggle('paid_checks', 'Test credit on Claude and OpenAI', 'These two show an empty balance only when asked to write something, so QuotaMesh asks for one token when it finds a key, when it retries an empty one and when you press Check. That costs a tiny fraction of a cent.', settings.paid_checks, save('paid_checks')),
    ], 'Each key is sent only to its own service.');
  }

  // How the desktop app starts when the person signs in to the computer.
  QM.quietStart = () => `It opens ${QM.state.desktop === 'mac' ? 'in the menu bar' : 'next to the clock'}, without a window.`;

  function startup() {
    const {autostart} = QM.state.settings;
    if (autostart === null) return '';
    const how = QM.state.desktop ? QM.quietStart() : 'It runs in the background, without a window. Open it with `quotamesh open` or your bookmark.';
    return section(QM.state.desktop === 'mac' ? 'Open at login' : 'Start with Windows',
      toggle('autostart', 'Start QuotaMesh when I sign in', `Connected projects need it. ${how}`, autostart, save('autostart')));
  }

  const THEMES = [['system', 'System'], ['light', 'Light'], ['dark', 'Dark']];
  const ACCENTS = [['blue', 'Blue'], ['purple', 'Purple'], ['pink', 'Pink'], ['orange', 'Orange'], ['green', 'Green'], ['graphite', 'Graphite']];

  // A small drawing of a window in one theme.
  const mini = tone => h('span', {class: 'mini ' + tone}, h('i', {class: 'mini-side'}), h('i', {class: 'mini-sheet'}), h('i', {class: 'mini-pick'}));

  function appearance() {
    const {settings} = QM.state;
    const theme = settings.theme || 'system';
    const accent = settings.accent || 'blue';
    return section('Appearance', [
      h('div', {class: 'row wrap'}, words('Theme'),
        h('div', {class: 'themes', role: 'group', 'aria-label': 'Theme'}, THEMES.map(([value, name]) => h('button', {
          type: 'button', class: 'theme', 'aria-pressed': String(value === theme), onclick: () => QM.setting({theme: value}),
        }, h('span', {class: 'preview', 'aria-hidden': 'true'}, value === 'system' ? [mini('light'), mini('dark split')] : mini(value)),
        h('span', null, name))))),
      h('div', {class: 'row wrap'}, words('Accent colour', ACCENTS.find(([value]) => value === accent)?.[1]),
        h('div', {class: 'swatches', role: 'group', 'aria-label': 'Accent colour'}, ACCENTS.map(([value, name]) => h('button', {
          type: 'button', class: 'swatch ' + value, 'aria-label': name, title: name, 'aria-pressed': String(value === accent),
          onclick: () => QM.setting({accent: value}),
        })))),
      toggle('reduce_glass', 'Reduce transparency', 'Solid backgrounds without blur. Easier to read, and lighter on older computers.',
        settings.reduce_glass, event => QM.setting({reduce_glass: event.target.checked})),
    ]);
  }

  function about() {
    const {version} = QM.state;
    return section('About', [
      h('div', {class: 'row'}, words('QuotaMesh'), h('span', {class: 'row-value'}, version ? `Version ${version}` : '')),
      h('div', {class: 'row wrap'}, words('Shortcuts', 'Press ', h('kbd', null, '?'), ' anywhere to see them.'),
        button('Keyboard shortcuts', () => QM.showShortcuts())),
    ]);
  }

  // In display order.
  QM.settingsSections = [folders, checks, appearance, recovery, startup, about];

  QM.views['/settings'] = {
    title: 'Settings',
    mount(area) {
      root = h('div', {class: 'prefs'});
      area.append(QM.head('Settings'), h('div', {class: 'page-body'}, root));
    },
    update() {
      if (!QM.busy(root)) QM.fill(root, QM.settingsSections.map(section => section()));
    },
  };
}
