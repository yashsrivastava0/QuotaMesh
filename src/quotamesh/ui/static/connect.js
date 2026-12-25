'use strict';
// Changing a project's files: connect it and undo that. Lines are shown first.
{
  const {h, button} = QM;
  const list = words => new Intl.ListFormat('en').format(words);

  const changes = QM.changes = plan => plan.changes.map(change => h('div', {class: 'file'}, h('h3', null, change.file),
    change.connected && h('p', {class: 'muted small'}, 'Connected, so the file stays as it is. QuotaMesh sends the new key from now on.'),
    h('ul', {class: 'lines'}, change.lines.map(line => [
      line.old !== null && h('li', {class: 'old'}, h('span', {class: 'visually-hidden'}, 'Before: '), line.old),
      h('li', {class: 'new'}, h('span', {class: 'visually-hidden'}, 'After: '), line.new)]))));

  const kept = QM.kept = plan => plan.kept.length > 0 && h('details', {open: !plan.changes.length},
    h('summary', null, plan.kept.length === 1 ? '1 key stays as it is' : `${plan.kept.length} keys stay as they are`),
    h('ul', {class: 'places'}, plan.kept.map(row => h('li', null, h('strong', null, keyName(row.label)), h('code', null, `${row.name} in ${row.file}`), h('span', null, row.reason)))));

  // A plan carries the saved name of a key, which is unique.
  const keyName = label => {
    const key = QM.state.keys.find(item => item.label === label);
    return key ? QM.name(key) : label;
  };

  // Places QuotaMesh could still take over: a switchable service, in a file that runs here.
  const open = (key, place) => place.env && !place.gone && !place.commented && !place.connected && !place.browser
    && QM.state.services.find(service => service.id === key.service)?.switches;
  QM.canConnect = project => Boolean(project.exists) && project.keys.some(entry => {
    const key = QM.key(entry.id);
    return key && entry.places.some(place => open(key, place));
  });
  QM.canConnectKey = key => QM.state.projects.find(project => project.owner && project.exists && key.places.some(place => place.project_id === project.id && open(key, place)));
  // Files with this key that "Change this key" can write to.
  QM.replaceable = key => QM.current(key).some(place => !place.commented && !place.connected && !place.code
    && QM.state.projects.some(project => project.id === place.project_id && project.exists));
  QM.siblings = key => QM.state.keys.filter(other => other.id !== key.id && other.enabled && other.service === key.service && other.owner === key.owner && !other.replaced_at && !QM.BROKEN.includes(other.state) && (!other.own_address || key.own_address));

  QM.connect = async (project, control) => {
    if (!project.owner) { QM.toast('Choose who pays for this project first.', true); return; }
    const plan = await QM.load(`/api/projects/${project.id}/connect`, control);
    if (!plan) return;
    const dialog = QM.dialog(`Connect ${project.name}`, steps(project, plan, () => dialog.close()), 'wide');
  };

  function steps(project, plan, close) {
    const names = list([...new Set(plan.changes.map(change => change.service_name))]);
    const {autostart} = QM.state.settings;
    const start = h('input', {type: 'checkbox', checked: true});
    const run = async control => {
      const done = await QM.act(control, async () => {
        const result = await QM.api(`/api/projects/${project.id}/connect`, {version: plan.version});
        if (autostart === false && start.checked) await QM.api('/api/settings', {autostart: true});
        close();
        return result;
      }, `${project.name} is connected. Restart the app so it reads its settings again.`);
      if (done) return;
      const now = await QM.load(`/api/projects/${project.id}/connect`); // a file changed meanwhile, so show it as it is now
      if (!now) return;
      const next = steps(project, now, close);
      box.replaceWith(next);
      next.querySelector('.primary').focus();
    };
    const box = h('div', {class: 'stack'}, plan.changes.length ? [
      h('p', null, `This project will get its ${names} key from QuotaMesh. When a key is empty, limited or rejected, the next key paid by ${project.owner} takes over.`),
      changes(plan), kept(plan),
      h('p', {class: 'notice'}, 'QuotaMesh has to be running whenever this project makes a call. Undo puts these lines back.'),
      autostart === false && h('label', {class: 'option'}, start, h('span', null, h('strong', null, QM.state.desktop ? 'Open QuotaMesh when I sign in' : 'Start QuotaMesh when I sign in'), h('span', {class: 'muted'}, QM.state.desktop ? QM.quietStart() : 'It runs in the background, without a window.'))),
      plan.needs_recovery && h('p', null, 'The real key leaves the file, so save a recovery file first. It is your copy if this computer breaks.'),
      h('div', {class: 'actions end'}, button('Cancel', close),
        button(plan.needs_recovery ? 'Save recovery file, then connect' : 'Connect', event => (plan.needs_recovery ? QM.recoveryDialog(() => run(null)) : run(event.currentTarget)), 'primary')),
    ] : [h('p', null, 'None of the keys in this project can be switched automatically.'), kept(plan),
      h('div', {class: 'actions end'}, button('Close', close, 'primary'))]);
    return box;
  }

  QM.disconnect = async (project, control) => {
    const sure = await QM.confirm(`Undo Connect for ${project.name}?`, 'Its files get their own keys back, exactly as they were. It will no longer switch keys by itself.', 'Undo Connect', false);
    if (!sure) return;
    let dialog = null;
    const undo = async (control, leave = false) => {
      const result = await QM.act(control, () => QM.api(`/api/projects/${project.id}/disconnect`, {leave}));
      if (!result) return;
      const again = dialog;
      dialog?.close();
      if (result.left.length && !leave) {
        dialog = QM.dialog(`${project.name} is still connected`, stuck(result.left, undo), 'wide');
        if (again) QM.toast('These lines are still left.', true);
      } else QM.toast(leave ? `${project.name} is no longer connected.`
        : result.missed.length ? `Undone, but some lines had been changed by hand in ${list(result.missed)}. Please check them.`
          : 'Undone. Restart the app so it reads its settings again.');
    };
    await undo(control);
  };

  // What Undo could not put back. A person can do it by hand, bring the file back, or give up.
  const stuck = (left, undo) => h('div', {class: 'stack'},
    h('p', null, 'QuotaMesh could not put these lines back. Change them by hand, or bring the file back, and try again.'),
    left.map(({file, why, lines}) => h('section', {class: 'part'}, h('h3', null, file), h('p', {class: 'muted'}, why),
      h('ul', {class: 'places'}, lines.map(({name, line, remove, key, label}) => {
        const saved = QM.key(key), called = saved ? QM.name(saved) : label;
        return h('li', null, h('strong', null, name),
          h('span', null, line && `Line ${line}. `, remove ? 'Take this line out.' : key ? `Put your own key back: ${called}.` : 'Put back what was there before.'),
          saved && button('Copy the key', event => QM.copyKey(saved, event.currentTarget), 'small', {'aria-label': `Copy ${called}`}));
      })))),
    h('p', {class: 'muted small'}, 'If you leave the lines as they are, the project no longer counts as connected.'),
    h('div', {class: 'actions end'}, button('Leave them as they are', event => undo(event.currentTarget, true)),
      button('Try again', event => undo(event.currentTarget), 'primary')));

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
    h('p', {class: 'muted small'}, QM.COUNTED),
    QM.field('Dollars per day', day), QM.field('Dollars per month', month),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Save'))), 'small');
  };
}
