'use strict';

window.MetaEyeCollection = (() => {
  const field = id => document.getElementById(id);
  const camera = field('collection-camera');
  const modes = {trial: '试录 10 分钟', continuous: '持续录制', timed: '定时录制'};
  const stages = {preparing: '正在准备检测模型', connecting: '正在连接摄像头', receiving: '正在录制',
    reconnecting: '连接中断，正在重连', draining: '录像已停止，正在完成建库', stopped: '已停止',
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

  function render(data) {
    activeJob = data.job;
    const job = data.job;
    const ids = data.cameras.join(',');
    if (ids !== cameraList) {
      cameraList = ids;
      field('collection-cameras').replaceChildren(...data.cameras.map(id => new Option(id, id)));
    }
    let summary = '未开始采集';
    if (job) {
      const stage = job.active && job.stop_requested && job.state !== 'draining' ? '正在停止采集' : stages[job.state];
      summary = (job.active ? '' : '上次采集 · ') + stage + ' · ' + modes[job.mode];
      if (job.detail && (job.state === 'failed' || job.state === 'interrupted')) summary += '。' + job.detail;
      if (job.active && ['trial','continuous'].includes(job.mode)) field('collection-mode').value = job.mode;
    }
    field('collection-state').textContent = summary;
    const planned = job?.planned_end ? format(job.planned_end) :
      (job?.mode === 'continuous' ? '手动停止' : '—');
    field('collection-timing').textContent = '预计停止 ' + planned + ' · 最后收到画面 ' +
      (job?.last_frame_at ? format(job.last_frame_at) : '尚未收到');
    const detector = data.detector;
    const deviceLine = field('collection-detector');
    deviceLine.hidden = !detector;
    if (detector) {
      const device = detector.device === 'cuda' ? 'GPU（CUDA）' : detector.device.toUpperCase();
      deviceLine.textContent = '最近建库的行人检测设备　' + device + ' · ' + format(detector.updated_at) +
        (detector.reason ? '。' + detector.reason : '');
    }
    field('collection-count').textContent = data.camera + ' 累计已入库 ' + data.images +
      ' 张行人代表图，当前保留 ' + data.retained + ' 张';
    buttons(true);
  }

  async function refresh(version) {
    const id = camera.value.trim();
    if (!/^[A-Za-z0-9_-]{1,32}$/.test(id)) {
      field('collection-state').textContent = '请填写由字母、数字、下划线或短横线组成的机位编号。';
      buttons(false);
      return;
    }
    try {
      const data = await api('/api/collection/status?camera=' + encodeURIComponent(id));
      if (version !== generation || !enabled || camera.value.trim() !== id) return;
      render(data);
      try {localStorage.setItem('metaeye.capture.camera', id);} catch {}
    } catch (error) {
      if (version !== generation) return;
      field('collection-state').textContent = '暂时无法读取采集状态。' + error.message;
      buttons(false);
    } finally {
      if (enabled && version === generation) timer = setTimeout(() => refresh(version), 2000);
    }
  }

  function show(onDevicePage) {
    clearTimeout(timer);
    const version = ++generation;
    enabled = Boolean(onDevicePage && field('camera-type').value === 'network');
    field('collection-controls').hidden = !enabled;
    activeJob = null;
    buttons(false);
    if (enabled) {
      field('collection-state').textContent = '正在读取机位状态…';
      field('collection-count').textContent = '';
      field('collection-timing').textContent = '';
      field('collection-detector').hidden = true;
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
        const address = field('camera-address').value.trim();
        const port = Number(field('camera-port').value);
        const channel = Number(field('camera-channel').value);
        const username = field('camera-user').value.trim();
        const password = field('camera-password');
        const body = {camera: id, modality: field('camera-modality').value, mode: field('collection-mode').value};
        if (password.value) {
          body.connection = {address, port, channel, username, password: password.value};
          password.value = '';
        } else if (networkPreview && networkPreview.address === address && networkPreview.port === port &&
                   networkPreview.channel === channel && networkPreview.username === username) {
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
