'use strict';
{
  const {h, button} = QM;
  let root;

  // An empty list of keys is only good news when everything could be read.
  const unread = folder => folder.unread.length > 0 && h('details', null,
    h('summary', null, folder.unread.length === 1 ? '1 file or folder could not be read' : `${folder.unread.length} files or folders could not be read`),
    h('ul', {class: 'places'}, folder.unread.map(row => h('li', null, h('strong', null, row.file), h('span', null, `${row.why}.`)))));

  function folders() {
    const {state} = QM;
    return h('section', {class: 'card'},
      h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Folders'), h('p', {class: 'muted'}, 'Changed files are noticed within seconds, new projects within ten minutes.')),
        h('div', {class: 'actions'}, state.folders.length > 0 && button('Scan now', async event => {
          const work = QM.act(event.currentTarget, () => QM.api('/api/scan', {}));
          QM.followScan();
          const result = await work;
          if (!result) return;
          const lost = QM.state.folders.filter(folder => !folder.exists || folder.problem);
          const found = result.new ? `${QM.count(result.new, 'new key')} found` : 'No new keys';
          QM.toast(!lost.length ? found : lost.length > 1 ? `${lost.length} folders could not be read. ${found}` : lost[0].exists ? `${lost[0].path} cannot be read.` : `${lost[0].path} is missing.`, lost.length > 0);
        }), button('Add folder', () => QM.pickFolder(path => QM.addFolders([path])), 'primary'))),
      state.scan && h('p', {class: 'notice busy', role: 'status'}, `Looking in ${state.scan.folder}…`),
      state.folders.length ? h('ul', {class: 'rows'}, state.folders.map(folder => h('li', {class: 'issue'},
        h('div', {class: 'key-name'}, h('strong', {class: 'path'}, folder.path), unread(folder),
          h('span', {class: folder.exists && !folder.problem ? 'muted' : 'warn'}, folder.exists && folder.problem ? folder.problem : folder.exists ? ['Scanned ', QM.time(folder.scanned_at), ` · ${QM.count(folder.files, 'file')} with keys`] : 'This folder no longer exists')),
        button('Stop watching', async event => {
          const sure = await QM.confirm('Stop watching this folder?', `${folder.path}. Its keys stay saved in QuotaMesh and its files are not changed.`, 'Stop watching', false);
          if (sure) QM.act(event.target, () => QM.api('/api/folders/' + folder.id, undefined, 'DELETE'), 'Done');
        }, 'quiet')))) : h('p', {class: 'muted'}, 'No folders yet.'));
  }

  // --- Who pays, and the coding agents -----------------------------------------------------------

  // Folder rules and agent settings are not part of the page's state, so they are asked for apart.
  let setup = null, said = [], reading = 0;
  // What a change answers is newer than anything that was still being asked for.
  const answered = result => { reading++; setup = result; };
  async function readSetup() {
    const mine = ++reading;
    const now = await QM.load('/api/setup');
    if (!now || mine !== reading || JSON.stringify(now) === JSON.stringify(setup)) return;
    setup = now;
    draw();
  }

  // Windows does not tell large and small letters apart.
  const sameFolder = (a, b) => a === b || (/^[a-z]:/i.test(a) && a.toLowerCase() === b.toLowerCase());
  const payer = (folder, owner, control) => QM.act(control, async () => {
    const result = await QM.api('/api/setup/owner-rules', {folder, owner});
    answered(result);
    return result;
  }, result => (result.changed ? `Saved. ${QM.count(result.changed, 'project')} got a payer.` : 'Saved'));

  const addRule = () => QM.pickFolder(folder => {
    const dialog = QM.dialog('Who pays for this folder?', h('div', {class: 'stack'},
      h('p', {class: 'path'}, folder),
      QM.ownerSelect(null, async owner => { if (owner && await payer(folder, owner)) dialog.close(); }, 'Who pays for this folder'),
      h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()))), 'small');
    dialog.querySelector('select').focus();
  });

  function payers() {
    if (!setup) return '';
    const {home, owner_rules: rules} = setup;
    const rest = rules.find(rule => sameFolder(rule.folder, home));
    const row = ({title, path, folder = title, owner, label, remove}) => h('li', {class: 'owner-row'},
      h('span', {class: 'key-name'}, h('strong', {class: 'path'}, title), path && h('span', {class: 'muted path'}, path)),
      QM.ownerSelect(owner, name => payer(folder, name), label),
      remove);
    const everything = rest?.folder || home;
    return h('section', {class: 'card'},
      h('h2', null, 'Who pays'),
      h('p', {class: 'muted'}, 'A project takes its payer from the closest folder. A payer you chose yourself is never changed.'),
      h('ul', {class: 'rows'},
        row({title: 'Everything else on this computer', path: everything, folder: everything, owner: rest?.owner || null, label: 'Who pays for everything else on this computer'}),
        rules.filter(rule => rule !== rest).map(rule => row({title: rule.folder, owner: rule.owner, label: `Who pays for ${rule.folder}`,
          remove: button('Remove', event => payer(rule.folder, null, event.currentTarget), 'quiet', {'aria-label': `Remove the payer of ${rule.folder}`})}))),
      h('div', {class: 'actions'}, button('Add a folder', addRule)));
  }

  function agents() {
    if (!setup) return '';
    const {demo} = QM.state;
    const change = (event, agent, on) => QM.act(event.currentTarget, async () => {
      const result = await QM.api('/api/setup/agents', {agent, on});
      answered(result);
      said = result.messages;
    });
    const none = !setup.agents.some(agent => agent.on);
    // Without a choice the server sets up what it finds on this computer, or both.
    const found = setup.agents.filter(agent => agent.found);
    const command = `${setup.terminal.command} agent on`;
    const row = agent => h('li', {class: 'issue'},
      h('div', {class: 'key-name'}, h('strong', null, agent.name),
        h('span', {class: 'muted wrap'}, !demo && !agent.on && !agent.found && 'Not found on this computer. ', 'Type ', h('code', null, agent.type), ' in a project.')),
      h('span', {class: agent.on ? 'status working' : 'status off'}, agent.on ? 'On' : 'Off'),
      !demo && button(agent.on ? 'Turn off' : 'Turn on', event => change(event, agent.id, !agent.on), '', {'aria-label': `${agent.on ? 'Turn off' : 'Turn on'} ${agent.name}`}));
    return h('section', {class: 'card'},
      h('div', {class: 'card-head'},
        h('div', null, h('h2', null, 'Coding agents'),
          h('p', {class: 'muted'}, 'Let Claude Code and Codex give your projects their keys, so you never paste a key into a chat.')),
        !demo && none && h('div', {class: 'actions'}, button(found.length === 1 ? `Set up ${found[0].name}` : 'Set up both', event => change(event, null, true), 'primary'))),
      demo && h('p', {class: 'notice good'}, 'This is the demo, so your coding agents stay as they are. Run ', h('code', null, 'quotamesh start'), ' to set them up.'),
      h('ul', {class: 'rows'}, setup.agents.map(row)),
      said.length > 0 && h('ul', {class: 'notice good'}, said.map(text => h('li', null, text))),
      h('ul', {class: 'tips muted small'},
        !said.some(text => text.includes('/hooks')) && h('li', null, 'Codex: open ', h('code', null, '/hooks'), ' once and trust the new hooks.'),
        h('li', null, 'While this is on, Claude Code’s ', h('code', null, '/plan'), ' opens plan mode instead of its side panel.'),
        h('li', null, 'In a terminal: ', h('code', null, command), ' ', QM.copyButton('Copy', command, 'small'))));
  }

  // A browser does not say whether a download arrived, so the person does.
  function askSaved(form, dialog, name, snapshot, onsaved) {
    const question = h('p', {tabindex: -1}, h('strong', null, 'Did the file save?'), ` Look for ${name}, usually in your Downloads folder. QuotaMesh counts it only after you say yes.`);
    form.replaceWith(h('div', {class: 'stack'}, question, h('div', {class: 'actions end'},
      button('Not yet', () => dialog.close()),
      button('Yes, it is saved', async event => {
        if (!await QM.act(event.currentTarget, () => QM.api('/api/recovery/saved', {snapshot}), 'Recovery file saved')) return;
        dialog.close();
        onsaved?.();
      }, 'primary'))));
    question.focus();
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
      const file = await QM.act(event.submitter, async () => {
        const response = await QM.request('/api/recovery', {passphrase: first.value});
        return {content: await response.blob(), snapshot: response.headers.get('X-Recovery-Snapshot')};
      });
      if (!file) return;
      const name = `quotamesh-recovery-${new Date().toISOString().slice(0, 10)}.qmr`;
      const url = URL.createObjectURL(file.content);
      h('a', {href: url, download: name}).click();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      askSaved(event.target, dialog, name, file.snapshot, onsaved);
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

  const option = (name, title, text) => h('label', {class: 'option'},
    h('input', {type: 'checkbox', name, checked: Boolean(QM.state.settings[name]), onchange: event => QM.act(event.target, () => QM.api('/api/settings', {[name]: event.target.checked}), 'Saved')}),
    h('span', null, h('strong', null, title), h('span', {class: 'muted'}, text)));

  function places() {
    return h('section', {class: 'card'}, h('h2', null, 'Where to look'),
      h('p', {class: 'muted'}, 'In your folders QuotaMesh always reads .env files and settings files such as .vercel, wrangler.toml and service account files.'),
      option('scan_code', 'Look for keys in code', 'Finds keys that were written into JavaScript, Python and other code, so you can move them out.'),
      !QM.state.demo && option('tool_files', 'Look at this computer’s tools', 'AWS, Google Cloud, npm, Docker, Git and others, your shell profile and environment variables. These files are read, never changed.'));
  }

  // --- Other devices ---------------------------------------------------------------------------------

  const codeRow = code => h('div', {class: 'secret-row'}, h('code', {class: 'secret code'}, code), QM.copyButton('Copy', code, 'primary'));

  // One dialog for the first device, which gets a code, and for the next ones, which ask for it.
  QM.shareDevices = async () => {
    const body = h('div', {class: 'stack'});
    const dialog = QM.dialog('Share with your other devices', body);
    let found = [];
    try { found = (await QM.api('/api/devices/places')).places; } catch (error) { QM.toast(error.message, true); }
    const choose = (path, code) => QM.act(null, async () => {
      const result = await QM.api('/api/devices', {folder: path, code});
      if (result.needs_code) enter(path); else finish(result.code);
    });
    const enter = path => {
      const code = h('input', {type: 'text', required: true, maxlength: 60, autocomplete: 'off', spellcheck: 'false', placeholder: 'ABCD-EFGH-JKLM-NPQR-STUV'});
      body.replaceChildren(h('form', {class: 'stack', onsubmit: event => { event.preventDefault(); choose(path, code.value); }},
        h('p', null, 'Another device already uses this folder. Its code is there under Settings, Your devices.'),
        QM.field('Code', code), h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Connect'))));
      code.focus();
    };
    const finish = code => body.replaceChildren(...QM.solid(code ? [
      h('p', null, 'This device is ready. On your other device, open QuotaMesh, go to Settings, Your devices, choose the same folder and enter this code:'),
      codeRow(code),
      h('p', {class: 'muted small'}, 'Without the code nobody can read the files in that folder. You can see it again in Settings.'),
      h('div', {class: 'actions end'}, button('Done', () => dialog.close(), 'primary')),
    ] : [
      h('p', null, 'Connected. Keys from your other devices arrive here, and changes travel both ways.'),
      h('div', {class: 'actions end'}, button('Done', () => dialog.close(), 'primary')),
    ]));
    body.replaceChildren(
      h('p', null, 'Choose a folder that reaches your other devices. QuotaMesh puts encrypted files into it, and your cloud drive carries them.'),
      h('ul', {class: 'browser'}, found.map(place => h('li', null, h('button', {type: 'button', onclick: () => choose(place.path)}, h('strong', null, place.name), h('span', {class: 'muted path'}, place.path)))),
        h('li', null, h('button', {type: 'button', onclick: () => QM.pickFolder(path => choose(path))}, h('strong', null, 'Another folder…'), h('span', {class: 'muted'}, 'For example a USB stick or a network folder')))));
  };

  function devices() {
    const {sync, demo} = QM.state;
    if (demo) return '';
    if (!sync.folder) {
      return h('section', {class: 'card'}, h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Your devices'),
        h('p', {class: 'muted'}, 'Have the same keys, tags and .env files on your other computers. They travel encrypted through OneDrive, iCloud Drive, Dropbox or a USB stick.')),
      h('div', {class: 'actions'}, button('Share with my devices', QM.shareDevices, 'primary'))));
    }
    const name = h('input', {type: 'text', value: sync.device.name, maxlength: 60, 'aria-label': 'Name of this device', onchange: () => { name.dataset.done = 'true'; QM.act(null, () => QM.api('/api/devices/name', {name: name.value}), 'Saved'); }});
    return h('section', {class: 'card'}, h('div', {class: 'card-head'},
      h('div', null, h('h2', null, 'Your devices'), h('p', {class: 'muted path'}, sync.folder)),
      h('div', {class: 'actions'},
        button('Show code', async event => {
          const result = await QM.act(event.currentTarget, () => QM.api('/api/devices/code', {}));
          if (result) QM.dialog('Code for another device', h('div', {class: 'stack'}, h('p', null, 'On the other device, choose the same folder and enter this code.'), codeRow(result.code)), 'small');
        }),
        button('Update now', event => QM.act(event.currentTarget, () => QM.api('/api/devices/sync', {}), result => result.problem || 'Up to date')))),
    sync.problem && h('p', {class: 'notice'}, sync.problem),
    h('ul', {class: 'rows'},
      h('li', {class: 'issue'}, h('div', {class: 'key-name'}, h('span', {class: 'inline-field'}, name), h('span', {class: 'muted'}, 'This device', sync.synced_at && [' · updated ', QM.time(sync.synced_at)])),
        button('Stop sharing', async event => {
          const control = event.currentTarget;
          if (await QM.confirm('Stop sharing on this device?', 'All keys and copies of .env files stay on this device and on the others. Changes no longer travel between them.', 'Stop sharing', false)) QM.act(control, () => QM.api('/api/devices', undefined, 'DELETE'), 'Done');
        }, 'quiet')),
      sync.devices.map(device => h('li', {class: 'issue'}, h('div', {class: 'key-name'}, h('strong', null, device.name), h('span', {class: 'muted'}, device.system, device.system && ' · ', 'last change ', QM.time(device.synced_at))))),
      !sync.devices.length && h('li', {class: 'issue muted'}, 'No other device yet. Install QuotaMesh there, choose the same folder and enter the code.')));
  }

  function checks() {
    return h('section', {class: 'card'}, h('h2', null, 'Checking keys'),
      option('checks_enabled', 'Check keys automatically', 'New keys at once, empty ones every 30 minutes, the rest about once a day. Each key is sent only to its own service.'),
      option('paid_checks', 'Test credit on Claude and OpenAI', 'These two show an empty balance only when asked to write something. QuotaMesh asks for one token when it finds a key, when it retries an empty one and when you press Check. That costs a tiny fraction of a cent.'),
      QM.state.desktop && option('notify', 'Tell me when a key needs me', 'A short message on the screen when a key runs out of credit, is rejected or is about to expire.'));
  }

  // How the desktop app starts when the person signs in to the computer.
  QM.quietStart = () => `It opens ${QM.state.desktop === 'mac' ? 'in the menu bar' : 'next to the clock'}, without a window.`;

  function startup() {
    const {autostart} = QM.state.settings;
    if (autostart === null) return '';
    const how = QM.state.desktop ? QM.quietStart() : ['It runs in the background, without a window. Open it with ', h('code', null, 'quotamesh open'), ' or your bookmark.'];
    return h('section', {class: 'card'}, h('h2', null, 'Keep running'), h('label', {class: 'option'},
      h('input', {type: 'checkbox', name: 'autostart', checked: autostart, onchange: event => QM.act(event.target, () => QM.api('/api/settings', {autostart: event.target.checked}), 'Saved')}),
      h('span', null, h('strong', null, 'Start QuotaMesh when I sign in'), h('span', {class: 'muted'}, 'Connected projects need it. ', how))));
  }

  // In display order.
  QM.settingsSections = [folders, payers, agents, places, devices, checks, recovery, startup];

  function draw() {
    if (root.isConnected && !QM.busy(root)) QM.fill(root, QM.settingsSections.map(section => section()));
  }

  QM.views['/settings'] = {
    title: 'Settings',
    mount(area) {
      said = [];
      root = h('div', {class: 'stack'});
      area.append(h('div', {class: 'page-head'}, h('h1', null, 'Settings')), root);
    },
    update() {
      draw();
      readSetup();
    },
  };
}
