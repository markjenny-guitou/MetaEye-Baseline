'use strict';

window.MetaEyeCollection = (() => {
  const field = id => document.getElementById(id);
  const camera = field('collection-camera');
  const modes = {trial: '试录 10 分钟', continuous: '持续录制', timed: '定时录制'};
  const stages = {preparing: '正在启动录像', connecting: '录像正在连接摄像头', receiving: '正在录制',
    reconnecting: '录像连接中断，正在重连', draining: '录像已停止，采集任务正在收尾', stopped: '录像已停止',
    interrupted: '采集进程已中断', failed: '采集失败'};
  let enabled = false;
  let generation = 0;
  let timer;
  let activeJob = null;
  let submitting = false;
  let cameraList = '';
  const format = value => new Date(value).toLocaleString('zh-CN', {hour12: false});

  try {camera.value = localStorage.getItem('metaeye.capture.camera') || camera.value;} catch {}

  function note(value) {
    const node = field('collection-error');
    node.textContent = value;
    node.hidden = !value;
  }

  function buttons(known) {
    field('collection-start').disabled = !known || submitting || Boolean(activeJob?.active);
    field('collection-stop').disabled = !known || submitting || !activeJob?.active ||
      Boolean(activeJob.stop_requested) || activeJob.state === 'draining';
    field('collection-mode').disabled = submitting || Boolean(activeJob?.active);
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
          (job.ended_at ? format(job.ended_at) : stages[job.state]) + ' · ' + job.detail +
          (job.last_frame_at ? '' : ' 尚未收到画面');
        return item;
      }));
      if (!data.items.length) list.textContent = '暂无采集记录';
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
      if (pending) parts.push('待建库 ' + pending + ' 段');
      if (processing) parts.push((worker.state === 'running' ? '正在处理 ' : '已领取未完成 ') + processing + ' 段');
      if (failed) parts.push('建库失败 ' + failed + ' 段');
      if (parts.length) parts[0] = '本机位录像 · ' + parts[0];
      if (worker.state === 'unavailable') {
        parts.push('共享建库进程不可用' + (worker.detail ? '。' + worker.detail : ''));
      } else if (worker.state === 'starting') {
        parts.push('共享建库进程正在启动');
      } else if (worker.state === 'idle' && (pending || processing)) {
        parts.push('等待建库进程');
      }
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
    field('collection-count').textContent = '';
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
    let summary = '未开始采集';
    if (job) {
      const stage = job.active && job.stop_requested && job.state !== 'draining' ? '正在停止录像' : stages[job.state];
      summary = (job.active ? '' : '上次') + stage + (job.active ? ' · ' + modes[job.mode] : '');
      if (job.detail && (job.state === 'failed' || job.state === 'interrupted')) summary += ' · ' + job.detail.replace(/^采集任务失败，请/, '请');
      if (job.active && ['trial','continuous'].includes(job.mode)) field('collection-mode').value = job.mode;
    }
    const status = field('collection-state');
    status.dataset.state = job?.state || 'idle';
    if (status.textContent !== summary) status.textContent = summary;
    let timing = '';
    if (job) {
      if (job.ended_at) timing = '结束于 ' + format(job.ended_at);
      else if (job.planned_end) timing = '预计停止 ' + format(job.planned_end);
      else if (job.mode === 'continuous') timing = '手动停止';
      timing += (timing ? ' · ' : '') + '最后收到画面 ' +
        (job.last_frame_at ? format(job.last_frame_at) : '尚未收到');
    }
    field('collection-timing').textContent = timing;
    const detector = data.detector;
    const deviceLine = field('collection-detector');
    deviceLine.hidden = !detector;
    if (detector) {
      const device = detector.device === 'cuda' ? 'GPU（CUDA）' : detector.device.toUpperCase();
      deviceLine.textContent = '最近检测　' + device + ' · ' + format(detector.updated_at) +
        (detector.reason ? '。' + detector.reason : '');
    }
    field('collection-count').textContent = data.camera + ' · 累计入库 ' + data.images + ' 张' +
      (data.retained === data.images ? '' : ' · 保留 ' + data.retained + ' 张');
    renderIndexing(data.indexing);
    window.MetaEyeCaptureSettings.renderWorker(data.last_worker_settings);
    buttons(true);
  }

  async function refresh(version) {
    const id = camera.value.trim();
    if (!/^[A-Za-z0-9_-]{1,32}$/.test(id)) {
      clearStatus('请填写由字母、数字、下划线或短横线组成的机位编号。');
      return;
    }
    try {
      const data = await api('/api/collection/status?camera=' + encodeURIComponent(id));
      if (version !== generation || !enabled || camera.value.trim() !== id) return;
      render(data);
      try {localStorage.setItem('metaeye.capture.camera', id);} catch {}
    } catch (error) {
      if (version !== generation) return;
      clearStatus('暂时无法读取采集状态。' + error.message);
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
      clearStatus('正在读取机位状态…');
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
          throw new Error('请填入这台摄像头的密码，或先连接它的网络预览。');
        }
        await api('/api/collection/start', {method: 'POST', headers: {'Content-Type':'application/json'},
          body: JSON.stringify(body)});
      } else if (job) {
        await api('/api/collection/' + encodeURIComponent(id) + '/' + encodeURIComponent(job.id) + '/stop',
          {method: 'POST'});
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
  camera.addEventListener('input', () => {note(''); show(visible());});
  field('camera-type').addEventListener('change', () => show(visible()));
  field('collection-start').addEventListener('click', () => act(true));
  field('collection-stop').addEventListener('click', () => act(false));
  return {show};
})();
