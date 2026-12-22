'use strict';

window.MetaEyeCollection = (() => {
  const field = id => document.getElementById(id);
  const camera = field('collection-camera');
  const modes = {trial: '试录 10 分钟', continuous: '持续', timed: '定时'};
  const stages = {
    preparing: '启动中…', connecting: '连接中…', receiving: '正在拍人',
    reconnecting: '重连中…', draining: '收尾中…', stopped: '未开启',
    interrupted: '已中断', failed: '启动失败',
  };
  let enabled = false;
  let generation = 0;
  let timer;
  let activeJob = null;
  let submitting = false;
  let cameraList = '';
  const format = value => new Date(value).toLocaleString('zh-CN', {hour12: false});

  try { camera.value = localStorage.getItem('metaeye.capture.camera') || camera.value; } catch {}

  function note(value) {
    const node = field('collection-error');
    node.textContent = value;
    node.hidden = !value;
  }

  function buttons(known) {
    const running = Boolean(activeJob?.active);
    const startBtn = field('collection-start');
    const stopBtn = field('collection-stop');
    startBtn.hidden = running;
    stopBtn.hidden = !running;
    startBtn.disabled = !known || submitting || running;
    stopBtn.disabled = !known || submitting || !running || Boolean(activeJob.stop_requested) || activeJob.state === 'draining';
    field('collection-mode').disabled = submitting || running;
  }

  let historyPage = 1;
  let historyRequest = 0;
  let lastSession = '';
  async function sessions(page) {
    const request = ++historyRequest;
    if (!enabled || !field('session-log').open) return;
    const list = field('session-items');
    list.textContent = '读取中…';
    try {
      const data = await api('/api/collection/history?' + new URLSearchParams({camera: camera.value.trim(), page}));
      if (request !== historyRequest) return;
      historyPage = page;
      list.replaceChildren(...data.items.map(job => {
        const item = document.createElement('li');
        item.textContent = modes[job.mode] + ' · ' + format(job.started_at) + ' — ' +
          (job.ended_at ? format(job.ended_at) : stages[job.state]) +
          (job.detail ? ' · ' + job.detail : '');
        return item;
      }));
      if (!data.items.length) list.textContent = '暂无记录';
      field('session-prev').hidden = page === 1;
      field('session-next').hidden = !data.more;
    } catch (error) { if (request === historyRequest) list.textContent = error.message; }
  }
  field('session-log').addEventListener('toggle', () => sessions(1));
  field('session-prev').onclick = () => sessions(historyPage - 1);
  field('session-next').onclick = () => sessions(historyPage + 1);

  function renderIndexing(indexing) {
    const line = field('collection-indexing');
    const parts = [];
    if (indexing) {
      const {pending, processing, failed, worker} = indexing;
      if (pending) parts.push('待整理 ' + pending);
      if (processing) parts.push('整理中 ' + processing);
      if (failed) parts.push('失败 ' + failed);
      if (worker.state === 'unavailable') parts.push('整理服务异常' + (worker.detail ? '：' + worker.detail : ''));
      else if (worker.state === 'starting') parts.push('整理服务启动中');
    }
    const value = parts.join(' · ');
    line.hidden = !value;
    if (line.textContent !== value) line.textContent = value;
  }

  function clearStatus(message) {
    activeJob = null;
    const status = field('collection-state');
    if (status.textContent !== message) status.textContent = message;
    delete status.dataset.state;
    const dot = field('collection-dot');
    if (dot) delete dot.dataset.state;
    field('collection-count').textContent = '';
    field('collection-count').hidden = true;
    field('collection-timing').textContent = '';
    field('collection-detector').hidden = true;
    field('collection-applied').hidden = true;
    renderIndexing(null);
    buttons(false);
  }

  function render(data) {
    activeJob = data.job;
    const job = data.job;
    const key = [data.camera, job?.id, job?.state, Boolean(job?.last_frame_at)].join('/');
    if (lastSession !== key) { lastSession = key; sessions(1); }
    const ids = data.cameras.join(',');
    if (ids !== cameraList) {
      cameraList = ids;
      field('collection-cameras').replaceChildren(...data.cameras.map(id => new Option(id, id)));
    }
    let summary = '未开启';
    if (job) {
      const stage = job.active && job.stop_requested && job.state !== 'draining' ? '正在停止…' : stages[job.state];
      summary = job.active ? stage : (job.state === 'failed' || job.state === 'interrupted' ? stage : '未开启');
      if (job.detail && (job.state === 'failed' || job.state === 'interrupted')) {
        summary += ' · ' + job.detail.replace(/^采集任务失败，请/, '请');
      }
      if (job.active && ['trial', 'continuous'].includes(job.mode)) field('collection-mode').value = job.mode;
    }
    const status = field('collection-state');
    status.dataset.state = job?.state || 'idle';
    if (status.textContent !== summary) status.textContent = summary;
    const dot = field('collection-dot');
    if (dot) dot.dataset.state = job?.active ? job.state : (job?.state === 'failed' || job?.state === 'interrupted' ? job.state : 'idle');

    let timing = '';
    if (job?.active) {
      if (job.planned_end) timing = '预计 ' + format(job.planned_end) + ' 结束';
      if (job.last_frame_at) timing += (timing ? ' · ' : '') + '刚收到画面 ' + new Date(job.last_frame_at).toLocaleTimeString('zh-CN', {hour12: false});
    }
    field('collection-timing').textContent = timing;

    const detector = data.detector;
    const deviceLine = field('collection-detector');
    deviceLine.hidden = !detector;
    if (detector) {
      const device = detector.device === 'cuda' ? 'GPU' : detector.device.toUpperCase();
      deviceLine.textContent = '检测设备 ' + device + (detector.reason ? ' · ' + detector.reason : '');
    }
    const countNode = field('collection-count');
    countNode.hidden = false;
    countNode.textContent = data.camera + ' · 已拍 ' + data.images + ' 张';
    renderIndexing(data.indexing);
    window.MetaEyeCaptureSettings.renderWorker(data.last_worker_settings);
    buttons(true);
  }

  async function refresh(version) {
    const id = camera.value.trim();
    if (!/^[A-Za-z0-9_-]{1,32}$/.test(id)) {
      clearStatus('机位名只能用字母、数字或 - _');
      return;
    }
    try {
      const data = await api('/api/collection/status?camera=' + encodeURIComponent(id));
      if (version !== generation || !enabled || camera.value.trim() !== id) return;
      render(data);
      try { localStorage.setItem('metaeye.capture.camera', id); } catch {}
    } catch (error) {
      if (version !== generation) return;
      clearStatus('读取失败：' + error.message);
    } finally {
      if (enabled && version === generation) timer = setTimeout(() => refresh(version), 2000);
    }
  }

  function show(onDevicePage) {
    clearTimeout(timer);
    const version = ++generation;
    historyRequest++;
    field('session-log').open = false;
    enabled = Boolean(onDevicePage && field('camera-type').value === 'network');
    field('collection-controls').hidden = !enabled;
    field('record-status').hidden = !enabled;
    field('record-actions').hidden = !enabled;
    if (enabled) {
      window.MetaEyeCaptureSettings.open();
      clearStatus('读取中…');
      refresh(version);
    }
  }

  async function act(start) {
    const id = camera.value.trim();
    const job = activeJob;
    const version = generation;
    submitting = true;
    buttons(false);
    camera.disabled = true;
    note('');
    try {
      if (start) {
        await window.MetaEyeCaptureSettings.saveEdits();
        const connection = cameraConnectionFields();
        const password = field('camera-password');
        const body = {camera: id, modality: field('camera-modality').value, mode: field('collection-mode').value};
        if (password.value) {
          body.connection = {...connection, password: password.value};
          password.value = '';
        } else if (networkPreview && Object.entries(connection).every(([key, value]) =>
                   networkPreview.connection[key] === value)) {
          body.preview = networkPreview.id;
        } else {
          throw new Error('请先填密码，或先点「看画面」。');
        }
        await api('/api/collection/start', {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
        });
      } else if (job) {
        await api('/api/collection/' + encodeURIComponent(id) + '/' + encodeURIComponent(job.id) + '/stop', {method: 'POST'});
      }
    } catch (error) {
      if (version === generation) note(error.message);
    } finally {
      camera.disabled = false;
      submitting = false;
      if (version === generation) show(enabled);
    }
  }

  const visible = () => location.hash === '#devices' && state.status?.local_collection;
  camera.addEventListener('input', () => { note(''); show(visible()); });
  field('camera-type').addEventListener('change', () => show(visible()));
  field('collection-start').addEventListener('click', () => act(true));
  field('collection-stop').addEventListener('click', () => act(false));
  return {show};
})();
