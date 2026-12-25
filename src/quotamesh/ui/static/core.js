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
  // What a field starts with, so that text typed since then can be told apart.
  if ('defaultValue' in element && props?.value) element.defaultValue = props.value;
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

  // Something to show first. The control rests meanwhile, so a double click does not ask twice.
  QM.load = async (path, control, body) => {
    const back = control && QM.rest(control);
    try { return await QM.api(path, body); } catch (error) { QM.toast(error.message, true); return null; } finally { back?.(); }
  };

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

  // Switch a control off, and later on again with the keyboard focus it had.
  QM.rest = control => {
    const back = document.activeElement === control && QM.spot(control);
    control.disabled = true;
    control.setAttribute('aria-busy', 'true');
    return () => {
      control.disabled = false;
      control.removeAttribute('aria-busy');
      // A press on a resting control moves the focus to the page around it.
      if (back && [document.body, document.getElementById('main')].includes(document.activeElement)) back();
    };
  };

  // Run a change from a button: one at a time, with the error shown where people look for it.
  QM.act = async (button, work, message) => {
    const back = button && QM.rest(button);
    try {
      const result = await work();
      if (message) QM.toast(typeof message === 'function' ? message(result) : message);
      await QM.refresh();
      return result;
    } catch (error) {
      QM.toast(error.message, true);
      return undefined;
    } finally {
      back?.();
    }
  };

  const toast = document.getElementById('toast');
  let toastTimer;
  // A message, with one thing to do about it when `action` is {label, run}.
  QM.toast = (text, bad = false, action = null) => {
    // An open dialog covers the page and the selection bar its end, so the message goes into them.
    const dialogs = document.querySelectorAll('dialog[open]');
    (dialogs[dialogs.length - 1] || document.querySelector('.bar:not([hidden])') || document.body).append(toast);
    toast.replaceChildren(text, ...QM.solid([action && QM.button(action.label, () => {
      toast.hidden = true;
      document.getElementById('main').focus({preventScroll: true});
      action.run();
    }, 'small')]));
    toast.classList.toggle('bad', bad);
    toast.hidden = false;
    clearTimeout(toastTimer);
    const hide = () => {
      if (action && toast.matches(':hover, :focus-within')) toastTimer = setTimeout(hide, 2000);
      else toast.hidden = true;
    };
    toastTimer = setTimeout(hide, action ? 12000 : bad ? 8000 : 3500);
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

  const DAY = 86400000, SOON = 14; // only the last two weeks are worth a warning
  QM.date = value => new Date(value).toLocaleDateString('en', {day: 'numeric', month: 'short', year: 'numeric'});
  // The last day a key works. A plain date is saved as the midnight (UTC) that ends it, and is the
  // same day everywhere; any other moment falls on the day it has here.
  QM.lastDay = ends => {
    const last = new Date(new Date(ends) - 1);
    return (last.getTime() + 1) % DAY ? new Date(last.getFullYear(), last.getMonth(), last.getDate())
      : new Date(last.getUTCFullYear(), last.getUTCMonth(), last.getUTCDate());
  };
  const daysLeft = key => Math.round((QM.lastDay(key.expires_at) - new Date().setHours(0, 0, 0, 0)) / DAY);
  QM.byEnd = (a, b) => new Date(a.expires_at) - new Date(b.expires_at);
  QM.ending = key => Boolean(key.expires_at) && key.state !== 'expired' && key.enabled && daysLeft(key) < SOON;
  QM.endText = key => {
    if (key.state === 'expired' || new Date(key.expires_at) <= Date.now()) return `Expired on ${QM.date(QM.lastDay(key.expires_at))}`;
    const left = daysLeft(key);
    return left < 1 ? 'Expires today' : left === 1 ? 'Expires tomorrow' : `Expires in ${left} days`;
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
  const nameOf = element => element.dataset.id || element.getAttribute('aria-label') || element.name || element.textContent;
  const twins = (element, area) => [...area.querySelectorAll(element.tagName)].filter(other => nameOf(other) === nameOf(element));
  // Remember where the keyboard focus is. The result puts it back after a redraw: on the same
  // control, else into the same card, the row of the same list that moved up, or the page.
  const headOf = item => item?.closest('section,.group')?.querySelector('h2')?.firstChild.textContent;
  QM.spot = (element, area = element.closest('dialog') || document.getElementById('main')) => {
    const nth = twins(element, area).indexOf(element);
    const card = element.closest('[data-id]')?.dataset.id;
    const item = element.closest('.rows > li'), head = headOf(item);
    const rows = () => [...area.querySelectorAll('.rows > li')].filter(other => headOf(other) === head);
    const row = rows().indexOf(item);
    return () => {
      if (area.open === false) return; // a closed dialog gives the focus back by itself
      const same = twins(element, area), left = row >= 0 && (rows()[row] || rows().pop());
      const target = same[nth] || same[0]
        || (card && [...area.querySelectorAll('[data-id]')].find(item => item.dataset.id === card)?.querySelector('button,select'))
        || (left && ([...left.querySelectorAll('button')].find(other => other.textContent === element.textContent) || left.querySelector(element.tagName) || left.querySelector('button,select')));
      for (const element of QM.solid([target, document.getElementById('main')])) {
        element.focus({preventScroll: true});
        if (document.activeElement === element) return;
      }
    };
  };
  const typed = element => element.value !== element.defaultValue && !element.dataset.done;
  const TEXTS = 'input:not([type=checkbox],[type=file]),textarea';
  // Replace the content. Keyboard focus and text that was typed but not saved stay.
  QM.fill = (area, ...children) => {
    const back = area.contains(document.activeElement) && QM.spot(document.activeElement, area);
    const drafts = [...area.querySelectorAll(TEXTS)].filter(typed);
    area.replaceChildren(...QM.solid(children));
    for (const draft of drafts) {
      const field = twins(draft, area)[0];
      if (field) field.value = draft.value;
    }
    if (back) back();
  };

  // --- Widgets ---------------------------------------------------------------------------------

  QM.button = (label, onclick, kind = '', props = {}) => h('button', {type: 'button', class: ('button ' + kind).trim(), onclick, ...props}, label);
  // Passwords and similar have nothing to test, so they show no status at all.
  QM.status = key => {
    if (QM.state.checking.includes(key.id)) return h('span', {class: 'status checking'}, 'Checking…');
    if (key.replaced_at && key.state === 'working') return h('span', {class: 'status no_credit'}, 'Replaced, still works');
    return key.state !== 'stored' && h('span', {class: 'status ' + key.state, title: key.reason || undefined}, key.state_name);
  };
  // A page of the service itself. It opens beside QuotaMesh.
  QM.external = (label, href, kind = '') => h('a', {class: kind, href, target: '_blank', rel: 'noreferrer'}, label,
    h('span', {'aria-hidden': 'true'}, '\u00a0↗'), h('span', {class: 'visually-hidden'}, ' (opens in a new window)'));
  QM.check = (key, control) => QM.act(control, () => QM.api(`/api/keys/${key.id}/check`, {}), result => {
    const name = QM.name(key);
    return {
      working: `${name} works`, no_credit: `${name} has no credit`, rejected: `${name} was rejected`,
      blocked: `${name} is blocked`, limited: `${name} is rate limited right now`,
    }[result.state] || 'The service did not give a clear answer. Nothing was changed.';
  });
  QM.tile = key => h('span', {class: 'tile ' + key.kind, 'aria-hidden': 'true'}, (key.service_name || '?')[0].toUpperCase());
  QM.current = key => key.places.filter(place => !place.gone);
  QM.usedIn = key => [...new Set(QM.current(key).map(place => place.project))];
  // A deleted project without keys is listed only for the copies of its files.
  QM.projects = () => QM.state.projects.filter(project => project.exists || project.connected_at || project.keys.length);
  QM.key = id => QM.state.keys.find(key => key.id === id);
  QM.names = keys => keys.slice(0, 4).map(key => QM.name(key)).join(', ') + (keys.length > 4 ? ` and ${keys.length - 4} more` : '');
  // Project IDs, team IDs and public keys are saved too, but nobody counts them as keys.
  QM.secrets = () => QM.state.keys.filter(key => key.kind !== 'id');
  QM.account = key => {
    const login = key.login && QM.key(key.login.id);
    return key.email || key.account?.email || [key.username, login?.username].find(name => name?.includes('@')) || key.account?.name || '';
  };

  // --- Key names -------------------------------------------------------------------------------

  // A saved name such as "Claude (2)" only says that there is another one. On screen a key is named
  // by what tells it apart: service, project, who pays, live or test. The saved name stays as it is.

  // The name without what was added to keep saved names different, or null when a person chose it.
  const madeUp = key => {
    const name = key.label.replace(/ \(old\)$/, '').replace(/ \(\d+\)$/, '');
    const variables = [key.variable, ...key.places.map(place => place.name), ...(key.elsewhere || []).map(place => place.name)];
    return name === key.service_name || name.startsWith(`${key.service_name} · `) || variables.includes(name) ? name : null;
  };
  // Where a key is used, or else where it was.
  const projectsOf = key => {
    const here = QM.current(key), used = here.filter(place => !place.commented);
    const places = [used, here, key.elsewhere, key.places].find(list => list?.length) || [];
    return [...new Set(places.map(place => place.project))].sort((a, b) => a.localeCompare(b, 'en'));
  };
  // Live or test, as the key itself says, or else the name of its .env file.
  const FILES = {production: ['production', 'prod', 'live'], test: ['test', 'testing', 'ci', 'e2e']};
  const modeOf = key => {
    if (key.tags.includes('Test')) return 'test';
    if (key.tags.includes('Live') || key.tags.includes('Production')) return 'production';
    const said = new Set(QM.current(key).filter(place => place.env && !place.commented).flatMap(place => {
      const pieces = place.file.split('/').pop().toLowerCase().split(/[._-]/);
      return Object.keys(FILES).filter(mode => FILES[mode].some(word => pieces.includes(word)));
    }));
    return said.size === 1 ? [...said][0] : '';
  };
  // Added one after the other while two keys still have the same name.
  const TIES = {
    account: key => QM.account(key),
    variable: key => QM.current(key)[0]?.name || key.elsewhere?.[0]?.name || key.variable,
    file: key => QM.current(key)[0]?.file,
    ending: key => key.hint?.includes('…') && `…${key.hint.split('…').pop()}`,
    number: key => /\(\d+\)/.exec(key.label)?.[0] || `#${key.id}`,
  };

  // The parts of the names of these keys, by id. Inside the card of a project, that project and its
  // owner go without saying, and so does the variable that the row shows anyway.
  function compose(keys, project) {
    const rows = keys.map(key => {
      const parts = [];
      const add = (text, role) => {
        if (text && !parts.some(part => part.text.toLowerCase() === text.toLowerCase())) parts.push({text, role});
      };
      const base = madeUp(key);
      if (base === null) add(key.label);
      else {
        add(base);
        const [first, ...others] = projectsOf(key);
        const here = project && QM.current(key).some(place => place.project_id === project.id);
        if (first && !here) add(others.length ? `${first} +${others.length}` : first);
        if (!project || key.owner !== project.owner) add(key.owner, 'owner');
        add(modeOf(key));
        if (key.replaced_at || key.label.endsWith(' (old)')) add('old', 'old');
      }
      return {key, parts, add};
    });
    const alike = of => {
      const groups = new Map();
      for (const row of rows) {
        const name = of(row.parts).map(part => part.text).join(' · ').toLowerCase();
        if (!groups.has(name)) groups.set(name, []);
        groups.get(name).push(row);
      }
      return [...groups.values()].filter(group => group.length > 1);
    };
    for (const [kind, tie] of Object.entries(TIES)) {
      if (project && kind === 'variable') continue;
      for (const group of alike(parts => parts)) {
        const values = group.map(row => tie(row.key) || '');
        if (new Set(values).size > 1) group.forEach((row, index) => row.add(values[index]));
      }
    }
    // A phone has little room, so it leaves out who pays where the name is clear without.
    const needed = new Set(alike(parts => parts.filter(part => part.role !== 'owner')).flat());
    return new Map(rows.map(row => [row.key.id, row.parts.map(part => ({...part, extra: part.role === 'owner' && !needed.has(row)}))]));
  }

  let named = {};
  QM.nameParts = key => {
    if (named.state !== QM.state) named = {state: QM.state, parts: compose(QM.state.keys)};
    return named.parts.get(key.id) || [{text: key.label}];
  };
  // The names inside the card of one project, of its own keys and of `others`.
  QM.namesIn = (project, others = []) => {
    const ids = [...project.keys.map(entry => entry.id), ...(project.ids || []), ...others.map(key => key.id)];
    return compose([...new Set(ids)].map(QM.key).filter(Boolean), project);
  };
  // `old: false` for a sentence that says itself that the key is an old one.
  QM.name = (key, {parts = QM.nameParts(key), old = true} = {}) => parts.filter(part => old || part.role !== 'old').map(part => part.text).join(' · ');
  // A sentence about a key, with the name in it marked as in the lists, so a phone can shorten it.
  QM.marked = (text, key) => {
    if (!key) return text;
    const parts = QM.nameParts(key);
    for (const shown of [parts, parts.filter(part => part.role !== 'old')]) {
      const name = QM.name(key, {parts: shown}), at = text.indexOf(name);
      if (at >= 0) return [text.slice(0, at), QM.nameNodes(shown), text.slice(at + name.length)];
    }
    return text;
  };
  // The name on screen, with what a phone leaves out marked.
  QM.nameNodes = parts => parts.map((part, index) => {
    const text = (index ? ' · ' : '') + part.text;
    return part.extra ? h('span', {class: 'name-more'}, text) : text;
  });

  // A closed list changes at every press of an arrow key. Such a choice counts once Enter is
  // pressed or the list is left; a choice from the open list counts at once.
  QM.onChoice = (select, commit) => {
    let before = select.value, pressed = false, waiting = false;
    select.addEventListener('focus', () => { before = select.value; });
    const press = () => { pressed = true; setTimeout(() => { pressed = false; }); };
    const finish = left => { waiting = false; commit(left); before = select.value; };
    select.addEventListener('keydown', event => {
      if (waiting && event.key === 'Enter') { event.preventDefault(); finish(false); return; }
      if (waiting && event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); select.value = before; waiting = false; return; }
      press();
    });
    select.addEventListener('keypress', press);
    select.addEventListener('change', () => { if (pressed) waiting = select.value !== before; else finish(false); });
    select.addEventListener('blur', () => { if (waiting) finish(true); });
  };

  // A typed date changes at every digit of the year. It counts once Enter is pressed or the field is
  // left; a date picked from the calendar counts at once.
  QM.dateInput = (name, moment, commit) => {
    let typing = false, waiting = false;
    const input = h('input', {type: 'date', name, max: '9999-12-31', value: moment ? QM.lastDay(moment).toLocaleDateString('sv') : ''});
    const finish = () => { if (waiting) { waiting = false; commit(input); } };
    input.addEventListener('pointerdown', () => { typing = false; });
    input.addEventListener('keydown', event => {
      typing = true;
      if (event.key === 'Enter') finish();
    });
    input.addEventListener('change', () => { waiting = true; if (!typing) finish(); });
    input.addEventListener('blur', finish);
    return input;
  };

  const owners = () => [...new Set(['Company', 'Mine', ...QM.state.owners])];
  QM.COUNTED = 'Limits are counted for Claude, OpenAI and Gemini only, and are close estimates while calls are running.';

  // "Someone else…" swaps the list for a text box, so a new name needs no separate screen.
  QM.ownerSelect = (value, onchange, label = 'Who pays') => {
    const select = h('select', {class: 'owner', 'aria-label': label},
      value === undefined && h('option', {value: '\u0001', selected: true, disabled: true}, 'Who pays…'),
      h('option', {value: '', selected: value !== undefined && !value}, value === null ? 'Choose…' : 'No owner'),
      // A folder rule can name somebody who has no key yet.
      [...new Set([...owners(), value].filter(Boolean))].map(name => h('option', {value: name, selected: name === value}, name)),
      h('option', {value: '\u0000'}, 'Someone else…'));
    const box = h('span', {class: 'owner-box'}, select);
    const reset = () => { select.value = value === undefined ? '\u0001' : value || ''; };
    QM.onChoice(select, left => {
      if (select.value !== '\u0000') {
        select.dataset.done = 'true';
        onchange(select.value || null);
        return;
      }
      if (left) { reset(); return; }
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
          reset();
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

  let titles = 0;
  QM.dialog = (title, content, className = '') => {
    const id = `dialog-title-${++titles}`, opened = performance.now();
    const main = document.getElementById('main');
    const back = QM.spot(document.activeElement === document.body ? main : document.activeElement);
    const dialog = h('dialog', {class: className, 'aria-labelledby': id},
      h('div', {class: 'dialog-head'}, h('h2', {id}, title),
        h('button', {type: 'button', class: 'close', 'aria-label': 'Close', onclick: () => dialog.close()}, '×')),
      content);
    dialog.addEventListener('close', () => {
      if (dialog.contains(toast)) document.body.append(toast);
      dialog.remove();
      // The browser returns the focus by itself, unless the control was redrawn meanwhile.
      if (document.activeElement === document.body) back();
    });
    // A click on the backdrop lands on the dialog element itself. The second half of a double
    // click does too, and typed text must not be lost by a click beside the form.
    let pressed = null;
    dialog.addEventListener('pointerdown', event => { pressed = performance.now() - opened > 500 && event.target; });
    dialog.addEventListener('click', event => {
      if (event.target !== dialog || pressed !== dialog) return;
      if ([...dialog.querySelectorAll(TEXTS)].some(typed)) QM.toast('What you typed is not saved yet. Press × to leave without saving.');
      else dialog.close();
    });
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
  }, `Copied ${QM.name(key)}`);

  // Text this page shows already, such as a share. Web views cannot copy, so the app does it.
  QM.copyText = async (text, secret = false) => {
    if (QM.state.desktop) await QM.api('/api/desktop/copy', {text, secret});
    else await navigator.clipboard.writeText(text);
  };
  QM.copyButton = (label, text, kind = '', secret = false) => QM.button(label, async event => {
    const control = event.currentTarget;
    try { await QM.copyText(text, secret); } catch { QM.toast('Copying did not work. Select the text instead.', true); return; }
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

  QM.working = key => QM.siblings(key).filter(other => other.state === 'working');

  // Everything that waits for a person, the most urgent first.
  QM.attention = state => {
    const used = key => QM.current(key).some(place => !place.commented);
    // A connected project has already moved on to another key, so there is nothing to do.
    const covered = key => QM.current(key).every(place => place.connected || place.commented) && QM.siblings(key).length > 0;
    const broken = state.keys.filter(key => QM.BROKEN.includes(key.state) && used(key) && !covered(key))
      .map(key => ({kind: 'key', key, rank: QM.working(key).length ? QM.BROKEN.indexOf(key.state) : -1}))
      .sort((a, b) => a.rank - b.rank);
    const ending = state.keys.filter(key => QM.ending(key) && used(key)).sort(QM.byEnd);
    const unknown = state.keys.filter(key => key.service === 'unknown' && !key.replaced_at);
    // First what strangers can use or what is broken now, then what ends, costs or can wait.
    return QM.solid([
      state.folders.filter(folder => !folder.exists || folder.problem).map(folder => ({kind: 'folder', folder, weight: 0})),
      broken.map(item => ({...item, weight: item.rank < 0 ? 2 : 3})),
      ending.length > 0 && {kind: 'ending', keys: ending, weight: 5},
      state.sync.problem && {kind: 'sync', weight: 5},
      unknown.length > 0 && {kind: 'unknown', keys: unknown, weight: 7},
      QM.careIssues(state),
    ]).sort((a, b) => a.weight - b.weight);
  };
  // Some of it can wait. That has a list of its own on Home and is not in the number of the menu.
  QM.canWait = item => item.weight >= 7;
  // The list on Home: what waits, and the habits that make a leak likely, the most urgent first.
  QM.needs = () => [...QM.attention(QM.state), ...QM.habits()].sort((a, b) => a.weight - b.weight);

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
