'use strict';
// Files to take along: end dates for a calendar, a list for a client, everything for another program.
{
  const {h, button} = QM;

  // The desktop app asks where to save. A browser puts the file into the downloads.
  async function save(control, name, body, address) {
    if (QM.state.desktop) {
      const done = await QM.act(control, () => QM.api(`/api/desktop/${name}`, body), result => (result.saved ? 'Saved' : 'Nothing was saved'));
      return Boolean(done?.saved);
    }
    const file = await QM.act(control, async () => {
      const reply = await QM.request(address, address === '/api/passwords' ? body : undefined);
      return {name: /filename="([^"]+)"/.exec(reply.headers.get('content-disposition'))?.[1] || name, blob: await reply.blob()};
    }, 'Saved to your downloads');
    if (!file) return false;
    const url = URL.createObjectURL(file.blob);
    h('a', {href: url, download: file.name}).click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    return true;
  }

  QM.handover = (chosen = '') => {
    const {projects, owners} = QM.state;
    const option = (value, text) => h('option', {value, selected: value === chosen}, text);
    const what = h('select', {name: 'what'},
      h('optgroup', {label: 'One project'}, projects.map(project => option(`project ${project.id}`, project.name))),
      owners.length > 0 && h('optgroup', {label: 'Everything paid by'}, owners.map(owner => option(`owner ${owner}`, owner))));
    const send = (csv, control) => {
      const [, kind, value] = /^(\w+) (.*)$/.exec(what.value);
      const body = kind === 'project' ? {project: Number(value), csv} : {owner: value, csv};
      return save(control, 'handover', body, `/api/handover?${new URLSearchParams(body)}`).then(done => done && dialog.close());
    };
    const dialog = QM.dialog('List of accounts and keys', h('div', {class: 'stack'},
      h('p', null, 'For a client, a colleague who takes over, or yourself in a year: which services are used, whose account it is, who pays, and what ends when. It holds no key and no password.'),
      QM.field('For', what),
      h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()),
        button('Save as a table', event => send(true, event.currentTarget)),
        button('Save as a page to print', event => send(false, event.currentTarget), 'primary'))));
  };

  const everything = () => {
    const sure = h('input', {type: 'checkbox', required: true, name: 'understood'});
    const dialog = QM.dialog('Save everything as readable text', h('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      if (await save(event.submitter, 'passwords', {understood: true}, '/api/passwords')) dialog.close();
    }},
    h('p', null, 'One table with every key and password, to move to Bitwarden or another password manager. To keep a copy for yourself, save a recovery file instead: that one is encrypted.'),
    h('label', {class: 'option'}, sure, h('span', null, h('strong', null, 'I know that anyone who opens this file can read all of my keys'), h('span', {class: 'muted'}, 'Delete it as soon as you have imported it.'))),
    h('div', {class: 'actions end'}, button('Cancel', () => dialog.close()), h('button', {class: 'button primary'}, 'Save the file'))));
  };

  const line = (title, text, control) => h('li', {class: 'issue'}, h('div', {class: 'key-name'}, h('strong', null, title), h('span', {class: 'muted wrap'}, text)), control);

  QM.settingsSections.push(() => (QM.state.keys.length > 0 || QM.state.waved_off.length > 0) && h('section', {class: 'card'}, h('h2', null, 'Lists and files to take along'),
    h('ul', {class: 'rows'},
      line('End dates for your calendar', 'Keys, credit, certificates and models, with reminders 30 days, a week and a day before. Import the file again when dates change.',
        button('Save calendar file', event => save(event.currentTarget, 'calendar', {}, '/api/calendar'))),
      QM.state.projects.length + QM.state.owners.length > 0 && line('List of accounts and keys', 'For a client or a successor. Names and dates only.', button('Make a list…', () => QM.handover())),
      line('Everything as readable text', 'To move to another password manager.', button('Save everything…', everything)),
      QM.state.waved_off.length > 0 && line(QM.count(QM.state.waved_off.length, 'hidden notice'), 'Notices you marked as fine.',
        button('Show them again', event => QM.act(event.currentTarget, () => QM.api('/api/notices', undefined, 'DELETE'), 'They are back on Home'))))));
}
