'use strict';

window.MetaEyeTrajectory = (() => {
  const el = (id) => document.getElementById(id);
  const base = '/api/trajectory';
  const modes = {visible: '可见光', thermal: '热红外'};
  const decisions = {confirmed: '已确认', rejected: '已排除', pending: '待复核'};
  let setup = {models: [], bundles: [], links: [], cameras: []};
  let current = null;
  let selectedTrack = null;
  let initialized = false;
  let inheritedId = null;

  let restoringId = null;
  let imageRevision = 0;
  let queryRevision = 0;

  const reasons = {
    ready: '可检索', absent: '无录像记录', empty: '已处理，未生成行人图', recording: '正在录制',
    pending: '等待建库', processing: '正在建库', failed: '建库失败', incomplete: '录像中断',
    features: '待提取特征', version: '模型版本不匹配', unchecked: '版本未核对',
    expired: '资料已过期', partial: '部分行人图已过期', unknown: '录像时长未知',
  };
  let windowRequest = 0;
  let lastQuery = null;

  function resetResult() {
    el('tr-stale').hidden = true;
    queryRevision += 1;
    current = selectedTrack = null;
    el('tr-history').value = '';
    el('tr-query-image').removeAttribute('src');
    el('tr-query-preview').hidden = true;
    el('tr-result-summary').textContent = '';
    el('tr-result').replaceChildren();
    message('');
    map();
    return queryRevision;
  }

  function useImage(item, keepFile = false) {
    imageRevision += 1;
    restoringId = null;
    inheritedId = item?.id || null;
    resetResult();
    if (!keepFile) el('tr-photo').value = '';
    if (item) {
      el('tr-modality').value = item.modality;
      el('tr-inherited-img').src = item.url;
    } else {
      el('tr-inherited-img').removeAttribute('src');
    }
    el('tr-modality').disabled = Boolean(item);
    el('tr-photo').hidden = Boolean(item);
    el('tr-photo').labels[0].hidden = Boolean(item);
    if (initialized && !pendingInspection && !el('page-trajectory').hidden) showWindow();
    el('tr-photo').required = !item;
    el('tr-inherited').hidden = !item;
  }

  function removeImageParam() {
    const url = new URL(location.href);
    url.searchParams.delete('trimage');
    window.history.replaceState(null, '', url);
  }

  async function restoreImage() {
    const id = new URL(location.href).searchParams.get('trimage');
    if ((!restoringId && id === inheritedId) || (id && id === restoringId)) return;
    useImage(null);
    if (!id) return;
    restoringId = id;
    const revision = imageRevision;
    const stillHere = () => imageRevision === revision && location.hash === '#trajectory' &&
      new URL(location.href).searchParams.get('trimage') === id;
    try {
      const item = await api('/api/images/' + encodeURIComponent(id));
      if (stillHere()) useImage(item);
    } catch (error) {
      if (stillHere()) { removeImageParam(); useImage(null); toast(error.message); }
    } finally {
      if (imageRevision === revision) restoringId = null;
    }
  }

  function recentWindow() {
    const end = new Date();
    return [new Date(end.getTime() - 10 * 60 * 1000), end];
  }

  function updateWindow() {
    const custom = el('tr-window').value === 'custom';
    el('tr-dates').hidden = !custom;
    el('tr-start').disabled = el('tr-end').disabled = !custom;
    if (custom && !el('tr-start').value) {
      const [start, end] = recentWindow();
      el('tr-start').value = localInput(start);
      el('tr-end').value = localInput(end);
    }
  }

  function element(tag, value, className) {
    const node = document.createElement(tag);
    if (value) node.textContent = value;
    if (className) node.className = className;
    return node;
  }

  function format(value) {
    const date = new Date(value);
    return date.toLocaleString('zh-CN', {hour12: false});
  }

  function localInput(value) {
    const date = new Date(value);
    return new Date(date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
  }

  function message(value, error = false) {
    const node = el('tr-banner');
    node.textContent = value;
    node.classList.toggle('notice', Boolean(value));
    node.classList.toggle('error', error);
  }

  function options(id, entries, placeholder = null) {
    const select = el(id);
    const before = select.value;
    const items = entries.map(([value, label]) => new Option(label, value));
    if (placeholder) items.unshift(new Option(placeholder, ''));
    select.replaceChildren(...items);
    if (items.some((item) => item.value === before)) select.value = before;
  }

  function names(id) {
    return setup.cameras.find((camera) => camera.id === id)?.name || id;
  }

  function draw() {
    const canvas = el('tr-lines');
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!width || !height) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    if (!setup.plan) return;
    const context = canvas.getContext('2d');
    context.scale(ratio, ratio);
    context.strokeStyle = '#d17b08';
    context.lineWidth = 3;
    context.setLineDash([7, 6]);
    for (const [from, to] of current?.route_edges || []) {
      const a = setup.cameras.find((camera) => camera.id === from);
      const b = setup.cameras.find((camera) => camera.id === to);
      if (!a || !b) continue;
      context.beginPath();
      context.moveTo(a.x * width, a.y * height);
      context.lineTo(b.x * width, b.y * height);
      context.stroke();
    }
  }

  function cameraForm(camera) {
    el('tr-setup').open = true;
    el('tr-camera-id').value = camera.id;
    el('tr-camera-name').value = camera.name;
    el('tr-camera-mode').value = camera.modality;
    el('tr-x').value = (camera.x * 100).toFixed(2);
    el('tr-y').value = (camera.y * 100).toFixed(2);
    el('tr-point-help').textContent = camera.name + '的配置已填入下方表单。';
  }

  function map() {
    el('tr-panel-heading').textContent = setup.plan ? '机位与路线' : '出现记录';
    el('tr-map').hidden = !setup.plan && Boolean(current);
    const pins = el('tr-pins');
    el('tr-map-legend').hidden = !setup.plan || !current?.route_edges?.length;
    const active = current && findTrack(current, selectedTrack);
    pins.replaceChildren(...(setup.plan ? setup.cameras : []).map((camera) => {
      const button = element('button', camera.id, 'tr-pin');
      button.type = 'button';
      button.title = camera.name + ' · ' + modes[camera.modality];
      button.dataset.modality = camera.modality;
      button.style.left = (camera.x * 100) + '%';
      button.style.top = (camera.y * 100) + '%';
      button.setAttribute('aria-pressed', String(active?.camera === camera.id));
      button.addEventListener('click', (event) => {
        event.stopPropagation();
        if (current?.camera_counts.some((item) => item.camera === camera.id)) {
          changePage(current, {camera: camera.id, day: '', page: 1});
        }
        else cameraForm(camera);
      });
      return button;
    }));
    draw();
  }

  function setPlan(reload = false) {
    const plan = el('tr-plan');
    plan.hidden = !setup.plan;
    el('tr-map-empty').hidden = setup.plan;
    const hint = el('tr-point-help');
    hint.hidden = !setup.plan;
    hint.textContent = setup.plan ? '点击地图设置机位。' : '';
    if (setup.plan && (reload || !plan.getAttribute('src'))) plan.src = base + '/plan?v=' + Date.now();
    map();
  }

  function modelDownloads() {
    const model = setup.models.find(item => item.id === el('tr-model').value);
    for (const [id, file] of [['tr-download-model', 'inference.onnx'], ['tr-download-config', 'inference.json']]) {
      const anchor = el(id);
      anchor.hidden = !model?.downloads?.includes(file);
      if (!anchor.hidden) anchor.href = base + '/models/' + encodeURIComponent(model.id) + '/' + file;
      else anchor.removeAttribute('href');
    }
  }

  function uploadList(item) {
    const count = item.images > item.tracks ? '原有 ' + item.images + ' 张，保留 ' + item.tracks + ' 张（其余已过期）' :
      item.tracks ? item.tracks + ' 张行人图' : '未生成行人图';
    return names(item.camera) + ' · ' + format(item.start) + ' 至 ' + format(item.end) + ' · ' + count;
  }

  let inventoryRequest = 0;
  let resultRequest = 0;

  function pager(page, total, size, label, load) {
    const pages = Math.max(1, Math.ceil(total / size));
    const nav = element('nav', null, 'tr-review');
    nav.setAttribute('aria-label', label + '分页');
    for (const [name, number] of [['上一页', page - 1], ['下一页', page + 1]]) {
      if (number > page) nav.append(element('span', page + ' / ' + pages + ' 页', 'help'));
      const button = element('button', name, 'text-button');
      button.type = 'button';
      button.setAttribute('aria-label', label + name);
      button.disabled = number < 1 || number > pages;
      button.addEventListener('click', () => load(number));
      nav.append(button);
    }
    return nav;
  }

  function displayRecordings(data) {
    el('tr-bundles').replaceChildren(...data.bundles.map(item => {
      const row = element('li', item.source_name + ' · ' + uploadList(item));
      if (!item.versions?.length && item.tracks) row.append(element('p', '待提取特征', 'help'));
      for (const version of item.versions || []) {
        const device = version.device ? version.device.toUpperCase() + ' · ' + version.backend : '设备未记录';
        row.append(element('p', '索引 ' + version.model.slice(0, 12) + ' · ' + device, 'help'));
      }
      return row;
    }));
    el('tr-recording-total').textContent = '共 ' + data.bundle_total + ' 段录像';
    el('tr-recording-pages').replaceChildren();
    if (data.bundle_total <= data.bundle_size) return;
    const load = async (page) => {
      const request = ++inventoryRequest;
      try {
        const next = await api(base + '/bundles?page=' + page);
        if (request === inventoryRequest) displayRecordings(next);
      } catch (error) { if (request === inventoryRequest) message(error.message, true); }
    };
    el('tr-recording-pages').append(pager(data.bundle_page, data.bundle_total, data.bundle_size, '录像', load));
  }

  let selectedRange;
  function range() {
    if (el('tr-window').value === 'recent') return recentWindow().map(d => d.toISOString());
    return selectedRange || ['tr-start', 'tr-end'].map(id => new Date(el(id).value).toISOString());
  }

  function selectRange(start, end) {
    resetResult();
    fillWindow(start, end);
  }

  function fillWindow(start, end, snapshot = null) {
    el('tr-window').value = 'custom';
    updateWindow();
    selectedRange = [start, end];
    el('tr-start').value = localInput(start);
    el('tr-end').value = localInput(Math.ceil(new Date(end).getTime() / 1000) * 1000);
    showWindow(snapshot);
  }

  function drawWindow(data, start, end) {
    const target = data.latest || data.last_recorded;
    const latest = el('tr-latest');
    latest.hidden = !target;
    if (target) {
      latest.textContent = (data.latest ? '最近可查' : '最近录像') + ' · ' +
        (data.latest_start ? format(data.latest_start) + ' 至 ' : '') + format(target) + ' ↗';
      latest.onclick = () => selectRange(data.latest_start || new Date(new Date(target) - 600000).toISOString(), target);
    }
    el('tr-range').textContent = format(start) + ' — ' + format(end);
    const bars = el('tr-bars');
    const note = el('tr-interval');
    bars.replaceChildren();
    const labels = new Set();
    const lines = new Map();
    for (const item of data.intervals) {
      if (!lines.has(item.camera)) {
        const row = element('div', null, 'record-toolbar');
        const line = element('div', null, 'record-line');
        row.append(element('span', names(item.camera)), line);
        lines.set(item.camera, line);
        bars.append(row);
      }
      const label = reasons[item.state];
      labels.add(label);
      const button = element('button');
      button.type = 'button';
      button.dataset.kind = item.state;
      button.title = names(item.camera) + ' · ' + label + ' · ' + format(item.start) + ' — ' + format(item.end);
      button.setAttribute('aria-label', button.title);
      button.style.flexGrow = Math.max(1, new Date(item.end) - new Date(item.start));
      button.onclick = () => {
        if (['ready', 'partial'].includes(item.state)) selectRange(item.start, item.end);
        else note.textContent = button.title + (item.detail ? ' · ' + item.detail : '');
      };
      lines.get(item.camera).append(button);
    }
    note.textContent = (labels.size ? [...labels].join(' · ') : '没有符合搜索范围的机位') +
      (data.total > data.intervals.length ? ' · 仅显示前 300 段，请缩短时段' : '');
  }

  async function showWindow(snapshot = null) {
    const request = ++windowRequest;
    el('tr-latest').hidden = true;
    el('tr-bars').replaceChildren();
    el('tr-interval').textContent = '';
    el('tr-range').textContent = '读取录像时段…';
    try {
      const [start, end] = range();
      const params = new URLSearchParams({start, end, scope: el('tr-scope').value, modality: el('tr-modality').value});
      // Opening a saved query does not require allocating an inference model.
      const info = snapshot || await window.MetaEyeDevice.resolve('tr').catch(() => null);
      if (request !== windowRequest) return;
      if (info?.model_sha256) params.set('sha', info.model_sha256);
      const data = await api(base + '/timeline?' + params);
      if (request === windowRequest) {
        drawWindow(data, start, end);
        if (snapshot) {
          el('tr-overview').textContent = '当前录像覆盖 · 按原查询版本核对';
        } else if (info && setup.bundle_total) {
          el('tr-overview').textContent = '已入库 ' + setup.bundle_total + ' 段录像' +
            (data.latest ? '' : ' · 当前模型与搜索范围暂无可查行人图');
        } else if (!info && setup.models.length) {
          el('tr-overview').textContent = '未核对模型版本，请查看推理设备。';
        }
      }
    } catch (error) {
      if (request === windowRequest) el('tr-range').textContent = error.message;
    }
  }

  async function repeatQuery() {
    const source = current;
    const button = el('tr-again');
    button.disabled = true;
    try {
      const image = await fetch(base + '/queries/' + source.id + '/image');
      if (!image.ok) throw new Error('原查询图不可用，请重新上传。');
      const data = new FormData();
      data.set('file', await image.blob(), 'query.jpg');
      for (const key of ['model', 'modality', 'threshold', 'scope', 'start', 'end']) data.set(key, source[key]);
      if (lastQuery?.id === source.id && lastQuery.recent) {
        const [start, end] = recentWindow();
        data.set('start', start.toISOString());
        data.set('end', end.toISOString());
      }
      data.set('device', source.runtime?.requested || 'auto');
      if (current !== source) return;
      message('正在重新查询…');
      const result = await api(base + '/search', {method: 'POST', body: data});
      if (current !== source) return;
      if (lastQuery?.id === source.id) lastQuery.id = result.id;
      showWindow();
      message('');
      render(result);
      await history();
      if (current === result) el('tr-history').value = result.id;
    } catch (error) { message(error.message, true); }
    finally { button.disabled = false; }
  }

  async function refresh(reloadMap = false, deferWindow = false) {
    setup = await api(base + '/setup');
    options('tr-model', setup.models.map((model) => [model.id, model.name + ' · ' + model.stage]), '选择检索模型');
    if (!el('tr-model').value && setup.models.length) el('tr-model').value = setup.models[0].id;
    modelDownloads();
    const cameras = setup.cameras.map((camera) => [camera.id, camera.name + ' · ' + camera.id]);
    options('tr-from', cameras, '请选择');
    options('tr-to', cameras, '请选择');
    el('tr-links').replaceChildren(...setup.links.map((link) => element('li', names(link.source) +
      (link.bidirectional ? ' ↔ ' : ' → ') + names(link.target) + ' · ' + link.min_seconds + '–' + link.max_seconds + ' 秒')));
    inventoryRequest += 1;
    displayRecordings(setup);

    setPlan(reloadMap);
    let overview;
    if (!setup.models.length) overview = '请先登记建库使用的人物比对模型。';
    else if (!setup.bundle_total) overview = '等待首段录像入库，或在下方导入录像索引。';
    else if (setup.searchable_total === 0) overview = '暂无可查录像。请核对录像索引是否有与现有模型匹配的行人特征。';
    else if (Number.isInteger(setup.searchable_total)) {
      overview = '可查录像 ' + setup.searchable_total + ' 段' + (setup.models.length > 1 ? '（全部就绪模型）' : '');
    } else overview = '已入库录像 ' + setup.bundle_total + ' 段';
    el('tr-overview').textContent = overview;
    if (current) el('tr-stale').hidden = false;
    if (!deferWindow) showWindow();
  }

  async function history() {
    const data = await api(base + '/queries');
    options('tr-history', data.items.map((item) =>
      [item.id, format(item.created_at) + ' · ' + format(item.start) + ' 至 ' + format(item.end)]), '选择历史任务');
  }

  function findTrack(result, id) {
    return result.candidates.find(item => item.id === id) || result.route_items.find(item => item.id === id);
  }

  function pageParams(result, changes = {}) {
    const values = Object.assign({page: result.page, day: result.day, camera: result.camera,
      route_page: result.route_page, gap_page: result.gap_page}, changes);
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(values)) if (value) params.set(key, value);
    return '?' + params;
  }

  async function changePage(result, changes) {
    const request = ++resultRequest;
    try {
      const next = await api(base + '/queries/' + result.id + pageParams(result, changes));
      if (request === resultRequest && current === result) render(next);
    } catch (error) { if (request === resultRequest && current === result) message(error.message, true); }
  }

  function candidateFilter(result, key, label, entries) {
    const field = element('label', label);
    const select = element('select');
    select.append(new Option('全部', ''), ...entries.map(([value, name]) => new Option(name, value)));
    select.value = result[key] || '';
    select.addEventListener('change', () => changePage(result, {[key]: select.value, page: 1}));
    field.append(select);
    return field;
  }

  function describe(track) {
    return track.name + ' · ' + modes[track.modality] + ' · ' + format(track.start) + ' 至 ' + format(track.end) +
      ' · 相似度 ' + track.score.toFixed(3);
  }

  function reviewButton(result, track, decision, title) {
    const control = element('button', title, 'button quiet');
    control.type = 'button';
    control.disabled = (result.reviews[track.id] || 'pending') === decision;
    control.addEventListener('click', async () => {
      control.disabled = true;
      try {
        const next = await send('/queries/' + result.id + '/review' + pageParams(result), {track: track.id, decision}, 'POST');
        if (current === result) render(next, track.id);
        else if (current?.id === result.id) changePage(current, {});
      } catch (error) {
        message(error.message, true);
        control.disabled = false;
      }
    });
    return control;
  }

  function localEvidence(track) {
    const group = element('div', null, 'tr-local-evidence');
    const content = element('div');
    const toolbar = element('div', null, 'tr-review');
    const basePath = base + '/tracks/' + encodeURIComponent(track.id);
    const items = [
      {title: '查看原始整帧', route: '/original-frame', tag: 'img'},
      {title: '查看带框原帧', route: '/frame', tag: 'img'},
      {title: '回放附近片段', route: '/clip', tag: 'video'}
    ];
    for (const item of items) {
      const button = element('button', item.title, 'button quiet');
      button.type = 'button';
      toolbar.append(button);
      button.addEventListener('click', () => {
        const player = element(item.tag);
        if (item.tag === 'video') {
          player.controls = true;
          player.autoplay = true;
        } else {
          player.alt = item.title;
        }
        const status = element('p', '正在读取本地原录像…', 'help');
        player.addEventListener(item.tag === 'video' ? 'loadedmetadata' : 'load', () => status.remove());
        player.addEventListener('error', () => {
          status.textContent = '读取失败。请检查原录像是否在本机，并稍后重试。';
          player.hidden = true;
        });
        content.replaceChildren(status, player);
        player.src = basePath + item.route;
      });
    }
    group.append(toolbar, content);
    return group;
  }

  function render(result, selected = result.candidates[0]?.id) {
    if (current?.id !== result.id) el('tr-stale').hidden = true;
    current = result;
    selectedTrack = selected;
    el('tr-query-preview').hidden = Boolean(inheritedId);
    el('tr-query-image').src = base + '/queries/' + result.id + '/image';
    const panel = el('tr-result');
    const summary = el('tr-result-summary');
    const counts = '已比对 ' + result.searched + ' 个行人片段，' + result.matched + ' 个达到阈值。';
    if (summary.textContent !== counts) summary.textContent = counts;
    panel.replaceChildren(element('p', '本次查询时段　' + format(result.start) + ' 至 ' + format(result.end), 'help'));
    if (result.retained < result.matched) {
      panel.append(element('p', '这条旧查询保存了其中 ' + result.retained +
        ' 个候选。重新查询可复核当前图库内的全部匹配。', 'help'));
    }

    if (result.runtime) {
      const runtime = element('details', null, 'options');
      runtime.append(element('summary', '本次推理详情'), element('p', window.MetaEyeDevice.format(result.runtime), 'help'));
      panel.append(runtime);
    }
    if (result.gap_count) {
      const coverage = element('details');
      coverage.open = result.gap_page > 1 || !result.coverage_count;
      coverage.append(element('summary', '时段说明 · ' + result.gap_count + ' 处'));
      const list = element('ul', null, 'tr-index-list');
      list.append(...result.gaps.map((gap) => element('li', names(gap.camera) + ' · ' +
        format(gap.start) + ' 至 ' + format(gap.end) + ' · ' + (reasons[gap.state] || '旧查询未记录原因'))));
      coverage.append(list);
      if (result.gap_count > result.page_size) coverage.append(pager(result.gap_page, result.gap_count,
        result.page_size, '缺口', page => changePage(result, {gap_page: page})));
      panel.append(coverage);
    }
    if (!result.coverage_count && !result.gap_count) {
      panel.append(element('p', '没有符合所选模态的机位，请检查搜索范围。', 'muted'));
    }

    if (result.route.length) {
      const timeline = element('ol', null, 'tr-timeline');
      timeline.start = (result.route_page - 1) * result.page_size + 1;
      for (const track of result.route_items) {
        const id = track.id;
        const row = element('li');
        const button = element('button', describe(track), 'text-button');
        button.type = 'button';
        button.addEventListener('click', () => render(result, id));
        row.append(button);
        timeline.append(row);
      }
      panel.append(element('h3', result.route_total > 1 ? '可能经过顺序' : '单点路线'), timeline);
      if (result.route_total === 1) panel.append(element('p', '要串联更多机位，请核对相邻机位和通行时间配置。', 'help'));
      if (result.route_total > result.page_size) panel.append(pager(result.route_page, result.route_total,
        result.page_size, '路线', page => changePage(result, {route_page: page})));
    } else if (result.coverage_count) {
      panel.append(element('p', '这一时段暂无满足条件的可用候选。', 'muted'));
    }

    const track = findTrack(result, selected);
    if (track) {
      const card = element('div', null, 'tr-evidence');
      const image = element('img');
      image.src = base + '/tracks/' + track.id + '/image';
      image.alt = track.name + '的行人证据截图';
      image.addEventListener('error', () => image.replaceWith(element('p', '该证据图已不可用，请核对录像保留情况。', 'help')));
      const description = element('div');
      description.append(element('strong', describe(track)),
        element('p', track.source_name + ' · 截图位于录像第 ' + track.offset.toFixed(2) + ' 秒', 'help'),
        element('p', '复核状态 · ' + decisions[result.reviews[track.id] || 'pending'], 'help'));
      const controls = element('div', null, 'tr-review');
      controls.append(reviewButton(result, track, 'confirmed', '确认候选'),
        reviewButton(result, track, 'rejected', '排除候选'),
        reviewButton(result, track, 'pending', '恢复待复核'));
      description.append(controls);
      if (track.snapshot_at) {
        const timing = track.snapshot_in_window ? '' : '（片段与查询时段重叠，代表帧在时段外）';
        description.append(element('p', '截图时间 ' + format(track.snapshot_at) + timing, 'help'));
      }
      if (Number.isInteger(track.frame_index)) {
        description.append(element('p', '段内帧序号 ' + track.frame_index + '（从 0 计）', 'help'),
          localEvidence(track));
      }
      card.append(image, description);
      panel.append(card);
    }

    if (result.retained) {
      panel.append(element('h3', '相似候选'));
      const filters = element('div', null, 'tr-pair');
      filters.append(candidateFilter(result, 'day', '代表帧日期（北京时间）', result.days.map(
        item => [item.day, item.day + ' · ' + item.total + ' 段'])),
        candidateFilter(result, 'camera', '机位', result.camera_counts.map(
        item => [item.camera, names(item.camera) + ' · ' + item.total + ' 段'])));
      panel.append(filters, element('p', '当前筛选共 ' + result.filtered + ' 个候选', 'help'));
      const list = element('div', null, 'tr-candidates');
      result.candidates.forEach((candidate, index) => {
        const rank = (result.page - 1) * result.page_size + index + 1;
        const button = element('button', rank + '. ' + describe(candidate) + ' · ' +
          decisions[result.reviews[candidate.id] || 'pending'], 'text-button');
        button.type = 'button';
        button.addEventListener('click', () => render(result, candidate.id));
        list.append(button);
      });
      panel.append(list);
      if (result.filtered > result.page_size) panel.append(pager(result.page, result.filtered, result.page_size,
        '候选', page => changePage(result, {page})));
    }
    map();
  }

  function send(path, object, method = 'PUT') {
    return api(base + path, {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(object)});
  }

  function form(id, submit) {
    el(id).addEventListener('submit', async (event) => {
      event.preventDefault();
      const node = event.currentTarget;
      const button = node.querySelector('button[type="submit"]');
      button.disabled = true;
      try { await submit(new FormData(node), node); }
      catch (error) { message(error.message, true); }
      finally { button.disabled = false; }
    });
  }

  let taskTimer;
  async function recovery(action) {
    clearTimeout(taskTimer);
    const panel = el('tr-recovery');
    const buttons = panel.querySelectorAll('button');
    const status = el('tr-task');
    buttons.forEach(button => button.disabled = true);
    let running = false;
    try {
      const body = {action};
      if (action === 'reindex') {
        const info = await window.MetaEyeDevice.resolve('tr');
        if (!info) throw new Error('请先选择检索模型。');
        Object.assign(body, {model: el('tr-model').value, device: info.requested, sha: info.model_sha256});
      }
      const task = await api('/api/collection/recovery', action ?
        {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {});
      status.textContent = task.detail;
      running = task.state === 'running';
      if (running) {
        panel.open = true;
        taskTimer = setTimeout(() => recovery(), 2500);
      } else if (task.state !== 'idle' && panel.open) {
        await Promise.all([captureStatus(), refresh()]);
      }
    } catch (error) { status.textContent = error.message; }
    finally { buttons.forEach(button => button.disabled = running); }
  }

  async function captureStatus() {
    const data = await api(base + '/capture-status');
    const box = el('tr-capture-errors');
    box.replaceChildren();
    const states = [['recording', '录制中'], ['pending', '待处理'], ['processing', '处理中'],
      ['failed', '失败'], ['incomplete', '中断']];
    const counts = states.filter(([key]) => data[key] > 0).map(([key, label]) => label + ' ' + data[key] + ' 段');
    el('tr-queue').textContent = counts.length ? ' · 本机采集　' + counts.join('、') : '';
    if (data.recent_errors?.length) {
      const errors = element('details');
      errors.append(element('summary', '最近失败或中断的录像'));
      const list = element('ul', null, 'tr-index-list');
      list.append(...data.recent_errors.map(item => element('li', item.camera + ' · ' +
        format(item.start) + ' · ' + item.error)));
      errors.append(list);
      box.append(errors);
    }
  }

  function bind() {
    for (const button of el('tr-recovery').querySelectorAll('button')) {
      button.onclick = () => recovery(button.dataset.action);
    }
    el('tr-again').addEventListener('click', repeatQuery);
    const reload = el('tr-refresh');
    reload.addEventListener('click', async () => {
      reload.disabled = true;
      if (el('tr-banner').classList.contains('error')) message('');
      try { await Promise.all([captureStatus(), refresh()]); }
      catch (error) { message(error.message, true); }
      finally { reload.disabled = false; }
    });
    el('tr-window').addEventListener('change', updateWindow);
    for (const id of ['tr-window', 'tr-start', 'tr-end', 'tr-scope', 'tr-threshold', 'tr-model', 'tr-device', 'tr-modality']) {
      el(id).addEventListener('change', () => {
        if (['tr-window', 'tr-start', 'tr-end'].includes(id)) selectedRange = null;
        resetResult();
        showWindow();
      });
    }
    el('tr-search').addEventListener('invalid', event => {
      if (event.target.closest('#tr-advanced')) el('tr-advanced').open = true;
    }, true);
    el('tr-advanced').addEventListener('toggle', () => {
      if (el('tr-advanced').open) window.MetaEyeDevice.show('tr');
    });
    el('tr-replace').onclick = () => { removeImageParam(); useImage(null); el('tr-photo').click(); };
    el('tr-photo').addEventListener('change', () => {
      if (el('tr-photo').files.length || !inheritedId) { removeImageParam(); useImage(null, true); }
    });
    form('tr-search', async (data) => {
      const [start, end] = range();
      if (inheritedId) {
        data.delete('file');
        data.set('query_id', inheritedId);
        data.set('modality', el('tr-modality').value);
      }
      if (!(new Date(start) < new Date(end))) throw new Error('结束时间必须晚于开始时间。');
      data.set('start', start);
      data.set('end', end);
      const revision = resetResult();
      try {
        message('正在检索已建库片段…');
        data.set('device', await window.MetaEyeDevice.requestDevice('tr', data.get('model')));
        if (revision !== queryRevision) return;
        const result = await api(base + '/search', {method: 'POST', body: data});
        if (revision !== queryRevision) return;
        message('');
        lastQuery = {id: result.id, recent: el('tr-window').value === 'recent'};
        render(result);
        showWindow();
        await history();
        if (revision !== queryRevision) return;
        el('tr-history').value = result.id;
      } catch (error) {
        if (revision === queryRevision) throw error;
      }
    });
    form('tr-plan-form', async (data, node) => {
      await api(base + '/plan', {method: 'POST', body: data});
      await refresh(true);
      node.reset();
      message('平面图已保存。');
    });
    form('tr-camera-form', async (data) => {
      await send('/cameras', {...Object.fromEntries(data),
        x: Number(el('tr-x').value) / 100, y: Number(el('tr-y').value) / 100});
      await refresh();
      message('机位已保存。');
    });
    form('tr-link-form', async (data) => {
      await send('/links', {source: data.get('source'), target: data.get('target'),
        min_seconds: Number(data.get('min_seconds')), max_seconds: Number(data.get('max_seconds')),
        bidirectional: data.has('bidirectional')});
      await refresh();
      message('通行规则已保存。');
    });
    form('tr-bundle-form', async (data, node) => {
      message('正在导入录像索引…');
      const item = await api(base + '/bundles', {method: 'POST', body: data});
      await refresh();
      node.reset();
      message(item.duplicate ? '这段录像索引已经存在。' : '已导入 ' + item.tracks + ' 个行人片段。');
    });
    el('tr-model').addEventListener('change', () => {
      modelDownloads();
      if (el('tr-model').value) {
        el('home-model').value = el('tr-model').value;
        window.CameraSearch.reset();
      }
      window.MetaEyeDevice.show('tr');
    });
    el('tr-history').addEventListener('change', event => {
      const id = event.target.value;
      if (id) { removeImageParam(); useImage(null); }
      loadSnapshot(id);
    });
    el('tr-map').addEventListener('click', (event) => {
      if (!setup.plan) return;
      const bounds = event.currentTarget.getBoundingClientRect();
      el('tr-x').value = Math.max(0, Math.min(100, (event.clientX - bounds.left) / bounds.width * 100)).toFixed(2);
      el('tr-y').value = Math.max(0, Math.min(100, (event.clientY - bounds.top) / bounds.height * 100)).toFixed(2);
      el('tr-setup').open = true;
      el('tr-point-help').textContent = '坐标已填入下方机位表单。';
    });
    el('tr-plan').addEventListener('load', (event) => {
      const image = event.target;
      el('tr-map').style.aspectRatio = image.naturalWidth + ' / ' + image.naturalHeight;
      draw();
    });
    new ResizeObserver(draw).observe(el('tr-map'));
  }

  function maintenance() {
    el('tr-recovery').hidden = !state.status?.local_collection;
    if (state.status?.local_collection) recovery();
  }

  let pendingInspection = null;
  function inspect(id, track, image) {
    pendingInspection = {id, track};
    const url = new URL(location.href);
    if (image) url.searchParams.set('trimage', image.id);
    else url.searchParams.delete('trimage');
    url.hash = 'trajectory';
    window.history.pushState(null, '', url);
    useImage(image);
    route();
    window.scrollTo(0, 0);
  }

  async function loadSnapshot(id, track) {
    const revision = resetResult();
    if (!id) return;
    el('tr-history').value = id;
    try {
      const result = await api(base + '/queries/' + encodeURIComponent(id));
      if (revision !== queryRevision) return;
      if (setup.models.some(entry => entry.id === result.model)) {
        el('tr-model').value = result.model;
        modelDownloads();
      }
      el('tr-scope').value = result.scope || 'all';
      el('tr-threshold').value = result.threshold;
      if (!inheritedId) el('tr-modality').value = result.modality;
      fillWindow(result.start, result.end, result);
      lastQuery = null;
      render(result, track || undefined);
      el('tr-stale').hidden = Boolean(inheritedId);
      if (track && !el('page-trajectory').hidden) {
        el('tr-result').querySelector('.tr-evidence')?.scrollIntoView({block: 'nearest'});
      }
    } catch (error) { if (revision === queryRevision) message(error.message, true); }
  }

  async function open() {
    if (!initialized) {
      bind();
      initialized = true;
      window.addEventListener('popstate', () => {
        if (location.hash === '#trajectory') restoreImage();
      });
      updateWindow();
    }
    maintenance();
    const inspection = pendingInspection;
    pendingInspection = null;
    const revision = queryRevision;
    try {
      await Promise.all([restoreImage(), refresh(false, Boolean(inspection)), history(), captureStatus()]);
      if (inspection && revision === queryRevision && !el('page-trajectory').hidden) {
        await loadSnapshot(inspection.id, inspection.track);
      }
    }
    catch (error) { message(error.message, true); }
  }

  return {open, useImage, maintenance, inspect, reason: key => reasons[key]};
})();
