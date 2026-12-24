'use strict';
// Changing a project's files: connect it, undo that, or write another key. Lines are shown first.
{
  const {h, button} = QM;
  const list = words => new Intl.ListFormat('en').format(words);

  const changes = plan => plan.changes.map(change => h('div', {class: 'file'}, h('h3', null, change.file),
    h('ul', {class: 'lines'}, change.lines.map(line => [
      line.old !== null && h('li', {class: 'old'}, h('span', {class: 'visually-hidden'}, 'Before: '), line.old),
      h('li', {class: 'new'}, h('span', {class: 'visually-hidden'}, 'After: '), line.new)]))));

  const kept = plan => plan.kept.length > 0 && h('details', {open: !plan.changes.length},
    h('summary', null, plan.kept.length === 1 ? '1 key stays as it is' : `${plan.kept.length} keys stay as they are`),
    h('ul', {class: 'places'}, plan.kept.map(row => h('li', null, h('strong', null, row.label), h('code', null, `${row.name} in ${row.file}`), h('span', null, row.reason)))));

  // Places QuotaMesh could still take over: a switchable service, in a file that runs here.
  const open = (key, place) => place.env && !place.gone && !place.commented && !place.connected && !place.browser
    && QM.state.services.find(service => service.id === key.service)?.switches;
  QM.canConnect = project => Boolean(project.exists) && project.keys.some(entry => {
    const key = QM.key(entry.id);
    return key && entry.places.some(place => open(key, place));
  });
  QM.canConnectKey = key => QM.state.projects.find(project => project.owner && project.exists && key.places.some(place => place.project_id === project.id && open(key, place)));
  // Files with this key that "Use another key" can write to.
  QM.replaceable = key => QM.current(key).some(place => !place.commented && !place.connected && !place.code
    && QM.state.projects.some(project => project.id === place.project_id && project.exists));
  QM.siblings = key => QM.state.keys.filter(other => other.id !== key.id && other.enabled && other.service === key.service && other.owner === key.owner && !QM.BROKEN.includes(other.state));

  QM.connect = async (project, control) => {
    if (!project.owner) { QM.toast('Choose who pays for this project first.', true); return; }
    const plan = await QM.load(`/api/projects/${project.id}/connect`, control);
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
    const dialog = QM.dialog(`Connect ${project.name}`, h('div', {class: 'stack'}, plan.changes.length ? [
      h('p', null, `This project will get its ${names} key from QuotaMesh. When a key is empty, limited or rejected, the next key paid by ${project.owner} takes over.`),
      changes(plan), kept(plan),
      h('p', {class: 'notice'}, 'QuotaMesh has to be running whenever this project makes a call. Undo puts these lines back.'),
      autostart === false && h('label', {class: 'option'}, start, h('span', null, h('strong', null, QM.state.desktop ? 'Open QuotaMesh when I sign in' : 'Start QuotaMesh with Windows'), h('span', {class: 'muted'}, QM.state.desktop ? QM.quietStart() : 'It runs in the background, without a window.'))),
      plan.needs_recovery && h('p', null, 'The real key leaves the file, so save a recovery file first. It is your copy if this computer breaks.'),
      h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()),
        button(plan.needs_recovery ? 'Save recovery file, then connect' : 'Connect', event => (plan.needs_recovery ? QM.recoveryDialog(() => run(null)) : run(event.currentTarget)), 'primary')),
    ] : [h('p', null, 'None of the keys in this project can be switched automatically.'), kept(plan),
      h('div', {class: 'actions end'}, button('Close', () => dialog.close(), 'primary'))]), 'wide');
  };

  QM.disconnect = async (project, control) => {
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
      plan = await QM.load(`/api/keys/${key.id}/replace?key=${choice.value}`);
      area.replaceChildren(...QM.solid(plan ? [plan.changes.length ? changes(plan) : h('p', null, 'No file uses this key directly.'), kept(plan)] : []));
      write.disabled = !plan?.changes.length;
    };
    const choice = h('select', {onchange: show}, others.map(other => h('option', {value: other.id}, `${other.label} (${other.hint})`)));
    const dialog = QM.dialog(`Replace ${key.label}`, h('div', {class: 'stack'},
      QM.field('Write this key instead', choice), area,
      h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), write)), 'wide');
    await show();
  };

  QM.limitDialog = project => {
    const amount = (label, value) => h('input', {type: 'number', min: 0, step: '0.01', inputmode: 'decimal', value: value ?? '', placeholder: 'No limit', 'aria-label': label});
    const day = amount('Dollars per day', project.daily_limit_usd);
    const month = amount('Dollars per month', project.monthly_limit_usd);
    const number = control => (control.value === '' ? null : Number(control.value));
    const dialog = QM.dialog(`Spending limit for ${project.name}`, h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      if (await QM.act(event.submitter, () => QM.api(`/api/projects/${project.id}`, {paid_daily_cap_usd: number(day), paid_monthly_cap_usd: number(month)}, 'PATCH'), 'Saved')) dialog.close();
    }},
    h('p', {class: 'muted'}, 'Paid keys stop answering this project once it has spent this much. Requests without a known price are not counted.'),
    QM.field('Dollars per day', day), QM.field('Dollars per month', month),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Save'))), 'small');
  };
}
