'use strict';
// Keys: a list with an inspector beside it, or a grid of cards. The same inspector opens in a
// drawer on narrow windows, in grid view and from other pages.
{
  const {h, button, status, tile} = QM;
  const NO_FILTER = {text: '', state: '', owner: '', kind: '', pinned: false};
  const filter = {...NO_FILTER};
  const ORDER = ['rejected', 'no_credit', 'blocked', 'limited', 'working', 'unchecked', 'off'];
  // Parts of the mounted page.
  let body, list, detail, count, search, tools, layouts, layout;
  let selected = null; // id of the key shown beside the list
  let pane = null; // the inspector beside the list
  let drawer = null; // the inspector in a drawer

  // --- Add ---------------------------------------------------------------------------------------

  const sheetRow = (label, control) => h('div', {class: 'group'}, h('div', {class: 'row'}, h('span', {class: 'row-label'}, label), control));
  const sheetFoot = () => h('div', {class: 'sheet-foot'},
    h('span', {class: 'muted small'}, 'Saved encrypted on this computer.'), h('button', {class: 'button primary'}, 'Save'));

  QM.addKey = () => {
    let owner = null;
    const paste = h('textarea', {rows: 6, required: true, spellcheck: 'false', autocomplete: 'off', class: 'paste',
      placeholder: 'sk-ant-…\nor  TAVILY_API_KEY=tvly-…\nor a whole .env file'});
    const read = async chosen => { if (chosen) paste.value = await chosen.text(); };
    paste.addEventListener('dragover', event => event.preventDefault());
    paste.addEventListener('drop', event => {
      if (!event.dataTransfer.files.length) return;
      event.preventDefault();
      read(event.dataTransfer.files[0]);
    });
    const file = h('input', {type: 'file', class: 'visually-hidden', id: 'env-file', onchange: () => read(file.files[0])});
    const pasteForm = h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      const result = await QM.act(event.submitter, () => QM.api('/api/keys', {text: paste.value, owner}),
        saved => saved.added.length ? `Added ${QM.count(saved.added.length, 'key')}` : 'Already saved');
      if (!result) return;
      dialog.close();
      if (result.added.length === 1) QM.openKey(result.added[0]);
    }},
    QM.field('Paste a key, a line or a whole .env file', paste, 'QuotaMesh works out which service each key belongs to.'),
    h('div', {class: 'actions'}, h('label', {class: 'button', for: 'env-file'}, 'Choose a file…'), file, h('span', {class: 'muted small'}, 'or drop one on the box')),
    sheetRow('Who pays', QM.ownerSelect(null, value => { owner = value; })),
    sheetFoot());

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
    sheetRow('Who pays', QM.ownerSelect(null, value => { passwordOwner = value; })),
    sheetFoot());

    const tab = (label, form, other) => h('button', {type: 'button', class: 'tab', 'aria-pressed': String(!form.hidden), onclick: event => {
      form.hidden = false;
      other.hidden = true;
      for (const item of event.target.parentNode.children) item.setAttribute('aria-pressed', String(item === event.target));
      form.querySelector('textarea,input').focus();
    }}, label);
    const dialog = QM.dialog('Add', h('div', {class: 'add-sheet'},
      h('div', {class: 'tabs'}, tab('API key or .env', pasteForm, passwordForm), tab('Password or other secret', passwordForm, pasteForm)),
      pasteForm, passwordForm));
    paste.focus();
  };

  // --- One key -------------------------------------------------------------------------------------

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
    let words = EXPLAIN[key.state];
    if (!words) return '';
    if (key.state === 'unchecked' && !key.checkable) words = ['QuotaMesh has no way to test keys of this service.', 'Nothing to do. Use it as usual.'];
    return h('div', {class: 'callout'},
      h('p', null, words[0]),
      h('p', {class: 'muted'}, words[1]),
      key.reason && h('p', {class: 'small reason'}, key.reason),
      key.limited.length > 0 && h('p', {class: 'small reason'}, 'Rate limited: ', key.limited.map((limit, index) => [index ? ', ' : '', limit.model === '*' ? 'all models' : limit.model, ' until ', new Date(limit.until).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})])),
      key.checkable && h('p', {class: 'small checked'}, key.checked_at ? ['Checked ', QM.time(key.checked_at)] : 'Not checked yet'));
  }

  const old = key => key.state !== 'stored' && Date.now() - new Date(key.created_at) > 90 * 86400 * 1000;

  // In the list the pin is named after its key; the inspector's names only the key in view.
  const pin = (key, name = `Pin ${key.label}`) => h('button', {type: 'button', class: 'pin', 'aria-pressed': String(Boolean(key.pinned)), 'aria-label': name,
    title: key.pinned ? 'Unpin' : 'Pin to the top',
    onclick: event => QM.act(event.currentTarget, () => QM.api(`/api/keys/${key.id}`, {pinned: !key.pinned}, 'PATCH'), key.pinned ? 'Unpinned' : 'Pinned to the top')}, QM.icon('pin'));

  const section = (title, ...rows) => h('section', null, h('h3', {class: 'group-label'}, title), h('div', {class: 'group'}, rows));
  const line = (label, ...control) => h('div', {class: 'row'}, h('span', {class: 'row-label'}, label), control);

  // Draw one inspector. A field someone is typing in is left alone.
  function paint(look) {
    const key = QM.key(look.id);
    if (!key) {
      look.dialog?.close();
      return;
    }
    if (QM.busy(look.box)) return;
    const save = changes => QM.act(null, () => QM.api(`/api/keys/${key.id}`, changes, 'PATCH'), 'Saved');
    const field = (name, aria, props = {}, tag = 'input') => {
      const control = h(tag, {name, 'aria-label': aria, type: tag === 'input' ? 'text' : undefined, value: key[name] || '', autocomplete: 'off', ...props,
        onchange: () => { control.dataset.done = 'true'; save({[name]: control.value}); }});
      return control;
    };
    const secretWord = key.kind === 'password' ? 'Password' : 'Value';

    const value = h('code', {class: 'secret'}, look.revealed || key.hint);
    const reveal = button(look.revealed ? 'Hide' : 'Reveal', async () => {
      if (look.revealed) look.revealed = null;
      else {
        try { look.revealed = (await QM.api(`/api/keys/${key.id}/reveal`, {})).value; } catch (error) { QM.toast(error.message, true); }
      }
      paint(look);
    }, 'quiet');

    const places = QM.current(key);
    const gone = key.places.filter(place => place.gone);
    const place = item => h('li', {class: 'place' + (item.gone ? ' gone' : '')},
      h('strong', null, item.project),
      h('code', null, item.name),
      h('span', {class: 'where'}, `${item.file}${item.gone || item.connected ? '' : ':' + item.line}`),
      item.commented && h('em', null, 'commented out'),
      item.connected && h('em', {class: 'good'}, 'connected, so QuotaMesh chooses the key'),
      item.gone && h('em', null, 'no longer there'),
      !item.gone && item.browser && h('em', {class: 'warn'}, 'sent to every visitor’s browser'));
    const swap = places.some(item => !item.connected && !item.commented) && QM.siblings(key).length > 0;

    const amount = h('input', {type: 'number', min: 0, step: '0.01', inputmode: 'decimal', placeholder: '20.00', 'aria-label': 'Credit in dollars'});
    const services = h('select', {name: 'service', 'aria-label': 'Service', onchange: () => { services.dataset.done = 'true'; save({service: services.value}); }},
      QM.state.services.filter(item => item.id !== 'private_key').map(item => h('option', {value: item.id, selected: item.id === key.service}, item.name)));

    QM.fill(look.box,
      h('header', {class: 'insp-head'}, tile(key, true),
        h('div', {class: 'insp-title'}, h('h2', null, key.label), h('p', null, h('span', null, key.service_name), status(key))),
        pin(key, 'Pin this key')),
      h('div', {class: 'insp-actions'},
        button('Copy', event => QM.copyKey(key, event.currentTarget), 'primary'),
        key.env_name && button(`Copy as ${key.env_name}=value`, event => QM.copyKey(key, event.currentTarget, 'env'), 'copy-env'),
        key.checkable && button('Check now', event => QM.check(key, event.currentTarget))),
      explain(key),
      key.service === 'unknown' && h('p', {class: 'notice'}, 'QuotaMesh could not tell which service this belongs to. Choose it below.'),
      h('div', {class: 'group'},
        h('div', {class: 'row value'}, h('span', {class: 'row-label'}, secretWord), value, reveal),
        line('Who pays', QM.ownerSelect(key.owner, owner => save({owner}))),
        line('Service', services)),
      section(places.length ? 'Used in' : 'Projects',
        places.length + gone.length ? h('ul', {class: 'rows'}, places.map(place), gone.map(place))
          : h('div', {class: 'row'}, h('span', {class: 'muted'}, 'Not used in any project')),
        swap && h('div', {class: 'row'}, button('Use another key there', () => QM.replaceKey(key), 'quiet'))),
      key.state !== 'stored' && section('Credit',
        h('div', {class: 'credit-block'}, QM.creditBlock(key),
          key.credit?.source !== 'service' && h('form', {class: 'inline', onsubmit: event => { event.preventDefault(); if (amount.value !== '') { amount.blur(); save({credit_usd: Number(amount.value)}); } }},
            h('span', {class: 'prefix'}, '$'), amount, h('button', {class: 'button'}, key.credit?.source === 'entered' ? 'Update' : 'Set credit'),
            key.credit?.source === 'entered' && button('Clear', () => save({credit_usd: null}), 'quiet')),
          key.manage_url && h('a', {href: key.manage_url, target: '_blank', rel: 'noreferrer'}, `Open your ${key.service_name} account`))),
      section('Details',
        line('Name', field('label', 'Key name', {maxlength: 100, required: true})),
        line('Username or ID', field('username', 'Username or ID', {maxlength: 200, placeholder: 'None'})),
        line('Note', field('note', 'Note', {rows: 2, maxlength: 500, placeholder: 'None'}, 'textarea'))),
      h('footer', {class: 'insp-foot'},
        h('p', {class: 'muted small'}, 'Added ', QM.time(key.created_at), key.last_used_at && [' · last used ', QM.time(key.last_used_at)]),
        old(key) && h('p', {class: 'muted small'}, 'QuotaMesh has had this key for over 90 days. If you have not changed it in a while, consider making a new one.'),
        h('div', {class: 'actions'},
          button('Share', () => QM.shareFile([key.id])),
          button(key.enabled ? 'Turn off' : 'Turn on', event => QM.act(event.currentTarget, () => QM.api(`/api/keys/${key.id}`, {enabled: !key.enabled}, 'PATCH'))),
          button('Remove', async event => {
            const sure = await QM.confirm(`Remove ${key.label}?`, places.length ? 'It is deleted from QuotaMesh only. Your project files keep it, and the next scan will leave it out.' : 'Its value is deleted from this computer and cannot be brought back.', 'Remove');
            if (sure) await QM.act(event.target, () => QM.api(`/api/keys/${key.id}`, undefined, 'DELETE'), 'Removed');
          }, 'danger'))),
    );
  }

  const inspector = id => ({id, box: h('div', {class: 'inspector'}), revealed: null});

  function openDrawer(id) {
    drawer?.dialog.close();
    const look = inspector(id);
    look.dialog = QM.dialog('Key details', look.box, 'drawer');
    look.dialog.addEventListener('close', () => {
      if (drawer === look) drawer = null;
      if (document.activeElement === document.body) document.querySelector(`[data-focus="row-${id}"]`)?.focus({preventScroll: true});
    });
    drawer = look;
    paint(look);
    look.dialog.querySelector('.close').focus();
  }

  // True where the key can be shown beside the list instead of over the page.
  const beside = () => location.pathname === '/keys' && view() === 'list' && QM.wide() && Boolean(detail?.isConnected);

  QM.openKey = id => {
    if (!beside()) {
      openDrawer(id);
      return;
    }
    select(id);
    list.querySelector('.key-row.selected')?.scrollIntoView({block: 'nearest'});
  };

  QM.creditBlock = key => {
    const credit = key.credit;
    if (!credit) return h('p', {class: 'muted'}, 'Not known. Enter an amount to count it down as connected projects use this key.');
    const parts = [h('strong', {class: 'credit-left'}, QM.creditText(credit))];
    if (credit.limit) parts.push(h('progress', {max: credit.limit, value: credit.remaining, 'aria-label': 'Credit left'}));
    parts.push(h('p', {class: 'muted small'}, credit.source === 'service'
      ? ['Reported by ', key.service_name, ' ', QM.time(credit.at)]
      : ['Counted down from ', QM.dollars(credit.limit), ', entered ', QM.time(credit.at),
        credit.uncounted ? `. ${QM.count(credit.uncounted, 'request')} had no known price.` : '.']));
    return h('div', {class: 'credit-facts'}, parts);
  };

  // --- All keys ------------------------------------------------------------------------------------

  function matches(key) {
    if (filter.state === 'attention' ? !['rejected', 'no_credit', 'blocked'].includes(key.state) : filter.state && key.state !== filter.state) return false;
    if (filter.owner && (key.owner || '-') !== filter.owner) return false;
    if (filter.kind && key.kind !== filter.kind) return false;
    if (filter.pinned && !key.pinned) return false;
    if (!filter.text) return true;
    const text = [key.label, key.service_name, key.kind_name, key.owner, key.username, key.note, key.hint,
      ...key.places.flatMap(place => [place.project, place.file, place.name])].join(' ').toLowerCase();
    return filter.text.toLowerCase().split(/\s+/).every(word => text.includes(word));
  }
  const filtered = () => Object.keys(NO_FILTER).some(name => filter[name]);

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

  // Pinned keys come first and appear only there.
  function groups() {
    const shown = QM.state.keys.filter(matches);
    const rest = shown.filter(key => !key.pinned);
    return [['Pinned', shown.filter(key => key.pinned)],
      ...Object.entries(QM.state.kinds).map(([kind, name]) => [name, rest.filter(key => key.kind === kind)])]
      .filter(([, group]) => group.length)
      .map(([name, group]) => [name, group.sort(SORTS[sorting()])]);
  }

  function select(id) {
    selected = id;
    for (const item of list.querySelectorAll('.key-row')) {
      const on = item.dataset.id === String(id);
      item.classList.toggle('selected', on);
      if (on) item.firstElementChild.setAttribute('aria-current', 'true');
      else item.firstElementChild.removeAttribute('aria-current');
    }
    drawPane();
  }

  function dot(key) {
    if (key.state === 'stored') return '';
    const checking = QM.state.checking.includes(key.id);
    const words = checking ? 'Checking…' : key.state_name;
    return h('span', {class: `dot ${checking ? 'checking' : key.state}`, title: words}, h('span', {class: 'visually-hidden'}, words));
  }

  function row(key) {
    const grid = layout === 'grid';
    const on = !grid && QM.wide() && key.id === selected;
    const used = QM.usedIn(key);
    return h('li', {class: ['key-row', key.state === 'off' && 'off', on && 'selected'].filter(Boolean).join(' '), 'data-id': key.id},
      h('button', {type: 'button', class: 'key-main', 'data-focus': `row-${key.id}`, 'aria-current': on ? 'true' : undefined, onclick: () => QM.openKey(key.id)},
        tile(key),
        h('span', {class: 'key-name'}, h('strong', null, key.label), h('span', {class: 'sub'}, key.username || key.hint)),
        grid ? h('span', {class: 'card-facts'},
          h('span', null, status(key) || h('span', {class: 'muted'}, key.kind_name), h('span', null, QM.creditText(key.credit))),
          h('span', {class: 'muted'}, h('span', null, key.owner || 'No owner'),
            h('span', null, used.length > 1 ? `${used.length} projects` : used[0] || 'Not used')))
          : dot(key)),
      h('span', {class: 'row-actions'}, pin(key),
        h('button', {type: 'button', class: 'icon-button', 'aria-label': `Copy ${key.label}`, title: 'Copy',
          onclick: event => QM.copyKey(key, event.currentTarget)}, QM.icon('copy'))));
  }

  // A filter was changed by hand: show the first match if the key in view no longer matches.
  function refilter() {
    if (!QM.state.keys.filter(matches).some(key => key.id === selected)) selected = null;
    draw();
  }

  const choice = (name, label, options) => h('select', {'aria-label': label, onchange: event => { event.target.dataset.done = 'true'; filter[name] = event.target.value; refilter(); }},
    h('option', {value: ''}, label), options.map(([value, text]) => h('option', {value, selected: filter[name] === value}, text)));

  const clear = () => {
    Object.assign(filter, NO_FILTER);
    search.value = '';
    refilter();
  };

  function drawTools(found) {
    if (QM.busy(tools)) return;
    const {keys, kinds, owners} = QM.state;
    const states = new Map(keys.map(key => [key.state, key.state_name]));
    const sort = h('select', {'aria-label': 'Sort by', class: 'sort', onchange: event => { event.target.dataset.done = 'true'; QM.setting({keys_sort: event.target.value}); }},
      [['status', 'Sort: status'], ['name', 'Sort: name'], ['newest', 'Sort: newest'], ['used', 'Sort: last used']]
        .map(([value, text]) => h('option', {value, selected: sorting() === value}, text)));
    QM.fill(tools,
      h('div', {class: 'keys-filters'},
        choice('state', 'Any status', [['attention', 'Needs attention'], ...ORDER.filter(state => states.has(state)).map(state => [state, states.get(state)])]),
        choice('owner', 'Any owner', [...owners.map(name => [name, name]), ['-', 'No owner']]),
        choice('kind', 'Any type', Object.entries(kinds).filter(([kind]) => keys.some(key => key.kind === kind)))),
      h('div', {class: 'keys-order'},
        sort,
        filter.pinned && h('span', {class: 'pill'}, 'Pinned only'),
        filtered() && found && button('Clear filters', clear, 'quiet')));
  }

  function drawPane() {
    if (layout !== 'list' || !QM.wide()) {
      pane = null;
      detail?.replaceChildren();
      return;
    }
    if (!QM.key(selected)) {
      pane = null;
      detail.replaceChildren(h('div', {class: 'empty'}, h('p', null, 'Select a key to see it here.')));
      return;
    }
    if (pane && pane.id === selected && pane.box.isConnected) {
      paint(pane);
      return;
    }
    pane = inspector(selected);
    paint(pane);
    // Only a newly chosen key moves; a redraw of the same one never does.
    pane.box.classList.add('enter');
    detail.replaceChildren(pane.box);
    detail.scrollTop = 0;
  }

  // Arrow keys move through the list, as in Mail.
  function arrows(event) {
    if (!['ArrowDown', 'ArrowUp'].includes(event.key) || !beside() || !event.target.matches('.key-main')) return;
    event.preventDefault();
    const rows = [...list.querySelectorAll('.key-row')];
    const at = rows.indexOf(event.target.closest('.key-row'));
    const next = rows[at + (event.key === 'ArrowDown' ? 1 : -1)];
    if (!next) return;
    select(QM.state.keys.find(key => String(key.id) === next.dataset.id).id);
    next.firstElementChild.focus();
  }

  // The frame differs between the two layouts; the search field and filters move with it.
  function build() {
    layout = view();
    pane = null;
    list = h('div', {class: 'list-body', onkeydown: arrows});
    const bar = h('div', {class: 'list-tools'}, search, tools);
    let next;
    if (layout === 'grid') {
      detail = null;
      next = h('div', {class: 'page-body keys-grid'}, bar, list);
    } else {
      detail = h('div', {class: 'split-detail'});
      next = h('div', {class: 'split keys-split'}, h('div', {class: 'split-list'}, bar, list), detail);
    }
    body.replaceWith(next);
    body = next;
  }

  function draw() {
    const {keys} = QM.state;
    if (view() !== layout) build();
    QM.fill(layouts, QM.segmented('Layout', [['list', '', 'list', 'List view'], ['grid', '', 'grid', 'Grid view']], view(), value => QM.setting({keys_view: value})));
    const found = groups();
    const shown = found.reduce((total, [, group]) => total + group.length, 0);
    count.textContent = shown === keys.length ? QM.count(keys.length, 'key') : `${shown} of ${QM.count(keys.length, 'key')}`;
    drawTools(shown > 0);
    body.classList.toggle('none', !keys.length);
    if (layout === 'list' && QM.wide() && !QM.key(selected)) selected = found[0]?.[1][0].id ?? null;
    if (!keys.length) {
      list.replaceChildren(h('div', {class: 'empty'}, h('h2', null, 'No keys yet'),
        h('p', null, 'Add your project folders and QuotaMesh finds the keys in them, or paste one.'),
        h('div', {class: 'actions center'}, h('a', {class: 'button', href: '/'}, 'Choose folders'), button('Paste a key', QM.addKey))));
    } else if (!shown) {
      list.replaceChildren(h('div', {class: 'empty'}, h('h2', null, 'Nothing matches'), h('p', null, 'Try another word or filter.'), button('Clear filters', clear)));
    } else {
      QM.fill(list, found.map(([name, group]) => h('section', null,
        h('h2', {class: 'list-label'}, name, h('span', null, String(group.length))),
        h('ul', {class: layout === 'grid' ? 'key-grid' : 'key-list'}, group.map(row)))));
    }
    if (layout === 'list') drawPane();
  }

  // Open the list with exactly these filters, from any page.
  QM.showKeys = filters => {
    Object.assign(filter, NO_FILTER, filters);
    selected = null;
    QM.go('/keys');
  };

  QM.views['/keys'] = {
    title: 'Keys',
    mount(root) {
      search = h('input', {type: 'search', value: filter.text, placeholder: 'Search by service, project, owner…', 'aria-label': 'Search keys', id: 'search',
        oninput: () => { filter.text = search.value; refilter(); }});
      count = h('p', {role: 'status'});
      tools = h('div', {class: 'keys-tools'});
      layouts = h('div');
      body = h('div');
      layout = null;
      pane = null;
      root.append(QM.head('Keys', count,
        button('Check all', event => QM.act(event.currentTarget, () => QM.api('/api/check', {}), result => `Checked ${QM.count(result.checked, 'key')}`)),
        button('Add key', QM.addKey, 'primary'), layouts), body);
    },
    update: draw,
  };

  QM.updateDrawer = () => { if (drawer) paint(drawer); };

  // Widening or narrowing the window changes where a key is shown.
  matchMedia('(min-width: 981px)').addEventListener('change', event => {
    if (location.pathname !== '/keys' || !list?.isConnected) return;
    if (event.matches && drawer && view() === 'list') {
      selected = drawer.id;
      drawer.dialog.close();
    }
    draw();
  });
}
