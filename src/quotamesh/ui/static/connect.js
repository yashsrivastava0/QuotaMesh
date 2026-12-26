'use strict';
// Changing a project's files: connect it, undo that, or write another key. Lines are shown first.
{
  const {h, button} = QM;
  const list = words => new Intl.ListFormat('en').format(words);

  const changes = plan => plan.changes.map(change => h('div', {class: 'file'}, h('h3', null, change.file),
    h('ul', {class: 'lines'}, change.lines.map(line => [
      line.old !== null && h('li', {class: 'old'}, h('span', {class: 'visually-hidden'}, 'Before: '), line.old),
      h('li', {class: 'new'}, h('span', {class: 'visually-hidden'}, 'After: '), line.new)]))));

  const kept = plan => plan.kept.length > 0 && h('details', {class: 'kept', open: !plan.changes.length},
    h('summary', null, plan.kept.length === 1 ? '1 key stays as it is' : `${plan.kept.length} keys stay as they are`),
    h('ul', {class: 'places'}, plan.kept.map(row => h('li', null, h('strong', null, row.label), h('code', null, `${row.name} in ${row.file}`), h('span', null, row.reason)))));

  // Where the person is in a short flow. `current` counts from 0.
  const steps = (names, current) => h('ol', {class: 'flow', 'aria-label': 'Steps'}, names.map((name, index) => h('li',
    {class: index < current ? 'done' : '', 'aria-current': index === current ? 'step' : undefined},
    h('span', {class: 'step-mark', 'aria-hidden': 'true'}, index < current ? QM.icon('check') : String(index + 1)), h('span', null, name))));

  // What will happen, one plain line each.
  const facts = (...rows) => h('ul', {class: 'facts'}, rows.filter(Boolean).map(([icon, words]) => h('li', null, QM.icon(icon), h('span', null, words))));

  // The buttons stay in reach while long diffs scroll above them.
  const foot = (...buttons) => h('div', {class: 'sheet-foot'}, buttons);

  const load = async path => {
    try { return await QM.api(path); } catch (error) { QM.toast(error.message, true); return null; }
  };

  // Places QuotaMesh could still take over: a switchable service, in a file that runs here.
  const open = (key, place) => !place.gone && !place.commented && !place.connected && !place.browser
    && QM.state.services.find(service => service.id === key.service)?.switches;
  QM.canConnect = project => project.keys.some(entry => {
    const key = QM.key(entry.id);
    return key && entry.places.some(place => open(key, place));
  });
  QM.canConnectKey = key => QM.state.projects.find(project => project.owner && key.places.some(place => place.project_id === project.id && open(key, place)));
  QM.siblings = key => QM.state.keys.filter(other => other.id !== key.id && other.enabled && other.service === key.service && other.owner === key.owner && !['rejected', 'no_credit', 'blocked'].includes(other.state));

  QM.connect = async project => {
    QM.selectProject?.(project.id);
    if (!project.owner) { QM.toast('Choose who pays for this project first.', true); return; }
    const plan = await load(`/api/projects/${project.id}/connect`);
    if (!plan) return;
    const names = list([...new Set(plan.changes.map(change => change.service_name))]);
    const {autostart} = QM.state.settings;
    const start = h('input', {type: 'checkbox', checked: true});
    const run = control => QM.act(control, async () => {
      const result = await QM.api(`/api/projects/${project.id}/connect`, {version: plan.version});
      if (autostart === false && start.checked) await QM.api('/api/settings', {autostart: true});
      dialog.close();
      return result;
    }, `${project.name} is connected. Restart the app so it reads its settings again.`);
    const flow = plan.needs_recovery ? ['Review the lines', 'Save a recovery file', 'Restart your app'] : ['Review the lines', 'Restart your app'];
    const dialog = QM.dialog(`Connect ${project.name}`, h('div', {class: 'stack sheet'}, plan.changes.length ? [
      steps(flow, 0),
      h('p', null, `This project will get its ${names} key from QuotaMesh. These are the only lines that change.`),
      changes(plan), kept(plan),
      facts(
        ['swap', `When a key is empty, limited or rejected, the next key paid by ${project.owner} takes over.`],
        ['monitor', 'QuotaMesh has to be running whenever this project makes a call.'],
        ['refresh', 'Undo Connect puts these lines back.'],
        plan.needs_recovery && ['shield', 'The real key leaves the file, so you save a recovery file first. It is your copy if this computer breaks.']),
      autostart === false && h('div', {class: 'group'}, h('label', {class: 'option row'}, start, h('span', null, h('strong', null, QM.state.desktop ? 'Open QuotaMesh when I sign in' : 'Start QuotaMesh with Windows'), h('span', {class: 'muted'}, QM.state.desktop ? QM.quietStart() : 'It runs in the background, without a window.')))),
      foot(button('Cancel', () => dialog.close()),
        button(plan.needs_recovery ? 'Save recovery file, then connect' : 'Connect', event => (plan.needs_recovery ? QM.recoveryDialog(() => run(null)) : run(event.currentTarget)), 'primary')),
    ] : [h('p', null, 'None of the keys in this project can be switched automatically.'), kept(plan),
      foot(button('Close', () => dialog.close(), 'primary'))]), 'wide');
  };

  QM.disconnect = async (project, control) => {
    QM.selectProject?.(project.id);
    const sure = await QM.confirm(`Undo Connect for ${project.name}?`, 'Its files get their own keys back, exactly as they were. It will no longer switch keys by itself.', 'Undo Connect', false);
    if (sure) await QM.act(control, () => QM.api(`/api/projects/${project.id}/disconnect`, {}),
      result => (result.missed.length ? `Undone, but some lines had been changed by hand in ${list(result.missed)}. Please check them.` : 'Undone. Restart the app so it reads its settings again.'));
  };

  QM.replaceKey = async key => {
    const others = QM.siblings(key);
    let plan = null;
    const area = h('div', {class: 'stack'});
    const write = button('Change the files', event => QM.act(event.currentTarget, async () => {
      const result = await QM.api(`/api/keys/${key.id}/replace`, {key: Number(choice.value), version: plan.version});
      dialog.close();
      return result;
    }, result => `Changed ${QM.count(result.files, 'file')}. Restart the app so it reads its settings again.`), 'primary');
    const show = async () => {
      write.disabled = true;
      plan = await load(`/api/keys/${key.id}/replace?key=${choice.value}`);
      area.replaceChildren(...QM.solid(plan ? [plan.changes.length ? changes(plan) : h('p', null, 'No file uses this key directly.'), kept(plan)] : []));
      write.disabled = !plan?.changes.length;
    };
    const choice = h('select', {onchange: show}, others.map(other => h('option', {value: other.id}, `${other.label} (${other.hint})`)));
    const dialog = QM.dialog(`Replace ${key.label}`, h('div', {class: 'stack sheet'},
      steps(['Choose a key', 'Review the lines', 'Restart your app'], 1),
      h('div', {class: 'group'}, h('label', {class: 'row'}, h('span', {class: 'row-label'}, 'Write this key instead'), choice)),
      area,
      facts(['monitor', 'Only the key itself changes. Restart the app afterwards so it reads the new one.']),
      foot(button('Cancel', () => dialog.close()), write)), 'wide');
    await show();
  };

  QM.limitDialog = project => {
    const amount = (label, value) => h('input', {type: 'number', min: 0, step: '0.01', inputmode: 'decimal', value: value ?? '', placeholder: 'No limit', 'aria-label': label});
    const day = amount('Dollars per day', project.daily_limit_usd);
    const month = amount('Dollars per month', project.monthly_limit_usd);
    const number = control => (control.value === '' ? null : Number(control.value));
    const line = (label, control) => h('label', {class: 'row'}, h('span', {class: 'row-label'}, label),
      h('span', {class: 'money'}, h('span', {class: 'prefix', 'aria-hidden': 'true'}, '$'), control));
    const dialog = QM.dialog(`Spending limit for ${project.name}`, h('form', {class: 'stack sheet', onsubmit: async event => {
      event.preventDefault();
      if (await QM.act(event.submitter, () => QM.api(`/api/projects/${project.id}`, {paid_daily_cap_usd: number(day), paid_monthly_cap_usd: number(month)}, 'PATCH'), 'Saved')) dialog.close();
    }},
    h('p', {class: 'muted'}, 'Paid keys stop answering this project once it has spent this much. Leave a field empty for no limit.'),
    h('div', {class: 'group'}, line('Dollars per day', day), line('Dollars per month', month)),
    h('p', {class: 'muted small'}, 'Requests without a known price are not counted.'),
    foot(button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Save'))), 'small');
  };
}
