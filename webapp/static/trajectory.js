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
    const context = canvas.getContext('2d');
    context.scale(ratio, ratio);
    context.strokeStyle = '#d17b08';
    context.lineWidth = 3;
    context.setLineDash([7, 6]);
    const tracks = current?.route.map((id) => current.candidates.find((track) => track.id === id)) || [];
    for (let i = 1; i < tracks.length; i += 1) {
      const a = setup.cameras.find((camera) => camera.id === tracks[i - 1].camera);
      const b = setup.cameras.find((camera) => camera.id === tracks[i].camera);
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
    const pins = el('tr-pins');
    const active = current?.candidates.find((track) => track.id === selectedTrack);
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
        const track = current?.route.map((id) => current.candidates.find((candidate) => candidate.id === id))
          .find((candidate) => candidate.camera === camera.id);
        if (track) render(current, track.id);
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
    return names(item.camera) + ' · ' + format(item.start) + ' 至 ' + format(item.end) + ' · ' + item.tracks + ' 段';
  }

  async function refresh(reloadMap = false) {
    setup = await api(base + '/setup');
    options('tr-model', setup.models.map((model) => [model.id, model.name + ' · ' + model.stage]), '选择检索模型');
    if (!el('tr-model').value && setup.models.length) el('tr-model').value = setup.models[0].id;
    modelDownloads();
    if (!el('page-trajectory').hidden) window.MetaEyeDevice.show('tr');
    const cameras = setup.cameras.map((camera) => [camera.id, camera.name + ' · ' + camera.id]);
    options('tr-from', cameras, '请选择');
    options('tr-to', cameras, '请选择');
    el('tr-links').replaceChildren(...setup.links.map((link) => element('li', names(link.source) +
      (link.bidirectional ? ' ↔ ' : ' → ') + names(link.target) + ' · ' + link.min_seconds + '–' + link.max_seconds + ' 秒')));
    el('tr-bundles').replaceChildren(...setup.bundles.map(item => {
      const row = element('li', item.source_name + ' · ' + uploadList(item));
      for (const version of item.versions || []) {
        const device = version.device ? version.device.toUpperCase() + ' · ' + version.backend : '设备未记录';
        row.append(element('p', '索引 ' + version.model.slice(0, 12) + ' · ' + device, 'help'));
      }
      return row;
    }));
    if (!el('tr-start').value && setup.bundles.length) {
      const earliest = setup.bundles.at(-1).start;
      const latest = setup.bundles.map((item) => item.end).sort().at(-1);
      el('tr-start').value = localInput(earliest);
      el('tr-end').value = localInput(Math.ceil(Date.parse(latest) / 1000) * 1000);
    }
    setPlan(reloadMap);
    if (!setup.models.length) message('当前未接入轨迹检索模型，请先登记建库使用的模型产物。');
    else if (!setup.bundles.length) message('等待首段录像入库，也可以手动导入已生成的索引包。');
    else message('已建库 ' + setup.bundles.length + ' 段录像，选择查询图与时间范围开始检索。');
  }

  async function history() {
    const data = await api(base + '/queries');
    options('tr-history', data.items.map((item) =>
      [item.id, format(item.created_at) + ' · ' + format(item.start) + ' 至 ' + format(item.end)]), '选择历史任务');
  }

  function gaps(result) {
    const lines = [];
    const start = Date.parse(result.start);
    const end = Date.parse(result.end);
    for (const camera of result.cameras || []) {
      const spans = result.coverage.filter((item) => item.camera === camera.id);
      let cursor = start;
      for (const span of spans) {
        const left = Math.max(start, Date.parse(span.start));
        if (left > cursor) lines.push(camera.name + ' · ' + format(cursor) + ' 至 ' + format(left));
        cursor = Math.max(cursor, Date.parse(span.end));
      }
      if (cursor < end) lines.push(camera.name + ' · ' + format(cursor) + ' 至 ' + format(end));
    }
    return lines;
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
        const next = await send('/queries/' + result.id + '/review', {track: track.id, decision}, 'POST');
        if (current?.id === result.id) render(next, track.id);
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
          player.alt = '命中的原始画面与行人框';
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

  function render(result, selected = result.route[0] || result.candidates[0]?.id) {
    current = result;
    selectedTrack = selected;
    el('tr-query-preview').hidden = false;
    el('tr-query-image').src = base + '/queries/' + result.id + '/image';
    const panel = el('tr-result');
    panel.replaceChildren(element('p', '已比对 ' + result.searched + ' 个行人片段，' +
      (result.matched ?? result.candidates.length) + ' 个达到阈值。' +
      ((result.matched ?? 0) > result.candidates.length ? '展示相似度最高的 100 个候选。' : ''), 'muted'));

    if (result.runtime) panel.append(element('p', '本次比对　' + window.MetaEyeDevice.format(result.runtime), 'help'));
    const missing = gaps(result);
    if (missing.length) {
      const coverage = element('details');
      coverage.append(element('summary', '存在 ' + missing.length + ' 个未建库时段'));
      const list = element('ul', null, 'tr-index-list');
      list.append(...missing.map((value) => element('li', value)));
      coverage.append(list);
      panel.append(coverage);
    }
    if (!result.coverage.length) panel.append(element('p', '当前时段和模态中没有匹配此模型版本的索引。可在下方核对录像版本，再选择对应设备或用原图重算索引。', 'muted'));

    if (result.route.length) {
      const timeline = element('ol', null, 'tr-timeline');
      for (const id of result.route) {
        const track = result.candidates.find((candidate) => candidate.id === id);
        const row = element('li');
        const button = element('button', describe(track), 'text-button');
        button.type = 'button';
        button.addEventListener('click', () => render(result, id));
        row.append(button);
        timeline.append(row);
      }
      panel.append(element('h3', result.route.length > 1 ? '可能的经过顺序' : '单机位候选'),
        timeline, element('p', result.route.length > 1
          ? '虚线表示根据机位通行时间推断的连接。请逐一核对截图。'
          : '要串联更多机位，请核对相邻机位和通行时间配置。', 'help'));
    } else if (result.coverage.length) {
      panel.append(element('p', '这一时段暂无满足条件的可用候选。', 'muted'));
    }

    const track = result.candidates.find((candidate) => candidate.id === selected);
    if (track) {
      const card = element('div', null, 'tr-evidence');
      const image = element('img');
      image.src = base + '/tracks/' + track.id + '/image';
      image.alt = track.name + '的行人证据截图';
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

    if (result.candidates.length) {
      const first = element('div', null, 'tr-candidates');
      const extra = element('div', null, 'tr-candidates');
      result.candidates.forEach((candidate, index) => {
        const button = element('button', (index + 1) + '. ' + describe(candidate) + ' · ' +
          decisions[result.reviews[candidate.id] || 'pending'], 'text-button');
        button.type = 'button';
        button.addEventListener('click', () => render(result, candidate.id));
        (index < 5 ? first : extra).append(button);
      });
      panel.append(element('h3', '相似候选'), first);
      if (result.candidates.length > 5) {
        const details = element('details');
        details.append(element('summary', '查看其余 ' + (result.candidates.length - 5) + ' 个候选'), extra);
        panel.append(details);
      }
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

  async function captureStatus() {
    const box = el('tr-capture-status');
    const data = await api(base + '/capture-status');
    box.replaceChildren();
    if (!data.registered) return;
    const latest = data.latest_completed_start ? format(data.latest_completed_start) : '暂无';
    const status = element('p', '本机录像 · 录制中 ' + data.recording + ' 段 · 待处理 ' + data.pending +
      ' 段 · 处理中 ' + data.processing + ' 段 · 已完成 ' + data.completed + ' 段 · 失败 ' + data.failed +
      ' 段 · 中断 ' + data.incomplete + ' 段。最近已入库录像的开始时间 ' + latest, 'help');
    const reload = element('button', '刷新采集状态', 'text-button');
    reload.type = 'button';
    reload.addEventListener('click', async () => {
      reload.disabled = true;
      try { await Promise.all([captureStatus(), refresh()]); }
      catch (error) { message(error.message, true); reload.disabled = false; }
    });
    box.append(status, reload);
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
    const status = element('div');
    status.id = 'tr-capture-status';
    el('tr-banner').after(status);
    form('tr-search', async (data) => {
      const start = new Date(el('tr-start').value);
      const end = new Date(el('tr-end').value);
      if (!(start < end)) throw new Error('结束时间必须晚于开始时间。');
      data.set('start', start.toISOString());
      data.set('end', end.toISOString());
      data.set('device', await window.MetaEyeDevice.requestDevice('tr', data.get('model')));
      message('正在检索已建库片段…');
      const result = await api(base + '/search', {method: 'POST', body: data});
      render(result);
      await history();
      el('tr-history').value = result.id;
      message('查询完成。可选择候选查看证据并人工复核。');
    });
    form('tr-plan-form', async (data, node) => {
      await api(base + '/plan', {method: 'POST', body: data});
      await refresh(true);
      node.reset();
      message('平面图已保存。点击图中位置可填写摄像头坐标。');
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
    el('tr-model').addEventListener('change', () => { modelDownloads(); window.MetaEyeDevice.show('tr'); });
    el('tr-history').addEventListener('change', async (event) => {
      if (!event.target.value) return;
      try { render(await api(base + '/queries/' + event.target.value)); }
      catch (error) { message(error.message, true); }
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

  async function open() {
    if (!initialized) {
      bind();
      initialized = true;
    }
    try { await Promise.all([refresh(), history(), captureStatus()]); }
    catch (error) { message(error.message, true); }
  }

  return {open};
})();
