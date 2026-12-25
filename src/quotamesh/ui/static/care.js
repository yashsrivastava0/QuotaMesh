'use strict';
// A project's check-up, and the steps that change a key everywhere. Lines are shown before a file changes.
{
  const {h, button} = QM;
  const list = words => new Intl.ListFormat('en').format(words);
  const codes = names => names.map((name, index) => [index > 0 && ', ', h('code', null, name)]);

  // --- Check-up of one project ------------------------------------------------------------------------

  QM.checkup = async (project, control) => {
    const area = h('div', {class: 'stack'});
    const path = `/api/projects/${project.id}/checkup`;
    let dialog = null;

    // Show the lines first; the button below them makes exactly this change. Back finds the form as it was.
    const propose = async (body, control, before = [...area.childNodes]) => {
      const plan = await QM.act(control, () => QM.api(path, body));
      if (!plan) return;
      if (!plan.changes.length) {
        QM.toast('There is nothing to change.');
        if (!control) await draw();
        return;
      }
      const files = plan.changes.length, verb = plan.changes.every(change => change.new) ? 'Create' : 'Change';
      const go = button(`${verb} ${files > 1 ? `${files} files` : 'the file'}`, async event => {
        const done = await QM.act(event.currentTarget, async () => {
          await QM.api(path, {...body, version: plan.version});
          await draw();
          return true;
        }, ['example', 'ignore'].includes(body.action) ? 'Done' : 'Done. Restart the app so it reads its settings again.');
        if (!done) await propose(body, null, before); // a file changed meanwhile, so show it as it is now
      }, 'primary');
      area.replaceChildren(h('p', null, 'These lines will be written. Values are shortened here.'), ...QM.changes(plan),
        h('div', {class: 'actions end'}, button('Back', () => { area.replaceChildren(...before); rest(); }), go));
      go.focus();
    };
    // The control that had the keyboard focus is gone after a step, so the dialog takes it.
    const rest = () => { if (dialog && !dialog.contains(document.activeElement)) dialog.querySelector('.close').focus(); };

    const part = (title, text, ...content) => h('section', {class: 'part'}, h('h3', null, title), text && h('p', {class: 'muted'}, text), content);

    // One line per variable: a saved key, what the example says, or typed text.
    const asking = (rows, body, label) => {
      const fields = rows.map(row => {
        const typed = h('input', {type: 'text', 'aria-label': `Value of ${row.name}`, placeholder: 'Type a value', autocomplete: 'off', spellcheck: 'false', hidden: true});
        const sure = row.keys.find(key => key.sure);
        const select = h('select', {'aria-label': row.name, onchange: () => { typed.hidden = select.value !== 'text'; if (!typed.hidden) typed.focus(); }},
          h('option', {value: ''}, 'Leave it out'),
          row.keys.map(choice => {
            const key = QM.key(choice.id), name = key && QM.name(key);
            return key && h('option', {value: `${choice.id}${choice.user ? ' user' : ''}`, selected: choice === sure},
              choice.user ? `User name of ${name}` : [name, key.kind !== 'password' && `(${key.hint})`, key.owner && !name.includes(key.owner) && `· ${key.owner}`, QM.BROKEN.includes(key.state) && `· ${key.state_name}`].filter(Boolean).join(' '));
          }),
          row.example && h('option', {value: 'example', selected: !sure}, 'As in the example file'),
          h('option', {value: 'text'}, 'Type a value…'));
        return {row, select, typed};
      });
      const collect = () => Object.fromEntries(fields.filter(({select, typed}) => select.value && (select.value !== 'text' || typed.value.trim())).map(({row, select, typed}) => {
        if (select.value === 'example') return [row.name, {example: true}];
        if (select.value === 'text') return [row.name, {text: typed.value}];
        const [key, user] = select.value.split(' ');
        return [row.name, {key: Number(key), user: Boolean(user)}];
      }));
      return h('form', {class: 'stack', onsubmit: event => {
        event.preventDefault();
        const values = collect();
        if (!Object.keys(values).length) { QM.toast('Choose or type at least one value.', true); return; }
        propose({...body, values}, event.submitter);
      }}, h('ul', {class: 'rows ask'}, fields.map(({row, select, typed}) => h('li', null, h('span', {class: 'key-name'}, h('code', null, row.name), row.file && h('span', {class: 'muted'}, `${row.file}:${row.line}`)), select, typed))),
      h('div', {class: 'actions'}, h('button', {class: 'button primary'}, label)));
    };

    const sections = found => {
      const fixable = [...new Set(found.odd.filter(row => row.kind !== 'example' && row.kind !== 'twice' && row.kind !== 'quote' && row.kind !== 'line').map(row => row.file))];
      return [
        found.source && part('This copy has no .env file yet', `The same project is ${found.source.device ? `on ${found.source.device}` : `in ${found.source.path}`} and has ${list(found.source.files.map(file => file.file))}.`,
          button('Take its files', event => propose({action: 'copy', files: found.source.files.map(file => file.id)}, event.currentTarget), 'primary')),
        QM.lost(project.id, found.lost).map(row => {
          const names = lostNames(row);
          return part(`${row.file} has lost ${QM.count(names.length, 'line')}`, 'They were in an earlier version, and no other file has them now.',
            h('p', null, codes(names)),
            h('div', {class: 'actions'}, button('Bring them back', event => propose({action: 'restore', file: row.file, names}, event.currentTarget), 'primary'), fine('lost', project.id, row.file, ...names)));
        }),
        // With files to take over, filling in an example by hand is the second choice.
        (found.source ? parts => parts.length > 0 && h('details', null, h('summary', null, 'Or fill in the example file yourself'), parts) : parts => parts)(found.missing.map(gap => part(gap.exists ? `Missing in ${gap.target}` : `${gap.target} does not exist yet`, `${gap.template} asks for ${gap.needed.length + gap.preset.length === 1 ? 'this variable' : 'these variables'}.`,
          asking([...gap.needed, ...gap.preset.map(row => ({...row, example: true}))], {action: 'fill', file: gap.target, template: gap.exists ? undefined : gap.template}, 'Show the lines')))),
        found.odd.length > 0 && part('Values that will not work', '',
          h('ul', {class: 'places'}, found.odd.map(row => h('li', null, h('strong', null, row.name), h('span', null, `${row.file}:${row.line}`), h('span', null, `${row.text}.`)))),
          h('div', {class: 'actions'}, fixable.map(file => button(`Repair ${file}`, event => propose({action: 'repair', file}, event.currentTarget), 'primary')))),
        found.unread.length > 0 && part('Files that could not be read', '', h('ul', {class: 'places'}, found.unread.map(row => h('li', null, h('strong', null, row.file), h('span', null, `${row.why}.`))))),
        found.undefined.length > 0 && part('The code reads these, but no file sets them', '', asking(found.undefined, {action: 'fill', file: found.files[0] || '.env'}, 'Show the lines')),
        found.overridden.length > 0 && part('Another value wins', 'These are also set for the whole computer. Most programs use that value and ignore the one in the file.',
          h('ul', {class: 'places'}, found.overridden.map(row => h('li', null, h('strong', null, row.name), h('span', null, row.file ? `set in ${row.file}` : 'set on this computer'))))),
        found.mixed.length > 0 && part('Live and test keys look swapped', '',
          h('ul', {class: 'places'}, found.mixed.map(row => h('li', null, h('strong', null, row.name), h('span', null, `${QM.key(row.key)?.tags.includes('Test') ? 'A test key' : 'A live key'} in ${row.file}`))))),
        found.open.length > 0 && part('The next commit would take these files along', 'Everyone who can see the repository could then read the keys.',
          h('p', null, codes(found.open)), h('div', {class: 'actions'}, button('Keep them out of Git', event => propose({action: 'ignore'}, event.currentTarget), 'primary'))),
        found.baked.length > 0 && part('Docker copies these files into the image', 'Everyone who gets the image could then read the keys.',
          h('p', null, codes(found.baked)), h('div', {class: 'actions'}, button('Keep them out of the image', event => propose({action: 'ignore', docker: true}, event.currentTarget), 'primary'))),
        found.certificates.length > 0 && part('Certificates', '', h('ul', {class: 'places'}, found.certificates.map(row => h('li', null, h('strong', null, row.file), h('span', null, QM.untilText(row.ends)))))),
      ].flat().filter(Boolean);
    };

    const fine = (kind, ...cause) => button('It is fine as it is', async event => {
      if (await QM.hide(QM.subject(kind, ...cause), event.currentTarget)) await draw();
    }, 'quiet');

    const MARKS = {set: '✓', empty: 'empty', none: '–'};
    const more = found => [
      found.compare.map(table => h('details', null, h('summary', null, `Compare the files${table.folder ? ` in ${table.folder}` : ''}`),
        h('div', {class: 'scroll'}, h('table', null,
          h('thead', null, h('tr', null, h('th', null, 'Variable'), table.files.map(file => h('th', null, file)))),
          h('tbody', null, table.rows.map(row => h('tr', null, h('th', null, h('code', null, row.name)), row.in.map(mark => h('td', {class: mark}, MARKS[mark])))))) ))),
      found.unused.length > 0 && h('details', null, h('summary', null, `${QM.count(found.unused.length, 'variable')} that the code does not mention`),
        h('p', {class: 'muted'}, 'A library may still read them by itself, so look before you delete one.'),
        h('ul', {class: 'places'}, found.unused.map(row => h('li', null, h('strong', null, row.name), h('span', null, row.file))))),
    ];

    const draw = async control => {
      const found = await QM.load(path, control);
      if (!found) return false;
      const problems = sections(found), example = found.files.find(file => file === '.env') || found.files[0];
      const tools = QM.solid([
        example && button(found.examples.length ? 'Update the example file' : 'Make an example file', event => propose({action: 'example', file: example}, event.currentTarget)),
        (QM.checkupExtras || []).map(extra => extra(found, area, draw))]);
      area.replaceChildren(...QM.solid([
        problems.length ? problems : h('p', {class: 'notice good'}, found.files.length ? `Nothing is missing in ${list(found.files)}.` : 'There is no .env file here, and nothing asks for one.'),
        !found.complete && h('p', {class: 'muted small'}, 'This project has a lot of code, so only a part of it was read.'),
        more(found),
        tools.length > 0 && h('div', {class: 'actions'}, tools),
      ]));
      const fresh = QM.state.waiting.some(folder => folder.id === project.id);
      if (!dialog) dialog = QM.dialog(`${fresh ? 'Set up' : 'Check-up of'} ${project.name}`, area, 'wide');
      rest();
      return true;
    };
    await draw(control);
  };

  // --- Notices that somebody does not want to see again ---------------------------------------------------

  // The subject names the cause, so the notice returns when something else happens.
  QM.subject = (kind, ...cause) => {
    let hash = 5381;
    for (const char of cause.flat().join('\n')) hash = (hash * 33 ^ char.codePointAt(0)) >>> 0;
    return `${kind}:${hash.toString(36)}`;
  };
  QM.hide = (subject, control) => QM.act(control, () => QM.api('/api/notices', {subject}), 'Hidden. Settings can show it again.');
  // Lines that a file lost, without those that are fine as they are.
  const lostNames = row => row.versions.flatMap(version => version.names);
  QM.lost = (project, rows) => rows.filter(row => !QM.state.waved_off.includes(QM.subject('lost', project, row.file, ...lostNames(row))));

  // --- What a check-up and the keys have to say on Home ------------------------------------------------------

  const DAY = 86400000;
  const daysTo = moment => (new Date(moment) - Date.now()) / DAY;
  QM.untilText = ends => (daysTo(ends) <= 0 ? `ended on ${QM.date(QM.lastDay(ends))}` : `ends on ${QM.date(QM.lastDay(ends))}`);
  const inUse = key => QM.current(key).some(place => !place.commented);
  const LOGINS = ['password', 'app', 'database', 'id'];
  QM.low = key => {
    const {remaining, limit, unit} = key.credit || {};
    return remaining > 0 && (limit ? remaining <= limit / 10 : unit === 'usd' && remaining < 1);
  };

  // Works, costs money, and every visitor of a website can take it.
  QM.leaks = key => key.state === 'working' && !key.tags.includes('Public') && ['ai', 'search', 'payments', 'messaging'].includes(key.kind)
    && QM.current(key).some(place => place.browser && !place.commented);

  // `weight` puts what stops an app or costs money first. From 7 on it is good to know, not urgent.
  QM.careIssues = state => {
    const items = [];
    const add = (kind, weight, cause, rest) => items.push({kind, weight, subject: QM.subject(kind, cause), ...rest});
    for (const key of state.keys.filter(item => item.enabled && item.kind !== 'id')) {
      const used = inUse(key), live = !['rejected', 'expired'].includes(key.state);
      if (QM.leaks(key)) add('leak', 1, [key.id], {key});
      if (key.replaced_at && used && live) add('stale', 4, [key.id, key.replaced_at], {key});
      else if (key.replaced_at && live && !own(key)) add('old', 6, [key.id, key.replaced_at], {key});
      if (key.replaced_at) continue;
      if (key.credit_ends_at && daysTo(key.credit_ends_at) < 30 && key.credit?.remaining !== 0) add('credit', 5, [key.id, key.credit_ends_at], {key});
      if (used && key.state === 'working' && QM.low(key)) add('low', 5, [key.id, key.credit.limit], {key});
      if (key.renew_at && daysTo(key.renew_at) <= 0) add('renew', 6, [key.id, key.renew_at], {key});
    }
    for (const project of state.projects.filter(item => item.exists && item.checkup)) {
      const {lost, odd, missing, certificates} = project.checkup;
      for (const row of lost.filter(item => item.accident)) add('lost', 2, [project.id, row.file, ...lostNames(row)], {project, row});
      const bad = odd.filter(row => !['twice', 'hash', 'example'].includes(row.kind));
      if (bad.length) add('odd', 4, [project.id, ...bad.map(row => row.file + row.name + row.kind)], {project, rows: bad});
      for (const row of certificates.filter(item => daysTo(item.ends) < 30)) add('certificate', 5, [project.id, row.file, row.ends], {project, row});
      for (const row of project.ending_models.filter(item => daysTo(item.ends) < 90)) add('model', 5, [project.id, row.model], {project, row});
      const needed = missing.filter(gap => gap.newer).flatMap(gap => gap.needed);
      if (needed.length) add('missing', 7, [project.id, ...needed], {project, names: needed});
    }
    for (const project of state.waiting.filter(item => item.source)) add('fresh', 7, [project.id], {project});
    return items.filter(item => !state.waved_off.includes(item.subject));
  };

  const look = (label, project) => button(label, event => QM.checkup(project, event.currentTarget));
  const change = (key, options) => button('Change this key', () => QM.replaceKey(key, options));
  // A password, an app's own secret or the address of a database: no service has a list to delete it from.
  const own = key => ['password', 'app'].includes(key.kind) || Boolean(key.hint?.includes('://'));
  const its = key => (key.service === 'unknown' ? 'its service' : key.service_name);
  QM.CARE_ROWS = {
    leak: ({key}) => ({key, title: `${QM.name(key)}: visitors can take this key`, text: 'It is part of the website, so anyone can use it at your expense. Call the service from a server, then change the key.', main: change(key, {leaked: true})}),
    stale: ({key}) => ({key, title: `${QM.name(key, {old: false})}: the old key is still in use`, text: `A new one took over ${QM.ago(key.replaced_at)}.`, main: change(key)}),
    old: ({key}) => ({key, title: `${QM.name(key, {old: false})}: ${key.checkable ? 'the old key still works' : 'is the old key deleted?'}`,
      text: `Replaced ${QM.ago(key.replaced_at)}, and nothing here uses it. Delete it at ${its(key)}, so nobody else can use it.`, main: key.manage_url && QM.external('Delete it there', key.manage_url, 'button')}),
    credit: ({key}) => ({key, title: `The credit of ${QM.name(key)} ${QM.untilText(key.credit_ends_at)}`, text: key.credit ? `${QM.creditText(key.credit)}.` : 'Use it before it is gone.', main: key.billing_url && QM.external('Open its credit', key.billing_url, 'button')}),
    low: ({key}) => ({key, title: `${QM.name(key)} is almost empty`, text: `${QM.creditText(key.credit)}.`, main: (key.billing_url || key.manage_url) && QM.external('Add credit', key.billing_url || key.manage_url, 'button')}),
    renew: ({key}) => ({key, title: `Time to change ${QM.name(key)}`, text: 'You asked to be reminded.', main: change(key)}),
    lost: ({project, row}) => {
      const names = lostNames(row);
      return {title: `${project.name}: ${row.file} has lost ${QM.count(names.length, 'line')}`, text: `${names.slice(0, 4).join(', ')}${names.length > 4 ? ` and ${names.length - 4} more` : ''}. QuotaMesh kept them.`, main: look('Bring them back', project)};
    },
    odd: ({project, rows: [first, ...others]}) => ({title: `${project.name}: ${first.name} will not work`, text: `${first.text} (${first.file}:${first.line}).${others.length ? ` ${QM.count(others.length, 'more line')} like it.` : ''}`, main: look('Repair', project)}),
    certificate: ({project, row}) => ({title: `${project.name}: a certificate ${QM.untilText(row.ends)}`, text: row.file, main: look('Look', project)}),
    model: ({project, row}) => ({title: `${project.name} uses ${row.model}, which stops on ${QM.date(QM.lastDay(row.ends))}`, text: 'Choose a newer model in the app before then.', main: QM.external('Read more', row.source, 'button')}),
    missing: ({project, names}) => ({title: `${project.name} needs ${names.length === 1 ? 'a new variable' : `${names.length} new variables`}`, text: `${names.slice(0, 4).join(', ')}${names.length > 4 ? ` and ${names.length - 4} more` : ''}.`, main: look('Fill in', project)}),
    fresh: ({project}) => ({title: `${project.name} has no .env file yet`, text: `The same project is ${project.source.device ? `on ${project.source.device}` : `in ${project.source.path}`} and has one.`, main: look('Take its files', project)}),
  };

  // Habits of projects, such as a file that the next commit would take along.
  QM.projectRisks = () => {
    const projects = QM.state.projects.filter(project => project.exists && project.checkup), ignored = new Map();
    // One setting of this computer can win in many projects, and that is one thing to look at.
    for (const project of projects) {
      for (const {name, file} of project.checkup.overridden) {
        const subject = QM.subject('overridden', name, file || '');
        if (!ignored.has(subject)) ignored.set(subject, {name, file, projects: []});
        ignored.get(subject).projects.push(project);
      }
    }
    return [...projects.flatMap(project => ofProject(project)), ...[...ignored].map(([subject, {name, file, projects: [project, ...others]}]) => ({
      source: 'overridden', project, subject, title: others.length ? `${name} may be ignored in ${others.length + 1} projects` : `${project.name}: its ${name} may be ignored`,
      text: `It is also set ${file ? `in ${file}` : 'on this computer'}, and most programs use that value instead of the one in the project.`, label: !others.length && 'Look',
    }))].filter(risk => !QM.state.waved_off.includes(risk.subject));
  };
  const ofProject = project => {
    const {open, baked, mixed} = project.checkup;
    return [
      open.length > 0 && {source: 'open', project, subject: QM.subject('open', project.id, open), title: `${project.name}: the next commit takes ${open.join(', ')} along`, text: 'Everyone who can see the repository could then read the keys.', label: 'Keep it out'},
      baked.length > 0 && {source: 'baked', project, subject: QM.subject('baked', project.id, baked), title: `${project.name}: Docker copies ${baked.join(', ')} into the image`, text: 'Everyone who gets the image could then read the keys.', label: 'Keep it out'},
      mixed.length > 0 && {source: 'mixed', project, subject: QM.subject('mixed', project.id, mixed.map(row => row.file + row.name)), title: `${project.name}: live and test keys look swapped`, text: mixed.map(row => `${row.name} in ${row.file}`).join(', '), label: 'Look'},
    ].filter(Boolean);
  };

  // Habits that make a leak likely. Nothing is broken, so they never count in the number of the
  // menu. What others can read already, or soon will, stands with the urgent things.
  const HABIT_WEIGHTS = {git: 1.1, open: 1.2, baked: 1.3, browser: 1.4, mixed: 4.5, ends: 7.2, overridden: 7.4, code: 7.5, reused: 7.6, forgotten: 7.7};
  const ADVICE = {
    code: 'Keys belong in a .env file, so they do not travel with the code.',
    git: 'Everyone who can see the repository can read it. Replace the key, then keep the file out of Git.',
    browser: 'Every visitor of the website can read it. Allow the key only for your address, or call the service from a server.',
    reused: 'One leak opens every account with that password.',
  };
  QM.habits = () => {
    const ofKeys = QM.risks().map(risk => ({...risk, keys: risk.keys.filter(key => risk.kind !== 'browser' || !QM.leaks(key))})) // those are listed by name
      .filter(risk => risk.keys.length).map(({kind, name, keys}) => ({
        source: kind, subject: QM.subject(kind, keys.map(key => key.id)), title: `${name}: ${QM.count(keys.length, kind === 'reused' ? 'login' : 'key')}`,
        text: ADVICE[kind] || QM.RISKS[kind].advice, label: 'Show', run: () => (keys.length === 1 ? QM.openKey(keys[0].id) : QM.showKeys({state: kind})),
      }));
    const ofProjects = QM.projectRisks().map(risk => ({...risk, run: event => QM.checkup(risk.project, event.currentTarget)}));
    return [...ofKeys, ...ofProjects].filter(item => !QM.state.waved_off.includes(item.subject))
      .map(item => ({...item, kind: 'habit', weight: HABIT_WEIGHTS[item.source]}));
  };

  // Works, but no project uses it, or only projects that nobody has touched for half a year.
  QM.forgotten = key => {
    if (key.state !== 'working' || LOGINS.includes(key.kind) || key.replaced_at || key.elsewhere.length) return false;
    if (daysTo(key.created_at) > -30 || (key.last_used_at && daysTo(key.last_used_at) > -30)) return false;
    return QM.current(key).every(place => {
      const touched = QM.state.projects.find(project => project.id === place.project_id)?.checkup?.touched;
      return touched && daysTo(touched) < -180;
    });
  };

  // --- Parts of a key's panel -------------------------------------------------------------------------------

  const dateField = (label, name, moment, send, note) => QM.field(label, QM.dateInput(name, moment, input => send(input, {[name]: input.value})), note);
  const later = (days, from = Date.now()) => new Date(new Date(from).setHours(12, 0, 0, 0) + days * DAY).toLocaleDateString('sv');

  // What is worth knowing about this key, above everything else in its panel.
  QM.keyNotes = (key, save) => [
    key.replaced_at && h('p', {class: 'notice'}, `Replaced ${QM.ago(key.replaced_at)}. `,
      ['rejected', 'expired'].includes(key.state) ? 'It is off, so you can remove it.'
        : inUse(key) ? 'Some of your projects still use it.' : own(key) ? 'Nothing here uses it any more, so you can remove it.'
          : ['Delete it at ', key.manage_url ? QM.external(key.service_name, key.manage_url) : its(key), ', so nobody else can use it. '],
      ' ', button('It was not replaced', () => save({replaced: false}), 'quiet small')),
    key.notice && h('p', {class: 'notice'}, key.notice.text, ' ', QM.external('Read more', key.notice.source)),
    key.renew_at && daysTo(key.renew_at) <= 0 && h('p', {class: 'notice'}, 'You asked to be reminded to change this key.'),
    QM.forgotten(key) && h('p', {class: 'notice'}, QM.usedIn(key).length ? 'It works, but its project has not been touched for half a year. ' : 'It works, but nothing here uses it. ',
      key.manage_url && ['Delete it at ', QM.external(key.service_name, key.manage_url), ' if you do not need it.']),
  ];

  // Under the credit: when it ends, and what to do once it is paid for.
  QM.keyMoney = (key, send) => h('div', {class: 'stack money'}, [
    (key.credit || key.credit_ends_at) && [
      dateField('Credit ends on', 'credit_ends', key.credit_ends_at, send, key.credit_days ? `Bought credit lasts ${key.credit_days === 365 ? 'a year' : `${key.credit_days} days`} there.` : ''),
      key.credit_days > 0 && !key.credit_ends_at && h('div', {class: 'actions'}, button('I bought it today', event => QM.act(event.currentTarget, () => QM.api(`/api/keys/${key.id}`, {credit_ends: later(key.credit_days)}, 'PATCH'), 'Saved'))),
    ],
    h('div', {class: 'actions'}, key.state !== 'no_credit' && key.billing_url && QM.external('Add credit', key.billing_url, 'button'),
      key.limits_url && QM.external('Set a spending limit', key.limits_url, 'button')),
  ]);
  // An empty key says so at the top of its panel, and this is what to do about it.
  QM.payNow = key => key.state === 'no_credit' && h('div', {class: 'actions'},
    (key.billing_url || key.manage_url) && QM.external('Add credit', key.billing_url || key.manage_url, 'button'),
    key.paid_at && daysTo(key.paid_at) > -1 / 24 ? h('span', {class: 'muted small'}, 'QuotaMesh looks every two minutes, because you have just paid.')
      : key.checkable && button('I have just paid', event => QM.act(event.currentTarget, () => QM.api(`/api/keys/${key.id}/paid`, {}), 'QuotaMesh looks every two minutes for an hour.')));

  // Which button of the sign-in page belongs to this account.
  QM.signIn = (key, send) => {
    const input = h('input', {type: 'text', name: 'sign_in', list: 'sign-in-ways', maxlength: 60, value: key.sign_in || '', placeholder: 'Google, GitHub, password…', autocomplete: 'off', onchange: () => send(input, {sign_in: input.value})});
    return [QM.field('How you sign in there', input), h('datalist', {id: 'sign-in-ways'}, ['Google', 'GitHub', 'Email and password', 'Microsoft', 'Apple', 'Link by email', 'Company sign-in'].map(way => h('option', {value: way})))];
  };

  QM.renewField = (key, send) => dateField('Remind me to change it on', 'renew', key.renew_at, send);

  QM.givenTo = key => key.given.length > 0 && h('section', null, h('h3', null, 'Given to'),
    h('ul', {class: 'places'}, key.given.map(({person, at}) => h('li', null, h('strong', null, person), h('span', null, QM.time(at)),
      button('Show all of theirs', () => QM.showKeys({text: person}), 'quiet small', {'aria-label': `Show all keys given to ${person}`})))),
    h('p', {class: 'muted small'}, 'If they leave, change these keys.'));

  QM.changeButtons = key => key.kind !== 'id' && !key.replaced_at && [
    button('Change this key…', () => QM.replaceKey(key)),
    !LOGINS.includes(key.kind) && button('It leaked', () => QM.replaceKey(key, {leaked: true}), 'quiet')];

  Object.assign(QM.RISKS, {
    forgotten: {name: 'Works, but not used', test: QM.forgotten, advice: 'Nobody would notice if somebody else used it. Delete what you do not need at its service.'},
    ends: {name: 'A kind of key that is being switched off', test: key => key.notice?.kind === 'ends' && inUse(key), advice: 'Its service replaces it with a new kind. The key says what to do.'},
  });

  // Where a key is besides this computer's files: "Vercel" when its project is deployed there, or a device.
  QM.places = key => {
    const deployed = QM.current(key).filter(place => !place.commented).flatMap(place => {
      const project = QM.state.projects.find(item => item.id === place.project_id);
      return (project?.checkup?.deployed || []).filter(({names}) => !names.length || names.includes(place.name)).map(({on}) => on);
    });
    return [...new Set([...deployed, ...key.elsewhere.map(place => place.device)])];
  };

  // Money that is left, each account once: several keys of one account report the same balance.
  QM.moneyLeft = () => {
    const accounts = new Map();
    for (const key of QM.state.keys) {
      if (key.credit?.unit !== 'usd' || !(key.credit.remaining > 0) || key.replaced_at) continue;
      const same = key.credit.source === 'entered' ? key.id : key.account?.id || QM.account(key) || key.credit.remaining;
      accounts.set(`${key.service} ${same}`, {service: key.service, left: key.credit.remaining});
    }
    const rows = [...accounts.values()];
    return {total: rows.reduce((sum, row) => sum + row.left, 0), services: new Set(rows.map(row => row.service)).size};
  };

  // --- A key that changes -----------------------------------------------------------------------------------

  QM.replaceKey = (key, {leaked = false} = {}) => {
    const others = QM.siblings(key);
    const area = h('div', {class: 'stack'});
    const login = ['password', 'app'].includes(key.kind);
    const dialog = QM.dialog(`Change ${QM.name(key)}`, area, 'wide');

    const choose = way => {
      const tabs = others.length > 0 && h('div', {class: 'tabs'}, [['new', 'A new key'], ['saved', 'Another saved key']].map(([name, label]) =>
        h('button', {type: 'button', class: 'tab', 'aria-pressed': String(way === name), onclick: () => choose(name)}, label)));
      const content = way === 'saved' ? saved() : fresh();
      area.replaceChildren(...QM.solid([leaked && h('p', {class: 'notice bad'}, 'Somebody else may have this key. Put the new one in place first, then delete the old one at once.'), tabs, content]));
      area.querySelector('input,select')?.focus();
    };

    const fresh = () => {
      const value = h('input', {type: 'password', name: 'new-key', required: true, autocomplete: 'off', spellcheck: 'false'});
      const user = key.username && !login && h('input', {type: 'text', name: 'new-user', value: key.username, autocomplete: 'off'});
      return h('form', {class: 'stack', onsubmit: async event => {
        event.preventDefault();
        const made = await QM.act(event.submitter, () => QM.api(`/api/keys/${key.id}/successor`, {value: value.value, username: user ? user.value : undefined}));
        if (!made) return;
        if (made.state === 'rejected') { QM.toast(`${key.service_name} rejected this key. Copy it again, completely.`, true); return; }
        await lines(made.id, true);
      }}, h('ol', {class: 'steps'},
        h('li', null, h('p', null, key.kind === 'app' ? 'Make a new value.' : login ? 'Make a new password.' : own(key) ? 'Make a new password for this database. The whole address belongs below, not only the password.' : 'Make a new key. Do not delete the old one yet, so nothing stops working.'),
          !login && key.manage_url && QM.external(`Open the keys of ${key.service_name}`, key.manage_url, 'button'),
          key.kind === 'app' && button('Make one', () => { value.type = 'text'; value.value = QM.random(); })),
        h('li', null, QM.field('Paste it here', value), user && QM.field('Its user name or ID', user))),
      h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, key.checkable ? 'Check it and show the lines' : 'Show the lines')));
    };

    const saved = () => {
      const select = h('select', null, others.map(other => h('option', {value: other.id}, `${QM.name(other)} (${other.hint})`)));
      return h('form', {class: 'stack', onsubmit: event => { event.preventDefault(); lines(Number(select.value), false, event.submitter); }},
        QM.field('Write this key instead', select),
        h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Show the lines')));
    };

    // Files that really change. A connected one keeps its stand-in.
    const written = plan => plan.changes.filter(change => !change.connected).length;
    // Back finds the form as it was, with what was typed.
    const lines = async (id, retire, control, before = [...area.childNodes]) => {
      const plan = await QM.load(`/api/keys/${key.id}/replace?key=${id}`, control);
      if (!plan) return;
      const files = written(plan);
      const write = button(files ? `Change ${QM.count(files, 'file')}` : 'Use the new key', async event => {
        const done = await QM.act(event.currentTarget, () => QM.api(`/api/keys/${key.id}/replace`, {key: id, version: plan.version, retire}));
        if (done) await finished(plan, retire);
        else await lines(id, retire, null, before); // a file changed meanwhile, so show it as it is now
      }, 'primary');
      area.replaceChildren(...QM.solid([
        plan.changes.length ? QM.changes(plan) : h('p', null, 'No .env file here uses the old key directly. The new key is saved.'), QM.kept(plan),
        h('div', {class: 'actions end'}, button('Back', () => { area.replaceChildren(...before); area.querySelector('input,select').focus(); }), plan.changes.length ? write : button('Next', () => finished(plan, retire), 'primary'))]));
      area.querySelector('.actions .primary').focus();
    };

    // The part people forget: other computers, servers, and the old key itself.
    const finished = async (plan, retire) => {
      if (retire && !plan.changes.length) await QM.act(null, () => QM.api(`/api/keys/${key.id}`, {replaced: true}, 'PATCH'));
      const names = [...new Set(key.places.map(place => place.name))];
      const projects = QM.state.projects.filter(project => key.places.some(place => place.project_id === project.id));
      const step = (...parts) => h('span', null, parts);
      const steps = QM.solid([
        written(plan) > 0 && step('Restart the app, so it reads its settings again.'),
        plan.kept.map(row => step(h('strong', null, row.file), `: change ${row.name} by hand.`)),
        [...new Set(key.elsewhere.map(place => `${place.project} on ${place.device}`))].map(place => step(h('strong', null, place), ' still has the old key. Open QuotaMesh there and choose “Change this key”.')),
        projects.flatMap(project => (project.checkup?.deployed || []).filter(place => !place.names.length || place.names.some(name => names.includes(name))).map(place => step(
          h('strong', null, `${project.name} on ${place.on}`), `: enter the new ${list(place.names.length ? place.names.filter(name => names.includes(name)) : names)} there${place.on === 'GitHub Actions' ? '' : ', then deploy again'}. `,
          place.on === 'GitHub Actions' && project.remote?.startsWith('github.com/') && QM.external('Open its secrets', `https://${project.remote}/settings/secrets/actions`)))),
        retire && !own(key) && step(`Delete the old key at ${its(key)}. `, key.manage_url && QM.external('Open', key.manage_url), key.checkable && ' QuotaMesh keeps testing it and tells you when it is off.'),
      ]);
      area.replaceChildren(h('p', {class: 'notice good'}, written(plan) ? `Changed ${QM.count(written(plan), 'file')}.` : plan.changes.length ? 'Your connected project uses the new key from now on.' : 'Saved.'),
        ...QM.solid([steps.length > 0 && [h('h3', null, 'What is left'), h('ul', {class: 'todo'}, steps.map(row => h('li', null, h('label', {class: 'option'}, h('input', {type: 'checkbox'}), row))))]]),
        h('div', {class: 'actions end'}, button('Done', () => dialog.close(), 'primary')));
      area.querySelector('.actions .primary').focus();
    };

    choose(others.some(other => other.state === 'working') && !leaked && QM.BROKEN.includes(key.state) ? 'saved' : 'new');
  };
}
