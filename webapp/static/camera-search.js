'use strict';

// Compact preview of a saved trajectory query. Full evidence and review stay on the trace page.
window.CameraSearch = (() => {
  const field = id => document.getElementById(id);
  const base = '/api/trajectory';
  let revision = 0;
  let snapshot;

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
    const mode = field('home-window').value;
    if (mode === 'custom') {
      const start = new Date(field('home-start').value);
      const end = new Date(field('home-end').value);
      if (!(start < end)) throw new Error('请填写有效的起止时间。');
      return [start.toISOString(), end.toISOString()];
    }
    const now = Date.now();
    const start = new Date(now - 600000).toISOString();
    const end = new Date(now).toISOString();
    if (mode === 'recent') return [start, end];
    const params = new URLSearchParams({start, end, scope, modality, sha: info.model_sha256});
    const data = await api(base + '/timeline?' + params);
    if (!data.latest) throw new Error('当前模型和范围没有可查录像，请到轨迹追溯查看建库状态。');
    return [data.latest_start, data.latest];
  }

  function render(result) {
    snapshot = result;
    field('recent-camera').hidden = true;
    field('home-results').hidden = false;
    const grid = field('home-matches');
    grid.replaceChildren();
    const states = new Set(result.gaps.map(gap => gap.state));
    const reason = states.size === 1 && result.gaps.length === result.gap_count ?
      window.MetaEyeTrajectory.reason(result.gaps[0]?.state) : result.gap_count ? '部分时段不可查，请查看详情' : '';
    const status = result.retained ? result.retained + ' 个候选' + (result.retained > 6 ? '，展示前 6 个' : '') :
      result.coverage_count ? '没有达到阈值的候选' : reason || '没有符合搜索范围的机位';
    field('home-summary').textContent = formatTime(result.start) + ' 至 ' + formatTime(result.end) + ' · ' + status;
    for (const item of result.candidates.slice(0, 6)) {
      const tile = cameraTile({...item, camera_name: item.name || item.camera,
        image_url: base + '/tracks/' + encodeURIComponent(item.id) + '/image'}, false);
      const score = tile.querySelector('.feature-status');
      score.className = 'match-score';
      score.textContent = '相似度 ' + item.score.toFixed(3);
      if (!item.snapshot_in_window) score.textContent += ' · 代表帧在时段外';
      tile.onclick = () => window.MetaEyeTrajectory.inspect(result.id, item.id, state.query);
      grid.append(tile);
    }
    if (!field('page-search').hidden && matchMedia('(max-width: 620px)').matches) {
      field('home-results').scrollIntoView({block: 'start'});
    }
    field('home-trace').textContent = result.retained ? '查看完整轨迹与原帧 →' : '查看时段详情 →';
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
    button.textContent = '检索中…';
    try {
      const model = field('home-model').value;
      const scope = field('home-scope').value;
      const {id, modality} = state.query;
      const info = await window.MetaEyeDevice.resolve('home');
      if (!info) throw new Error('请在高级设置中检查模型和推理设备。');
      const [start, end] = await period(info, scope, modality);
      if (request !== revision) return;
      const data = new FormData();
      for (const [key, value] of Object.entries({model, scope, modality, query_id: id, start, end,
        threshold: threshold.value, device: info.requested})) data.set(key, value);
      const result = await api(base + '/search', {method: 'POST', body: data});
      if (request === revision) render(result);
    } catch (error) {
      if (request === revision) feedback.textContent = error.message;
    } finally {
      button.textContent = '开始检索';
      busy(false);
    }
  }

  field('home-reset').onclick = reset;
  field('home-trace').onclick = () => {
    if (snapshot) window.MetaEyeTrajectory.inspect(snapshot.id, null, state.query);
  };
  field('home-window').addEventListener('change', dates);
  for (const id of ['home-model','home-window','home-start','home-end','home-threshold','home-scope','home-device']) {
    field(id).addEventListener('change', reset);
  }
  field('home-model').addEventListener('change', () => {
    const model = field('home-model').value;
    const other = field('tr-model');
    if (!other.options.length && model) other.add(new Option(field('home-model').selectedOptions[0].text, model));
    if ([...other.options].some(option => option.value === model)) other.value = model;
    window.MetaEyeDevice.show('home');
  });
  return {reset, search};
})();
