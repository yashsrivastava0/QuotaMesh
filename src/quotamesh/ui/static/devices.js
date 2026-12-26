'use strict';
// Devices: paired computers, the page for a phone, and the encrypted file for everything else.
{
  const {h, button} = QM;
  const DEFAULT_PORT = 8790;
  const NOTHING = {on: false, problem: null, name: '', addresses: [], port: DEFAULT_PORT, pairing: null, nearby: [], devices: [], phone: null};
  const sharing = () => ({...NOTHING, ...QM.state.sharing});
  const BOTH_WAYS = 'All your saved keys are copied both ways, so pair only your own computers.';
  let root;
  let follower = null;

  // "3 keys added, 1 updated"
  const changes = result => [['added', result.added], ['updated', result.updated], ['removed', result.removed]]
    .filter(([, number]) => number)
    .map(([word, number], index) => `${index ? number.toLocaleString('en') : QM.count(number, 'key')} ${word}`).join(', ');
  const address = value => (sharing().port === DEFAULT_PORT ? value : `${value}:${sharing().port}`);
  const stop = path => QM.request(path, undefined, 'DELETE').then(() => QM.refresh()).catch(() => {});
  const seconds = until => Math.max(0, Math.ceil((new Date(until) - Date.now()) / 1000));
  const clock = left => `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;

  // A dialog for something the other device finishes: it asks for news, counts down and redraws
  // only when `phase()` changes, so nothing flickers or loses focus in between.
  function follow(title, {phase, draw, until, closed}) {
    const area = h('div', {class: 'stack'});
    const dialog = QM.dialog(title, area);
    const left = h('strong');
    let shown = null;
    let ticks = 0;
    const update = () => {
      if (!dialog.open) return;
      left.textContent = until ? clock(seconds(until())) : '';
      const next = phase(dialog);
      if (!dialog.open || next === shown) return;
      shown = next;
      QM.fill(area, draw(next, dialog, left));
    };
    const timer = setInterval(() => {
      update();
      ticks += 1;
      if (ticks % 3 === 0) QM.refresh().catch(() => {});
    }, 1000);
    dialog.addEventListener('close', () => {
      clearInterval(timer);
      if (follower === update) follower = null;
      closed?.();
    });
    follower = update;
    update();
    return dialog;
  }
  QM.updateDevices = () => follower?.();

  // --- Computers ---------------------------------------------------------------------------------

  const stamp = device => `${device.id} ${device.paired_at}`;

  async function showCode(control) {
    const before = new Set(sharing().devices.map(stamp));
    const make = from => QM.act(from, () => QM.api('/api/sharing/pairing', {}));
    let pairing = await make(control);
    if (!pairing) return;
    let seen = false;
    let done = false;
    follow('Pair another computer', {
      until: () => pairing.expires_at,
      phase(dialog) {
        const added = sharing().devices.find(device => !before.has(stamp(device)));
        if (added) {
          done = true;
          dialog.close();
          QM.toast(`Paired with ${added.name}. Your keys now stay the same on both.`);
          return 'done';
        }
        const open = sharing().pairing?.code === pairing.code;
        seen ||= open;
        return (seen && !open) || !seconds(pairing.expires_at) ? 'ended' : [pairing.code, ...sharing().addresses].join(' ');
      },
      draw(phase, dialog, left) {
        if (phase === 'ended') {
          return [h('p', null, 'This code no longer works. Make a new one and use it within ten minutes.'),
            h('div', {class: 'actions end'}, button('New code', async event => {
              const next = await make(event.currentTarget);
              if (!next) return;
              seen = false;
              pairing = next;
              QM.updateDevices();
            }, 'primary'))];
        }
        const found = sharing().addresses;
        const places = found.length ? found : pairing.addresses || [];
        return [h('p', {class: 'notice'}, BOTH_WAYS),
          h('div', {class: 'code-box'}, h('span', {class: 'muted'}, 'Code'), h('output', {class: 'code'}, pairing.code),
            h('span', {class: 'muted'}, 'Works once, for ', left)),
          h('ol', {class: 'steps'},
            h('li', null, 'On the other computer open QuotaMesh, then ', h('strong', null, 'Devices'), '.'),
            h('li', null, 'Press ', h('strong', null, 'Enter a code'), ' and type this code.'),
            places.length > 0 && h('li', null, 'If it asks for an address, type ',
              places.map((place, index) => [index ? ' or ' : '', h('code', {class: 'address'}, address(place))]), '.')),
          places.length ? h('p', {class: 'muted small'}, 'Both computers have to be on the same network. This window closes by itself when they are paired.')
            : h('p', {class: 'notice bad'}, 'This computer is not on a network right now. Join the same Wi-Fi as the other computer first.')];
      },
      closed() { if (!done) stop('/api/sharing/pairing'); },
    });
  }

  const plainCode = text => text.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 12);
  const groupedCode = text => (plainCode(text).match(/.{1,4}/g) || []).join('-');

  function enterCode() {
    let chosen = null;
    const place = h('input', {name: 'address', type: 'text', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', maxlength: 100, placeholder: '192.168.1.20'});
    const typed = QM.field('Address of the other computer', place, 'It is shown under the code on that computer.');
    const code = h('input', {name: 'code', type: 'text', class: 'code-input', required: true, autocomplete: 'off', autocapitalize: 'characters', spellcheck: 'false', placeholder: 'ABCD-EFGH-JKLM',
      oninput: () => {
        // Only at the end, so a correction in the middle keeps the cursor where it is.
        if (code.selectionStart === code.value.length) code.value = groupedCode(code.value);
      },
      onblur: () => { code.value = groupedCode(code.value); }});
    const nearby = h('div');
    const select = value => {
      chosen = value;
      typed.hidden = value !== '';
      place.required = value === '';
    };
    const form = h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      if (plainCode(code.value).length < 12) { QM.toast('The code has 12 letters and numbers.', true); return; }
      const result = await QM.act(event.submitter, () => QM.api('/api/sharing/join', {address: chosen || place.value.trim(), code: groupedCode(code.value)}),
        joined => `Paired with ${joined.name}. ${changes(joined) || 'Both already had the same keys'}.`);
      if (result) dialog.close();
    }},
    h('p', {class: 'notice'}, BOTH_WAYS),
    nearby, typed,
    QM.field('Code', code, 'On the other computer open Devices and press Show a code.'),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Pair')));

    let dialog = null;
    const option = (value, title, text) => h('li', null, h('label', null,
      h('input', {type: 'radio', name: 'computer', value, checked: chosen === value, onchange: () => select(value)}),
      h('span', null, h('strong', null, title), h('span', {class: 'muted'}, text))));
    dialog = follow('Enter a code', {
      // Computers that show a code right now appear by themselves while this is open.
      phase: () => JSON.stringify(sharing().nearby),
      draw() {
        const found = sharing().nearby;
        const known = found.some(item => item.address === chosen) || (chosen === '' && place.value);
        if (!known) select(found.length ? found[0].address : '');
        nearby.replaceChildren(...(found.length ? [h('fieldset', {class: 'field'}, h('legend', null, 'Computer'),
          h('ul', {class: 'choices'}, found.map(item => option(item.address, item.name || item.address, item.address)),
            option('', 'Another computer', 'Type its address')))] : []));
        nearby.hidden = !found.length;
        return form;
      },
    });
    (typed.hidden ? code : place).focus();
  }

  function deviceState(device) {
    if (device.problem) return h('span', {class: 'warn small'}, device.problem);
    if (!sharing().on) return h('span', {class: 'warn small'}, 'Paused, because sharing over the network is off.');
    if (!device.online) return h('span', {class: 'muted'}, 'Not reachable right now. It catches up when both are on the same network.');
    return h('span', {class: 'muted'}, device.synced_at ? ['In sync, ', QM.time(device.synced_at)] : 'Paired. The first copy is on its way.');
  }

  function computers() {
    const {devices} = sharing();
    const off = Boolean(QM.state.demo);
    return h('section', {class: 'card'},
      h('div', {class: 'card-head'},
        h('div', null, h('h2', null, 'Your computers'), h('p', {class: 'muted'}, 'Pair a Windows computer and a Mac once. After that both keep the same keys whenever they are on the same network.')),
        h('div', {class: 'actions'}, button('Enter a code', enterCode, '', {disabled: off}), button('Show a code', event => showCode(event.currentTarget), devices.length ? '' : 'primary', {disabled: off}))),
      devices.length > 0 && h('ul', {class: 'rows'}, devices.map(device => h('li', {class: 'issue device'},
        h('span', {class: 'tile ai', 'aria-hidden': 'true'}, (device.name || '?')[0].toUpperCase()),
        h('div', {class: 'key-name'}, h('strong', null, device.name), deviceState(device)),
        button('Remove', async event => {
          const control = event.currentTarget;
          const sure = await QM.confirm(`Remove ${device.name}?`, 'The two computers stop sharing. Keys already copied stay on that computer. If you no longer have it, replace those keys at their services.', 'Remove');
          if (sure) QM.act(control, () => QM.api('/api/sharing/devices/' + device.id, undefined, 'DELETE'), `${device.name} removed`);
        }, 'quiet', {'aria-label': `Remove ${device.name}`, disabled: off})))),
      h('div', {class: 'actions foot'}, h('p', {class: 'muted small'}, BOTH_WAYS),
        devices.length > 0 && button('Sync now', event => QM.act(event.currentTarget, () => QM.api('/api/sharing/sync', {}), result => {
          if (!result.synced) return 'Nothing was copied. The list says why.';
          return `In sync. ${changes(result) || 'Nothing was different'}.${result.failed ? ` ${QM.count(result.failed, 'computer')} could not be reached.` : ''}`;
        }), '', {disabled: off || !sharing().on})));
  }

  // --- Phone -------------------------------------------------------------------------------------

  async function showPhone(control) {
    const make = from => QM.act(from, () => QM.api('/api/sharing/phone', {}));
    let link = await make(control);
    if (!link) return;
    let seen = false;
    let ended = false;
    follow('Connect your phone', {
      until: () => sharing().phone?.expires_at || link.expires_at,
      phase() {
        const {phone} = sharing();
        seen ||= Boolean(phone);
        ended = (seen && !phone) || !seconds(phone?.expires_at || link.expires_at);
        if (ended) return 'ended';
        return phone?.opened ? 'opened' : link.expires_at;
      },
      draw(phase, dialog, left) {
        const finish = button('Stop', async event => {
          await QM.act(event.currentTarget, () => QM.api('/api/sharing/phone', undefined, 'DELETE'), 'The phone page is closed');
          dialog.close();
        }, 'danger');
        if (phase === 'ended') {
          return [h('p', null, 'The phone page is closed. Make a new code to use it again.'),
            h('div', {class: 'actions end'}, button('New code', async event => {
              const next = await make(event.currentTarget);
              if (!next) return;
              seen = false;
              link = next;
              QM.updateDevices();
            }, 'primary'))];
        }
        if (phase === 'opened') {
          return [h('p', {class: 'notice busy', role: 'status'}, 'Your phone is connected.'),
            h('p', null, 'You can copy keys on the phone, or send a key from it to this computer. The page closes in ', left, '.'),
            h('div', {class: 'actions end'}, finish, button('Done', () => dialog.close(), 'primary'))];
        }
        return [h('img', {class: 'qr', src: '/api/sharing/phone/qr.svg?' + encodeURIComponent(link.expires_at), alt: 'QR code that opens your keys on your phone', width: 232, height: 232}),
          h('ol', {class: 'steps'},
            h('li', null, 'Put the phone on the same Wi-Fi as this computer.'),
            h('li', null, 'Open the Camera, point it here and tap the link.'),
            h('li', null, 'Safari warns once, because your computer made its own certificate. Tap ', h('strong', null, 'Show Details'), ', then ', h('strong', null, 'visit this website'), '.')),
          h('div', {class: 'actions foot'}, h('p', {class: 'muted small'}, 'Works for one phone. Closes in ', left, '.'), finish)];
      },
      // Without the picture on screen nobody can use the code any more, unless a phone already did.
      async closed() {
        if (ended) return;
        await QM.refresh().catch(() => {});
        if (sharing().phone && !sharing().phone.opened) stop('/api/sharing/phone');
      },
    });
  }

  function phoneCard() {
    const {phone} = sharing();
    const connected = phone?.opened && seconds(phone.expires_at) > 0;
    return h('section', {class: 'card'}, h('div', {class: 'card-head'},
      h('div', null, h('h2', null, 'Your phone'), h('p', {class: 'muted'}, 'Scan a code with the camera to copy a key on your phone, or to send one to this computer. No app needed. The page closes after ten minutes.')),
      h('div', {class: 'actions'},
        connected && button('Stop', event => QM.act(event.currentTarget, () => QM.api('/api/sharing/phone', undefined, 'DELETE'), 'The phone page is closed'), 'danger'),
        button('Show QR code', event => showPhone(event.currentTarget), '', {disabled: Boolean(QM.state.demo)}))),
    connected && h('p', {class: 'notice busy', role: 'status'}, 'Your phone is connected. The page closes at ',
      new Date(phone.expires_at).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'}), '.'));
  }

  // --- A file ------------------------------------------------------------------------------------

  const HOW_TO_SEND = 'On a Mac, right-click the saved file and choose Share, then AirDrop. On Windows, right-click it and choose Share, or Send to and Bluetooth device. A USB stick works too.';
  const AFTER_SENDING = ['On the other computer open ', h('strong', null, 'Devices'), ', then press ', h('strong', null, 'Open a share file'), '. Tell the passphrase separately, not together with the file.'];
  const sendingHelp = () => [h('p', {class: 'muted small'}, HOW_TO_SEND), h('p', null, AFTER_SENDING.map(part => (part.cloneNode ? part.cloneNode(true) : part)))];

  function download(file) {
    const url = URL.createObjectURL(file);
    h('a', {href: url, download: file.name}).click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  // The browser's own share sheet: AirDrop in Safari, nearby devices and Bluetooth on Windows.
  // Chromium only passes on file types it knows, so there the same file goes as .txt.
  function sendButton(content, name) {
    const files = [new File([content], name + '.qms', {type: 'application/octet-stream'}), new File([content], name + '.txt', {type: 'text/plain'})];
    if (navigator.userAgentData) files.reverse();
    const next = () => {
      while (files.length && !navigator.canShare?.({files: [files[0]]})) files.shift();
      return files[0];
    };
    if (!next()) return '';
    const control = button('Send…', async () => {
      try {
        await navigator.share({files: [files[0]]});
      } catch (error) {
        if (error.name === 'AbortError') return;
        files.shift();
        if (next()) { QM.toast('Press Send once more.', true); return; }
        control.hidden = true;
        QM.toast('This browser cannot send files. Save the file and send it yourself.', true);
      }
    }, 'primary');
    return control;
  }

  // Only these keys, or a choice between all and some when none are given.
  QM.shareFile = (ids = null) => {
    const {keys, settings, desktop} = QM.state;
    const least = settings.min_passphrase;
    const secret = () => h('input', {type: 'password', autocomplete: 'new-password', required: true, minlength: least});
    const first = secret();
    const second = secret();
    const picked = new Set();
    let some = false;

    const list = h('ul', {class: 'choices picks', hidden: true, 'aria-label': 'Keys to share'}, keys.map(key => h('li', null, h('label', null,
      h('input', {type: 'checkbox', onchange: event => { if (event.target.checked) picked.add(key.id); else picked.delete(key.id); }}),
      h('span', null, h('strong', null, key.label), h('span', {class: 'muted'}, [key.service_name, key.owner].filter(Boolean).join(' · ')))))));
    const which = (value, title) => h('label', {class: 'pick'}, h('input', {type: 'radio', name: 'which', checked: some === value, onchange: () => { some = value; list.hidden = !some; }}), title);
    const chosen = () => (ids || (some ? [...picked] : null));

    const only = ids && ids.map(id => QM.key(id)?.label).filter(Boolean).join(', ');
    const area = h('div', {class: 'stack'});
    const dialog = QM.dialog(only ? `Share ${only}` : 'Make a share file', area);
    const ready = file => {
      const name = `quotamesh-keys-${new Date().toISOString().slice(0, 10)}`;
      const send = file && sendButton(file, name);
      dialog.querySelector('h2').textContent = file ? 'The file is ready' : 'The file is saved';
      QM.fill(area,
        file && h('p', null, send ? 'Press Send to use AirDrop, Bluetooth or another app on this computer, or save the file.' : 'Save the file, then send it any way you like.'),
        sendingHelp(),
        h('div', {class: 'actions end'}, button(file ? 'Close' : 'Done', () => dialog.close(), file ? 'quiet' : 'primary'),
          file && button('Save file', () => { download(new File([file], name + '.qms')); QM.toast('Saved to your downloads'); }, send ? '' : 'primary'), send));
      area.querySelector('.primary')?.focus();
    };
    area.append(h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      if (first.value !== second.value) { QM.toast('The two passphrases are different.', true); return; }
      const selection = chosen();
      if (selection && !selection.length) { QM.toast('Choose at least one key.', true); return; }
      const body = {passphrase: first.value, ...(selection && {keys: selection})};
      if (desktop) {
        const done = await QM.act(event.submitter, () => QM.api('/api/desktop/share', body), result => (result.saved ? 'Share file saved' : 'Nothing was saved'));
        if (done?.saved) ready(null);
        return;
      }
      const file = await QM.act(event.submitter, async () => (await QM.request('/api/share/file', body)).blob());
      if (file) ready(file);
    }},
    h('p', null, only ? 'This makes an encrypted file with this key, its name, owner and note.' : 'This makes an encrypted file with your keys, their names, owners and notes.'),
    !ids && h('fieldset', {class: 'field'}, h('legend', null, 'What to share'), which(false, `All ${QM.count(keys.length, 'saved key')}`), which(true, 'Only some keys'), list),
    QM.field('Passphrase', first, `At least ${least} characters. The other computer asks for it.`),
    QM.field('Passphrase again', second),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, desktop ? 'Save file' : 'Make the file'))));
    first.focus();
  };

  const base64 = file => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.slice(reader.result.indexOf(',') + 1));
    reader.onerror = () => reject(new Error('The file could not be read.'));
    reader.readAsDataURL(file);
  });

  QM.openShare = () => {
    const {desktop} = QM.state;
    const name = h('span', {class: 'muted path'}, 'No file chosen');
    const input = h('input', {type: 'file', class: 'visually-hidden', id: 'share-file', accept: '.qms,.txt', onchange: () => { name.textContent = input.files[0]?.name || 'No file chosen'; }});
    const passphrase = h('input', {type: 'password', autocomplete: 'off', required: true});
    const dialog = QM.dialog('Open a share file', h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      if (!desktop && !input.files[0]) { QM.toast('Choose the file first.', true); return; }
      const result = await QM.act(event.submitter, async () => (desktop
        ? QM.api('/api/desktop/open-share', {passphrase: passphrase.value})
        : QM.api('/api/share/receive', {content: await base64(input.files[0]), passphrase: passphrase.value})),
      opened => (opened.cancelled ? 'No file was opened' : changes(opened) || 'You already have everything in this file'));
      if (result && !result.cancelled) dialog.close();
    }},
    h('p', null, 'Its keys are added to the ones you have. If both have the same key, the newer details are kept.'),
    !desktop && h('div', {class: 'actions'}, input, h('label', {class: 'button', for: 'share-file'}, 'Choose the file…'), name),
    QM.field('Passphrase', passphrase, 'The one that was chosen when the file was made.'),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, desktop ? 'Choose the file…' : 'Add the keys'))));
    (desktop ? passphrase : input).focus();
  };

  const fileCard = () => h('section', {class: 'card'}, h('div', {class: 'card-head'},
    h('div', null, h('h2', null, 'Send a file'), h('p', {class: 'muted'}, 'One encrypted file for AirDrop, Bluetooth, a USB stick or anything else. The computers do not need the same network.')),
    h('div', {class: 'actions'}, button('Open a share file', QM.openShare, '', {disabled: Boolean(QM.state.demo)}), button('Make a share file', () => QM.shareFile(), '', {disabled: !QM.state.keys.length}))));

  // --- The switch --------------------------------------------------------------------------------

  function network() {
    const {on, problem, name} = sharing();
    const off = Boolean(QM.state.demo);
    const save = (control, changed) => QM.act(control, () => QM.api('/api/sharing', changed), 'Saved');
    const field = h('input', {type: 'text', name: 'computer-name', value: name, maxlength: 60, autocomplete: 'off', disabled: off, onchange: () => {
      if (!field.value.trim()) { field.value = name; return; }
      field.dataset.done = 'true';
      save(null, {name: field.value.trim()});
    }});
    return h('section', {class: 'card'}, h('h2', null, 'Sharing over the network'),
      problem && h('p', {class: 'notice', role: 'status'}, problem),
      h('label', {class: 'option'},
        h('input', {type: 'checkbox', name: 'sharing', checked: on, disabled: off, onchange: async event => {
          // Turning it on can fail, for example on a busy port, and the reason is in the state.
          if (!await save(event.target, {on: event.target.checked})) QM.refresh().catch(() => {});
        }}),
        h('span', null, h('strong', null, 'Share over this network'), h('span', {class: 'muted'}, 'Off by default. When it is on, this computer answers your paired devices on the local network. Everything is encrypted. If Windows asks, allow QuotaMesh on private networks.'))),
      h('div', {class: 'name-field'}, QM.field('Name of this computer', field, 'Your other devices show this name.')),
      h('p', {class: 'muted small'}, 'Shared: keys with their names, owners and notes. Not shared: projects, folders, usage and credit, because those differ on each computer.'));
  }

  QM.views['/devices'] = {
    title: 'Devices',
    mount(area) {
      root = h('div', {class: 'stack'});
      area.append(h('div', {class: 'page-head'}, h('div', null, h('h1', null, 'Devices'), h('p', {class: 'muted'}, 'Use the same keys on your other computers and your phone.'))), root);
    },
    update() {
      if (QM.busy(root)) return;
      QM.fill(root,
        QM.state.demo && h('p', {class: 'notice'}, 'Connecting devices is off in the demo. It works in your own QuotaMesh.'),
        computers(), phoneCard(), fileCard(), network());
    },
  };
}
