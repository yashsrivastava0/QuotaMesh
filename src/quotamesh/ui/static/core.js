'use strict';
// Shared state, DOM helpers and small widgets. Text always goes through text nodes, never markup.
const QM = {state: JSON.parse(document.getElementById('state').textContent), views: {}};

QM.h = (tag, props, ...children) => {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith('on')) element.addEventListener(name.slice(2), value);
    else if (name === 'class') element.className = value;
    else if (['value', 'checked', 'disabled', 'selected', 'open', 'hidden'].includes(name)) element[name] = value;
    else element.setAttribute(name, value === true ? '' : value);
  }
  element.append(...QM.solid(children));
  return element;
};
// Drop the empty results of conditions such as `ready && button(…)`.
QM.solid = children => children.flat(Infinity).filter(child => child !== null && child !== undefined && child !== false && child !== '');
{
  const {h} = QM;

  // --- Server --------------------------------------------------------------------------------

  QM.request = async (path, body, method) => {
    let response;
    try {
      response = await fetch(path, {
        method: method || (body === undefined ? 'GET' : 'POST'),
        headers: body === undefined ? {} : {'Content-Type': 'application/json'},
        body: body === undefined ? undefined : JSON.stringify(body),
        cache: 'no-store',
      });
    } catch {
      throw new Error('QuotaMesh is not running. Start it with `quotamesh start`.');
    }
    if (response.ok) return response;
    if (response.status === 401) location.reload();
    const problem = await response.json().catch(() => ({}));
    throw new Error(problem.error?.message || 'That did not work. Please try again.');
  };
  QM.api = async (path, body, method) => (await QM.request(path, body, method)).json();

  let loading = null;
  // Bursts of changes share one reload; a change during a reload causes exactly one more.
  QM.refresh = () => {
    if (loading) {
      loading.again = true;
      return loading.done;
    }
    const job = {again: false};
    loading = job;
    job.done = (async () => {
      try {
        do {
          job.again = false;
          QM.state = await QM.api('/api/state');
        } while (job.again);
      } finally {
        loading = null;
      }
      QM.render();
    })();
    return job.done;
  };

  // Run a change from a button: one at a time, with the error shown where people look for it.
  QM.act = async (button, work, message) => {
    if (button) {
      button.disabled = true;
      button.setAttribute('aria-busy', 'true');
    }
    try {
      const result = await work();
      if (message) QM.toast(typeof message === 'function' ? message(result) : message);
      await QM.refresh();
      return result;
    } catch (error) {
      QM.toast(error.message, true);
      return undefined;
    } finally {
      if (button) {
        button.disabled = false;
        button.removeAttribute('aria-busy');
      }
    }
  };

  let toastTimer;
  QM.toast = (text, bad = false) => {
    const area = document.getElementById('toast');
    // An open dialog covers the page, so the message has to be inside it to be seen.
    const dialogs = document.querySelectorAll('dialog[open]');
    (dialogs[dialogs.length - 1] || document.body).append(area);
    area.textContent = text;
    area.classList.toggle('bad', bad);
    area.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { area.hidden = true; }, bad ? 8000 : 3500);
  };

  // --- Words and numbers -----------------------------------------------------------------------

  const UNITS = [[86400, 'day'], [3600, 'hour'], [60, 'minute']];
  QM.ago = value => {
    if (!value) return 'never';
    const seconds = (Date.now() - new Date(value)) / 1000;
    const [size, unit] = UNITS.find(([length]) => Math.abs(seconds) >= length) || [];
    if (!size) return seconds < 0 ? 'in a moment' : 'just now';
    return new Intl.RelativeTimeFormat('en', {numeric: 'auto'}).format(-Math.round(seconds / size), unit);
  };
  QM.time = value => h('time', {datetime: value, title: value ? new Date(value).toLocaleString() : ''}, QM.ago(value));
  QM.count = (number, word, plural = word + 's') => `${number.toLocaleString('en')} ${number === 1 ? word : plural}`;
  QM.dollars = value => '$' + value.toLocaleString('en', {
    minimumFractionDigits: 2, maximumFractionDigits: value && Math.abs(value) < 0.1 ? 4 : 2,
  });
  QM.creditText = credit => {
    if (!credit || credit.remaining === null || credit.remaining === undefined) return '';
    if (credit.unit === 'usd') return QM.dollars(credit.remaining) + ' left';
    if (/^[A-Z]{3}$/.test(credit.unit)) return `${credit.remaining.toLocaleString('en')} ${credit.unit} left`;
    return `${Math.round(credit.remaining).toLocaleString('en')} ${credit.unit} left`;
  };

  const DAY = 86400000, SOON = 14 * DAY;
  QM.date = value => new Date(value).toLocaleDateString('en', {day: 'numeric', month: 'short', year: 'numeric'});
  // How long a key still works, when that is known. Only the last two weeks are worth a warning.
  QM.ending = key => Boolean(key.expires_at) && key.state !== 'expired' && key.enabled && new Date(key.expires_at) - Date.now() < SOON;
  QM.endText = key => {
    const left = Math.ceil((new Date(key.expires_at) - Date.now()) / DAY);
    if (left <= 0) return `Expired on ${QM.date(key.expires_at)}`;
    return left === 1 ? 'Expires today' : `Expires in ${left} days`;
  };

  // A random secret without letters that look alike.
  QM.random = (length = 40) => {
    const letters = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789';
    const most = 256 - (256 % letters.length);
    let text = '';
    while (text.length < length) {
      for (const byte of crypto.getRandomValues(new Uint8Array(length))) if (byte < most && text.length < length) text += letters[byte % letters.length];
    }
    return text;
  };

  // --- Redrawing -------------------------------------------------------------------------------

  // True while someone is typing or choosing here; a redraw would take it from under them.
  QM.busy = area => {
    const active = document.activeElement;
    return area.contains(active) && active.matches('input:not([type=checkbox]),textarea,select') && !active.dataset.done;
  };
  const nameOf = element => element.getAttribute('aria-label') || element.name || element.textContent;
  // Replace the content and put keyboard focus back on the control with the same name.
  QM.fill = (area, ...children) => {
    const before = area.contains(document.activeElement) ? document.activeElement : null;
    area.replaceChildren(...QM.solid(children));
    if (before) [...area.querySelectorAll(before.tagName)].find(element => nameOf(element) === nameOf(before))?.focus({preventScroll: true});
  };

  // --- Widgets ---------------------------------------------------------------------------------

  QM.button = (label, onclick, kind = '', props = {}) => h('button', {type: 'button', class: ('button ' + kind).trim(), onclick, ...props}, label);
  // Passwords and similar have nothing to test, so they show no status at all.
  QM.status = key => {
    if (QM.state.checking.includes(key.id)) return h('span', {class: 'status checking'}, 'Checking…');
    return key.state !== 'stored' && h('span', {class: 'status ' + key.state, title: key.reason || undefined}, key.state_name);
  };
  QM.check = (key, control) => QM.act(control, () => QM.api(`/api/keys/${key.id}/check`, {}), result => ({
    working: `${key.label} works`, no_credit: `${key.label} has no credit`, rejected: `${key.label} was rejected`,
    blocked: `${key.label} is blocked`, limited: `${key.label} is rate limited right now`,
  }[result.state] || 'The service did not give a clear answer. Nothing was changed.'));
  QM.tile = key => h('span', {class: 'tile ' + key.kind, 'aria-hidden': 'true'}, (key.service_name || '?')[0].toUpperCase());
  QM.current = key => key.places.filter(place => !place.gone);
  QM.usedIn = key => [...new Set(QM.current(key).map(place => place.project))];
  QM.key = id => QM.state.keys.find(key => key.id === id);
  // Project IDs, team IDs and public keys are saved too, but nobody counts them as keys.
  QM.secrets = () => QM.state.keys.filter(key => key.kind !== 'id');
  QM.account = key => {
    const login = key.login && QM.key(key.login.id);
    return key.email || key.account?.email || [key.username, login?.username].find(name => name?.includes('@')) || key.account?.name || '';
  };

  const owners = () => [...new Set(['Company', 'Mine', ...QM.state.owners])];

  // "Someone else…" swaps the list for a text box, so a new name needs no separate screen.
  QM.ownerSelect = (value, onchange, label = 'Who pays') => {
    const select = h('select', {class: 'owner', 'aria-label': label},
      value === undefined && h('option', {value: '\u0001', selected: true, disabled: true}, 'Who pays…'),
      h('option', {value: '', selected: value !== undefined && !value}, 'No owner'),
      owners().map(name => h('option', {value: name, selected: name === value}, name)),
      h('option', {value: '\u0000'}, 'Someone else…'));
    const box = h('span', {class: 'owner-box'}, select);
    select.addEventListener('change', () => {
      if (select.value !== '\u0000') {
        select.dataset.done = 'true';
        onchange(select.value || null);
        return;
      }
      const input = h('input', {type: 'text', maxlength: 40, 'aria-label': label, placeholder: 'Name'});
      let done = false;
      const finish = save => {
        if (done) return;
        done = true;
        const name = input.value.trim();
        if (save && name) {
          input.dataset.done = 'true';
          onchange(name);
        }
        else {
          select.value = value === undefined ? '\u0001' : value || '';
          box.replaceChildren(select);
        }
      };
      input.addEventListener('keydown', event => {
        if (event.key === 'Enter') { event.preventDefault(); finish(true); }
        if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); finish(false); }
      });
      input.addEventListener('blur', () => finish(true));
      box.replaceChildren(input);
      input.focus();
    });
    return box;
  };

  // Tags as buttons to press, with a box for one's own words.
  const TAGS = ['Office', 'Personal', 'Client', 'Public', 'Production', 'Test'];
  QM.tagPicker = (chosen, onchange) => {
    const on = new Map(chosen.map(tag => [tag.toLowerCase(), tag]));
    const known = new Map([...TAGS, ...QM.state.keys.flatMap(key => key.tags), ...chosen].map(tag => [tag.toLowerCase(), tag]));
    const box = h('div', {class: 'chips', role: 'group', 'aria-label': 'Tags'});
    const change = (tag, add) => {
      if (add) on.set(tag.toLowerCase(), tag); else on.delete(tag.toLowerCase());
      known.set(tag.toLowerCase(), tag);
      draw();
      onchange([...on.values()]);
    };
    const input = h('input', {type: 'text', maxlength: 30, placeholder: 'Other…', 'aria-label': 'Another tag'});
    const add = () => {
      const tag = input.value.trim();
      input.value = '';
      input.dataset.done = 'true';
      if (tag) change(known.get(tag.toLowerCase()) || tag, true);
    };
    input.addEventListener('focus', () => delete input.dataset.done);
    input.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); add(); } });
    input.addEventListener('blur', add);
    const draw = () => QM.fill(box, [...known].map(([name, tag]) => h('button', {
      type: 'button', class: 'chip', 'aria-pressed': String(on.has(name)), onclick: () => change(tag, !on.has(name)),
    }, tag)), input);
    draw();
    return box;
  };

  QM.dialog = (title, content, className = '') => {
    const heading = h('h2', {id: 'dialog-title'}, title);
    const dialog = h('dialog', {class: className, 'aria-labelledby': 'dialog-title'},
      h('div', {class: 'dialog-head'}, heading,
        h('button', {type: 'button', class: 'close', 'aria-label': 'Close', onclick: () => dialog.close()}, '×')),
      content);
    dialog.addEventListener('close', () => {
      if (dialog.contains(document.getElementById('toast'))) document.body.append(document.getElementById('toast'));
      dialog.remove();
    });
    // A click on the backdrop lands on the dialog element itself.
    let pressed = null;
    dialog.addEventListener('pointerdown', event => { pressed = event.target; });
    dialog.addEventListener('click', event => { if (event.target === dialog && pressed === dialog) dialog.close(); });
    document.body.append(dialog);
    dialog.showModal();
    return dialog;
  };

  QM.confirm = (title, text, label, danger = true) => new Promise(resolve => {
    let answer = false;
    const dialog = QM.dialog(title, h('div', {class: 'stack'}, h('p', null, text), h('div', {class: 'actions end'},
      QM.button('Cancel', () => dialog.close()),
      QM.button(label, () => { answer = true; dialog.close(); }, danger ? 'danger' : 'primary'))), 'small');
    dialog.addEventListener('close', () => resolve(answer));
  });

  QM.field = (label, control, help) => h('label', {class: 'field'}, h('span', null, label), control, help && h('small', null, help));

  QM.copyKey = (key, button) => QM.act(button, async () => {
    // The desktop app copies by itself, so the value never reaches this page.
    if (QM.state.desktop) { await QM.api(`/api/desktop/keys/${key.id}/copy`, {}); return; }
    const {value} = await QM.api(`/api/keys/${key.id}/reveal`, {});
    await navigator.clipboard.writeText(value);
  }, `Copied ${key.label}`);

  // Text this page shows already, such as a share. Web views cannot copy, so the app does it.
  QM.copyText = async text => {
    if (QM.state.desktop) await QM.api('/api/desktop/copy', {text});
    else await navigator.clipboard.writeText(text);
  };
  QM.copyButton = (label, text, kind = '') => QM.button(label, async event => {
    const control = event.currentTarget;
    try { await QM.copyText(text); } catch { QM.toast('Copying did not work. Select the text instead.', true); return; }
    control.textContent = 'Copied';
    setTimeout(() => { control.textContent = label; }, 1500);
  }, kind);

  QM.copyEnv = (keys, button) => QM.act(button, async () => {
    const ids = keys.map(key => key.id);
    if (QM.state.desktop) { await QM.api('/api/desktop/env', {ids}); return; }
    const {text} = await QM.api('/api/keys/env', {ids});
    await navigator.clipboard.writeText(text);
  }, `Copied ${QM.count(keys.length, 'line')} for a .env file`);

  // --- What needs a person ---------------------------------------------------------------------

  QM.BROKEN = ['rejected', 'expired', 'no_credit', 'blocked'];

  QM.attention = state => {
    const items = [];
    const used = key => QM.current(key).some(place => !place.commented);
    for (const folder of state.folders.filter(f => !f.exists || f.problem)) items.push({kind: 'folder', folder});
    // A connected project has already moved on to another key, so there is nothing to do.
    const covered = key => QM.current(key).every(place => place.connected || place.commented) && QM.siblings(key).length > 0;
    for (const key of state.keys.filter(k => k.enabled && used(k) && !covered(k))) {
      if (QM.BROKEN.includes(key.state)) items.push({kind: 'key', key});
    }
    const ending = state.keys.filter(key => QM.ending(key) && used(key));
    if (ending.length) items.push({kind: 'ending', keys: ending});
    if (state.sync.problem) items.push({kind: 'sync'});
    const unknown = state.keys.filter(key => key.service === 'unknown');
    if (unknown.length) items.push({kind: 'unknown', keys: unknown});
    const unowned = state.projects.filter(project => !project.owner);
    if (unowned.length) items.push({kind: 'owner', projects: unowned});
    return items;
  };

  // Habits that make a leak likely. Nothing is broken, so these never show as a number in the menu.
  QM.RISKS = {
    code: {name: 'Written in code', test: key => QM.current(key).some(place => place.code && !place.browser)},
    git: {name: 'In a file that Git shares', test: key => QM.current(key).some(place => place.tracked && !place.browser)},
    browser: {name: 'Sent to browsers', test: key => QM.current(key).some(place => place.browser)},
    reused: {name: 'Password used twice', test: key => key.reused > 0},
  };
  QM.risks = () => Object.entries(QM.RISKS)
    .map(([kind, {name, test}]) => ({kind, name, keys: QM.secrets().filter(key => key.enabled && !key.tags.includes('Public') && test(key))}))
    .filter(risk => risk.keys.length);
}
