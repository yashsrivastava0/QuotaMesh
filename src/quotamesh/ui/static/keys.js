'use strict';
{
  const {h, button, status, tile} = QM;
  const EMPTY = {text: '', state: '', owner: '', kind: '', tag: '', place: ''};
  const filter = {...EMPTY};
  const ORDER = ['rejected', 'expired', 'no_credit', 'blocked', 'limited', 'working', 'unchecked', 'stored', 'off'];
  const SHOWN = 60000; // a key hides itself after a minute, for instance when the screen is shared
  let list, count, clear, controls, lists, bar, tools, group = 'kind';
  let picked = null; // the ids ticked while selecting several keys
  let filtersShown = false; // the lists to filter with wait behind one button

  // --- Add ---------------------------------------------------------------------------------------

  QM.addKey = () => {
    let owner = null, tags = [];
    const paste = h('textarea', {rows: 7, required: true, spellcheck: 'false', autocomplete: 'off',
      placeholder: 'sk-ant-…\nor  TAVILY_API_KEY=tvly-…\nor a whole .env file',
      oninput: () => { shared.hidden = !paste.value.includes('quotamesh-share:'); code.required = !shared.hidden; }});
    const code = h('input', {type: 'text', maxlength: 60, autocomplete: 'off', spellcheck: 'false', placeholder: 'ABCD-EFGH-JKLM-NPQR'});
    const shared = QM.field('Code of this share', code, 'The person who sent it has the code.');
    shared.hidden = true;
    const file = h('input', {type: 'file', class: 'visually-hidden', id: 'env-file', onchange: async () => {
      if (!file.files[0]) return;
      paste.value = await file.files[0].text();
      paste.dispatchEvent(new Event('input'));
    }});
    const pasteForm = h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      const result = await QM.act(event.submitter, () => QM.api('/api/keys', {text: paste.value, owner, tags, code: shared.hidden ? null : code.value}),
        saved => [saved.added.length ? `Added ${QM.count(saved.added.length, 'entry', 'entries')}.` : 'Already saved.', leftOut(saved.left_out)].filter(Boolean).join(' '));
      if (!result) return;
      dialog.close();
      if (result.added.length === 1) QM.openKey(result.added[0]);
    }},
    QM.field('Paste a key, a line, a whole .env file or a share', paste, 'QuotaMesh works out which service each key belongs to. Passwords exported from a browser, 1Password or Bitwarden as CSV work too.'),
    h('div', {class: 'actions'}, h('label', {class: 'button', for: 'env-file'}, 'Choose a file…'), file),
    shared,
    h('div', {class: 'field'}, h('span', null, 'Who pays'), QM.ownerSelect(null, value => { owner = value; })),
    h('div', {class: 'field'}, h('span', null, 'Tags'), QM.tagPicker([], value => { tags = value; })),
    h('div', {class: 'actions end'}, h('button', {class: 'button primary'}, 'Save')));

    let passwordOwner = null, passwordTags = [];
    const input = (name, props) => h('input', {name, type: 'text', autocomplete: 'off', ...props});
    const secret = input('value', {type: 'password', required: true, autocomplete: 'new-password'});
    const passwordForm = h('form', {class: 'stack', hidden: true, onsubmit: async event => {
      event.preventDefault();
      const values = Object.fromEntries(new FormData(event.target));
      const result = await QM.act(event.submitter, () => QM.api('/api/secrets', {...values, owner: passwordOwner, tags: passwordTags}), 'Saved');
      if (result) dialog.close();
    }},
    QM.field('Name', input('name', {required: true, maxlength: 100, placeholder: 'Hosting login'})),
    QM.field('Email or user name', input('username', {maxlength: 200})),
    QM.field('Password, secret or ID', h('span', {class: 'inline'}, secret, button('Make one', () => { secret.type = 'text'; secret.value = QM.random(); }))),
    QM.field('Website', input('site', {maxlength: 300, placeholder: 'example.com'})),
    QM.field('Note', h('textarea', {name: 'note', rows: 2, maxlength: 500})),
    h('div', {class: 'field'}, h('span', null, 'Who pays'), QM.ownerSelect(null, value => { passwordOwner = value; })),
    h('div', {class: 'field'}, h('span', null, 'Tags'), QM.tagPicker([], value => { passwordTags = value; })),
    h('div', {class: 'actions end'}, h('button', {class: 'button primary'}, 'Save')));

    const tab = (label, form, other) => h('button', {type: 'button', class: 'tab', 'aria-pressed': String(!form.hidden), onclick: event => {
      form.hidden = false;
      other.hidden = true;
      for (const item of event.target.parentNode.children) item.setAttribute('aria-pressed', String(item === event.target));
      form.querySelector('textarea,input').focus();
    }}, label);
    const dialog = QM.dialog('Add', h('div', null,
      h('div', {class: 'tabs'}, tab('API key or .env', pasteForm, passwordForm), tab('Password or other secret', passwordForm, pasteForm)),
      pasteForm, passwordForm));
    paste.focus();
  };

  // --- One key -------------------------------------------------------------------------------------

  let open = null;

  QM.openKey = id => {
    const body = h('div', {class: 'stack'});
    const dialog = QM.dialog('Key', body, 'drawer');
    open = {id, body, dialog, revealed: null, more: false};
    dialog.addEventListener('close', () => { open = null; });
    drawKey();
  };

  function drawKey() {
    if (!open) return;
    const key = QM.key(open.id);
    if (!key) { open.dialog.close(); return; }
    if (QM.busy(open.body)) return;
    const save = changes => QM.act(null, () => QM.api(`/api/keys/${key.id}`, changes, 'PATCH'), 'Saved');
    // Saved text is no draft any more. If saving fails it stays one.
    const send = async (field, changes) => {
      field.dataset.done = 'true';
      if (!await save(changes)) delete field.dataset.done;
    };
    const text = (label, name, props = {}, tag = 'input', help = '') => {
      const control = h(tag, {name, type: tag === 'input' ? 'text' : undefined, value: key[name] || '', autocomplete: 'off', ...props, onchange: () => send(control, {[name]: control.value})});
      return QM.field(label, control, help);
    };
    const called = QM.name(key);
    open.dialog.querySelector('h2').textContent = called;

    const value = h('code', {class: 'secret'}, open.revealed || key.hint);
    const reveal = button(open.revealed ? 'Hide' : 'Reveal', async () => {
      if (open.revealed) open.revealed = null;
      else {
        try { open.revealed = (await QM.api(`/api/keys/${key.id}/reveal`, {})).value; } catch (error) { QM.toast(error.message, true); }
        const shown = open.revealed;
        setTimeout(() => { if (open?.revealed === shown) { open.revealed = null; drawKey(); } }, SHOWN);
      }
      drawKey();
    });

    const places = QM.current(key);
    const gone = key.places.filter(place => place.gone);
    const place = item => h('li', {class: item.gone ? 'gone' : ''},
      h('strong', null, item.project),
      h('span', null, `${item.file}${item.gone || item.connected ? '' : ':' + item.line}`),
      h('code', null, item.name),
      item.commented && h('em', null, 'commented out'),
      !item.gone && item.code && !item.browser && h('em', {class: 'warn'}, 'written in code: move it to a .env file'),
      !item.gone && item.tracked && !item.browser && h('em', {class: 'warn'}, 'saved in Git, so everyone with the repository has it'),
      item.connected && h('em', {class: 'good'}, 'connected, so QuotaMesh chooses the key'),
      item.gone && h('em', null, 'no longer there'),
      !item.gone && item.browser && h('em', {class: 'warn'}, 'sent to every visitor’s browser'));

    const amount = h('input', {type: 'number', min: 0, step: '0.01', inputmode: 'decimal', placeholder: '20.00', 'aria-label': 'Credit in dollars'});
    const expires = QM.dateInput('expires', key.expires_at, input => send(input, {expires: input.value || null}));
    const services = h('select', {name: 'service'},
      QM.state.services.filter(item => item.id !== 'private_key').map(item => h('option', {value: item.id, selected: item.id === key.service}, item.name)));
    QM.onChoice(services, () => send(services, {service: services.value}));

    const broken = QM.BROKEN.includes(key.state), unknown = key.service === 'unknown';
    const project = broken && QM.working(key).length > 0 && QM.canConnectKey(key);
    const credit = key.state !== 'stored' && h('section', null, h('h3', null, 'Credit'), QM.creditBlock(key),
      key.credit?.source !== 'service' && h('form', {class: 'inline', onsubmit: event => { event.preventDefault(); if (amount.value !== '') send(amount, {credit_usd: Number(amount.value)}); }},
        h('span', {class: 'prefix'}, '$'), amount, h('button', {class: 'button'}, key.credit?.source === 'entered' ? 'Update' : 'Set credit'),
        key.credit?.source === 'entered' && button('Clear', () => save({credit_usd: null}))), QM.keyMoney(key, send));
    const ends = key.kind !== 'id' && QM.field('Expires', expires, {value: 'Read from the key itself.', service: `Reported by ${key.service_name}.`}[key.expires_source]);
    const service = QM.field('Service', services);

    QM.fill(open.body,
      h('div', {class: 'key-head'}, tile(key), h('div', null, h('span', {class: 'muted'}, [key.service_name, QM.account(key)].filter(Boolean).join(' · ')), status(key)),
        key.checkable && h('div', {class: 'check'}, h('span', {class: 'muted small'}, key.checked_at ? ['Checked ', QM.time(key.checked_at)] : 'Not checked yet'), button('Check now', event => QM.check(key, event.currentTarget)))),
      key.reason && h('p', {class: key.state === 'stored' ? 'notice' : 'notice bad'}, key.reason), QM.payNow(key),
      (key.state === 'expired' || QM.ending(key)) && h('p', {class: key.state === 'expired' ? 'notice bad' : 'notice'}, QM.endText(key) + '.'),
      QM.keyNotes(key, save),
      key.reused > 0 && h('p', {class: 'notice'}, `The same password is saved for ${QM.count(key.reused, 'other login')}. One leak opens all of them.`),
      key.limited.length ? h('p', {class: 'notice'}, 'Rate limited: ', key.limited.map((limit, index) => [index ? ', ' : '', limit.model === '*' ? 'all models' : limit.model, ' until ', new Date(limit.until).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})])) : '',
      h('div', {class: 'secret-row'}, value, reveal, button('Copy', event => QM.copyKey(key, event.currentTarget), 'primary')),
      unknown && [h('p', {class: 'notice'}, 'QuotaMesh could not tell which service this belongs to. Choose it here.'), service],
      key.credit && credit,
      h('section', null, h('h3', null, places.length || key.elsewhere.length ? 'Used in' : 'Not used in any project'),
        h('ul', {class: 'places'}, places.map(place), key.elsewhere.map(item => h('li', null,
          h('strong', null, `${item.project} on ${item.device}`), h('span', null, item.file), h('code', null, item.name))), gone.map(place)),
        h('div', {class: 'actions'},
          QM.changeButtons(key),
          project && button(`Connect ${project.name}`, event => QM.connect(project, event.currentTarget)),
          broken && key.state !== 'no_credit' && key.manage_url && QM.external('Get a new key', key.manage_url, 'button'))),
      QM.givenTo(key),
      key.kind !== 'id' && accountOf(key, text, send),
      key.expires_at && ends,
      h('div', {class: 'field'}, h('span', null, 'Tags'), QM.tagPicker(key.tags, tags => save({tags}))),
      key.kind !== 'id' && h('div', {class: 'field'}, h('span', null, 'Who pays'), QM.ownerSelect(key.owner, owner => save({owner}))),
      h('details', {open: open.more, ontoggle: event => { if (open) open.more = event.target.open; }}, h('summary', null, 'More'), h('div', {class: 'stack'},
        text('Name', 'label', {maxlength: 100, required: true}, 'input', called !== key.label && `Shown as “${called}”. Type your own name to show that instead.`),
        !unknown && service,
        !key.expires_at && ends,
        key.kind !== 'id' && QM.renewField(key, send),
        text('Note', 'note', {rows: 2, maxlength: 500}, 'textarea'),
        passwordOf(key, send),
        !key.credit && credit)),
      h('div', {class: 'actions'},
        button('Share…', () => QM.shareKeys([key])),
        !places.length && isLogin(key) && button('Enter a new value', () => newValue(key)),
        key.kind !== 'id' && button(key.enabled ? 'Turn off' : 'Turn on', event => QM.act(event.currentTarget, () => QM.api(`/api/keys/${key.id}`, {enabled: !key.enabled}, 'PATCH'))),
        button('Remove', async event => {
          const sure = await QM.confirm(`Remove ${called}?`, places.length ? 'It is deleted from QuotaMesh only. Your project files keep it, and the next scan will leave it out.' : 'Its value is deleted from this computer and cannot be brought back.', 'Remove');
          if (sure) await QM.act(event.target, () => QM.api(`/api/keys/${key.id}`, undefined, 'DELETE'), 'Removed');
        }, 'danger')),
      h('p', {class: 'muted small'}, 'Added ', QM.time(key.created_at), key.last_used_at && [' · last used ', QM.time(key.last_used_at)]),
    );
    if (!open.dialog.contains(document.activeElement)) open.dialog.querySelector('.close').focus();
  }

  const isLogin = key => ['password', 'app'].includes(key.kind);

  // The password to sign in to the key's account. Once saved it is an entry of its own.
  function passwordOf(key, send) {
    if (key.kind === 'id' || isLogin(key) || key.login) return '';
    const password = h('input', {type: 'password', autocomplete: 'new-password', 'aria-label': `Password of the ${key.service_name} account`});
    return h('form', {class: 'field', onsubmit: event => { event.preventDefault(); if (password.value) send(password, {password: password.value}); }},
      h('span', null, 'Password of this account'), h('span', {class: 'inline'}, password, h('button', {class: 'button'}, 'Save password')));
  }

  // Whose account the key belongs to: what the service says, the email and the way to sign in.
  function accountOf(key, text, send) {
    const said = key.account && [key.account.name, key.account.email].filter(Boolean).join(' · ');
    return h('section', {class: 'stack'}, h('h3', null, 'Account'),
      said && h('p', null, h('strong', null, said), h('span', {class: 'muted'}, `, says ${key.service_name}`)),
      text('Email', 'email', {maxlength: 200, type: 'email', placeholder: key.account?.email || 'name@example.com'}),
      !isLogin(key) && QM.signIn(key, send),
      (isLogin(key) || key.username) && text('User name or ID', 'username', {maxlength: 200}),
      key.kind === 'password' && text('Website', 'site', {maxlength: 300, placeholder: 'example.com'}),
      key.site && h('p', null, QM.external(`Open ${key.site.replace(/^https?:\/\//, '')}`, key.site)),
      !isLogin(key) && key.login && h('p', null, 'Password saved as ', h('button', {type: 'button', class: 'link', onclick: () => {
        Object.assign(open, {id: key.login.id, revealed: null});
        open.body.replaceChildren(); // nothing typed for this key belongs to the other one
        drawKey();
      }}, QM.key(key.login.id) ? QM.name(QM.key(key.login.id)) : key.login.label), '.'),
      key.manage_url && h('p', null, QM.external(`Open your ${key.service_name} account`, key.manage_url)));
  }

  function newValue(key) {
    const value = h('input', {type: 'password', required: true, autocomplete: 'new-password'});
    const dialog = QM.dialog(`New value for ${QM.name(key)}`, h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      if (await QM.act(event.submitter, () => QM.api(`/api/keys/${key.id}`, {value: value.value}, 'PATCH'), 'Saved')) {
        if (open) open.revealed = null;
        dialog.close();
        drawKey();
      }
    }}, QM.field('New value', value, 'The old value is replaced. Name, tags and account stay.'),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Save'))), 'small');
    value.focus();
  }

  // Encrypted text for a chat or an email, and the code to give in another way.
  QM.shareKeys = keys => {
    const people = [...new Set(QM.state.keys.flatMap(key => key.given.map(({person}) => person)))].sort();
    const person = h('input', {type: 'text', name: 'person', maxlength: 60, list: 'people', autocomplete: 'off', placeholder: 'Name or email'});
    const area = h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      const share = await QM.act(event.submitter, () => QM.api('/api/keys/share', {ids: keys.map(key => key.id), person: person.value}));
      if (share) show(share);
    }}, QM.field('Who gets it', person, 'Not required. If they leave one day, QuotaMesh can tell which keys to change.'),
    h('datalist', {id: 'people'}, people.map(name => h('option', {value: name}))),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Make the text')));
    const show = share => {
      const text = h('textarea', {rows: 4, readonly: true, spellcheck: 'false', 'aria-label': 'Encrypted text', 'data-done': 'true'});
      text.value = share.text;
      area.replaceWith(h('div', {class: 'stack'},
        h('p', null, 'Send this text in any way you like. It is encrypted, and useless without the code.'),
        text, h('div', {class: 'actions'}, QM.copyButton('Copy the text', share.text, 'primary')),
        h('p', null, 'Give the code in another way, for example by phone.'),
        h('div', {class: 'secret-row'}, h('code', {class: 'secret code'}, share.code), QM.copyButton('Copy the code', share.code)),
        h('p', {class: 'muted small'}, 'The other person opens QuotaMesh, chooses Add key, pastes the text and enters the code. This code is not shown again.')));
      dialog.querySelector('.actions .primary').focus();
    };
    const dialog = QM.dialog(`Share ${keys.length === 1 ? QM.name(keys[0]) : QM.count(keys.length, 'key')}`, area);
    person.focus();
  };

  // An export of a password manager also has things that are no logins, or that do not belong here.
  const leftOut = left => left && [
    left.codes > 0 && `${QM.count(left.codes, 'code')} for two-factor sign-in ${left.codes === 1 ? 'was' : 'were'} left out, so keep them where they are.`,
    left.rows > 0 && `${QM.count(left.rows, 'row')} had no key or password.`,
    left.notes > 0 && `${QM.count(left.notes, 'note')} may hold a secret and ${left.notes === 1 ? 'was' : 'were'} not taken over.`].filter(Boolean).join(' ');

  QM.creditBlock = key => {
    const credit = key.credit;
    if (!credit) return h('p', {class: 'muted'}, 'Not known. Enter an amount to count it down as connected projects use this key.');
    const parts = [h('strong', {class: 'big'}, QM.creditText(credit))];
    if (credit.limit) parts.push(h('progress', {max: credit.limit, value: credit.remaining, 'aria-label': 'Credit left'}));
    parts.push(h('p', {class: 'muted small'}, credit.source === 'service'
      ? ['Reported by ', key.service_name, ' ', QM.time(credit.at)]
      : ['Counted down from ', QM.dollars(credit.limit), ', entered ', QM.time(credit.at),
        credit.uncounted ? `. ${QM.count(credit.uncounted, 'request')} had no known price.` : '.']));
    return h('div', null, parts);
  };

  // --- All keys ------------------------------------------------------------------------------------

  // Whatever Home asks about, and broken keys that nothing uses.
  let asked = {};
  const asksFor = key => {
    if (asked.state !== QM.state) asked = {state: QM.state, ids: new Set(QM.attention(QM.state).flatMap(item => item.keys || [item.key]).map(one => one?.id))};
    return asked.ids.has(key.id);
  };

  const STATE_TESTS = {
    attention: key => QM.BROKEN.includes(key.state) || QM.ending(key) || asksFor(key),
    ending: key => QM.ending(key),
    stored: key => key.state === 'stored', // without the IDs, as Home counts them
    ...Object.fromEntries(Object.entries(QM.RISKS).map(([kind, risk]) => [kind, key => risk.test(key) && !key.tags.includes('Public')])),
  };

  function matches(key) {
    if (filter.state && !(STATE_TESTS[filter.state] ? key.kind !== 'id' && STATE_TESTS[filter.state](key) : key.state === filter.state)) return false;
    if (filter.owner && (key.owner || '-') !== filter.owner) return false;
    if (filter.kind && key.kind !== filter.kind) return false;
    if (filter.tag && !key.tags.includes(filter.tag)) return false;
    if (filter.place && !QM.places(key).includes(filter.place)) return false;
    if (!filter.text) return true;
    const text = [QM.name(key), key.label, key.service_name, key.kind_name, key.owner, key.username, key.email, key.site, key.account?.email, key.account?.name, key.note, key.hint, key.sign_in, ...key.tags, ...key.given.map(({person}) => person), ...QM.places(key),
      ...key.places.flatMap(place => [place.project, place.file, place.name]),
      ...key.elsewhere.flatMap(place => [place.project, place.device, place.name])].join(' ').toLowerCase();
    return filter.text.toLowerCase().split(/\s+/).every(word => text.includes(word));
  }

  // Each way to group gives the headings a key belongs under. The last ones hold what is unknown.
  const LAST = '\uffff';
  const GROUPS = {
    kind: {name: 'By type', of: key => [key.kind_name]},
    project: {name: 'By project', of: key => QM.usedIn(key), none: 'Not in a project'},
    account: {name: 'By account', of: key => [QM.account(key)], none: 'Account not known'},
    owner: {name: 'By owner', of: key => [key.owner], none: 'No owner'},
    tag: {name: 'By tag', of: key => key.tags, none: 'No tag'},
    device: {name: 'By device', of: key => [QM.current(key).length && 'This device', ...new Set(key.elsewhere.map(place => place.device))], none: 'Only saved'},
  };

  let boxes = 0;
  function row(key) {
    const used = QM.usedIn(key);
    const places = used.length ? used : [...new Set(key.elsewhere.map(place => `${place.project} on ${place.device}`))];
    const who = key.kind === 'id' ? key.hint : key.username || QM.account(key) || key.hint;
    const box = `pick-${key.id}-${++boxes}`; // a key can be in several groups
    const parts = QM.nameParts(key), name = QM.name(key, {parts});
    // The name says most of it already, so the columns after it only add the rest.
    const said = new Set(parts.map(part => part.text));
    const more = places.length > 2 ? `${places[0]} + ${places.length - 1} more` : places.length > 1 || !said.has(places[0]) ? places.join(', ') : '';
    const tags = key.tags.filter(tag => !(tag === 'Test' && said.has('test')) && !(tag === 'Live' && said.has('production')));
    return h('li', {class: 'key-row' + (key.state === 'off' ? ' off' : '')},
      picked && h('input', {type: 'checkbox', id: box, checked: picked.has(key.id), 'aria-label': `Select ${name}`, onchange: event => { picked[event.target.checked ? 'add' : 'delete'](key.id); draw(); }}),
      h(...(picked ? ['label', {class: 'key-main', for: box}] : ['button', {type: 'button', class: 'key-main', 'data-id': `key-${key.id}`, onclick: () => QM.openKey(key.id)}]),
        tile(key),
        h('span', {class: 'key-name'}, h('strong', null, QM.nameNodes(parts)), h('span', {class: 'muted'}, who)),
        h('span', {class: 'cell state'}, status(key)),
        QM.ending(key) ? h('span', {class: 'cell warn'}, QM.endText(key)) : h('span', {class: 'cell credit'}, QM.creditText(key.credit)),
        h('span', {class: 'cell muted rest'}, [!said.has(key.owner) && key.owner, ...tags].filter(Boolean).join(' · ')),
        h('span', {class: 'cell muted rest used'}, more)),
      !picked && button('Copy', event => QM.copyKey(key, event.currentTarget), 'quiet', {'aria-label': `Copy ${name}`}));
  }

  const choice = (name, label, options) => h('select', {'aria-label': label, onchange: event => { event.target.dataset.done = 'true'; filter[name] = event.target.value; draw(); }},
    h('option', {value: ''}, label), options.map(([value, text]) => h('option', {value, selected: filter[name] === value}, text)));

  function drawControls() {
    if (QM.busy(controls)) return;
    const {keys, kinds, owners} = QM.state;
    const states = new Map(keys.map(key => [key.state, key.state_name]));
    const tags = [...new Set(keys.flatMap(key => key.tags))].sort(), places = [...new Set(keys.flatMap(QM.places))].sort();
    const special = [['attention', 'Needs you'], ['ending', 'Expires soon'], ...QM.risks().map(risk => [risk.kind, risk.name])]
      .filter(([kind]) => kind === 'attention' || kind === filter.state || keys.some(key => key.kind !== 'id' && STATE_TESTS[kind](key)));
    QM.fill(controls,
      h('select', {'aria-label': 'Group', onchange: event => { event.target.dataset.done = 'true'; group = event.target.value; draw(); }},
        Object.entries(GROUPS).map(([value, {name}]) => h('option', {value, selected: value === group}, name))),
      choice('state', 'Any status', [...special, ...ORDER.filter(state => states.has(state)).map(state => [state, states.get(state)])]),
      choice('kind', 'Any type', kinds.filter(({id}) => keys.some(key => key.kind === id)).map(({id, name}) => [id, name])),
      owners.length > 0 && choice('owner', 'Any owner', [...owners.map(name => [name, name]), ['-', 'No owner']]),
      tags.length > 0 && choice('tag', 'Any tag', tags.map(tag => [tag, tag])),
      places.length > 0 && choice('place', 'Anywhere', places.map(place => [place, `Also on ${place}`])));
  }

  // IDs would drown the keys, so they are listed only where they help: by type, by project or on request.
  const visible = () => QM.state.keys.filter(key => matches(key)
    && (key.kind !== 'id' || ['kind', 'project'].includes(group) || filter.text || filter.kind || filter.tag));

  function showFilters(on) {
    filtersShown = on;
    controls.classList.toggle('shown', on);
    lists.setAttribute('aria-expanded', String(on));
  }

  function draw() {
    const {keys, kinds} = QM.state;
    const shown = visible();
    const secrets = QM.secrets().length, ids = keys.length - secrets;
    const total = QM.count(secrets, 'key') + (ids ? ` and ${QM.count(ids, 'ID')}` : '');
    count.textContent = keys.every(matches) ? total : `${shown.length} of ${total}`;
    clear.hidden = !shown.length || !Object.values(filter).some(Boolean);
    const chosen = Object.entries(filter).filter(([name, value]) => value && name !== 'text').length;
    lists.textContent = chosen ? `Filter (${chosen})` : 'Filter';
    lists.classList.toggle('active', chosen > 0);
    drawBar();
    if (!keys.length) {
      list.replaceChildren(h('div', {class: 'empty'}, h('h2', null, 'No keys yet'),
        h('p', null, 'Add your project folders and QuotaMesh finds the keys in them, or paste one.'),
        h('div', {class: 'actions center'}, h('a', {class: 'button primary', href: '/'}, 'Choose folders'), button('Paste a key', QM.addKey))));
      return;
    }
    if (!shown.length) {
      list.replaceChildren(h('div', {class: 'empty'}, h('h2', null, 'Nothing matches'), button('Clear filters', () => QM.showKeys({}))));
      return;
    }
    const soonest = filter.state === 'ending', once = soonest && group === 'kind';
    const {of, none} = once ? {of: () => ['Expires soon']} : GROUPS[group], groups = new Map();
    for (const key of shown) {
      const names = of(key).filter(Boolean);
      for (const name of names.length ? names : [LAST]) {
        if (!groups.has(name)) groups.set(name, []);
        groups.get(name).push(key);
      }
    }
    const order = kinds.map(kind => kind.name), folded = kinds.find(kind => kind.id === 'id').name;
    const sorted = [...groups].sort(([a], [b]) => (group === 'kind' ? order.indexOf(a) - order.indexOf(b) : a.localeCompare(b)));
    QM.fill(list, sorted.map(([name, rows]) => {
      rows.sort((a, b) => (soonest && QM.byEnd(a, b)) || ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || a.service_name.localeCompare(b.service_name) || QM.name(a).localeCompare(QM.name(b), 'en', {numeric: true}));
      const heading = [name === LAST ? none : name, h('span', {class: 'muted'}, String(rows.length))];
      const content = h('ul', {class: 'rows'}, rows.map(row));
      return name === folded && !filter.text && !filter.kind && !filter.tag
        ? h('details', {class: 'group', open: idsOpen, ontoggle: event => { idsOpen = event.target.open; }}, h('summary', null, h('h2', null, heading)), content)
        : h('section', {class: 'group'}, h('h2', null, heading), content);
    }));
  }
  let idsOpen = false;

  // --- Several keys at once ------------------------------------------------------------------------

  function select(on) {
    picked = on ? new Set() : null;
    draw();
  }

  function drawBar() {
    if (!bar) return;
    bar.hidden = !picked;
    if (!picked || QM.busy(bar)) return;
    for (const id of picked) if (!QM.key(id)) picked.delete(id);
    const keys = [...picked].map(QM.key);
    const shown = new Set(visible()), hidden = keys.filter(key => !shown.has(key)).length;
    const ids = [...picked], some = keys.length > 0;
    const change = (changes, message = 'Saved') => QM.act(null, () => QM.api('/api/keys/change', {ids, ...changes}), message);
    QM.fill(tools, h('strong', {role: 'status'}, some ? `${keys.length} selected${hidden ? `, ${hidden} not shown` : ''}` : 'Tick the keys you want'),
      h('div', {class: 'actions'},
        button('All shown', () => { for (const key of visible()) picked.add(key.id); draw(); }, 'quiet'),
        some && [
          button('Tags…', () => tagKeys(keys)),
          QM.ownerSelect(undefined, owner => change({owner}), 'Who pays for the selected keys'),
          button('Share…', () => QM.shareKeys(keys)),
          button('Mark to change', () => change({renew: new Date(Date.now() - 86400000).toLocaleDateString('sv')}, 'Home lists them until each one is changed')),
          button('Copy as .env', event => QM.copyEnv(keys, event.currentTarget)),
          button('Remove', async event => {
            const control = event.currentTarget;
            const sure = await QM.confirm(`Remove ${QM.count(keys.length, 'entry', 'entries')}?`, `${QM.names(keys)}. They are deleted from QuotaMesh only. Your project files keep them, and the next scan will leave them out.`, 'Remove');
            if (sure) await QM.act(control, () => QM.api('/api/keys/remove', {ids}), result => (result.kept.length ? `Removed ${result.removed}. ${result.kept.join(' ')}` : `Removed ${result.removed}`));
          }, 'danger'),
        ],
        button('Done', () => select(false), 'primary')));
  }

  function tagKeys(keys) {
    // A tag shows as chosen when every selected key has it.
    const before = keys[0].tags.filter(tag => keys.every(key => key.tags.includes(tag)));
    let now = before;
    const dialog = QM.dialog(`Tags for ${QM.count(keys.length, 'entry', 'entries')}`, h('div', {class: 'stack'},
      QM.tagPicker(before, tags => { now = tags; }),
      h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), button('Save', async event => {
        const changes = {ids: keys.map(key => key.id), add_tags: now.filter(tag => !before.includes(tag)), remove_tags: before.filter(tag => !now.includes(tag))};
        if (await QM.act(event.currentTarget, () => QM.api('/api/keys/change', changes), 'Saved')) dialog.close();
      }, 'primary'))), 'small');
  }

  // Open the list with exactly these filters, from any page.
  QM.showKeys = filters => {
    Object.assign(filter, EMPTY, filters);
    QM.go('/keys');
  };

  QM.views['/keys'] = {
    title: 'Keys',
    mount(root) {
      const search = h('input', {type: 'search', value: filter.text, placeholder: 'Search by service, project, email, tag…', 'aria-label': 'Search keys', id: 'search',
        oninput: () => { filter.text = search.value; draw(); }});
      count = h('span', {role: 'status'});
      clear = h('button', {type: 'button', class: 'link', hidden: true, onclick: () => QM.showKeys({})}, 'Clear filters');
      controls = h('div', {class: 'filters', id: 'filters'});
      list = h('div');
      lists = button('Filter', () => showFilters(!filtersShown), '', {'aria-expanded': 'false', 'aria-controls': 'filters'});
      showFilters(filtersShown);
      tools = h('div', {class: 'tools'});
      bar = h('div', {class: 'bar', hidden: true}, tools);
      picked = null;
      root.append(h('div', {class: 'page-head'}, h('div', null, h('h1', null, 'Keys'), h('p', {class: 'muted'}, count, ' ', clear)), h('div', {class: 'actions'},
        button('Select', () => select(!picked)),
        button('Check all', event => QM.act(event.currentTarget, () => QM.api('/api/check', {}), result => `Checked ${QM.count(result.checked, 'key')}`)),
        button('Add key', QM.addKey, 'primary'))),
        h('div', {class: 'toolbar'}, search, lists, controls), list, bar);
    },
    update() { drawControls(); draw(); },
  };
  QM.updateDrawer = drawKey;
}
