/* The console's own script (ADR-062): the charts, the tools above a table and a log, and what keeps a reader's
   place while a part of the page is asked for anew (ADR-064). It adds to pages that are whole without it; it reads and writes nothing of the strategy's. */
(function () {
  'use strict';

  function all(selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); }

  /* ── charts ─────────────────────────────────────────────────────────── */
  var IST = 'Asia/Kolkata';
  var day = new Intl.DateTimeFormat('en-GB', { timeZone: IST, day: 'numeric', month: 'short', year: 'numeric' });
  var short = new Intl.DateTimeFormat('en-GB', { timeZone: IST, day: 'numeric', month: 'short' });
  var month = new Intl.DateTimeFormat('en-GB', { timeZone: IST, month: 'short', year: '2-digit' });
  var figure = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 });  // grouped as the tiles are

  function ink(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

  function draw(el) {
    if (el.plot) { el.plot.destroy(); el.plot = null; }  // uPlot keeps every plot it made until told otherwise
    var data = JSON.parse(document.getElementById(el.dataset.chart).textContent);
    el.textContent = '';
    if (!data.x.length) { el.textContent = 'Nothing to plot yet.'; el.classList.add('empty'); return; }
    var slots = data.slots || data.labels.map(function (_, i) { return i; });
    var few = data.x.length < 40;
    var dashes = [undefined, [7, 4], [2, 3]];  // eight colours can be told apart: a ninth line has the first's, dashed
    var names = ['solid', 'dashed', 'dotted'];
    function turn(slot) { return Math.floor(slot / 8) % 3; }
    var series = [{ label: 'day', value: function (u, v) { return v == null ? '' : day.format(new Date(v * 1000)); } }];
    data.labels.forEach(function (label, i) {
      var colour = ink('--series-' + (slots[i] % 8 + 1));
      series.push({
        label: label, stroke: colour, width: 2, spanGaps: true, dash: dashes[turn(slots[i])],
        points: { show: few, size: 7, fill: colour },
        value: function (u, v) { return v == null ? '–' : figure.format(v); }
      });
    });
    var axis = { stroke: ink('--ink-2'), grid: { stroke: ink('--line'), width: 1 }, ticks: { show: false }, font: '12px ' + ink('--font') };
    var span = data.x[data.x.length - 1] - data.x[0];
    var name = span > 300 * 86400 ? month : short;
    el.plot = new uPlot({
      width: el.clientWidth || 900, height: 280, series: series,
      cursor: { points: { size: 9 }, drag: { x: false, y: false } },
      legend: {
        live: true, isolate: true,  // a press on a name leaves that line alone, and the next one brings all back
        markers: {
          width: 3, fill: 'transparent',
          stroke: function (u, i) { return i ? series[i].stroke : 'transparent'; },
          dash: function (u, i) { return i ? names[turn(slots[i - 1])] : 'solid'; }
        }
      },
      hooks: {  // with no pointer on the chart, the figures of its last day
        ready: [function (u) { u.setLegend({ idx: data.x.length - 1 }, false); }],
        setCursor: [function (u) { if (u.cursor.idx == null) { u.setLegend({ idx: data.x.length - 1 }, false); } }]
      },
      axes: [
        Object.assign({ size: 30, space: 70, values: function (u, ticks) { return ticks.map(function (t) { return name.format(new Date(t * 1000)); }); } }, axis),
        Object.assign({ size: 80, values: function (u, ticks) { return ticks.map(function (t) { return figure.format(t); }); } }, axis)
      ]
    }, [data.x].concat(data.series), el);
    all('[data-under="' + el.id + '"]').forEach(function (under) {  // what stands below it stands on the same days
      var box = el.plot.bbox, ratio = window.devicePixelRatio || 1;
      under.firstElementChild.style.marginLeft = box.left / ratio + 'px';
      under.firstElementChild.style.width = box.width / ratio + 'px';
    });
  }

  function drawAll() { if (window.uPlot) { all('[data-chart]').forEach(draw); } }

  /* ── the tools above a table ────────────────────────────────────────── */
  function applyTools(tools) {
    var wrap = document.getElementById(tools.dataset.tools);
    if (!wrap) { return; }
    var box = tools.querySelector('[data-filter]');
    var raw = tools.querySelector('[data-raw]');
    var rows = all('tbody tr', wrap).filter(function (r) { return !r.querySelector('td.empty'); });
    var asked = box ? box.value.trim().toLowerCase() : '';
    var shown = 0;
    rows.forEach(function (row) {
      var found = !asked || all('th, td', row).some(function (cell) {  // what it shows, and what the file has
        return [cell.dataset.shown || cell.textContent, cell.title].some(function (text) {
          return text.toLowerCase().indexOf(asked) >= 0;
        });
      });
      row.hidden = !found;
      if (found) { shown += 1; }
    });
    var count = tools.querySelector('[data-count]');
    count.textContent = (shown === rows.length ? '' : shown + ' of ') + rows.length + (rows.length === 1 ? ' row' : ' rows') +
      (shown === rows.length ? '' : ' shown');
    count.classList.toggle('partial', shown !== rows.length);
    var written = all('td[title]', wrap);
    raw.closest('.switch').hidden = written.length === 0;
    wrap.classList.toggle('raw', raw.checked);
    written.forEach(function (cell) {
      if (cell.dataset.shown === undefined) { cell.dataset.shown = cell.textContent; }
      cell.textContent = raw.checked ? cell.title : cell.dataset.shown;
    });
  }

  function bindTools() {
    all('[data-tools]').forEach(function (tools) {
      if (!tools.dataset.bound) {
        tools.dataset.bound = 'yes';
        tools.addEventListener('input', function () { applyTools(tools); });
      }
      applyTools(tools);
    });
  }

  /* ── the settings ───────────────────────────────────────────────────── */
  function bindSettings() {
    var bar = document.querySelector('[data-settings]');
    if (!bar) { return; }
    var find = bar.querySelector('[data-find]'), only = bar.querySelector('[data-only-changed]');
    var said = bar.querySelector('[data-edited]'), mine = bar.querySelector('[data-only-edited]');
    function apply() {
      var asked = find.value.trim().toLowerCase(), edited = 0;
      all('.setting[data-name]').forEach(function (row) {
        var field = row.querySelector('[data-was]'), out = row.querySelector('[name="take_out"]');
        var typed = field ? field.value.trim() !== field.dataset.was.trim() : Boolean(out && out.checked);
        row.classList.toggle('edited', typed);
        if (typed) { edited += 1; }
        var found = (row.dataset.name + ' ' + row.querySelector('.what').textContent).toLowerCase().indexOf(asked) >= 0;
        row.hidden = !(found && (!only.checked || row.classList.contains('changed') || typed) && (!mine || !mine.checked || typed));
      });
      all('.settings').forEach(function (card) {
        var rows = all('.setting[data-name]', card);
        card.hidden = rows.length > 0 && rows.every(function (row) { return row.hidden; });
      });
      if (said) { said.textContent = edited ? edited + (edited === 1 ? ' setting edited' : ' settings edited') : 'Nothing edited'; }
    }
    bar.hidden = false;
    document.addEventListener('input', apply);
    all('[data-go]').forEach(function (link) {  // to a field that was refused, whatever hides it
      link.addEventListener('click', function (event) {
        event.preventDefault();
        find.value = ''; only.checked = false;
        if (mine) { mine.checked = false; }
        apply();
        var field = document.getElementById(link.hash.slice(1)) || document.querySelector('[data-name="' + link.hash.slice(1) + '"]');
        if (field) { field.scrollIntoView({ block: 'center' }); field.focus({ preventScroll: true }); }
      });
    });
    window.addEventListener('pageshow', apply);  // a browser puts back what was typed when one goes back
    apply();
  }

  /* ── logs ───────────────────────────────────────────────────────────── */
  function atEnd(box) { return box.scrollHeight - box.scrollTop - box.clientHeight < 40; }
  function toEnd(box) { box.scrollTop = box.scrollHeight; }

  function bindEnds() {  // the button to the end is there for who is not at it
    all('[data-to-end]').forEach(function (button) {
      var box = document.getElementById(button.dataset.toEnd);
      if (!box) { return; }
      function offer() { button.hidden = atEnd(box); }
      if (!button.dataset.bound) {
        button.dataset.bound = 'yes';
        button.addEventListener('click', function () { toEnd(box); box.focus({ preventScroll: true }); });
        box.addEventListener('scroll', offer, { passive: true });
      }
      offer();
    });
  }

  function bindLog() {
    var tools = document.querySelector('[data-log]');
    if (!tools) { return; }
    var box = document.getElementById(tools.dataset.log), find = tools.querySelector('[data-log-find]');
    var only = tools.querySelector('[data-log-warnings]'), count = tools.querySelector('[data-log-count]');
    function apply() {
      var asked = find.value.trim().toLowerCase(), shown = 0, lines = all('span', box);
      lines.forEach(function (line) {
        line.hidden = (only.checked && !line.classList.contains('warn')) || (asked && line.textContent.toLowerCase().indexOf(asked) < 0);
        if (!line.hidden) { shown += 1; }
      });
      count.textContent = (shown === lines.length ? '' : shown + ' of ') + lines.length + ' lines' + (shown === lines.length ? '' : ' shown');
      count.classList.toggle('partial', shown !== lines.length);
      bindEnds();
    }
    tools.addEventListener('input', apply);
    box.addEventListener('grown', apply);
    apply();
  }

  function stream(pre) {
    var source = new EventSource(pre.dataset.stream);
    source.onmessage = function (event) {
      var follows = atEnd(pre);
      var line = document.createElement('span');
      line.textContent = event.data + '\n';
      if (/ (WARNING|ERROR|CRITICAL) /.test(event.data)) { line.className = 'warn'; }
      pre.appendChild(line);
      pre.dispatchEvent(new Event('grown'));
      if (follows) { toEnd(pre); }
      bindEnds();
    };
    source.addEventListener('done', function () { source.close(); window.location.reload(); });
  }

  /* ── a part that is asked for anew leaves the reader in place (ADR-064) ─ */
  var drawn = {}, places = {};

  function keepPlace(event) {
    var target = event.detail.target, selection = window.getSelection();
    var answer = event.detail.xhr && event.detail.xhr.responseText;
    if (!target || !target.id || !event.detail.shouldSwap || !target.hasAttribute('hx-trigger')) { return; }
    var copying = selection && !selection.isCollapsed && target.contains(selection.anchorNode);
    if (drawn[target.id] === answer || copying) { event.detail.shouldSwap = false; return; }  // nothing new, or it is being copied
    drawn[target.id] = answer;
    places = {};
    all('[id]', target).forEach(function (el) {
      if (el.scrollTop || el.scrollLeft || el.tagName === 'DETAILS' || el.hasAttribute('data-follow')) {
        places[el.id] = { top: el.scrollTop, left: el.scrollLeft, open: el.open, end: el.hasAttribute('data-follow') && atEnd(el) };
      }
    });
    all('[data-tools]', target).forEach(function (tools) {
      var box = tools.querySelector('[data-filter]'), raw = tools.querySelector('[data-raw]');
      places['tools ' + tools.dataset.tools] = { filter: box ? box.value : '', raw: raw.checked };
    });
  }

  function putBack() {
    all('[data-tools]').forEach(function (tools) {
      var was = places['tools ' + tools.dataset.tools], box = tools.querySelector('[data-filter]');
      if (!was) { return; }
      if (box) { box.value = was.filter; }
      tools.querySelector('[data-raw]').checked = was.raw;
    });
    bindTools();
    Object.keys(places).forEach(function (id) {
      var el = document.getElementById(id), was = places[id];
      if (!el) { return; }
      if (el.tagName === 'DETAILS') { el.open = was.open; }
      el.scrollLeft = was.left;
      if (was.end) { toEnd(el); } else { el.scrollTop = was.top; }
    });
    bindEnds();
  }

  /* ── the frame ──────────────────────────────────────────────────────── */
  function measureBand() {  // it can take more than one line: what sticks below it has to know
    var band = document.querySelector('.band');
    if (band) { document.documentElement.style.setProperty('--band', band.offsetHeight + 'px'); }
  }

  function showWhereWeAre() {  // in a row that scrolls sideways, the page and the tab that are open
    all('.side a.active, .tabs a.active').forEach(function (link) {
      var row = link.closest('.side, .tabs');
      if (row.scrollWidth > row.clientWidth) {
        row.scrollLeft += link.getBoundingClientRect().left - row.getBoundingClientRect().left - (row.clientWidth - link.offsetWidth) / 2;
      }
    });
  }

  function watchTheDay() {  // Today is of the day it was opened on, and says so once another has begun
    var note = document.querySelector('[data-new-day]');
    if (!note) { return; }
    var iso = new Intl.DateTimeFormat('en-CA', { timeZone: IST, year: 'numeric', month: '2-digit', day: '2-digit' });
    function look() { note.hidden = iso.format(new Date()) <= note.dataset.newDay; }
    look();
    setInterval(look, 30000);
    document.addEventListener('visibilitychange', look);
  }

  document.addEventListener('DOMContentLoaded', function () {
    drawAll();
    bindTools();
    bindSettings();
    bindLog();
    measureBand();
    showWhereWeAre();
    watchTheDay();
    all('[data-follow]').forEach(toEnd);
    all('[data-stream]').forEach(function (pre) { toEnd(pre); stream(pre); });
    all('details').forEach(function (d) { d.addEventListener('toggle', function () { all('[data-follow]', d).forEach(toEnd); bindEnds(); }, { once: true }); });
    bindEnds();
    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', drawAll);
    var width = window.innerWidth, waiting;
    window.addEventListener('resize', function () {
      if (window.innerWidth === width) { return; }
      width = window.innerWidth;
      measureBand();
      clearTimeout(waiting);
      waiting = setTimeout(drawAll, 150);
    });
  });
  document.addEventListener('htmx:beforeSwap', keepPlace);
  // settling puts back the classes an element came with, so what was set is set again after it
  ['htmx:afterSwap', 'htmx:afterSettle'].forEach(function (name) { document.addEventListener(name, putBack); });
  document.addEventListener('htmx:afterSettle', showWhereWeAre);
  document.addEventListener('htmx:historyRestore', function () { window.location.reload(); });
})();
