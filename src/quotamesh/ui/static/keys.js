'use strict';
{
  const {h, button, status, tile} = QM;
  const EMPTY = {text: '', state: '', owner: '', kind: '', tag: ''};
  const filter = {...EMPTY};
  const ORDER = ['rejected', 'expired', 'no_credit', 'blocked', 'limited', 'working', 'unchecked', 'stored', 'off'];
  let list, count, controls, bar, group = 'kind';
  let picked = null; // the ids ticked while selecting several keys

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
        saved => saved.added.length ? `Added ${QM.count(saved.added.length, 'entry', 'entries')}` : 'Already saved');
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
    open = {id, body, dialog, revealed: null};
    dialog.addEventListener('close', () => { open = null; });
    drawKey();
  };

  function drawKey() {
    if (!open) return;
    const key = QM.key(open.id);
    if (!key) { open.dialog.close(); return; }
    if (QM.busy(open.body)) return;
    const save = changes => QM.act(null, () => QM.api(`/api/keys/${key.id}`, changes, 'PATCH'), 'Saved');
    const text = (label, name, props = {}, tag = 'input') => {
      const control = h(tag, {name, type: tag === 'input' ? 'text' : undefined, value: key[name] || '', autocomplete: 'off', ...props, onchange: () => { control.dataset.done = 'true'; save({[name]: control.value}); }});
      return QM.field(label, control);
    };
    open.dialog.querySelector('h2').textContent = key.label;

    const value = h('code', {class: 'secret'}, open.revealed || key.hint);
    const reveal = button(open.revealed ? 'Hide' : 'Reveal', async () => {
      if (open.revealed) open.revealed = null;
      else {
        try { open.revealed = (await QM.api(`/api/keys/${key.id}/reveal`, {})).value; } catch (error) { QM.toast(error.message, true); }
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
    // A saved moment is the end of its last day, so the day before it is the one to show.
    const lastDay = key.expires_at && new Date(new Date(key.expires_at) - (key.expires_source === 'entered' ? 1000 : 0)).toISOString().slice(0, 10);
    const expires = h('input', {type: 'date', value: lastDay || '', onchange: () => { expires.dataset.done = 'true'; save({expires: expires.value || null}); }});
    const services = h('select', {name: 'service', onchange: () => { services.dataset.done = 'true'; save({service: services.value}); }},
      QM.state.services.filter(item => item.id !== 'private_key').map(item => h('option', {value: item.id, selected: item.id === key.service}, item.name)));

    QM.fill(open.body,
      h('div', {class: 'key-head'}, tile(key), h('div', null, h('span', {class: 'muted'}, [key.service_name, QM.account(key)].filter(Boolean).join(' · ')), status(key)),
        key.checkable && h('div', {class: 'check'}, h('span', {class: 'muted small'}, key.checked_at ? ['Checked ', QM.time(key.checked_at)] : 'Not checked yet'), button('Check now', event => QM.check(key, event.currentTarget)))),
      key.reason && h('p', {class: 'notice bad'}, key.reason),
      (key.state === 'expired' || QM.ending(key)) && h('p', {class: key.state === 'expired' ? 'notice bad' : 'notice'}, QM.endText(key) + '.'),
      key.reused > 0 && h('p', {class: 'notice'}, `The same password is saved for ${QM.count(key.reused, 'other login')}. One leak opens all of them.`),
      key.limited.length ? h('p', {class: 'notice'}, 'Rate limited: ', key.limited.map((limit, index) => [index ? ', ' : '', limit.model === '*' ? 'all models' : limit.model, ' until ', new Date(limit.until).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})])) : '',
      h('div', {class: 'secret-row'}, value, reveal, button('Copy', event => QM.copyKey(key, event.currentTarget), 'primary')),
      key.service === 'unknown' && h('p', {class: 'notice'}, 'QuotaMesh could not tell which service this belongs to. Choose it below.'),
      key.state !== 'stored' && h('section', null, h('h3', null, 'Credit'), QM.creditBlock(key),
        key.credit?.source !== 'service' && h('form', {class: 'inline', onsubmit: event => { event.preventDefault(); if (amount.value !== '') { amount.blur(); save({credit_usd: Number(amount.value)}); } }},
          h('span', {class: 'prefix'}, '$'), amount, h('button', {class: 'button'}, key.credit?.source === 'entered' ? 'Update' : 'Set credit'),
          key.credit?.source === 'entered' && button('Clear', () => save({credit_usd: null}))),
      ),
      h('section', null, h('h3', null, places.length || key.elsewhere.length ? 'Used in' : 'Not used in any project'),
        h('ul', {class: 'places'}, places.map(place), key.elsewhere.map(item => h('li', null,
          h('strong', null, `${item.project} on ${item.device}`), h('span', null, item.file), h('code', null, item.name))), gone.map(place)),
        places.some(item => !item.connected && !item.commented && !item.code) && QM.siblings(key).length > 0 && h('div', {class: 'actions'}, button('Use another key there', () => QM.replaceKey(key)))),
      key.kind !== 'id' && accountOf(key, save, text),
      h('section', {class: 'stack'}, h('h3', null, 'Details'),
        text('Name', 'label', {maxlength: 100, required: true}),
        h('div', {class: 'field'}, h('span', null, 'Tags'), QM.tagPicker(key.tags, tags => save({tags}))),
        key.kind !== 'id' && h('div', {class: 'field'}, h('span', null, 'Who pays'), QM.ownerSelect(key.owner, owner => save({owner}))),
        QM.field('Service', services),
        key.kind !== 'id' && QM.field('Expires', expires, {value: 'Read from the key itself.', service: `Reported by ${key.service_name}.`}[key.expires_source]),
        text('Note', 'note', {rows: 2, maxlength: 500}, 'textarea')),
      h('div', {class: 'actions'},
        button('Share…', () => QM.shareKeys([key])),
        !places.length && button('Enter a new value', () => newValue(key)),
        key.kind !== 'id' && button(key.enabled ? 'Turn off' : 'Turn on', event => QM.act(event.currentTarget, () => QM.api(`/api/keys/${key.id}`, {enabled: !key.enabled}, 'PATCH'))),
        button('Remove', async event => {
          const sure = await QM.confirm(`Remove ${key.label}?`, places.length ? 'It is deleted from QuotaMesh only. Your project files keep it, and the next scan will leave it out.' : 'Its value is deleted from this computer and cannot be brought back.', 'Remove');
          if (sure) await QM.act(event.target, () => QM.api(`/api/keys/${key.id}`, undefined, 'DELETE'), 'Removed');
        }, 'danger')),
      h('p', {class: 'muted small'}, 'Added ', QM.time(key.created_at), key.last_used_at && [' · last used ', QM.time(key.last_used_at)]),
    );
    if (!open.dialog.contains(document.activeElement)) open.dialog.querySelector('.close').focus();
  }

  // Whose account the key belongs to: what the service says, the email and the password to sign in.
  function accountOf(key, save, text) {
    const isLogin = ['password', 'app'].includes(key.kind);
    const password = h('input', {type: 'password', autocomplete: 'new-password', placeholder: 'Password', 'aria-label': `Password of the ${key.service_name} account`});
    const said = key.account && [key.account.name, key.account.email].filter(Boolean).join(' · ');
    return h('section', {class: 'stack'}, h('h3', null, 'Account'),
      said && h('p', null, h('strong', null, said), h('span', {class: 'muted'}, `, says ${key.service_name}`)),
      text('Email', 'email', {maxlength: 200, type: 'email', placeholder: key.account?.email || 'name@example.com'}),
      (isLogin || key.username) && text('User name or ID', 'username', {maxlength: 200}),
      key.kind === 'password' && text('Website', 'site', {maxlength: 300, placeholder: 'example.com'}),
      key.site && h('p', null, h('a', {href: key.site, target: '_blank', rel: 'noreferrer'}, `Open ${key.site.replace(/^https?:\/\//, '')}`)),
      !isLogin && (key.login
        ? h('p', null, 'Password saved as ', h('button', {type: 'button', class: 'link', onclick: () => { open.id = key.login.id; open.revealed = null; drawKey(); }}, key.login.label), '.')
        : h('form', {class: 'inline', onsubmit: event => { event.preventDefault(); if (password.value) { password.blur(); save({password: password.value}); } }},
          password, h('button', {class: 'button'}, 'Save password'))),
      key.manage_url && h('p', null, h('a', {href: key.manage_url, target: '_blank', rel: 'noreferrer'}, `Open your ${key.service_name} account`)));
  }

  function newValue(key) {
    const value = h('input', {type: 'password', required: true, autocomplete: 'new-password'});
    const dialog = QM.dialog(`New value for ${key.label}`, h('form', {class: 'stack', onsubmit: async event => {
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
  QM.shareKeys = async (keys, control) => {
    const share = await QM.act(control, () => QM.api('/api/keys/share', {ids: keys.map(key => key.id)}));
    if (!share) return;
    const text = h('textarea', {rows: 4, readonly: true, spellcheck: 'false', 'aria-label': 'Encrypted text', 'data-done': 'true'});
    text.value = share.text;
    QM.dialog(`Share ${keys.length === 1 ? keys[0].label : QM.count(keys.length, 'key')}`, h('div', {class: 'stack'},
      h('p', null, 'Send this text in any way you like. It is encrypted, and useless without the code.'),
      text, h('div', {class: 'actions'}, QM.copyButton('Copy the text', share.text, 'primary')),
      h('p', null, 'Give the code in another way, for example by phone.'),
      h('div', {class: 'secret-row'}, h('code', {class: 'secret code'}, share.code), QM.copyButton('Copy the code', share.code)),
      h('p', {class: 'muted small'}, 'The other person opens QuotaMesh, chooses Add key, pastes the text and enters the code. This code is not shown again.')));
  };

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

  const STATE_TESTS = {
    attention: key => QM.BROKEN.includes(key.state) || QM.ending(key),
    ending: key => QM.ending(key),
    ...Object.fromEntries(Object.entries(QM.RISKS).map(([kind, risk]) => [kind, key => risk.test(key) && !key.tags.includes('Public')])),
  };

  function matches(key) {
    if (filter.state && !(STATE_TESTS[filter.state] ? key.kind !== 'id' && STATE_TESTS[filter.state](key) : key.state === filter.state)) return false;
    if (filter.owner && (key.owner || '-') !== filter.owner) return false;
    if (filter.kind && key.kind !== filter.kind) return false;
    if (filter.tag && !key.tags.includes(filter.tag)) return false;
    if (!filter.text) return true;
    const text = [key.label, key.service_name, key.kind_name, key.owner, key.username, key.email, key.site, key.account?.email, key.account?.name, key.note, key.hint, ...key.tags,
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

  function row(key) {
    const used = QM.usedIn(key);
    const places = used.length ? used : [...new Set(key.elsewhere.map(place => `${place.project} on ${place.device}`))];
    const who = key.kind === 'id' ? key.hint : key.username || QM.account(key) || key.hint;
    return h('li', {class: 'key-row' + (key.state === 'off' ? ' off' : '')},
      picked && h('input', {type: 'checkbox', checked: picked.has(key.id), 'aria-label': `Select ${key.label}`, onchange: event => { picked[event.target.checked ? 'add' : 'delete'](key.id); drawBar(); }}),
      h('button', {type: 'button', class: 'key-main', onclick: () => QM.openKey(key.id)},
        tile(key),
        h('span', {class: 'key-name'}, h('strong', null, key.label), h('span', {class: 'muted'}, who)),
        h('span', {class: 'cell'}, status(key)),
        QM.ending(key) ? h('span', {class: 'cell warn'}, QM.endText(key)) : h('span', {class: 'cell credit'}, QM.creditText(key.credit)),
        h('span', {class: 'cell muted'}, [key.owner, ...key.tags].filter(Boolean).join(' · ')),
        h('span', {class: 'cell muted used'}, places.length > 2 ? `${places[0]} + ${places.length - 1} more` : places.join(', '))),
      !picked && button('Copy', event => QM.copyKey(key, event.currentTarget), 'quiet', {'aria-label': `Copy ${key.label}`}));
  }

  const choice = (name, label, options) => h('select', {'aria-label': label, onchange: event => { event.target.dataset.done = 'true'; filter[name] = event.target.value; draw(); }},
    h('option', {value: ''}, label), options.map(([value, text]) => h('option', {value, selected: filter[name] === value}, text)));

  function drawControls() {
    if (QM.busy(controls)) return;
    const {keys, kinds, owners} = QM.state;
    const states = new Map(keys.map(key => [key.state, key.state_name]));
    const tags = [...new Set(keys.flatMap(key => key.tags))].sort();
    const special = [['attention', 'Needs attention'], ['ending', 'Expires soon'], ...QM.risks().map(risk => [risk.kind, risk.name])]
      .filter(([kind]) => kind === 'attention' || kind === filter.state || keys.some(key => key.kind !== 'id' && STATE_TESTS[kind](key)));
    QM.fill(controls,
      h('select', {'aria-label': 'Group', onchange: event => { event.target.dataset.done = 'true'; group = event.target.value; draw(); }},
        Object.entries(GROUPS).map(([value, {name}]) => h('option', {value, selected: value === group}, name))),
      choice('state', 'Any status', [...special, ...ORDER.filter(state => states.has(state)).map(state => [state, states.get(state)])]),
      choice('kind', 'Any type', Object.entries(kinds).filter(([kind]) => keys.some(key => key.kind === kind))),
      owners.length > 0 && choice('owner', 'Any owner', [...owners.map(name => [name, name]), ['-', 'No owner']]),
      tags.length > 0 && choice('tag', 'Any tag', tags.map(tag => [tag, tag])));
  }

  // IDs would drown the keys, so they are listed only where they help: by type, by project or on request.
  const visible = () => QM.state.keys.filter(key => matches(key)
    && (key.kind !== 'id' || ['kind', 'project'].includes(group) || filter.text || filter.kind || filter.tag));

  function draw() {
    const {keys, kinds} = QM.state;
    const shown = visible();
    const secrets = QM.secrets().length, ids = keys.length - secrets;
    const total = QM.count(secrets, 'key') + (ids ? ` and ${QM.count(ids, 'ID')}` : '');
    count.textContent = keys.every(matches) ? total : `${shown.length} of ${total}`;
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
    const {of, none} = GROUPS[group], groups = new Map();
    for (const key of shown) {
      const names = of(key).filter(Boolean);
      for (const name of names.length ? names : [LAST]) {
        if (!groups.has(name)) groups.set(name, []);
        groups.get(name).push(key);
      }
    }
    const order = Object.values(kinds);
    const sorted = [...groups].sort(([a], [b]) => (group === 'kind' ? order.indexOf(a) - order.indexOf(b) : a.localeCompare(b)));
    QM.fill(list, sorted.map(([name, rows]) => {
      rows.sort((a, b) => ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || a.service_name.localeCompare(b.service_name) || a.label.localeCompare(b.label));
      const heading = [name === LAST ? none : name, h('span', {class: 'muted'}, String(rows.length))];
      const content = h('ul', {class: 'rows'}, rows.map(row));
      return name === kinds.id && !filter.text && !filter.kind && !filter.tag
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
    const ids = [...picked], some = keys.length > 0;
    const change = (changes, message = 'Saved') => QM.act(null, () => QM.api('/api/keys/change', {ids, ...changes}), message);
    QM.fill(bar, h('strong', {role: 'status'}, some ? `${keys.length} selected` : 'Tick the keys you want'),
      h('div', {class: 'actions'},
        button('All shown', () => { for (const key of visible()) picked.add(key.id); draw(); }, 'quiet'),
        some && [
          button('Tags…', () => tagKeys(keys)),
          QM.ownerSelect(undefined, owner => change({owner}), 'Who pays for the selected keys'),
          button('Share…', event => QM.shareKeys(keys, event.currentTarget)),
          button('Copy as .env', event => QM.copyEnv(keys, event.currentTarget)),
          button('Remove', async event => {
            const control = event.currentTarget;
            const sure = await QM.confirm(`Remove ${QM.count(keys.length, 'entry', 'entries')}?`, 'They are deleted from QuotaMesh only. Your project files keep them, and the next scan will leave them out.', 'Remove');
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
      count = h('p', {class: 'muted', role: 'status'});
      controls = h('div', {class: 'filters'});
      list = h('div');
      bar = h('div', {class: 'bar', hidden: true});
      picked = null;
      root.append(h('div', {class: 'page-head'}, h('div', null, h('h1', null, 'Keys'), count), h('div', {class: 'actions'},
        button('Select', () => select(!picked)),
        button('Check all', event => QM.act(event.currentTarget, () => QM.api('/api/check', {}), result => `Checked ${QM.count(result.checked, 'key')}`)),
        button('Add key', QM.addKey, 'primary'))),
        h('div', {class: 'toolbar'}, search, controls), list, bar);
    },
    update() { drawControls(); draw(); },
  };
  QM.updateDrawer = drawKey;
}
