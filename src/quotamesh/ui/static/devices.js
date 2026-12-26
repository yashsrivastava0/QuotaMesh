'use strict';
// Devices: paired computers, the page for a phone, and the encrypted file for everything else.
{
  const {h, button} = QM;
  const DEFAULT_PORT = 8790;
  const NOTHING = {on: false, problem: null, name: '', addresses: [], port: DEFAULT_PORT, pairing: null, meeting: null, met: null, nearby: [], devices: [], phone: null, phones: []};
  const sharing = () => ({...NOTHING, ...QM.state.sharing});
  const BOTH_WAYS = 'All your saved keys are copied both ways, so connect only your own computers.';
  const followers = new Set();
  let root;

  // The same short labelled groups as in Settings.
  const section = (title, rows, note) => h('section', {class: 'pref'},
    h('h2', {class: 'group-label'}, title), h('div', {class: 'group'}, rows), note && h('p', {class: 'hint'}, note));
  const words = (title, ...detail) => h('span', {class: 'text'}, h('strong', null, title), detail.length > 0 && h('span', null, detail));
  const glyph = name => h('span', {class: 'glyph'}, QM.icon(name));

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
  function follow(title, {phase, draw, changed, until, closed, opener}) {
    const area = h('div', {class: 'stack'});
    const dialog = QM.dialog(title, area);
    const heading = dialog.querySelector('h2');
    heading.tabIndex = -1;
    const left = h('strong');
    let shown = null;
    let ticks = 0;
    const update = () => {
      if (!dialog.open) return;
      left.textContent = until ? clock(seconds(until())) : '';
      const next = phase(dialog);
      if (!dialog.open) return;
      if (next !== shown) {
        const first = shown === null;
        shown = next;
        QM.fill(area, draw(next, dialog, left));
        // The control in use may be gone, so go on from the heading, which says what is asked now.
        if (!first && !area.contains(document.activeElement)) heading.focus();
      }
      changed?.(next, left);
    };
    const timer = setInterval(() => {
      update();
      ticks += 1;
      if (ticks % 3 === 0) QM.refresh().catch(() => {});
    }, 1000);
    dialog.addEventListener('close', () => {
      clearInterval(timer);
      followers.delete(update);
      // The page was redrawn meanwhile, so the button that opened this may be a new one.
      if (document.activeElement === document.body) [...root?.querySelectorAll('button') || []].find(control => control.textContent === opener)?.focus({preventScroll: true});
      closed?.();
    });
    followers.add(update);
    update();
    return dialog;
  }

  // --- Computers ---------------------------------------------------------------------------------

  const CONNECT = 'Connect a computer';
  const stamp = device => `${device.id} ${device.paired_at}`;
  const plainCode = text => text.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 12);
  const groupedCode = text => (plainCode(text).match(/.{1,4}/g) || []).join('-');
  let connecting = false;
  let closing = null;
  const openPairing = control => QM.act(control, async () => {
    await closing;
    return QM.api('/api/sharing/pairing', {});
  });

  // For computers that do not find each other: this one's code, and a form for the other one's.
  function byCode(join) {
    const own = h('div', {class: 'code-box'});
    const place = h('input', {name: 'address', type: 'text', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', maxlength: 100, required: true, placeholder: '192.168.1.20'});
    const code = h('input', {name: 'code', type: 'text', class: 'code-input', required: true, autocomplete: 'off', autocapitalize: 'characters', spellcheck: 'false', placeholder: 'ABCD-EFGH-JKLM',
      oninput: () => {
        // Only at the end, so a correction in the middle keeps the cursor where it is.
        if (code.selectionStart === code.value.length) code.value = groupedCode(code.value);
      },
      onblur: () => { code.value = groupedCode(code.value); }});
    const form = h('form', {class: 'stack tight', onsubmit: event => {
      event.preventDefault();
      if (plainCode(code.value).length < 12) { QM.toast('The code has 12 letters and numbers.', true); return; }
      join(event.submitter, {address: place.value.trim(), code: groupedCode(code.value)});
    }},
    QM.field('Address on the other computer', place), QM.field('Code on the other computer', code),
    h('div', {class: 'actions end'}, h('button', {class: 'button'}, 'Connect with this code')));
    const area = h('details', {class: 'by-code'}, h('summary', null, 'They don’t find each other?'), h('div', {class: 'stack'},
      h('p', null, 'Both have to be on the same Wi-Fi. If Windows or your Mac asks, allow QuotaMesh on the network. Guest Wi-Fi often keeps computers apart.'),
      h('p', {class: 'notice warn'}, BOTH_WAYS),
      h('p', null, 'You can also use a code. Type this one on the other computer, in this same place:'),
      own,
      h('p', null, 'Or type the other computer’s code here. One of the two is enough.'),
      form));
    return {area, show(left) {
      const {pairing, addresses} = sharing();
      if (!pairing) return;
      QM.fill(own, h('output', {class: 'code'}, pairing.code),
        h('span', null, 'Address ', addresses.map((item, index) => [index ? ' or ' : '', h('strong', {class: 'address'}, address(item))])),
        h('span', {class: 'muted'}, 'Works once, for ', left));
    }};
  }

  // One window for all of it: find each other, compare the number, done. Both computers show it.
  function connect() {
    if (connecting) return;
    connecting = true;
    const before = new Set(sharing().devices.map(stamp));
    const nearby = h('div', {class: 'nearby'});
    let asking = null; // the address that was pressed, until the other computer answered
    let request = null;
    let drawn = '';
    let differ = false;
    let joining = false;
    let done = false;
    let dialog = null;

    const code = byCode(async (control, body) => {
      joining = true;
      const result = await QM.act(control, () => QM.api('/api/sharing/join', body),
        answer => `Paired with ${answer.name}. ${changes(answer) || 'Both already had the same keys'}.`);
      joining = false;
      if (!result) return;
      done = true;
      dialog.close();
      stop('/api/sharing/pairing'); // Only the code of the other computer was used up.
    });

    function ask(item) {
      if (asking) return;
      asking = item.address;
      QM.updateDevices();
      request = QM.act(null, () => QM.api('/api/sharing/meet', {address: item.address}))
        .then(() => { asking = null; QM.updateDevices(); });
    }

    // Computers appear and leave while somebody may be typing below, so only this list changes.
    function look(left) {
      const {nearby: found, addresses, pairing} = sharing();
      const now = JSON.stringify([found, addresses, pairing, asking]);
      if (now === drawn) return;
      drawn = now;
      QM.fill(nearby,
        !addresses.length ? h('p', {class: 'notice bad', role: 'status'}, 'This computer is not on a network right now. Join the same Wi-Fi as the other computer first.')
          : h('p', {role: 'status', class: found.length ? '' : 'status checking'}, asking ? 'Asking the other computer…' : found.length ? 'Found. Press your other computer:' : 'Looking for your other computer…'),
        found.length ? h('ul', {class: 'group'}, found.map(item => h('li', null, h('button', {type: 'button', class: 'found', 'aria-label': `Connect ${item.name || item.address}`, 'aria-busy': asking === item.address, onclick: () => ask(item)},
          QM.tile({service_name: item.name}),
          h('span', {class: 'key-name'}, h('strong', null, item.name || 'Computer'), h('span', {class: 'muted'}, item.address.replace(`:${DEFAULT_PORT}`, ''))),
          h('span', {class: 'go', 'aria-hidden': 'true'}, asking === item.address ? 'Asking…' : 'Connect')))))
          : h('p', {class: 'muted small'}, 'It shows up here, or this computer shows up over there. Press whichever comes first. Once is enough.'));
      code.show(left);
    }

    function compare({name, number, confirmed}, left) {
      differ = false;
      document.getElementById('toast').hidden = true; // An earlier refusal no longer matters.
      const sameNumber = h('div', {class: 'code-box'}, h('output', {class: 'number'}, number),
        h('span', {class: 'muted'}, 'Time left ', left));
      if (confirmed) {
        return [h('p', null, 'You said the numbers match. ', h('strong', null, name), ' has to say so too.'), sameNumber,
          h('p', {class: 'status checking', role: 'status'}, `Waiting for ${name}…`),
          h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()))];
      }
      const answers = [
        button('They differ', event => {
          differ = true;
          QM.act(event.currentTarget, () => QM.api('/api/sharing/meet', undefined, 'DELETE'));
        }, 'large', {disabled: true}),
        button('They match', event => QM.act(event.currentTarget, () => QM.api('/api/sharing/meet/confirm', {number})), 'primary large', {disabled: true}),
      ];
      // This can appear by itself under a hand that was about to press something else.
      setTimeout(() => { for (const control of answers) control.disabled = false; }, 700);
      return [h('p', null, 'Look at ', h('strong', null, name), '. It has to show the same number as this computer.'), sameNumber,
        h('p', {class: 'notice warn'}, BOTH_WAYS), h('div', {class: 'actions end'}, answers)];
    }

    const finish = text => {
      done = true;
      dialog.close();
      QM.toast(`${text} Your keys now stay the same on both.`);
      return 'done';
    };
    const again = (text, ...more) => [h('p', null, text), more, h('div', {class: 'actions end'}, button('Close', () => dialog.close()),
      button('Try again', async event => {
        if (!await openPairing(event.currentTarget)) return;
        differ = false;
        QM.updateDevices();
      }, 'primary'))];
    follow(CONNECT, {
      opener: CONNECT,
      until: () => sharing().meeting?.expires_at || sharing().pairing?.expires_at || 0,
      phase(own) {
        dialog = own;
        const {meeting, met, pairing, devices} = sharing();
        if (meeting) return JSON.stringify(['compare', meeting.name, meeting.number, meeting.confirmed]);
        if (joining) return 'look'; // It says itself how that ended.
        if (met?.ok) return finish(met.text);
        const added = devices.find(device => !before.has(stamp(device)));
        if (added) return finish(`Paired with ${added.name}.`);
        if (differ) return 'differ';
        if (met) return 'failed ' + met.text;
        return pairing && seconds(pairing.expires_at) ? 'look' : 'ended';
      },
      draw(phase, own, clockText) {
        const {meeting, met} = sharing();
        const heading = own.querySelector('h2');
        drawn = '';
        if (meeting) {
          heading.textContent = meeting.confirmed ? `Now press They match on ${meeting.name}` : `Is this number also on ${meeting.name}?`;
          return compare(meeting, clockText);
        }
        heading.textContent = phase === 'look' ? CONNECT : 'Not connected';
        if (phase === 'differ') return again('The numbers were different, so nothing was copied. Check that you pressed the right computer, then try again.', h('p', {class: 'muted'}, 'If they differ again, somebody else may be on this network. Use a share file instead.'));
        if (phase === 'ended') return again('This window stays open for ten minutes, or for a few tries. Open it again on this computer.');
        if (phase !== 'look') return again(met.text);
        return [h('p', null, 'On the other computer open QuotaMesh, then ', h('strong', null, 'Devices'), ', and press ', h('strong', null, CONNECT), ' there too.'),
          nearby, code.area];
      },
      changed(phase, clockText) { if (phase === 'look') look(clockText); },
      closed() {
        closing = (async () => {
          if (!done) {
            await request;
            await QM.refresh().catch(() => {});
            if (sharing().meeting) await stop('/api/sharing/meet');
            await stop('/api/sharing/pairing');
          }
          connecting = false;
        })();
      },
    });
  }

  QM.connectComputer = async control => { if (await openPairing(control)) connect(); };

  QM.updateDevices = () => {
    for (const update of [...followers]) update();
    // The other computer asked, and nobody opened the window on this page.
    if (sharing().meeting && !connecting) connect();
  };

  function deviceState(device) {
    if (device.problem) return h('span', {class: 'warn small'}, device.problem);
    if (!sharing().on) return h('span', {class: 'warn small'}, 'Paused, because sharing over the network is off.');
    if (!device.online) return h('span', {class: 'muted'}, 'Not reachable right now. It catches up when both are on the same network.');
    return h('span', {class: 'muted'}, device.synced_at ? ['In sync, ', QM.time(device.synced_at)] : 'Paired. The first copy is on its way.');
  }

  function computers() {
    const {on, devices} = sharing();
    const off = Boolean(QM.state.demo);
    return section('Your computers', [
      devices.map(device => h('div', {class: 'row'}, glyph('monitor'),
        h('span', {class: 'text'}, h('strong', null, device.name), deviceState(device)),
        button('Remove', async event => {
          const control = event.currentTarget;
          const sure = await QM.confirm(`Remove ${device.name}?`, 'The two computers stop sharing. Keys already copied stay on that computer. If you no longer have it, replace those keys at their services.', 'Remove');
          if (sure) QM.act(control, () => QM.api('/api/sharing/devices/' + device.id, undefined, 'DELETE'), `${device.name} removed`);
        }, 'quiet', {'aria-label': `Remove ${device.name}`, disabled: off}))),
      devices.length === 0 && h('div', {class: 'row'}, glyph('monitor'),
        words('No other computer yet', 'Connect a Windows computer and a Mac once. After that both keep the same keys whenever they are on the same network.')),
      h('div', {class: 'row foot'},
        button(CONNECT, event => QM.connectComputer(event.currentTarget), devices.length ? '' : 'primary', {disabled: off}),
        devices.length > 0 && button('Sync now', event => QM.act(event.currentTarget, () => QM.api('/api/sharing/sync', {}), result => {
          if (!result.synced) return 'Nothing was copied. The list says why.';
          return `In sync. ${changes(result) || 'Nothing was different'}.${result.failed ? ` ${QM.count(result.failed, 'computer')} could not be reached.` : ''}`;
        }), '', {disabled: off || !on})),
    ], BOTH_WAYS);
  }

  // --- Phone -------------------------------------------------------------------------------------

  const keepHint = () => ['To skip this next time, press ', h('strong', null, 'Keep this phone connected'), ' on the phone.'];

  QM.connectPhone = async (control = null) => {
    const make = from => QM.act(from, () => QM.api('/api/sharing/phone', {}));
    let link = await make(control);
    if (!link) return;
    const before = new Set(sharing().phones.map(phone => phone.id));
    let seen = false;
    let ended = false;
    follow('Connect your phone', {
      opener: 'Show QR code',
      until: () => sharing().phone?.expires_at || link.expires_at,
      phase(dialog) {
        const {phone, phones} = sharing();
        const kept = phones.find(item => !before.has(item.id));
        if (kept) {
          ended = true;
          dialog.close();
          QM.toast(`${kept.name} stays connected. You can remove it here at any time.`);
          return 'kept';
        }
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
            h('p', null, keepHint()),
            h('div', {class: 'actions end'}, finish, button('Done', () => dialog.close(), 'primary'))];
        }
        return [h('img', {class: 'qr', src: '/api/sharing/phone/qr.svg?' + encodeURIComponent(link.expires_at), alt: 'QR code that opens your keys on your phone', width: 232, height: 232}),
          h('ol', {class: 'steps'},
            h('li', null, 'Put the phone on the same Wi-Fi as this computer.'),
            h('li', null, 'Open the Camera, point it here and tap the link.'),
            h('li', null, 'Safari warns once, because your computer made its own certificate. Tap ', h('strong', null, 'Show Details'), ', then ', h('strong', null, 'visit this website'), '.'),
            h('li', null, keepHint())),
          h('div', {class: 'qr-foot'}, h('p', {class: 'muted small'}, 'Works for one phone. Closes in ', left, '.'), finish)];
      },
      // Without the picture on screen nobody can use the code any more, unless a phone already did.
      async closed() {
        if (ended) return;
        await QM.refresh().catch(() => {});
        if (sharing().phone && !sharing().phone.opened) stop('/api/sharing/phone');
      },
    });
  };

  function phone() {
    const {phone: open, phones} = sharing();
    const off = Boolean(QM.state.demo);
    const connected = open?.opened && seconds(open.expires_at) > 0;
    return section('Your phone', [
      connected && h('div', {class: 'row', role: 'status'}, glyph('phone'),
        words('Your phone is connected', 'The page closes at ', new Date(open.expires_at).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'}), '.'),
        button('Stop', event => QM.act(event.currentTarget, () => QM.api('/api/sharing/phone', undefined, 'DELETE'), 'The phone page is closed'), 'danger')),
      phones.map(item => h('div', {class: 'row'}, glyph('phone'), words(item.name, 'Stays connected. Last used ', QM.time(item.seen_at)),
        button('Remove', async event => {
          const control = event.currentTarget;
          const sure = await QM.confirm(`Remove ${item.name}?`, 'It can no longer open your keys. Keys already copied stay on the phone. If you no longer have it, replace those keys at their services.', 'Remove');
          if (sure) QM.act(control, () => QM.api('/api/sharing/phones/' + item.id, undefined, 'DELETE'), `${item.name} removed`);
        }, 'quiet', {'aria-label': `Remove ${item.name}`, disabled: off}))),
      !connected && phones.length === 0 && h('div', {class: 'row'}, glyph('phone'),
        words('No phone connected', 'Scan a code with the camera to copy a key on your phone, or to send one to this computer. No app needed.')),
      h('div', {class: 'row foot'}, button('Show QR code', event => QM.connectPhone(event.currentTarget), '', {disabled: off})),
    ], 'The page on the phone closes after ten minutes, unless you keep the phone connected.');
  }

  // --- A file ------------------------------------------------------------------------------------

  const HOW_TO_SEND = {
    mac: 'You can also right-click the file and choose Share. A USB stick works too.',
    windows: 'In the folder, right-click the file and choose Share, or Send to and Bluetooth device. A USB stick works too.',
    browser: 'On a Mac, right-click the saved file and choose Share, then AirDrop. On Windows, right-click it and choose Share, or Send to and Bluetooth device. A USB stick works too.',
  };
  const sendingHelp = () => [
    h('p', null, 'On the other computer double-click the file, or press ', h('strong', null, 'Open a share file'), ' under ', h('strong', null, 'Devices'), '. Tell the passphrase separately, not together with the file.'),
    h('p', {class: 'muted small'}, HOW_TO_SEND[QM.state.desktop] || HOW_TO_SEND.browser)];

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

    const list = h('ul', {class: 'group choices picks', hidden: true, 'aria-label': 'Keys to share'}, keys.map(key => h('li', null, h('label', null,
      h('input', {type: 'checkbox', onchange: event => { if (event.target.checked) picked.add(key.id); else picked.delete(key.id); }}),
      h('span', {class: 'choice-name'}, h('strong', null, key.label), h('span', {class: 'muted'}, [key.service_name, key.owner].filter(Boolean).join(' · ')))))));
    const which = (value, title) => h('label', {class: 'pick'}, h('input', {type: 'radio', name: 'which', checked: some === value, onchange: () => { some = value; list.hidden = !some; }}), title);
    const chosen = () => (ids || (some ? [...picked] : null));

    const only = ids && ids.map(id => QM.key(id)?.label).filter(Boolean).join(', ');
    const area = h('div', {class: 'stack'});
    const dialog = QM.dialog(only ? `Share ${only}` : 'Make a share file', area);
    const ready = file => {
      const name = `quotamesh-keys-${new Date().toISOString().slice(0, 10)}`;
      // The app remembers where it saved the file. A browser passes on the file itself.
      const send = file ? sendButton(file, name) : button(desktop === 'mac' ? 'Send with AirDrop' : 'Show in folder', event => QM.act(event.currentTarget, async () => {
        const {sent} = await QM.api('/api/desktop/send-share', {});
        if (!sent) throw new Error('That did not work. Find the file where you saved it and send it from there.');
      }), 'primary');
      dialog.querySelector('h2').textContent = file ? 'The file is ready' : 'The file is saved';
      QM.fill(area,
        file && h('p', null, send ? 'Press Send to use AirDrop, Bluetooth or another app on this computer, or save the file.' : 'Save the file, then send it any way you like.'),
        sendingHelp(),
        h('div', {class: 'actions end'}, button(file ? 'Close' : 'Done', () => dialog.close(), file ? 'quiet' : ''),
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

  let opened = null;

  // `waiting`: the desktop app holds a file that was opened with it. `dropped`: one from this page.
  QM.openShare = ({waiting = false, dropped = null} = {}) => {
    const desktop = QM.state.desktop && !dropped;
    let file = dropped;
    opened?.close(); // A second file takes the place of the first.
    const name = h('span', {class: 'muted path'}, file?.name || 'or drop it here');
    const input = h('input', {type: 'file', class: 'visually-hidden', id: 'share-file', accept: '.qms,.txt', onchange: () => {
      file = input.files[0] || file;
      name.textContent = file?.name || 'or drop it here';
    }});
    const passphrase = h('input', {type: 'password', autocomplete: 'off', required: true});
    const dialog = QM.dialog(waiting ? 'Add the keys in this file' : 'Open a share file', h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      if (!desktop && !file) { QM.toast('Choose the file first.', true); return; }
      const result = await QM.act(event.submitter, async () => (desktop
        ? QM.api('/api/desktop/open-share', {passphrase: passphrase.value, ...(waiting && {waiting})})
        : QM.api('/api/share/receive', {content: await base64(file), passphrase: passphrase.value})),
      answer => (answer.cancelled ? waiting ? 'The file is no longer there. Open it again.' : 'No file was opened' : changes(answer) || 'You already have everything in this file'));
      if (result && (waiting || !result.cancelled)) dialog.close();
    }},
    h('p', null, 'Its keys are added to the ones you have. If both have the same key, the newer details are kept.'),
    !desktop && h('div', {class: 'actions'}, input, h('label', {class: 'button', for: 'share-file'}, 'Choose the file…'), name),
    QM.field('Passphrase', passphrase, 'The one that was chosen when the file was made.'),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, desktop && !waiting ? 'Choose the file…' : 'Add the keys'))));
    opened = dialog;
    dialog.addEventListener('close', () => { if (opened === dialog) opened = null; });
    (desktop || file ? passphrase : input).focus();
  };

  // A share file dropped anywhere on the page. Without this the browser would leave the page for it.
  const takes = event => !QM.state.desktop && !QM.state.demo && [...event.dataTransfer?.types || []].includes('Files') && !event.target.closest?.('input[type=file]');
  document.addEventListener('dragover', event => { if (takes(event)) event.preventDefault(); });
  document.addEventListener('drop', event => {
    if (!takes(event)) return;
    event.preventDefault();
    const dropped = [...event.dataTransfer.files].find(file => /\.(qms|txt)$/i.test(file.name));
    if (dropped) QM.openShare({dropped});
    else QM.toast('Only a QuotaMesh share file can be dropped here. Its name ends in .qms.', true);
  });

  const file = () => section('Send a file', [
    h('div', {class: 'row'}, glyph('external'),
      words('One encrypted file', 'For AirDrop, Bluetooth, a USB stick or anything else. The computers do not need the same network.')),
    h('div', {class: 'row foot'}, button('Open a share file', () => QM.openShare(), '', {disabled: Boolean(QM.state.demo)}),
      button('Make a share file', () => QM.shareFile(), '', {disabled: !QM.state.keys.length})),
  ]);

  // --- The switch --------------------------------------------------------------------------------

  function network() {
    const {on, problem, name} = sharing();
    const off = Boolean(QM.state.demo);
    const save = (control, changed) => QM.act(control, () => QM.api('/api/sharing', changed), 'Saved');
    const field = h('input', {type: 'text', name: 'computer-name', class: 'computer-name', 'aria-label': 'Name of this computer', value: name, maxlength: 60, autocomplete: 'off', disabled: off, onchange: () => {
      if (!field.value.trim()) { field.value = name; return; }
      field.dataset.done = 'true';
      save(null, {name: field.value.trim()});
    }});
    return section('Sharing over the network', [
      problem && h('div', {class: 'row'}, h('p', {class: 'notice warn', role: 'status'}, problem)),
      h('label', {class: 'row switch'},
        h('span', {class: 'text'}, h('strong', {id: 'set-sharing'}, 'Share over this network'),
          h('span', {id: 'set-sharing-about'}, 'Off by default. When it is on, this computer answers your paired devices on the local network. Everything is encrypted. If Windows asks, allow QuotaMesh on private networks.')),
        h('input', {type: 'checkbox', name: 'sharing', checked: on, disabled: off, 'aria-labelledby': 'set-sharing', 'aria-describedby': 'set-sharing-about', onchange: async event => {
          // Turning it on can fail, for example on a busy port, and the reason is in the state.
          if (!await save(event.target, {on: event.target.checked})) QM.refresh().catch(() => {});
        }})),
      h('div', {class: 'row wrap'}, words('Name of this computer', 'Your other devices show this name.'), field),
    ], 'Shared: keys with their names, owners and notes. Not shared: projects, folders, usage and credit, because those differ on each computer.');
  }

  QM.views['/devices'] = {
    title: 'Devices',
    mount(area) {
      root = h('div', {class: 'prefs'});
      area.append(QM.head('Devices', 'Use the same keys on your other computers and your phone.'), h('div', {class: 'page-body'}, root));
    },
    update() {
      if (QM.busy(root)) return;
      QM.fill(root,
        QM.state.demo && h('p', {class: 'notice'}, 'Connecting devices is off in the demo. It works in your own QuotaMesh.'),
        computers(), phone(), file(), network());
    },
  };
}
