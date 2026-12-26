'use strict';
// What connected projects have used. Only counts and cost: never what was asked or answered.
{
  const {h, button} = QM;
  let root;
  let days = 30;
  let metric = 'requests';
  let data = null; // the last answer, with the number of days it covers
  let problem = '';
  let loading = false;
  let again = false;
  let drawn = '';

  const RANGES = [[7, '7 days'], [30, '30 days'], [90, '90 days']];
  const whole = value => (value || 0).toLocaleString('en');
  const money = (value, unknown) => QM.dollars(value || 0) + (unknown ? '+' : '');
  const day = value => new Date(value + 'T12:00:00Z').toLocaleDateString('en', {month: 'short', day: 'numeric', timeZone: 'UTC'});
  const visible = () => root?.isConnected;

  // One request at a time. A change while one is running causes exactly one more.
  async function load() {
    if (loading) { again = true; return; }
    loading = true;
    try {
      do {
        again = false;
        const wanted = days;
        try {
          data = {...await QM.api(`/api/activity?days=${wanted}`), range: wanted};
          problem = '';
        } catch (error) {
          problem = error.message;
        }
      } while (again);
    } finally {
      loading = false;
    }
    if (visible()) draw();
  }

  function chart(rows) {
    const value = row => (metric === 'cost' ? row.cost_usd || 0 : row.requests);
    const text = number => (metric === 'cost' ? QM.dollars(number) : whole(number));
    const top = Math.max(...rows.map(value), 0);
    const step = 600 / rows.length;
    const lines = [20, 95, 170].map(y => QM.svg('line', {class: 'grid-line', x1: 0, x2: 600, y1: y, y2: y}));
    const bars = rows.map((row, index) => {
      const height = top ? value(row) / top * 150 : 0;
      return QM.svg('rect', {class: 'bar', x: (index * step + step * 0.15).toFixed(2), y: (170 - height).toFixed(2),
        width: (step * 0.7).toFixed(2), height: (height ? Math.max(height, 2) : 0).toFixed(2), rx: Math.min(4, step * 0.2).toFixed(2)},
      QM.svg('title', {}, `${day(row.day)}: ${metric === 'cost' ? text(value(row)) : QM.count(row.requests, 'request')}`));
    });
    const label = (x, y, words, anchor) => QM.svg('text', {class: 'axis', x, y, 'text-anchor': anchor}, words);
    return QM.svg('svg', {class: 'chart', viewBox: '0 0 600 200', role: 'img',
      'aria-label': `${metric === 'cost' ? 'Cost' : 'Requests'} per day for the last ${rows.length} days, at most ${text(top)} in one day`},
    ...lines, ...bars, label(0, 14, text(top), 'start'), label(0, 192, day(rows[0].day), 'start'), label(600, 192, day(rows[rows.length - 1].day), 'end'));
  }

  function bars(title, rows, name, open) {
    const top = Math.max(1, ...rows.map(row => row.requests));
    return h('section', {class: 'card'}, h('h2', null, title),
      rows.length ? h('ul', {class: 'bars'}, rows.map(row => h('li', null,
        h('div', {class: 'meter-head'}, h('span', null, open(row) ? h('button', {type: 'button', class: 'link', onclick: open(row)}, name(row)) : name(row)),
          h('span', {class: 'muted'}, `${QM.count(row.requests, 'request')}, ${money(row.cost_usd, row.unknown_cost)}`)),
        h('progress', {max: top, value: row.requests, 'aria-label': `${name(row)}: ${QM.count(row.requests, 'request')}`}))))
        : h('p', {class: 'muted'}, 'Nothing in this period.'));
  }

  function recent(rows) {
    const cell = (...children) => h('td', null, ...children);
    return h('section', {class: 'card'}, h('h2', null, 'Recent calls'),
      h('div', {class: 'table-wrap', tabindex: 0, role: 'region', 'aria-label': 'Recent calls'}, h('table', {class: 'calls'},
        h('thead', null, h('tr', null, ['When', 'Project', 'Key', 'Model', 'Result', 'Tokens in / out', 'Cost'].map(words => h('th', {scope: 'col'}, words)))),
        h('tbody', null, rows.map(row => h('tr', null,
          cell(QM.time(row.ts)),
          cell(row.project || 'Removed project'),
          cell(QM.key(row.key_id) ? h('button', {type: 'button', class: 'link', 'aria-label': `${row.key_label}, ${day(row.ts.slice(0, 10))} ${new Date(row.ts).toLocaleTimeString()}`, onclick: () => QM.openKey(row.key_id)}, row.key_label) : row.key_label || row.service_name),
          cell(row.model || ''),
          cell(h('span', {class: 'pill ' + (row.ok ? 'good' : 'bad'), title: [row.outcome, row.status].filter(Boolean).join(' ') || undefined}, row.ok ? 'Answered' : 'Failed')),
          cell(`${whole(row.input_tokens)} / ${whole(row.output_tokens)}`),
          cell(row.cost_usd === null || row.cost_usd === undefined ? 'Unknown' : QM.dollars(row.cost_usd))))))));
  }

  function body() {
    if (!data) {
      return problem ? h('div', {class: 'empty'}, h('h2', null, 'Activity could not be loaded'), h('p', null, problem),
        h('div', {class: 'actions center'}, button('Try again', load, 'primary')))
        : h('p', {class: 'notice busy', role: 'status'}, 'Loading activity…');
    }
    const {totals} = data;
    if (!totals.requests) {
      return h('div', {class: 'empty'}, h('h2', null, 'Nothing to show yet'),
        h('p', null, `Only projects connected to QuotaMesh are counted. Connect one and its requests appear here. Nothing was counted in the last ${data.range} days.`),
        h('div', {class: 'actions center'}, button('Open Projects', () => QM.go('/projects', true), 'primary')));
    }
    const total = (words, figure) => h('div', {class: 'stat'}, h('strong', null, figure), h('span', null, words));
    return [
      problem && h('p', {class: 'notice bad'}, problem),
      h('div', {class: 'stats'}, total('requests', whole(totals.requests)), total('cost', money(totals.cost_usd, totals.unknown_cost)),
        total('tokens in', whole(totals.input_tokens)), total('tokens out', whole(totals.output_tokens))),
      totals.unknown_cost > 0 && h('p', {class: 'muted small'}, `${QM.count(totals.unknown_cost, 'request')} had no known price, so the real cost is higher.`),
      h('section', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', null, 'Per day'),
        QM.segmented('Chart shows', [['requests', 'Requests'], ['cost', 'Cost']], metric, value => { metric = value; draw(); })),
      chart(data.days)),
      h('div', {class: 'grid-2'},
        bars('By project', data.by_project, row => row.name || 'Removed project', () => null),
        bars('By key', data.by_key, row => row.label || row.service_name, row => QM.key(row.id) && (() => QM.openKey(row.id)))),
      recent(data.recent),
    ];
  }

  function draw() {
    if (!visible()) return;
    const now = JSON.stringify([data, days, metric, problem, QM.state.keys.map(key => key.id), Math.floor(Date.now() / 60000)]);
    if (now === drawn) return;
    drawn = now;
    QM.fill(root,
      h('div', {class: 'page-head'}, h('div', null, h('h1', null, 'Activity'),
        h('p', {class: 'muted'}, 'Requests and cost of your connected projects.')),
      QM.segmented('Period', RANGES, days, value => { days = value; draw(); load(); })),
      body());
  }

  QM.views['/activity'] = {
    title: 'Activity',
    mount(area) { root = h('div', {class: 'stack'}); drawn = ''; area.append(root); },
    update() { draw(); load(); },
  };
}
