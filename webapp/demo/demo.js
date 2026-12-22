'use strict';

// Installed only in /demo and exported HTML. Minimal, light, self-contained.
window.MetaEyeDemo = (() => {
  const byId = id => document.getElementById(id);
  const data = JSON.parse(byId('demo-data').textContent);
  const study = window.EpflStudy?.(data);
  const base = study ? 0 : new Date(2026, 11, 12, 14, 0, 0).getTime();
  const stamp = seconds => new Date(base + seconds * 1000).toISOString();
  const clock = at => study?.relativeTime(at) ?? new Date(at).toLocaleTimeString('zh-CN', {hour12: false});
  const samples = data.queries.map((q, i) => ({
    id: 'q' + i, url: q.image, label: q.label, camera: study ? '1 号机位' : '演示', modality: 'visible', scores: q.scores,
  }));
  const tracks = data.tracks.map(({camera, seconds, image, frame, start, end, segment, absolute, index: local}, index) => ({
    id: 't' + index, index, camera, camera_name: camera, name: camera,
    modality: 'visible', feature_status: 'ready', image_url: image, frame,
    start: stamp(start ?? seconds - 2), end: stamp(end ?? seconds + 2), snapshot_at: stamp(seconds),
    recording_id: study ? 'EPFL-0 / ' + (segment + 1) : 'DEMO-' + (index + 1),
    absolute, frame_index: local ?? seconds % 10 * 25,
  }));
  let count = tracks.length;
  const history = [];
  let current, selected, replay, tour;

  function setFrame(image, track) {
    delete image.dataset.pendingFrame;
    const src = tracks[track.index].frame;
    if (src) {
      image.src = src;
    } else {
      image.dataset.pendingFrame = track.index;
      image.src = 'data:image/svg+xml,' + encodeURIComponent(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 360 288"><rect width="360" height="288" fill="#111827"/><text x="180" y="146" text-anchor="middle" font-size="14" fill="#cbd5e1">画面载入中…</text></svg>');
    }
  }

  function figures(batch) {
    for (const [index, src] of batch) {
      tracks[index].frame = src;
      document.querySelectorAll(`img[data-pending-frame="${index}"]`).forEach(img => setFrame(img, tracks[index]));
    }
    data.remaining -= batch.length;
    study.progress();
  }

  function search(form) {
    const query = samples.find(q => q.id === form.get('query_id'));
    const start = form.get('start'), end = form.get('end');
    const eligible = tracks.slice(0, study ? tracks.length : count).filter(t => t.start < end && t.end >= start);
    const candidates = eligible.map(t => ({
      ...t, score: query.scores[t.index],
      snapshot_in_window: t.snapshot_at >= start && t.snapshot_at < end,
    })).filter(t => t.score >= Number(form.get('threshold'))).sort((a, b) => b.score - a.score);
    const result = {
      id: 'r' + (history.length + 1), start, end, query, image: query.url, created_at: new Date().toISOString(),
      searched: eligible.length, candidates, retained: candidates.length, gaps: [], gap_count: 0,
      coverage_count: eligible.length, reviews: {},
    };
    current = result;
    selected = null;
    history.unshift(result);
    return result;
  }

  function request(path, options) {
    const [url, params] = path.split('?');
    const filter = new URLSearchParams(params);
    switch (url) {
      case '/api/trajectory/search': return search(options.body);
      case '/api/trajectory/queries': return {items: history};
      case '/api/trajectory/timeline':
        return {latest_start: stamp(0), latest: stamp(data.duration ?? 120)};
      case '/api/trajectory/capture-status': return {};
      case '/api/trajectory/gallery': {
        const items = tracks.slice(0, count).reverse();
        if (study) items.sort((a, b) => b.snapshot_at.localeCompare(a.snapshot_at));
        const size = Number(filter.get('page_size'));
        const offset = (Number(filter.get('page') || 1) - 1) * size;
        const recordings = new Set(items.map(t => t.recording_id)).size;
        return {
          total: count, items: items.slice(offset, offset + size), page_size: size,
          summary: {recordings, ingested: count, tracklets: count, latest_at: items[0]?.snapshot_at},
        };
      }
      default: throw Error('演示模式仅使用内置样例。');
    }
  }

  function inspect(id, track) {
    current = history.find(r => r.id === id);
    selected = track;
    if (location.hash === '#trajectory') open();
    else location.hash = 'trajectory';
    window.scrollTo(0, 0);
  }

  function open() {
    current ??= history[0];
    const panel = byId('trace-demo');
    if (!current?.candidates.length) {
      panel.innerHTML = '<div class="empty"><h3>暂无结果</h3><a href="#search" class="button primary">回去找人</a></div>';
      return;
    }
    const order = [...current.candidates].sort((a, b) => a.start.localeCompare(b.start));
    const item = order.find(t => t.id === selected) || (study ? order[0] : current.candidates[0]);
    const labels = {confirmed: '是同一个人', rejected: '不是他', pending: '未核对'};
    const pct = Math.round(item.score * 100);
    panel.innerHTML = `<div class="section-line">
        <div class="page-title-group"><a href="#search" class="text-button">← 返回找人</a><h2>${esc(current.query.label)} · 找到 ${order.length} 处</h2></div>
        <span class="tag ${pct >= 72 ? 'ok' : 'cool'}">像 ${pct}%</span>
      </div>
      <div class="demo-layout" style="padding:0">
        <div>
          <div class="compare-frame"><img src="${current.image}" alt="要找的人"><img alt="监控带框画面"></div>
          <div class="section-line">
            <strong>${item.camera} · ${clock(item.start)} – ${clock(item.end)}</strong>
            <span class="tag">${labels[current.reviews[item.id] || 'pending']}</span>
          </div>
          <p class="help">黄框是系统框出来的人${item.snapshot_in_window ? '' : ' · 截图在时段外'}</p>
          <div class="tr-review">
            <button type="button" class="button primary" data-vote="confirmed">是同一个人</button>
            <button type="button" class="button quiet" data-vote="rejected">不是他</button>
            <button type="button" class="text-button" data-vote="pending">重置</button>
          </div>
        </div>
        <div>
          <h3 style="margin:0 0 6px;font-size:14px;color:var(--color-ink-2)">按时间切换</h3>
          <div id="demo-times"></div>
        </div>
      </div>`;
    setFrame(panel.querySelector('.compare-frame img:last-child'), item);
    for (const track of order) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'demo-time';
      btn.setAttribute('aria-pressed', track.id === item.id);
      const tPct = Math.round(track.score * 100);
      btn.innerHTML = `<img loading="lazy" decoding="async" src="${track.image_url}" alt="">
        <span><strong>${study ? clock(track.start) + ' – ' + clock(track.end) : track.camera + ' · ' + clock(track.snapshot_at)}</strong>
        <br><small>像 ${tPct}% · ${labels[current.reviews[track.id] || 'pending']}</small></span>`;
      btn.onclick = () => inspect(current.id, track.id);
      byId('demo-times').append(btn);
    }
    study?.trace(panel, item);
    panel.querySelectorAll('[data-vote]').forEach(btn => {
      btn.disabled = btn.dataset.vote === (current.reviews[item.id] || 'pending');
      btn.onclick = () => {
        current.reviews[item.id] = btn.dataset.vote;
        selected = item.id;
        open();
        const badge = byId('trace-demo').querySelector('.section-line .tag');
        if (badge) { badge.classList.remove('vote-pop'); void badge.offsetWidth; badge.classList.add('vote-pop'); }
      };
    });
  }

  function paintReplay() {
    const track = tracks[count - 1];
    setFrame(byId('demo-frame'), track);
    byId('demo-stamp').textContent = track.camera + ' · ' + clock(track.snapshot_at);
    byId('demo-count').textContent = `已拍到 ${count} / ${tracks.length}`;
    renderCameraTracks({items: tracks.slice(Math.max(0, count - 4), count).reverse()}, false, byId('demo-film'));
    byId('demo-replay').textContent = replay ? '暂停' : count === tracks.length ? '重放' : '继续';
    if (!byId('page-gallery').hidden) resumeCameraGallery?.();
    if (!byId('page-search').hidden) refreshRecentCamera();
  }

  function pauseReplay() {
    clearInterval(replay);
    replay = null;
    paintReplay();
  }

  function play() {
    if (replay) return pauseReplay();
    if (count === tracks.length) count = 1;
    replay = setInterval(() => {
      count = Math.min(count + (study ? Math.ceil(tracks.length / 12) : 1), tracks.length);
      if (count >= tracks.length) pauseReplay();
      else paintReplay();
    }, 680);
    paintReplay();
  }

  function select(index) {
    study?.highlight(index);
    document.querySelectorAll('#demo-people button').forEach((b, i) => b.setAttribute('aria-pressed', i === index));
    return setQuery(samples[index]);
  }

  function endTour() {
    clearTimeout(tour);
    if (tour && replay) pauseReplay();
    tour = null;
    byId('demo-go').textContent = '▶ 自动演示';
    byId('demo-go').className = 'button primary demo-go-btn';
    byId('demo-bar').hidden = true;
    byId('demo-step').textContent = '';
  }

  function guide() {
    if (tour) return endTour();
    byId('demo-go').textContent = '停止演示';
    byId('demo-go').className = 'button quiet demo-go-btn';
    byId('demo-bar').hidden = false;
    const steps = study ? study.guide(select, finishReplay) : [
      [3800, '① 摄像头自动拍下路过的人', () => {
        location.hash = 'devices';
        pauseReplay(); count = tracks.length; play();
      }],
      [3600, '② 自动整理进相册', () => { location.hash = 'gallery'; }],
      [2800, '③ 选一张想找的人', () => {
        location.hash = 'search';
        byId('home-window').value = 'latest';
        byId('home-window').dispatchEvent(new Event('change'));
        byId('home-threshold').value = '0.80';
        window.CameraSearch.syncThresholdPills?.();
        byId('search-advanced').open = false;
        select(0);
      }],
      [3000, '④ 点「开始找人」立刻出结果', () => byId('camera-search').click()],
      [4200, '⑤ 点开对比画面，一眼核对', () => byId('home-trace').click()],
    ];
    function advance() {
      const step = steps.shift();
      if (!step) return endTour();
      const stepEl = byId('demo-step');
      stepEl.textContent = step[1];
      stepEl.classList.remove('step-tick');
      void stepEl.offsetWidth;
      stepEl.classList.add('step-tick');
      step[2]();
      window.scrollTo(0, 0);
      tour = setTimeout(advance, step[0]);
    }
    advance();
  }

  function finishReplay() {
    count = tracks.length;
    clearInterval(replay);
    replay = null;
    if (!byId('page-devices').hidden) paintReplay();
  }

  function start() {
    state.status = {models: [], local_collection: false};
    state.initializing = false;
    window.MetaEyeDevice = {galleryVersion: () => data.sha, resolve: () => ({model_sha256: data.sha})};
    window.MetaEyeTrajectory = {open, inspect};
    window.MetaEyeRetention = {open: paintReplay};

    const devNav = document.querySelector('[data-nav="devices"]');
    if (devNav) devNav.textContent = '回放';

    byId('workbench-footer').textContent = '演示模式 · 刷新即重置';
    document.querySelector('.topbar-right').insertAdjacentHTML('beforeend',
      '<button type="button" class="button primary demo-go-btn" id="demo-go">▶ 自动演示</button>');
    byId('workspace').insertAdjacentHTML('afterbegin',
      '<div class="demo-bar" id="demo-bar" hidden><span id="demo-step" role="status"></span><button type="button" class="text-button" id="demo-stop-inline">退出引导</button></div>');

    byId('page-devices').insertAdjacentHTML('beforeend', `<div class="demo-layout panel">
      <div><img id="demo-frame" alt="摄像头回放"><div class="section-line"><strong id="demo-stamp"></strong>
      <button type="button" class="button primary" id="demo-replay"></button></div></div>
      <div><div class="section-line"><h2 id="demo-count" style="margin:0;font-size:16px"></h2><a class="text-button" href="#gallery">相册 →</a></div>
      <div id="demo-film" class="gallery-grid camera-grid"></div></div></div>`);
    byId('page-trajectory').insertAdjacentHTML('beforeend', '<div id="trace-demo" class="panel"></div>');
    byId('demo-replay').onclick = play;
    byId('demo-go').onclick = guide;
    byId('demo-stop-inline').onclick = endTour;
    endTour();

    document.addEventListener('click', e => {
      if (tour && e.isTrusted && !e.target.closest('#demo-go') && !e.target.closest('#demo-stop-inline')) endTour();
    }, true);

    byId('home-model').add(new Option('ADCA + TransReID', 'trajectory-cpu'));
    byId('home-window').querySelector('[value="recent"]')?.remove();
    byId('home-window').options[0].textContent = '全部 (2 分钟)';
    byId('home-start').value = '2026-12-12T14:00:00';
    byId('home-end').value = '2026-12-12T14:02:00';
    byId('home-threshold').value = '0.80';
    byId('home-threshold').step = '0.01';
    window.CameraSearch.syncThresholdPills?.();

    for (const id of ['gallery-source', 'camera-gallery-modality', 'record-source', 'search-gallery']) {
      const el = byId(id);
      while (el.options.length > 1) el.remove(1);
    }

    if (!study) {
      byId('query-meta-bar').insertAdjacentHTML('afterend', '<div id="demo-people"></div>');
      samples.forEach((q, i) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.title = q.label;
        btn.innerHTML = `<img src="${q.url}" alt="${esc(q.label)}">`;
        btn.onclick = () => select(i);
        byId('demo-people').append(btn);
      });
    }
    if (study) byId('query-image').loading = 'lazy';
    byId('query-detail').textContent = '换一个人';
    byId('query-detail').addEventListener('click', e => {
      e.stopImmediatePropagation();
      select((samples.indexOf(state.query) + 1) % samples.length);
    }, true);

    study?.mount(select);
    if (study) {
      window.addEventListener('hashchange', () => {
        if (!['#devices', '#gallery'].includes(location.hash) && count < tracks.length) finishReplay();
      });
    }
    document.addEventListener('drop', e => { e.stopImmediatePropagation(); e.preventDefault(); }, true);
    byId('image-dialog').addEventListener('close', () => byId('image-dialog').classList.remove('wide-frame'));
    document.querySelectorAll('[data-browse="camera"]').forEach(a => { a.href = '#gallery'; });
    syncAllPills();
    route();
    select(0);
  }

  function frame(track) {
    byId('image-dialog').classList.add('wide-frame');
    setFrame(byId('detail-image'), track);
    byId('detail-image').alt = '监控原画面';
    byId('dialog-title').textContent = track.camera + ' · ' + clock(track.snapshot_at);
  }

  return {
    start, request, frame, setFrame, figures,
    relativeTime: study?.relativeTime, formatTile: study?.formatTile,
    period: study?.period, renderMatches: study?.renderMatches,
  };
})();
