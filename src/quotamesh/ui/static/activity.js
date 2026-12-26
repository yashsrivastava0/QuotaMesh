'use strict';
// What connected projects have used. Only counts and cost: never what was asked or answered.
{
  const {h, button} = QM;
  let page;
  let period;
  let days = 30;
  let metric = 'requests';
  let everyCall = false;
  let data = null; // the last answer, with the number of days it covers
  let problem = '';
  let loading = false;
  let again = false;
  let drawn = '';

  const RANGES = [[7, '7 days'], [30, '30 days'], [90, '90 days']];
  const RECENT = 12;
  const whole = value => (value || 0).toLocaleString('en');
  const money = (value, unknown) => QM.dollars(value || 0) + (unknown ? '+' : '');
  const date = (value, options) => new Date(value + 'T12:00:00Z').toLocaleDateString('en', {...options, timeZone: 'UTC'});
  const day = value => date(value, {month: 'short', day: 'numeric'});
  const visible = () => page?.isConnected;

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

  // A round number at or above the busiest day, so the gridlines read easily.
  function ceiling(top, cost) {
    if (!top) return cost ? 1 : 2;
    const power = 10 ** Math.floor(Math.log10(top));
    const max = [1, 2, 4, 6, 8, 10].find(step => step * power >= top) * power;
    return cost ? max : Math.max(max, 2);
  }

  // Sizes across are percentages and heights are pixels, so text stays sharp at every width.
  function chart(rows) {
    const cost = metric === 'cost';
    const value = row => (cost ? row.cost_usd || 0 : row.requests);
    const text = number => (cost ? QM.dollars(number) : whole(number));
    const amount = row => (cost ? money(row.cost_usd, row.unknown_cost) : QM.count(row.requests, 'request'));
    const top = Math.max(...rows.map(value), 0);
    const max = ceiling(top, cost);
    const step = 100 / rows.length;
    const gap = rows.length > 45 ? 0.15 : rows.length > 10 ? 0.2 : 0.3;
    const round = rows.length > 45 ? 1.5 : 4;
    const percent = number => number.toFixed(3) + '%';
    const average = rows.reduce((sum, row) => sum + value(row), 0) / rows.length;

    const figure = h('strong');
    const words = h('span');
    const rest = () => {
      figure.textContent = cost ? QM.dollars(average) : whole(Math.round(average * 10) / 10);
      words.textContent = cost ? 'a day on average' : 'requests a day on average';
    };
    rest();

    const bars = rows.map((row, index) => {
      const height = value(row) ? Math.max(value(row) / max * 144, 2) : 0;
      return QM.svg('rect', {class: 'bar', x: percent((index + gap) * step), y: (144 - height).toFixed(2),
        width: percent((1 - 2 * gap) * step), height: height ? (height + round).toFixed(2) : 0, rx: round});
    });
    let svg;
    const point = index => {
      svg.classList.toggle('hovering', index !== null);
      bars.forEach((bar, other) => bar.classList.toggle('on', other === index));
      if (index === null) return rest();
      figure.textContent = amount(rows[index]);
      words.textContent = date(rows[index].day, {weekday: 'short', month: 'short', day: 'numeric'});
    };
    const hits = rows.map((row, index) => {
      const hit = QM.svg('rect', {class: 'hit', x: percent(index * step), y: 0, width: percent(step), height: 150},
        QM.svg('title', {}, `${day(row.day)}: ${amount(row)}`));
      hit.addEventListener('pointerenter', () => point(index));
      return hit;
    });

    const last = rows.length - 1;
    const marks = rows.length <= 7 ? rows.map((row, index) => index) : [0, 0.25, 0.5, 0.75, 1].map(part => Math.round(part * last));
    const axis = marks.map(index => {
      const [at, anchor] = rows.length <= 7 ? [index + 0.5, 'middle']
        : index === 0 ? [0, 'start'] : index === last ? [rows.length, 'end'] : [index + 0.5, 'middle'];
      return QM.svg('text', {class: 'axis', x: percent(at * step), y: 168, 'text-anchor': anchor},
        rows.length <= 7 ? date(rows[index].day, {weekday: 'short'}) : day(rows[index].day));
    });

    svg = QM.svg('svg', {class: 'chart', width: '100%', height: 176, role: 'img',
      'aria-label': `${cost ? 'Cost' : 'Requests'} per day for the last ${rows.length} days, at most ${text(top)} in one day`},
    ...[6, 78, 150].map(y => QM.svg('line', {class: 'grid-line', x1: 0, x2: '100%', y1: y + 0.5, y2: y + 0.5})),
    QM.svg('svg', {x: 0, y: 6, width: '100%', height: 144}, ...bars), ...hits, ...axis);
    svg.addEventListener('pointerleave', () => point(null));

    const scale = QM.svg('svg', {class: 'scale', width: cost ? 54 : 40, height: 176, 'aria-hidden': 'true'},
      ...[[max, 10], [max / 2, 82], [0, 154]].map(([number, y]) => QM.svg('text', {class: 'axis', x: '100%', y, 'text-anchor': 'end'},
        number ? text(number) : '0')));

    return h('section', {class: 'panel chart-panel'},
      h('div', {class: 'panel-head'},
        h('p', {class: 'readout'}, figure, words),
        QM.segmented('Chart shows', [['requests', 'Requests'], ['cost', 'Cost']], metric, choice => { metric = choice; draw(); })),
      h('div', {class: 'plot'}, svg, scale),
      // The same figures for people who cannot see the bars.
      h('ul', {class: 'visually-hidden', 'aria-label': 'Per day'}, rows.filter(row => row.requests).map(row => h('li', null, `${day(row.day)}: ${amount(row)}`))));
  }

  function share(title, rows, name, open) {
    const top = Math.max(1, ...rows.map(row => row.requests));
    return h('section', {class: 'share'}, h('h2', {class: 'group-label'}, title),
      h('ul', {class: 'group'}, rows.length ? rows.map(row => h('li', null,
        h('div', {class: 'share-line'},
          h('span', {class: 'share-name'}, open(row) ? h('button', {type: 'button', class: 'link', onclick: open(row)}, name(row)) : name(row)),
          h('span', {class: 'share-count'}, QM.count(row.requests, 'request')),
          h('span', {class: 'share-cost'}, money(row.cost_usd, row.unknown_cost))),
        h('progress', {max: top, value: row.requests, 'aria-label': `${name(row)}: ${QM.count(row.requests, 'request')}`})))
        : h('li', {class: 'muted'}, 'Nothing in this period.')));
  }

  function recent(rows) {
    // Prefixed, so that other pages' styles for a key or a project never reach these cells.
    const columns = [['When', 'col-when'], ['Project', 'col-project'], ['Key', 'col-key'], ['Model', 'col-model'], ['Result', 'col-result'],
      ['Tokens in / out', 'col-tokens num'], ['Cost', 'col-cost num']];
    const line = row => {
      const cells = [
        QM.time(row.ts),
        row.project || 'Removed project',
        QM.key(row.key_id) ? h('button', {type: 'button', class: 'link', 'aria-label': `${row.key_label}, ${day(row.ts.slice(0, 10))} ${new Date(row.ts).toLocaleTimeString()}`, onclick: () => QM.openKey(row.key_id)}, row.key_label) : row.key_label || row.service_name,
        row.model || '',
        h('span', {class: 'status ' + (row.ok ? 'working' : 'rejected'), title: [row.outcome, row.status].filter(Boolean).join(' ') || undefined}, row.ok ? 'Answered' : 'Failed'),
        `${whole(row.input_tokens)} / ${whole(row.output_tokens)}`,
        row.cost_usd === null || row.cost_usd === undefined ? 'Unknown' : QM.dollars(row.cost_usd),
      ];
      return h('tr', null, cells.map((content, index) => h('td', {class: columns[index][1]}, content)));
    };
    return h('section', null, h('h2', {class: 'group-label'}, 'Recent calls'),
      h('div', {class: 'group'},
        h('div', {class: 'calls-wrap', tabindex: 0, role: 'region', 'aria-label': 'Recent calls'}, h('table', {class: 'calls'},
          h('thead', null, h('tr', null, columns.map(([words, name]) => h('th', {scope: 'col', class: name}, words)))),
          h('tbody', null, (everyCall ? rows : rows.slice(0, RECENT)).map(line)))),
        rows.length > RECENT && h('div', {class: 'more'}, button(everyCall ? 'Show fewer' : `Show all ${rows.length}`, () => { everyCall = !everyCall; draw(); }, 'quiet'))));
  }

  function body() {
    if (!data) {
      return problem ? h('div', {class: 'empty'}, h('h2', null, 'Activity could not be loaded'), h('p', null, problem),
        h('div', {class: 'actions'}, button('Try again', load, 'primary')))
        : h('p', {class: 'notice busy', role: 'status'}, 'Loading activity…');
    }
    const {totals} = data;
    if (!totals.requests) {
      return h('div', {class: 'panel empty'}, QM.icon('activity'), h('h2', null, 'Nothing to show yet'),
        h('p', null, `Nothing was counted in the last ${data.range} days. Connect a project and its requests appear here.`),
        h('div', {class: 'actions'}, button('Open Projects', () => QM.go('/projects', true), 'primary')));
    }
    const total = (words, figure) => h('div', {class: 'stat'}, h('span', null, words), h('strong', null, figure));
    return [
      problem && h('p', {class: 'notice bad'}, problem),
      h('div', {class: 'summary'},
        h('div', {class: 'panel stats'}, total('Requests', whole(totals.requests)), total('Cost', money(totals.cost_usd, totals.unknown_cost)),
          total('Tokens in', whole(totals.input_tokens)), total('Tokens out', whole(totals.output_tokens))),
        totals.unknown_cost > 0 && h('p', {class: 'hint'}, `${QM.count(totals.unknown_cost, 'request')} had no known price, so the real cost is higher.`)),
      chart(data.days),
      h('div', {class: 'shares'},
        share('By project', data.by_project, row => row.name || 'Removed project', () => null),
        share('By key', data.by_key, row => row.label || row.service_name, row => QM.key(row.id) && (() => QM.openKey(row.id)))),
      recent(data.recent),
    ];
  }

  function draw() {
    if (!visible()) return;
    const now = JSON.stringify([data, days, metric, everyCall, problem, QM.state.keys.map(key => key.id), Math.floor(Date.now() / 60000)]);
    if (now === drawn) return;
    drawn = now;
    QM.fill(period, QM.segmented('Period', RANGES, days, choice => { days = choice; draw(); load(); }));
    QM.fill(page, body());
  }

  QM.views['/activity'] = {
    title: 'Activity',
    mount(area) {
      // Both stay for as long as the page does, so new data never replays the page's entrance.
      period = h('div');
      page = h('div', {class: 'page-body activity'});
      drawn = '';
      area.append(QM.head('Activity', 'Requests and cost of your connected projects.', period), page);
    },
    update() { draw(); load(); },
  };
}
