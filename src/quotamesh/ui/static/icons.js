'use strict';
// Small line icons, drawn on a 24 by 24 grid. This file loads before core.js, which shares it as QM.icon.
const qmSvg = (tag, attributes, ...children) => {
  const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name, value] of Object.entries(attributes || {})) element.setAttribute(name, value);
  element.append(...children);
  return element;
};

const qmIcon = (() => {
  const PATHS = {
    check: 'M5 12.5 10 17.5 19 7',
    x: 'M7 7l10 10M17 7 7 17',
    alert: 'M12 4 2.8 19.5h18.4ZM12 10v4M12 16.8h.01',
    info: 'M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17ZM12 11v5M12 8h.01',
    clock: 'M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17ZM12 7.5V12l3 2',
    key: 'M14.5 4a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11ZM10.5 13.5 4 20m2.5-2.5 2 2M15.8 8.2h.01',
    folder: 'M3.5 7.5A1.5 1.5 0 0 1 5 6h4.5l2 2.5H19a1.5 1.5 0 0 1 1.5 1.5v7.5A1.5 1.5 0 0 1 19 19H5a1.5 1.5 0 0 1-1.5-1.5Z',
    home: 'M4 11.5 12 5l8 6.5M6 10v9h4.5v-5h3v5H18v-9',
    activity: 'M3.5 12.5h4L10 6l4 12 2.5-5.5h4',
    devices: 'M3.5 5.5h12v9h-12ZM7 18.5h5M9.5 14.5v4M18 9h2.5v10H15v-1.5',
    phone: 'M8 3.5h8v17H8ZM11 17.5h2',
    settings: 'M4 8h9m4 0h3M4 16h3m4 0h9M15 5.8v4.4M9 13.8v4.4',
    user: 'M12 4.5a3.8 3.8 0 1 0 0 7.6 3.8 3.8 0 0 0 0-7.6ZM4.5 20c1.2-3.6 4-5 7.5-5s6.3 1.4 7.5 5',
    link: 'M10 14a4 4 0 0 0 5.7 0l3-3A4 4 0 0 0 13 5.3l-1.2 1.2M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.7l1.2-1.2',
    unlink: 'M13 5.3a4 4 0 0 1 5.7 5.7l-2 2M11 18.7A4 4 0 0 1 5.3 13l2-2M4 4l16 16',
    plus: 'M12 5v14M5 12h14',
    search: 'M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13ZM15.5 15.5 20 20',
    pin: 'M9 4h6l-1 6 3.5 3.5h-11L10 10ZM12 13.5V21',
    grid: 'M4 4h6.5v6.5H4ZM13.5 4H20v6.5h-6.5ZM4 13.5h6.5V20H4ZM13.5 13.5H20V20h-6.5Z',
    list: 'M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01',
    sun: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6 7 7M17 17l1.4 1.4M5.6 18.4 7 17M17 7l1.4-1.4',
    moon: 'M19.5 14.5A8 8 0 0 1 9.5 4.5a8 8 0 1 0 10 10Z',
    monitor: 'M3.5 5h17v11h-17ZM9 20h6M12 16v4',
    shield: 'M12 3.5 19 6v5.5c0 4.500-3 7.5-7 9-4-1.5-7-4.500-7-9V6Z',
    download: 'M12 4v11m-4.500-4.500L12 15l4.500-4.500M5 20h14',
    refresh: 'M19.5 12a7.500 7.500 0 1 1-2.200-5.300M19.500 4v4.500H15',
    copy: 'M9 9h10v11H9ZM15 9V4H5v11h4',
    keyboard: 'M3 6.500h18v11H3ZM7 10h.01M11 10h.01M15 10h.01M17.500 10h.01M8 14h8',
    swap: 'M7 7h12l-3-3M17 17H5l3 3',
    empty: 'M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17ZM8 12h8',
    spark: 'M13 3 5 13.500h6L10 21l8-10.500h-6Z',
    lock: 'M8 10.500V8a4 4 0 0 1 8 0v2.500M5.500 10.500h13V20h-13Z',
    database: 'M12 4c4 0 7 1.100 7 2.500S16 9 12 9 5 7.900 5 6.500 8 4 12 4ZM5 6.500v11C5 18.900 8 20 12 20s7-1.100 7-2.500v-11M5 12c0 1.400 3 2.500 7 2.500s7-1.100 7-2.500',
    external: 'M14 5h5v5M19 5l-8 8M17 14v5H5V7h5',
    chevron: 'M9.500 6 15.500 12l-6 6',
    back: 'M14.500 6 8.500 12l6 6',
    arrow: 'M5 12h14m-5-5 5 5-5 5',
  };
  return name => qmSvg('svg', {class: 'icon', viewBox: '0 0 24 24', 'aria-hidden': 'true', focusable: 'false'},
    qmSvg('path', {d: PATHS[name] || PATHS.info}));
})();
