'use strict';
{
  const {h, button, status, tile} = QM;
  const filter = {text: '', state: '', owner: '', kind: ''};
  const ORDER = ['rejected', 'no_credit', 'blocked', 'limited', 'working', 'unchecked', 'off'];
  let list, count, controls;

  // --- Add ---------------------------------------------------------------------------------------

  QM.addKey = () => {
    let owner = null;
    const paste = h('textarea', {rows: 7, required: true, spellcheck: 'false', autocomplete: 'off',
      placeholder: 'sk-ant-…\nor  TAVILY_API_KEY=tvly-…\nor a whole .env file'});
    const file = h('input', {type: 'file', class: 'visually-hidden', id: 'env-file', onchange: async () => {
      if (file.files[0]) paste.value = await file.files[0].text();
    }});
    const pasteForm = h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      const result = await QM.act(event.submitter, () => QM.api('/api/keys', {text: paste.value, owner}),
        saved => saved.added.length ? `Added ${QM.count(saved.added.length, 'key')}` : 'Already saved');
      if (!result) return;
      dialog.close();
      if (result.added.length === 1) QM.openKey(result.added[0]);
    }},
    QM.field('Paste a key, a line or a whole .env file', paste, 'QuotaMesh works out which service each key belongs to.'),
    h('div', {class: 'actions'}, h('label', {class: 'button', for: 'env-file'}, 'Choose a file…'), file),
    h('div', {class: 'field'}, h('span', null, 'Who pays'), QM.ownerSelect(null, value => { owner = value; })),
    h('div', {class: 'actions end'}, h('button', {class: 'button primary'}, 'Save')));

    let passwordOwner = null;
    const input = (name, props) => h('input', {name, type: 'text', autocomplete: 'off', ...props});
    const passwordForm = h('form', {class: 'stack', hidden: true, onsubmit: async event => {
      event.preventDefault();
      const values = Object.fromEntries(new FormData(event.target));
      const result = await QM.act(event.submitter, () => QM.api('/api/secrets', {...values, owner: passwordOwner}), 'Saved');
      if (result) dialog.close();
    }},
    QM.field('Name', input('name', {required: true, maxlength: 100, placeholder: 'Hosting login'})),
    QM.field('User name', input('username', {maxlength: 200})),
    QM.field('Password or secret', input('value', {type: 'password', required: true, autocomplete: 'new-password'})),
    QM.field('Note', h('textarea', {name: 'note', rows: 2, maxlength: 500})),
    h('div', {class: 'field'}, h('span', null, 'Who pays'), QM.ownerSelect(null, value => { passwordOwner = value; })),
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

  // What each state means and what a person can do about it.
  const EXPLAIN = {
    working: ['This key answered the last time it was tried.', 'Nothing to do.'],
    no_credit: ['The account behind this key has run out of credit or needs billing attention.', 'Add credit at the service. QuotaMesh notices by itself and marks it working again.'],
    limited: ['The service is asking this key to slow down for a while.', 'Wait. It comes back by itself, and connected projects use another key meanwhile.'],
    rejected: ['The service no longer accepts this key. It was probably deleted or replaced.', 'Make a new key at the service, add it here, then remove this one.'],
    blocked: ['The service does not accept this key from where you are.', 'Use a different key, or check which countries the service supports.'],
    unchecked: ['This key has not been tried yet, so QuotaMesh cannot say if it works.', 'Press Check now, or leave it: QuotaMesh checks keys while it is open.'],
    off: ['You turned this key off. Connected projects do not use it.', 'Turn it on when you want it back.'],
    stored: ['This is kept safely. There is nothing to test.', 'Copy it when you need it.'],
  };

  function explain(key) {
    const words = EXPLAIN[key.state];
    if (!words) return '';
    const unchecked = key.state === 'unchecked' && !key.checkable;
    return h('div', {class: 'explain'},
      h('strong', null, 'What this means'), h('p', null, unchecked ? 'QuotaMesh has no way to test keys of this service.' : words[0]),
      h('strong', null, 'What to do'), h('p', null, unchecked ? 'Nothing. Use it as usual.' : words[1]));
  }

  const old = key => key.state !== 'stored' && Date.now() - new Date(key.created_at) > 90 * 86400 * 1000;

  const pin = key => h('button', {type: 'button', class: 'pin', 'aria-pressed': String(Boolean(key.pinned)), 'aria-label': `Pin ${key.label}`,
    title: key.pinned ? 'Unpin' : 'Pin to the top',
    onclick: event => QM.act(event.currentTarget, () => QM.api(`/api/keys/${key.id}`, {pinned: !key.pinned}, 'PATCH'), key.pinned ? 'Unpinned' : 'Pinned to the top')}, QM.icon('pin'));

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
      item.connected && h('em', {class: 'good'}, 'connected, so QuotaMesh chooses the key'),
      item.gone && h('em', null, 'no longer there'),
      !item.gone && item.browser && h('em', {class: 'warn'}, 'sent to every visitor’s browser'));

    const amount = h('input', {type: 'number', min: 0, step: '0.01', inputmode: 'decimal', placeholder: '20.00', 'aria-label': 'Credit in dollars'});
    const services = h('select', {name: 'service', onchange: () => { services.dataset.done = 'true'; save({service: services.value}); }},
      QM.state.services.filter(item => item.id !== 'private_key').map(item => h('option', {value: item.id, selected: item.id === key.service}, item.name)));

    QM.fill(open.body,
      h('div', {class: 'key-head'}, tile(key), h('div', null, h('span', {class: 'muted'}, key.service_name), status(key)), pin(key),
        key.checkable && h('div', {class: 'check'}, h('span', {class: 'muted small'}, key.checked_at ? ['Checked ', QM.time(key.checked_at)] : 'Not checked yet'), button('Check now', event => QM.check(key, event.currentTarget)))),
      key.reason && h('p', {class: 'notice bad'}, key.reason),
      key.limited.length ? h('p', {class: 'notice'}, 'Rate limited: ', key.limited.map((limit, index) => [index ? ', ' : '', limit.model === '*' ? 'all models' : limit.model, ' until ', new Date(limit.until).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})])) : '',
      h('div', {class: 'secret-row'}, value, reveal, button('Copy', event => QM.copyKey(key, event.currentTarget), 'primary')),
      key.env_name && h('div', {class: 'actions'}, button(`Copy as ${key.env_name}=value`, event => QM.copyKey(key, event.currentTarget, 'env'), 'quiet')),
      explain(key),
      old(key) && h('p', {class: 'muted small'}, 'QuotaMesh has had this key for over 90 days. If you have not changed it in a while, consider making a new one.'),
      key.service === 'unknown' && h('p', {class: 'notice'}, 'QuotaMesh could not tell which service this belongs to. Choose it below.'),
      key.state !== 'stored' && h('section', null, h('h3', null, 'Credit'), QM.creditBlock(key),
        key.credit?.source !== 'service' && h('form', {class: 'inline', onsubmit: event => { event.preventDefault(); if (amount.value !== '') { amount.blur(); save({credit_usd: Number(amount.value)}); } }},
          h('span', {class: 'prefix'}, '$'), amount, h('button', {class: 'button'}, key.credit?.source === 'entered' ? 'Update' : 'Set credit'),
          key.credit?.source === 'entered' && button('Clear', () => save({credit_usd: null}))),
        key.manage_url && h('p', null, h('a', {href: key.manage_url, target: '_blank', rel: 'noreferrer'}, `Open your ${key.service_name} account`))),
      h('section', null, h('h3', null, places.length ? 'Used in' : 'Not used in any project'),
        h('ul', {class: 'places'}, places.map(place), gone.map(place)),
        places.some(item => !item.connected && !item.commented) && QM.siblings(key).length > 0 && h('div', {class: 'actions'}, button('Use another key there', () => QM.replaceKey(key)))),
      h('section', {class: 'stack'}, h('h3', null, 'Details'),
        text('Name', 'label', {maxlength: 100, required: true}),
        h('div', {class: 'field'}, h('span', null, 'Who pays'), QM.ownerSelect(key.owner, owner => save({owner}))),
        QM.field('Service', services),
        text('User name or ID', 'username', {maxlength: 200}),
        text('Note', 'note', {rows: 2, maxlength: 500}, 'textarea')),
      h('div', {class: 'actions'},
        button(key.enabled ? 'Turn off' : 'Turn on', event => QM.act(event.currentTarget, () => QM.api(`/api/keys/${key.id}`, {enabled: !key.enabled}, 'PATCH'))),
        button('Remove', async event => {
          const sure = await QM.confirm(`Remove ${key.label}?`, places.length ? 'It is deleted from QuotaMesh only. Your project files keep it, and the next scan will leave it out.' : 'Its value is deleted from this computer and cannot be brought back.', 'Remove');
          if (sure) await QM.act(event.target, () => QM.api(`/api/keys/${key.id}`, undefined, 'DELETE'), 'Removed');
        }, 'danger')),
      h('p', {class: 'muted small'}, 'Added ', QM.time(key.created_at), key.last_used_at && [' · last used ', QM.time(key.last_used_at)]),
    );
    if (!open.dialog.contains(document.activeElement)) open.dialog.querySelector('.close').focus();
  }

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

  function matches(key) {
    if (filter.state === 'attention' ? !['rejected', 'no_credit', 'blocked'].includes(key.state) : filter.state && key.state !== filter.state) return false;
    if (filter.owner && (key.owner || '-') !== filter.owner) return false;
    if (filter.kind && key.kind !== filter.kind) return false;
    if (!filter.text) return true;
    const text = [key.label, key.service_name, key.kind_name, key.owner, key.username, key.note, key.hint,
      ...key.places.flatMap(place => [place.project, place.file, place.name])].join(' ').toLowerCase();
    return filter.text.toLowerCase().split(/\s+/).every(word => text.includes(word));
  }

  // The order of keys inside each group.
  const rank = key => (ORDER.includes(key.state) ? ORDER.indexOf(key.state) : ORDER.length);
  const byName = (a, b) => a.label.localeCompare(b.label);
  const SORTS = {
    status: (a, b) => rank(a) - rank(b) || a.service_name.localeCompare(b.service_name) || byName(a, b),
    name: byName,
    newest: (a, b) => (b.created_at || '').localeCompare(a.created_at || '') || byName(a, b),
    used: (a, b) => (b.last_used_at || '').localeCompare(a.last_used_at || '') || byName(a, b),
  };
  const sorting = () => (SORTS[QM.state.settings.keys_sort] ? QM.state.settings.keys_sort : 'status');
  const view = () => (QM.state.settings.keys_view === 'grid' ? 'grid' : 'list');

  function row(key) {
    const used = QM.usedIn(key);
    return h('li', {class: 'key-row' + (key.state === 'off' ? ' off' : '')},
      h('button', {type: 'button', class: 'key-main', onclick: () => QM.openKey(key.id)},
        tile(key),
        h('span', {class: 'key-name'}, h('strong', null, key.label), h('span', {class: 'muted'}, key.username || key.hint)),
        h('span', {class: 'cell'}, status(key)),
        h('span', {class: 'cell credit'}, QM.creditText(key.credit)),
        h('span', {class: 'cell muted'}, key.owner || ''),
        h('span', {class: 'cell muted used'}, used.length > 2 ? `${used[0]} + ${used.length - 1} more` : used.join(', '))),
      pin(key),
      button('Copy', event => QM.copyKey(key, event.currentTarget), 'quiet', {'aria-label': `Copy ${key.label}`}));
  }

  const choice = (name, label, options) => h('select', {'aria-label': label, onchange: event => { event.target.dataset.done = 'true'; filter[name] = event.target.value; drawControls(); draw(); }},
    h('option', {value: ''}, label), options.map(([value, text]) => h('option', {value, selected: filter[name] === value}, text)));

  function drawControls() {
    if (QM.busy(controls)) return;
    const {keys, kinds, owners} = QM.state;
    const states = new Map(keys.map(key => [key.state, key.state_name]));
    const sort = h('select', {'aria-label': 'Sort by', onchange: event => { event.target.dataset.done = 'true'; QM.setting({keys_sort: event.target.value}); }},
      [['status', 'Sort: status'], ['name', 'Sort: name'], ['newest', 'Sort: newest'], ['used', 'Sort: last used']]
        .map(([value, text]) => h('option', {value, selected: sorting() === value}, text)));
    QM.fill(controls,
      QM.segmented('Show', [['', 'All'], ['working', 'Working'], ['attention', 'Needs attention']], filter.state, state => { filter.state = state; drawControls(); draw(); }),
      choice('state', 'Any status', [['attention', 'Needs attention'], ...ORDER.filter(state => states.has(state)).map(state => [state, states.get(state)])]),
      choice('owner', 'Any owner', [...owners.map(name => [name, name]), ['-', 'No owner']]),
      choice('kind', 'Any type', Object.entries(kinds).filter(([kind]) => keys.some(key => key.kind === kind))),
      sort,
      QM.segmented('Layout', [['list', '', 'list', 'List view'], ['grid', '', 'grid', 'Grid view']], view(), value => QM.setting({keys_view: value})));
  }

  function draw() {
    const {keys, kinds} = QM.state;
    const shown = keys.filter(matches);
    count.textContent = shown.length === keys.length ? QM.count(keys.length, 'key') : `${shown.length} of ${QM.count(keys.length, 'key')}`;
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
    // Pinned keys come first and appear only there.
    const section = (name, group) => group.length > 0 && h('section', {class: 'group'},
      h('h2', null, name, h('span', {class: 'muted'}, String(group.length))),
      h('ul', {class: view() === 'grid' ? 'rows key-grid' : 'rows'}, group.sort(SORTS[sorting()]).map(row)));
    const rest = shown.filter(key => !key.pinned);
    QM.fill(list, section('Pinned', shown.filter(key => key.pinned)),
      Object.entries(kinds).map(([kind, name]) => section(name, rest.filter(key => key.kind === kind))));
  }

  // Open the list with exactly these filters, from any page.
  QM.showKeys = filters => {
    Object.assign(filter, {text: '', state: '', owner: '', kind: ''}, filters);
    QM.go('/keys');
  };

  QM.views['/keys'] = {
    title: 'Keys',
    mount(root) {
      const search = h('input', {type: 'search', value: filter.text, placeholder: 'Search by service, project, owner…', 'aria-label': 'Search keys', id: 'search',
        oninput: () => { filter.text = search.value; draw(); }});
      count = h('p', {class: 'muted', role: 'status'});
      controls = h('div', {class: 'filters filter-row'});
      list = h('div');
      root.append(h('div', {class: 'page-head'}, h('div', null, h('h1', null, 'Keys'), count), h('div', {class: 'actions'},
        button('Check all', event => QM.act(event.currentTarget, () => QM.api('/api/check', {}), result => `Checked ${QM.count(result.checked, 'key')}`)),
        button('Add key', QM.addKey, 'primary'))),
        h('div', {class: 'toolbar'}, search, controls), list);
    },
    update() { drawControls(); draw(); },
  };
  QM.updateDrawer = drawKey;
}
