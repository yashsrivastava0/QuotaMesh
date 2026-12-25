'use strict';
// Copies of saved keys that nobody thinks of: chats with AI assistants, command histories, old commits.
{
  const {h, button} = QM;

  // Up to a minute, so the button says that something is happening.
  async function look(path, control) {
    const label = control.textContent;
    control.textContent = 'Looking…';
    try { return await QM.load(path, control, {}); } finally { control.textContent = label; }
  }

  const day = moment => new Date(moment).toLocaleDateString(undefined, {year: 'numeric', month: 'short', day: 'numeric'});

  // One key with the places it was found in, and the one step that helps for sure.
  const keyPart = (id, rows, close) => {
    const key = QM.key(id);
    if (!key) return null;
    return h('section', {class: 'part'}, h('h3', null, QM.name(key), ' ', h('code', {class: 'muted'}, key.hint)),
      key.replaced_at && h('p', {class: 'muted'}, 'You have replaced this key already.'),
      h('ul', {class: 'places'}, rows),
      h('div', {class: 'actions'},
        !key.replaced_at && button('Change this key…', () => { close(); QM.replaceKey(key, {leaked: true}); }),
        button('Details', () => { close(); QM.openKey(id); }, 'quiet')));
  };

  const ordinary = found => found.left_out > 0 && h('p', {class: 'muted small'},
    `${QM.count(found.left_out, 'short or common value')} could not be looked for, because the same text also appears by chance.`);

  // Broken and replaced keys are no danger any more, so the ones that work come first.
  const order = ids => [...ids].sort((a, b) => (QM.key(a)?.state === 'working' ? 0 : 1) - (QM.key(b)?.state === 'working' ? 0 : 1));

  async function lookForCopies(control) {
    const found = await look('/api/leftovers', control);
    if (!found) return;
    const byKey = new Map();
    for (const file of found.found) {
      for (const {id, times} of file.keys) {
        if (!byKey.has(id)) byKey.set(id, []);
        byKey.get(id).push(h('li', null, h('strong', null, file.kind === 'commands' ? `Commands you typed in ${file.tool}` : `Chats of ${file.tool}`),
          h('span', {class: 'path'}, file.file), h('span', null, `${times === 1 ? 'Once' : `${times} times`}, file changed ${QM.ago(file.changed)}`)));
      }
    }
    const dialog = QM.dialog('Copies of your keys', h('div', {class: 'stack'},
      byKey.size
        ? h('p', null, `${QM.count(byKey.size, 'key')} of yours ${byKey.size === 1 ? 'is' : 'are'} readable in ${QM.count(found.found.length, 'file')} on this computer. Delete the chat or the line there, or change the key, which always helps.`)
        : h('p', {class: 'notice good'}, found.keys ? `No copy of your keys in ${QM.count(found.files, 'file')} of AI assistants and command histories.` : 'There is no key to look for yet.'),
      order(byKey.keys()).map(id => keyPart(id, byKey.get(id), () => dialog.close())),
      !found.complete && h('p', {class: 'notice'}, 'There was not enough time for every file. The newest were read first.'),
      found.skipped.length > 0 && h('details', null, h('summary', null, `${QM.count(found.skipped.length, 'file')} not read`),
        h('ul', {class: 'places'}, found.skipped.map(row => h('li', null, h('strong', null, row.tool), h('span', {class: 'path'}, row.file), h('span', null, `${row.reason}.`))))),
      ordinary(found)), 'wide');
  }

  async function lookInCommits(project, control) {
    const found = await look(`/api/projects/${project.id}/history`, control);
    if (!found) return;
    const byKey = new Map();
    for (const row of found.found) {
      if (!byKey.has(row.key)) byKey.set(row.key, []);
      const same = row.oldest.commit === row.newest.commit;
      byKey.get(row.key).push(h('li', null, h('strong', null, row.file),
        h('span', null, same ? `Commit ${row.newest.commit.slice(0, 8)} on ${day(row.newest.date)}` : `From ${day(row.oldest.date)} (${row.oldest.commit.slice(0, 8)}) to ${day(row.newest.date)} (${row.newest.commit.slice(0, 8)})`),
        h('span', null, row.removed ? 'Taken out later, but the old commit still has it.' : 'The newest version of the file still has it.')));
    }
    const dialog = QM.dialog(`Old commits of ${project.name}`, h('div', {class: 'stack'},
      byKey.size
        ? h('p', null, `${QM.count(byKey.size, 'key')} of yours ${byKey.size === 1 ? 'is' : 'are'} in the history of this repository. Everyone who has a copy of it can read ${byKey.size === 1 ? 'it' : 'them'}, and taking the line out does not change that. Changing the key does.`)
        : found.complete && h('p', {class: 'notice good'}, 'No key that QuotaMesh knows is in the commits of this project.'),
      order(byKey.keys()).map(id => keyPart(id, byKey.get(id), () => dialog.close())),
      !found.complete && h('p', {class: 'notice'}, 'This history is too long to read all of it. The newest commits were read first.'),
      ordinary(found)), 'wide');
  }

  QM.checkupExtras = [...(QM.checkupExtras || []), (found, area) => found.git && button('Look in old commits', event => lookInCommits(QM.state.projects.find(project => project.id === found.id) || found, event.currentTarget))];

  // After the folders, who pays for them, the coding agents and what is read in the folders.
  QM.settingsSections.splice(4, 0, () => QM.state.keys.length > 0 && h('section', {class: 'card'},
    h('div', {class: 'card-head'}, h('div', null, h('h2', null, 'Copies of your keys'),
      h('p', {class: 'muted'}, 'Claude Code, Cursor, Codex, other AI assistants and your terminal keep what was typed or shown, often with keys in it. QuotaMesh looks for the keys it knows, only on this computer, and changes nothing.')),
    h('div', {class: 'actions'}, button('Look for copies', event => lookForCopies(event.currentTarget))))));
}
