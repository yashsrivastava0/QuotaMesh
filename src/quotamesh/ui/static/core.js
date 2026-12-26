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

  QM.icon = qmIcon;
  QM.svg = qmSvg;
  QM.badge = (name, tone = 'info') => h('span', {class: 'icon-badge ' + tone, 'aria-hidden': 'true'}, qmIcon(name));
  QM.mac = /Mac|iPhone|iPad/.test(navigator.platform);
  QM.motion = () => !matchMedia('(prefers-reduced-motion: reduce)').matches;

  // A row of choices where one is pressed. Each option is [value, text, icon, accessible name].
  QM.segmented = (label, options, value, onchange) => h('div', {class: 'segmented', role: 'group', 'aria-label': label},
    options.map(([option, text, icon, name]) => h('button', {
      type: 'button', 'aria-pressed': String(option === value), 'aria-label': name, title: name,
      onclick: () => onchange(option),
    }, icon && qmIcon(icon), text)));

  QM.applyLook = () => {
    const {settings} = QM.state;
    const root = document.documentElement.dataset;
    root.theme = settings.theme || 'system';
    root.accent = settings.accent || 'blue';
    root.glass = settings.reduce_glass ? 'reduced' : 'on';
  };

  // Save a preference and show it at once; put it back if it could not be saved.
  QM.setting = async changes => {
    const before = Object.fromEntries(Object.keys(changes).map(name => [name, QM.state.settings[name]]));
    Object.assign(QM.state.settings, changes);
    QM.render();
    try {
      await QM.api('/api/settings', changes);
      await QM.refresh();
    } catch (error) {
      Object.assign(QM.state.settings, before);
      QM.render();
      QM.toast(error.message, true);
    }
  };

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
    area.replaceChildren(qmIcon(bad ? 'alert' : 'check'), ' ', h('span', null, text));
    area.classList.toggle('bad', bad);
    area.hidden = false;
    // On top of everything, and placed in the window: a dialog would put it on its own buttons.
    if (area.showPopover) {
      area.popover = 'manual';
      if (area.matches(':popover-open')) area.hidePopover();
      area.showPopover();
    }
    const hideLater = () => {
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => { area.hidden = true; }, bad ? 8000 : 3500);
    };
    // A message stays while someone is reading it under the pointer.
    area.onpointerenter = () => clearTimeout(toastTimer);
    area.onpointerleave = hideLater;
    area.onclick = () => { area.hidden = true; };
    hideLater();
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

  // --- Redrawing -------------------------------------------------------------------------------

  // True while someone is typing or choosing here; a redraw would take it from under them.
  QM.busy = area => {
    const active = document.activeElement;
    return area.contains(active) && active.matches('input:not([type=checkbox]),textarea,select') && !active.dataset.done;
  };
  const nameOf = element => element.dataset.focus || element.getAttribute('aria-label') || element.name || element.textContent;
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
    blocked: `${key.label} does not work from your location`, limited: `${key.label} is rate limited right now`,
  }[result.state] || 'The service did not give a clear answer. Nothing was changed.'));
  // A monogram in a steady colour per service; passwords, databases and app secrets get a glyph.
  const GLYPHS = {password: 'lock', app: 'key', database: 'database'};
  const tone = text => [...text].reduce((sum, letter) => (sum * 31 + letter.codePointAt(0)) >>> 0, 7) % 8;
  QM.tile = (key, big) => {
    const glyph = GLYPHS[key.kind] || (key.service === 'unknown' && 'key');
    const name = key.service_name || '?';
    const look = [glyph ? '' : `tone-${tone(name)}`, big ? 'big' : ''].join(' ');
    return h('span', {class: `tile ${look}`.trim(), 'aria-hidden': 'true'}, glyph ? qmIcon(glyph) : name[0].toUpperCase());
  };
  // The toolbar at the top of every page: the title, one line under it and the page's actions.
  QM.head = (title, subtitle, ...actions) => h('div', {class: 'page-head'},
    h('div', null, h('h1', null, title), subtitle instanceof Node ? subtitle : subtitle && h('p', null, subtitle)),
    QM.solid(actions).length > 0 && h('div', {class: 'actions'}, actions));
  // True where a list and its inspector fit side by side.
  QM.wide = () => matchMedia('(min-width: 981px)').matches;
  QM.current = key => key.places.filter(place => !place.gone);
  QM.usedIn = key => [...new Set(QM.current(key).map(place => place.project))];
  QM.key = id => QM.state.keys.find(key => key.id === id);

  const owners = () => [...new Set(['Company', 'Mine', ...QM.state.owners])];

  // "Someone else…" swaps the list for a text box, so a new name needs no separate screen.
  QM.ownerSelect = (value, onchange, label = 'Who pays') => {
    const select = h('select', {class: 'owner', 'aria-label': label},
      h('option', {value: '', selected: !value}, 'No owner'),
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
          select.value = value || '';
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

  let dialogs = 0;
  QM.dialog = (title, content, className = '') => {
    const id = `dialog-title-${++dialogs}`;
    const heading = h('h2', {id}, title);
    const dialog = h('dialog', {class: className, 'aria-labelledby': id},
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

  // The same quoting as `assignment` in envfile.py, for a line that goes into a .env file.
  const envLine = (name, value) => {
    if (!/[\s#]/.test(value) && !/^["']/.test(value)) return `${name}=${value}`;
    if (!value.includes("'")) return `${name}='${value}'`;
    return `${name}="${value.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
  };

  // `as` 'env' copies the whole NAME=value line instead of the value alone.
  QM.copyKey = (key, button, as) => QM.act(button, async () => {
    // The desktop app copies by itself, so the value never reaches this page.
    if (QM.state.desktop) { await QM.api(`/api/desktop/keys/${key.id}/copy`, as ? {as} : {}); return; }
    const {value} = await QM.api(`/api/keys/${key.id}/reveal`, {});
    await navigator.clipboard.writeText(as === 'env' ? envLine(key.env_name, value) : value);
  }, as === 'env' ? `Copied ${key.env_name} and its value` : `Copied ${key.label}`);

  // --- What needs a person ---------------------------------------------------------------------

  QM.attention = state => {
    const items = [];
    const used = key => QM.current(key).some(place => !place.commented);
    for (const folder of state.folders.filter(f => !f.exists || f.problem)) items.push({kind: 'folder', folder});
    // A connected project has already moved on to another key, so there is nothing to do.
    const covered = key => QM.current(key).every(place => place.connected || place.commented) && QM.siblings(key).length > 0;
    for (const key of state.keys.filter(k => k.enabled && used(k) && !covered(k))) {
      if (['rejected', 'no_credit', 'blocked'].includes(key.state)) items.push({kind: 'key', key});
    }
    const unknown = state.keys.filter(key => key.service === 'unknown');
    if (unknown.length) items.push({kind: 'unknown', keys: unknown});
    const unowned = state.projects.filter(project => !project.owner);
    if (unowned.length) items.push({kind: 'owner', projects: unowned});
    return items;
  };
}
