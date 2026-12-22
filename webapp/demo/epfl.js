'use strict';

// EPFL cross-camera interactive study on the minimal light workbench.
window.EpflStudy = data => {
  const el = id => document.getElementById(id);
  const seconds = at => Date.parse(at) / 1000;
  const iso = value => new Date(value * 1000).toISOString();
  const two = num => String(num).padStart(2, '0');
  function time(value) {
    const tenths = Math.round(value * 10);
    return two(Math.floor(tenths / 600)) + ':' + two(Math.floor(tenths / 10) % 60) + '.' + tenths % 10;
  }
  function relativeTime(at) {
    const value = seconds(at);
    return value >= 0 && value <= data.duration ? time(value) : undefined;
  }
  function formatTile(track, stamp, label) {
    stamp.textContent = stamp.title = relativeTime(track.snapshot_at);
    label.textContent = label.title = track.camera;
  }
  function period() {
    const mode = el('home-window').value;
    if (mode !== 'custom') return [iso(0), iso(mode === 'latest' ? 30 : data.duration)];
    const from = el('ep-from').valueAsNumber, to = el('ep-to').valueAsNumber;
    if (!(0 <= from && from < to && to <= data.duration)) {
      throw Error(`请填写 0 到 ${data.duration} 秒内的时间。`);
    }
    return [iso(from), iso(to)];
  }

  let active = 0;
  function rectangle(node, [x, y, right, bottom]) {
    Object.assign(node.style, {
      left: x / 3.6 + '%', top: y / 2.88 + '%',
      width: (right - x) / 3.6 + '%', height: (bottom - y) / 2.88 + '%',
    });
  }
  function highlight(index) {
    active = index;
    const query = data.queries[index];
    const scene = data.scenes[query.scene];
    el('ep-scene').value = query.scene;
    if (typeof syncAllPills === 'function') syncAllPills();
    el('ep-view').src = scene.image;
    el('ep-view').alt = `1 号机位画面`;
    el('ep-status').textContent = '';
    const boxes = el('ep-boxes');
    boxes.replaceChildren();
    data.queries.forEach((q, i) => {
      if (q.scene !== query.scene) return;
      const area = document.createElement('span');
      area.className = 'ep-box' + (i === active ? ' picked' : '');
      rectangle(area, q.box);
      boxes.append(area);
    });
  }

  function bindSelection(select) {
    const stage = el('ep-stage'), draft = el('ep-draft');
    let drag;
    const clamp = n => Math.max(0, Math.min(1, n));
    function position(e) {
      const r = stage.getBoundingClientRect();
      return [clamp((e.clientX - r.left) / r.width) * 360, clamp((e.clientY - r.top) / r.height) * 288];
    }
    function extent(e) {
      const [x, y] = position(e);
      return [Math.min(x, drag.x), Math.min(y, drag.y), Math.max(x, drag.x), Math.max(y, drag.y)];
    }
    stage.onpointerdown = e => {
      if (e.button !== 0 || !e.isPrimary) return;
      if (el('demo-go').textContent === '停止演示') el('demo-go').click();
      const [x, y] = position(e);
      drag = {x, y, id: e.pointerId};
      stage.setPointerCapture(e.pointerId);
    };
    stage.onpointermove = e => {
      if (drag?.id !== e.pointerId) return;
      draft.hidden = false;
      rectangle(draft, extent(e));
    };
    stage.onlostpointercapture = stage.onpointercancel = () => { drag = null; draft.hidden = true; };
    stage.onpointerup = e => {
      if (drag?.id !== e.pointerId) return;
      const [x, y, r, b] = extent(e);
      draft.hidden = true;
      drag = null;
      const tap = r - x < 6 && b - y < 6;
      let best = -1, weight = 0;
      data.queries.forEach((q, i) => {
        if (q.scene !== data.queries[active].scene) return;
        const [l, t, right, bottom] = q.box;
        const overlap = Math.max(0, Math.min(right, r) - Math.max(l, x)) *
                        Math.max(0, Math.min(bottom, b) - Math.max(t, y));
        const iou = overlap / ((r - x) * (b - y) + (right - l) * (bottom - t) - overlap);
        const value = tap ? Number(x >= l && x <= right && y >= t && y <= bottom) : iou;
        if (value > weight) { weight = value; best = i; }
      });
      if (weight >= 0.12) select(best);
      else el('ep-status').textContent = '请点画面里的人，或拖框选人。';
    };
    el('ep-scene').onchange = e => select(data.queries.findIndex(q => q.scene === Number(e.target.value)));
  }

  function renderMatches(result, grid) {
    const {start, end, candidates, retained} = result;
    const order = [...candidates].sort((a, b) => a.start.localeCompare(b.start));
    el('home-summary').textContent = `找到 ${retained} 处 · ${relativeTime(start)} – ${relativeTime(end)}`;
    grid.replaceChildren();
    const line = el('ep-line');
    line.replaceChildren();
    line.hidden = !retained;
    el('ep-more').hidden = retained <= 6;
    el('ep-more').textContent = '看其余 ' + (retained - 6) + ' 处';
    if (!retained) {
      grid.innerHTML = '<div class="empty"><h3>没找到</h3><p>试试换个时间，或在「更多选项」调成「宽松」。</p></div>';
      return;
    }
    const span = seconds(end) - seconds(start);
    const bar = document.createElement('div');
    bar.className = 'ep-rail';
    order.forEach((item, idx) => {
      const tick = document.createElement('span');
      const left = Math.max(seconds(start), seconds(item.start));
      tick.style.left = (left - seconds(start)) / span * 100 + '%';
      tick.style.width = (Math.min(seconds(item.end), seconds(end)) - left) / span * 100 + '%';
      tick.style.setProperty('--i', idx);
      bar.append(tick);
    });
    line.append(bar);
    line.insertAdjacentHTML('beforeend', `<div class="ep-ticks"><span>${relativeTime(start)}</span>
      <span>${time(seconds(start) + span / 2)}</span><span>${relativeTime(end)}</span></div>`);
    function add(item, idx) {
      const pct = Math.round(item.score * 100);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ep-hit';
      btn.style.setProperty('--i', idx);
      btn.innerHTML = `<img loading="lazy" decoding="async" width="360" height="288" alt="0 号机位画面">
        <span class="match-score ${pct >= 72 ? 'high' : ''}">${pct}%</span>
        <strong>${relativeTime(item.start)} – ${relativeTime(item.end)}</strong>
        <small>0 号机位</small>`;
      window.MetaEyeDemo.setFrame(btn.querySelector('img'), item);
      btn.onclick = () => window.MetaEyeTrajectory.inspect(result.id, item.id);
      grid.append(btn);
    }
    order.slice(0, 6).forEach((item, i) => add(item, i));
    el('ep-more').onclick = () => { order.slice(6).forEach((item, i) => add(item, i)); el('ep-more').hidden = true; };
  }

  function trace(panel, item) {
    const list = el('demo-times');
    const selected = list.querySelector('[aria-pressed=true]');
    if (selected) list.scrollTop = selected.offsetTop - list.offsetTop - 70;
    panel.querySelector('.compare-frame').insertAdjacentHTML('beforebegin',
      '<div class="ep-camera-labels"><span>1 号机位（要找的人）</span><span>0 号机位（拍到的画面）</span></div>');
    if (item.snapshot_in_window === false) panel.querySelector('.help').classList.add('ep-warn');
  }

  function guide(select, finishReplay) {
    return [
      [2800, '① 在左边画面点选想找的人', () => {
        finishReplay();
        location.hash = 'search';
        el('home-window').value = 'latest';
        el('home-window').dispatchEvent(new Event('change'));
        el('home-threshold').value = '0.55';
        window.CameraSearch.syncThresholdPills?.();
        el('search-advanced').open = false;
        select(0);
      }],
      [3400, '② 点「开始找人」，在 0 号机位前 30 秒找到 3 处', () => el('camera-search').click()],
      [3200, '③ 点开结果，左右对比核对', () => el('home-trace').click()],
      [3000, '④ 切换下一处画面继续看', () => el('demo-times')?.children[1]?.click()],
      [3400, '⑤ 人多时看黄框，一眼确认', () => el('demo-times')?.children[2]?.click()],
    ];
  }

  function mount(select) {
    document.body.classList.remove('ep-preload');
    el('ep-loading')?.remove();
    document.body.classList.add('epfl');
    el('demo-frame').alt = '0 号机位回放';
    el('query-detail').textContent = '换一个人';
    el('home-results').querySelector('h2').textContent = '0 号机位 · 找到结果';
    el('recent-camera').querySelector('h2').firstChild.textContent = '0 号机位 · 抓拍 ';
    el('recent-camera').querySelector('h2').insertAdjacentHTML('afterend', '<span id="ep-progress"></span>');
    progress();
    el('home-threshold').value = '0.55';
    window.CameraSearch.syncThresholdPills?.();

    el('home-window').innerHTML = `<option value="latest">前 30 秒</option>
      <option value="all">全部 (${Math.round(data.duration)} 秒)</option>
      <option value="custom">自选秒数</option>`;
    el('home-window').addEventListener('change', () => {
      el('ep-dates').hidden = el('home-window').value !== 'custom';
    });
    el('home-dates').insertAdjacentHTML('afterend', `<div id="ep-dates" hidden>
      <label>开始（秒）<input id="ep-from" type="number" min="0" max="${data.duration}" step="0.1" value="0"></label>
      <label>结束（秒）<input id="ep-to" type="number" min="0" max="${data.duration}" step="0.1" value="30"></label></div>`);
    el('ep-dates').addEventListener('input', window.CameraSearch.reset);

    el('home-summary').insertAdjacentHTML('afterend', '<div id="ep-line" hidden></div>');
    el('home-matches').insertAdjacentHTML('afterend', '<button type="button" id="ep-more" class="text-button" hidden></button>');
    document.querySelector('.query-stage').insertAdjacentHTML('beforebegin', `
      <div class="seg-group ep-scene-pills" id="ep-scene-pills" role="group" aria-label="切换画面"></div>
      <select id="ep-scene" hidden aria-label="切换画面"></select>
      <div id="ep-stage"><img id="ep-view" draggable="false" alt=""><div id="ep-boxes"></div><span id="ep-draft" hidden></span></div>
      <p id="ep-status" role="status"></p>`);
    data.scenes.forEach((s, i) => {
      const sec = Math.round(s.index / 25);
      el('ep-scene').add(new Option(`第 ${sec} 秒`, i));
    });
    if (typeof bindPills === 'function') bindPills('ep-scene', 'ep-scene-pills');

    el('workbench-footer').innerHTML = `<a href="https://www.epfl.ch/labs/cvlab/data/data-pom-index-php/" target="_blank" rel="noopener">EPFL CVLab</a>
      <a href="https://www.epfl.ch/labs/cvlab/wp-content/uploads/2018/08/FleuretBLF08.pdf" target="_blank" rel="noopener">Fleuret 等，2008</a>`;
    el('recent-grid').insertAdjacentHTML('afterend', '<div class="ep-brief"><p>点左边画面里的人，再点「开始找人」试试看。</p></div>');
    bindSelection(select);
  }

  function progress() {
    const size = data.tracks.length;
    const node = el('ep-progress');
    if (node) node.textContent = data.remaining ? `画面载入中 ${size - data.remaining}/${size}` : '';
  }

  return {relativeTime, formatTile, period, mount, highlight, guide, renderMatches, trace, progress};
};
