'use strict';

// Compact home search + inline quick-compare modal for camera recordings.
window.CameraSearch = (() => {
  const field = id => document.getElementById(id);
  const base = '/api/trajectory';
  let revision = 0;
  let snapshot;

  function syncThresholdPills() {
    const val = Number(field('home-threshold').value);
    document.querySelectorAll('#threshold-pills .seg-btn').forEach(btn => {
      btn.setAttribute('aria-pressed', String(Math.abs(Number(btn.dataset.th) - val) < 0.005));
    });
    if (typeof updateIndicator === 'function') {
      requestAnimationFrame(() => updateIndicator(field('threshold-pills'), '.seg-btn[aria-pressed="true"]'));
    }
  }

  function reset() {
    revision++;
    snapshot = null;
    field('home-feedback').textContent = '';
    field('home-results').hidden = true;
    field('home-matches').replaceChildren();
    field('recent-camera').hidden = field('search-gallery').value !== 'camera';
    refreshRecentCamera();
  }

  function dates() {
    const custom = field('home-window').value === 'custom';
    field('home-dates').hidden = !custom;
    if (custom && !field('home-start').value) {
      for (const [id, offset] of [['home-start', 600000], ['home-end', 0]]) {
        const time = new Date(Date.now() - offset);
        field(id).value = new Date(time - time.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
      }
    }
  }

  async function period(info, scope, modality) {
    if (window.MetaEyeDemo?.period) return window.MetaEyeDemo.period();
    const mode = field('home-window').value;
    if (mode === 'custom') {
      const start = new Date(field('home-start').value);
      const end = new Date(field('home-end').value);
      if (!(start < end)) throw new Error('请选择正确的开始和结束时间。');
      return [start.toISOString(), end.toISOString()];
    }
    const now = Date.now();
    const start = new Date(now - 600000).toISOString();
    const end = new Date(now).toISOString();
    if (mode === 'recent') return [start, end];
    const params = new URLSearchParams({start, end, scope, modality, sha: info.model_sha256});
    const data = await api(base + '/timeline?' + params);
    if (!data.latest) throw new Error('还没有可查的监控录像。');
    return [data.latest_start, data.latest];
  }

  function openQuickCompare(result, item) {
    const dialog = field('quick-dialog');
    const scorePct = Math.round(item.score * 100);
    const camName = item.name || item.camera;
    field('quick-title').textContent = `${camName} · 像 ${scorePct}%`;
    field('quick-query-img').src = state.query?.url || (base + '/queries/' + encodeURIComponent(result.id) + '/image');
    field('quick-meta').textContent = `${formatTime(item.start)} – ${formatTime(item.end)}`;

    const mediaBox = field('quick-scene-media');
    const tabs = field('quick-media-tabs');
    const sceneLabel = field('quick-scene-label');
    const trackBase = base + '/tracks/' + encodeURIComponent(item.id);
    const hasFrame = Number.isInteger(item.frame_index);

    function showMedia(kind) {
      tabs.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.kind === kind)));
      mediaBox.replaceChildren();
      if (kind === 'clip') {
        sceneLabel.textContent = '附近录像';
        const video = document.createElement('video');
        video.controls = true;
        video.autoplay = true;
        video.src = trackBase + '/clip';
        video.onerror = () => {
          mediaBox.innerHTML = '<p class="help" style="color:#fff;padding:16px">暂无法播放录像片段</p>';
        };
        mediaBox.append(video);
        return;
      }
      const img = document.createElement('img');
      img.alt = camName;
      if (kind === 'frame') {
        sceneLabel.textContent = '带框原画面';
        img.src = trackBase + '/frame';
        img.onerror = () => { img.src = trackBase + '/image'; sceneLabel.textContent = '抓拍图'; };
      } else if (kind === 'original') {
        sceneLabel.textContent = '原始画面';
        img.src = trackBase + '/original-frame';
        img.onerror = () => { img.src = trackBase + '/image'; sceneLabel.textContent = '抓拍图'; };
      } else {
        sceneLabel.textContent = '抓拍图';
        img.src = trackBase + '/image';
      }
      mediaBox.append(img);
    }

    tabs.replaceChildren();
    const modes = hasFrame
      ? [['frame', '带框画面'], ['original', '原画面'], ['clip', '看视频']]
      : [['crop', '抓拍图']];
    for (const [kind, label] of modes) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'button quiet';
      btn.dataset.kind = kind;
      btn.textContent = label;
      btn.onclick = () => showMedia(kind);
      tabs.append(btn);
    }
    showMedia(modes[0][0]);

    const votes = field('quick-votes');
    function renderVotes() {
      const currentDecision = result.reviews?.[item.id] || 'pending';
      votes.replaceChildren();
      const defs = [
        ['confirmed', '是同一个人', 'button primary'],
        ['rejected', '不是他', 'button quiet'],
      ];
      for (const [decision, label, cls] of defs) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = cls;
        btn.textContent = currentDecision === decision ? '✓ ' + label : label;
        btn.disabled = currentDecision === decision;
        btn.onclick = async () => {
          btn.disabled = true;
          try {
            const next = await api(base + '/queries/' + encodeURIComponent(result.id) + '/review', {
              method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({track: item.id, decision}),
            });
            result.reviews = next.reviews;
            renderVotes();
            toast(decision === 'confirmed' ? '已标为同一个人' : '已排除');
          } catch (error) {
            toast(error.message);
            btn.disabled = false;
          }
        };
        votes.append(btn);
      }
    }
    renderVotes();

    field('quick-open-trace').onclick = () => {
      dialog.close();
      window.MetaEyeTrajectory.inspect(result.id, item.id, state.query);
    };
    if (!dialog.open) dialog.showModal();
  }

  function render(result) {
    snapshot = result;
    field('recent-camera').hidden = true;
    field('home-results').hidden = false;
    const grid = field('home-matches');
    grid.replaceChildren();
    if (window.MetaEyeDemo?.renderMatches) window.MetaEyeDemo.renderMatches(result, grid);
    else renderTiles(result, grid);
    if (!field('page-search').hidden && matchMedia('(max-width: 680px)').matches) {
      field('home-results').scrollIntoView({block: 'start'});
    }
    field('home-trace').hidden = Boolean(window.MetaEyeDemo && !result.retained);
    field('home-trace').textContent = result.retained ? '在轨迹与地图中查看 →' : '查看录像时间轴 →';
  }

  function renderTiles(result, grid) {
    const states = new Set(result.gaps.map(gap => gap.state));
    const reason = states.size === 1 && result.gaps.length === result.gap_count
      ? window.MetaEyeTrajectory?.reason?.(result.gaps[0]?.state)
      : result.gap_count ? '部分时段无录像' : '';
    const status = result.retained
      ? `找到 ${result.retained} 处` + (result.retained > 6 ? '（显示前 6 个）' : '')
      : result.coverage_count ? '没有找到很像的人' : reason || '这段时间没有录像';
    field('home-summary').textContent = `${status} · ${formatTime(result.start)} – ${formatTime(result.end)}`;
    if (!result.retained) {
      grid.innerHTML = '<div class="empty" style="grid-column:1/-1"><h3>没找到匹配</h3><p>试试换个时间，或在「更多选项」里调成「宽松」。</p></div>';
      return;
    }
    result.candidates.slice(0, 6).forEach((item, index) => {
      const tile = cameraTile({
        ...item,
        camera_name: item.name || item.camera,
        image_url: window.MetaEyeDemo ? item.image_url : base + '/tracks/' + encodeURIComponent(item.id) + '/image',
      }, false);
      tile.classList.add('stagger-in');
      tile.style.setProperty('--i', index);
      const pct = Math.round(item.score * 100);
      const score = tile.querySelector('.feature-status');
      score.className = 'match-score' + (pct >= 72 ? ' high' : '');
      score.textContent = pct + '%';
      tile.onclick = () => {
        if (window.MetaEyeDemo) window.MetaEyeTrajectory.inspect(result.id, item.id, state.query);
        else openQuickCompare(result, item);
      };
      grid.append(tile);
    });
  }

  async function search() {
    if (state.busy || queryUploading || state.initializing) return;
    if (!state.query) { field('query-file').click(); return; }
    const threshold = field('home-threshold');
    if (!threshold.validity.valid) {
      field('search-advanced').open = true;
      threshold.reportValidity();
      return;
    }
    reset();
    const request = revision;
    const button = field('camera-search');
    const feedback = field('home-feedback');
    busy(true);
    button.classList.add('is-loading');
    button.textContent = '正在找…';
    if (typeof pulseScan === 'function') pulseScan();
    try {
      const model = field('home-model').value;
      const scope = field('home-scope').value;
      const {id, modality} = state.query;
      const info = await window.MetaEyeDevice.resolve('home');
      if (!info) throw new Error('请在「更多选项」里检查模型。');
      const [start, end] = await period(info, scope, modality);
      if (request !== revision) return;
      const data = new FormData();
      for (const [key, value] of Object.entries({
        model, scope, modality, query_id: id, start, end,
        threshold: threshold.value, device: info.requested,
      })) data.set(key, value);
      const result = await api(base + '/search', {method: 'POST', body: data});
      if (request === revision) render(result);
    } catch (error) {
      if (request === revision) feedback.textContent = error.message;
    } finally {
      button.classList.remove('is-loading');
      button.textContent = '开始找人';
      busy(false);
    }
  }

  field('close-quick').onclick = () => field('quick-dialog').close();
  field('quick-dialog').addEventListener('click', event => {
    if (event.target === field('quick-dialog')) {
      const rect = field('quick-dialog').getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) {
        field('quick-dialog').close();
      }
    }
  });
  field('quick-dialog').addEventListener('close', () => {
    field('quick-scene-media').replaceChildren();
  });

  document.querySelectorAll('#threshold-pills .seg-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      field('home-threshold').value = btn.dataset.th;
      syncThresholdPills();
      reset();
    });
  });
  field('home-threshold').addEventListener('input', syncThresholdPills);
  syncThresholdPills();

  field('home-reset').onclick = reset;
  field('home-trace').onclick = () => {
    if (snapshot) window.MetaEyeTrajectory.inspect(snapshot.id, null, state.query);
  };
  field('home-window').addEventListener('change', dates);
  for (const id of ['home-model', 'home-window', 'home-start', 'home-end', 'home-threshold', 'home-scope', 'home-device']) {
    field(id).addEventListener('change', reset);
  }
  field('home-model').addEventListener('change', () => {
    const model = field('home-model').value;
    const other = field('tr-model');
    if (!other.options.length && model) other.add(new Option(field('home-model').selectedOptions[0].text, model));
    if ([...other.options].some(option => option.value === model)) other.value = model;
    window.MetaEyeDevice.show('home');
  });
  return {reset, search, syncThresholdPills};
})();
