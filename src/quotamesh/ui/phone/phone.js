'use strict';
// The phone page. Text always goes through text nodes, never markup, and nothing is stored.
{
  const get = id => document.getElementById(id);
  const h = (tag, props, ...children) => {
    const element = document.createElement(tag);
    for (const [name, value] of Object.entries(props || {})) {
      if (name === 'onclick') element.addEventListener('click', value);
      else if (name === 'class') element.className = value;
      else if (name in element) element[name] = value;
      else element.setAttribute(name, value);
    }
    element.append(...children.filter(Boolean));
    return element;
  };
  const REFRESH = 30000;
  let keys = [];
  let closesAt = 0;
  let closed = false;
  let kept = false; // stays connected, so nothing counts down
  let asked = 0; // an answer to an earlier question is out of date
  let waiting = 0;
  let ending = false;
  let drawn; // what the list shows now

  // --- Closing -------------------------------------------------------------------------------

  const close = () => {
    if (closed) return;
    closed = true;
    clearInterval(ticking);
    clearInterval(refreshing);
    keys = [];
    get('page').remove(); // the list, any shown value and typed text leave the phone's screen
    get('clock').hidden = true;
    get('toast').hidden = true;
    if (kept) get('closed-title').textContent = 'This phone is not connected';
    get('closed').hidden = false;
    get('closed').focus();
  };
  // The time is over. Only another tab can have kept this phone connected meanwhile.
  const timeOver = async () => {
    closesAt = 0;
    ending = true;
    get('page').hidden = get('clock').hidden = get('toast').hidden = true;
    await Promise.race([load(), new Promise(done => setTimeout(done, 4000))]).catch(() => {});
    if (closed) return;
    if (!kept) return close();
    ending = false;
    get('page').hidden = false;
  };
  const tick = () => {
    if (!closesAt) return;
    const left = Math.ceil((closesAt - Date.now()) / 1000);
    if (left <= 0) return timeOver();
    const clock = get('clock');
    clock.textContent = `Closes in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
    clock.classList.toggle('soon', left <= 60);
    clock.hidden = false;
  };
  const ticking = setInterval(tick, 500);

  // --- The computer --------------------------------------------------------------------------

  const api = async (path, body) => {
    let response;
    try {
      response = await fetch('/phone' + path, {
        method: body === undefined ? 'GET' : 'POST',
        headers: body === undefined ? {} : {'Content-Type': 'application/json'},
        body: body === undefined ? undefined : JSON.stringify(body),
        cache: 'no-store',
      });
    } catch {
      throw new Error('The computer did not answer. Is it on, and on the same Wi-Fi?');
    }
    if (response.ok) return response.json();
    if (response.status === 401) close();
    const problem = await response.json().catch(() => ({}));
    throw new Error(problem.error?.message || 'That did not work. Please try again.');
  };

  let toastTimer;
  const toast = (text, bad = false) => {
    if (closed) return;
    const area = get('toast');
    area.textContent = text;
    area.classList.toggle('bad', bad);
    area.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { area.hidden = true; }, bad ? 7000 : 2500);
  };

  // --- Copying -------------------------------------------------------------------------------

  const fetchValue = async key => (await api(`/keys/${key.id}/value`, {})).value;

  // Safari only allows a copy that starts inside the tap, so the clipboard gets a promise.
  const toClipboard = async promise => {
    if (!navigator.clipboard?.write || !window.ClipboardItem) throw new Error('No clipboard');
    const blob = promise.then(text => new Blob([text], {type: 'text/plain'}));
    blob.catch(() => {});
    await navigator.clipboard.write([new ClipboardItem({'text/plain': blob})]);
  };

  const row = key => {
    const place = h('div', {class: 'value', hidden: true});
    const service = key.label.startsWith(key.service_name) ? '' : key.service_name;
    const details = [service, key.username, key.hint, key.owner];
    const hide = () => {
      place.replaceChildren();
      place.hidden = true;
      show.textContent = 'Show';
      show.setAttribute('aria-expanded', 'false');
    };
    const reveal = (value, help) => {
      const box = h('textarea', {readOnly: true, rows: Math.min(8, Math.max(2, Math.ceil(value.length / 32))), 'aria-label': `Value of ${key.label}`, spellcheck: false});
      box.value = value;
      place.replaceChildren(...[help && h('p', {class: 'muted small'}, help), box].filter(Boolean));
      place.hidden = false;
      show.textContent = 'Hide';
      show.setAttribute('aria-expanded', 'true');
      return box;
    };
    const show = h('button', {type: 'button', class: 'button quiet', 'aria-expanded': 'false', 'aria-label': `Show ${key.label}`, onclick: async () => {
      if (!place.hidden) return hide();
      show.disabled = true;
      try {
        reveal(await fetchValue(key));
      } catch (error) {
        toast(error.message, true);
      } finally {
        show.disabled = false;
      }
    }}, 'Show');
    const copy = h('button', {type: 'button', class: 'button primary', 'aria-label': `Copy ${key.label}`, onclick: async () => {
      const value = fetchValue(key);
      value.catch(() => {});
      copy.disabled = true;
      try {
        await toClipboard(value);
        toast('Copied');
      } catch {
        // Not allowed to copy: show the value, selected, so the phone's own menu can.
        try {
          const box = reveal(await value, 'Tap and hold the key, then choose Copy.');
          box.focus();
          box.setSelectionRange(0, box.value.length);
        } catch (error) {
          toast(error.message, true);
        }
      } finally {
        copy.disabled = false;
      }
    }}, 'Copy');
    return h('li', {},
      h('div', {class: 'key'},
        h('div', {class: 'name'}, h('strong', {}, key.label), h('span', {}, details.filter(Boolean).join(' · '))),
        show, copy),
      place);
  };

  const draw = () => {
    const words = get('search').value.toLowerCase().split(/\s+/).filter(Boolean);
    const found = keys.filter(key => {
      const text = [key.label, key.service_name, key.kind_name, key.owner, key.username].filter(Boolean).join(' ').toLowerCase();
      return words.every(word => text.includes(word));
    });
    const groups = new Map();
    for (const key of found) groups.set(key.kind_name, [...(groups.get(key.kind_name) || []), key]);
    const parts = [...groups].sort(([a], [b]) => a.localeCompare(b)).map(([name, items]) =>
      h('div', {class: 'group'}, h('h2', {}, name), h('ul', {class: 'rows'}, ...items.map(row))));
    const nothing = keys.length ? 'No key matches your search.' : 'No keys on the computer yet. You can send one from here.';
    get('keys').replaceChildren(...(parts.length ? parts : [h('p', {class: 'empty'}, nothing)]));
  };

  const showStay = () => {
    get('keep').hidden = kept;
    get('kept').hidden = !kept;
    if (kept) get('clock').hidden = true;
  };
  const load = async () => {
    const mine = ++asked;
    waiting += 1;
    let reply;
    try {
      reply = await api('/keys');
    } finally {
      waiting -= 1;
    }
    if (closed || mine !== asked) return;
    keys = reply.keys;
    kept = reply.seconds_left === null;
    closesAt = kept ? 0 : Date.now() + reply.seconds_left * 1000;
    showStay();
    get('where').textContent = reply.computer ? `${keys.length === 1 ? '1 key' : `${keys.length} keys`} on ${reply.computer}` : '';
    get('where').hidden = !reply.computer;
    // Only what changed is drawn again: an open menu or a shown value stays as it is.
    const known = [...get('owner').options].slice(1).map(option => option.value);
    if (known.join('\n') !== reply.owners.join('\n')) {
      const chosen = get('owner').value;
      get('owner').replaceChildren(h('option', {value: ''}, 'Not set'), ...reply.owners.map(owner => h('option', {value: owner}, owner)));
      get('owner').value = reply.owners.includes(chosen) ? chosen : '';
      get('owner-field').hidden = !reply.owners.length;
    }
    tick();
    const now = JSON.stringify(keys);
    if (now !== drawn) draw();
    drawn = now;
  };
  const failed = error => {
    if (closed) return;
    get('where').textContent = error.message;
    get('where').hidden = !keys.length;
    if (keys.length) return;
    drawn = undefined;
    get('keys').replaceChildren(h('p', {class: 'empty'}, error.message, ' ', h('button', {type: 'button', class: 'button quiet', onclick: reload}, 'Try again')));
  };
  const reload = () => load().catch(error => {
    failed(error);
    toast(error.message, true);
  });
  const refreshing = setInterval(() => {
    if (!document.hidden && !waiting) load().catch(failed);
  }, REFRESH);

  // --- Staying connected ---------------------------------------------------------------------

  const press = (name, action) => get(name).addEventListener('click', async () => {
    get(name).disabled = true;
    try {
      await action();
    } catch (error) {
      toast(error.message, true);
    } finally {
      if (!closed) get(name).disabled = false;
    }
  });
  press('keep-button', async () => {
    await api('/keep', {});
    kept = true;
    closesAt = 0;
    showStay();
    // How to find the page again matters now. Later it is at the end of the list.
    get('search').before(get('kept'));
    get('kept').open = true;
    get('kept').firstElementChild.focus();
    reload();
  });
  press('leave-button', async () => {
    await api('/leave', {});
    close();
  });
  const apple = /iPhone|iPad|Macintosh/.test(navigator.userAgent);
  get('save-apple').hidden = !apple;
  get('save-other').hidden = apple;

  // --- Page ----------------------------------------------------------------------------------

  for (const name of ['copy', 'send']) {
    get('tab-' + name).addEventListener('click', () => {
      for (const other of ['copy', 'send']) {
        get(other).hidden = other !== name;
        get('tab-' + other).setAttribute('aria-pressed', String(other === name));
      }
      window.scrollTo(0, 0);
    });
  }
  get('search').addEventListener('input', draw);
  get('form').addEventListener('submit', async event => {
    event.preventDefault();
    const text = get('text').value;
    if (!text.trim()) return;
    get('send-button').disabled = true;
    try {
      const result = await api('/send', {text, owner: get('owner').value || null});
      get('text').value = '';
      get('text').blur();
      const added = result.added.length;
      toast(added ? `Saved ${added === 1 ? '1 key' : `${added} keys`} on the computer` : 'The computer already has this key');
      reload();
    } catch (error) {
      toast(error.message, true);
    } finally {
      if (!closed) get('send-button').disabled = false;
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (closed) return;
    if (document.hidden) draw(); // puts every shown value away
    else if (!ending) reload(); // the computer may have closed the page meanwhile
  });
  reload();
}
