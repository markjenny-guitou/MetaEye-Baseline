'use strict';

window.MetaEyeDevice = (() => {
  const modes = {auto: '自动', cpu: 'CPU', gpu: 'GPU'};
  let current = 'auto';
  let saved = 'auto';
  let initializing;
  let probeQueue = Promise.resolve();
  let saving = false;
  const checks = new Map();

  const field = (view, suffix) => document.getElementById(view + '-' + suffix);
  function format(info) {
    const kind = modes[info.device] || info.device;
    const name = info.device_name && info.device_name !== kind ? ' · ' + info.device_name : '';
    const reason = info.reason ? '。' + info.reason : '';
    return kind + name + ' · ' + info.backend + ' · ' + info.model_sha256.slice(0, 12) + reason;
  }

  function initialize() {
    if (!initializing) initializing = api('/api/reid/preference').then(data => {
      current = saved = data.device;
      for (const view of ['search', 'tr']) field(view, 'device').value = current;
    }).catch(error => {
      initializing = null;
      throw error;
    });
    return initializing;
  }

  async function resolve(view) {
    const status = field(view, 'device-info');
    const save = field(view, 'device-save');
    try { await initialize(); }
    catch (error) { status.textContent = error.message; throw error; }
    const model = field(view, 'model').value;
    if (!model) {
      checks.delete(view);
      status.textContent = '选择模型后可查看可用设备。';
      save.disabled = true;
      return;
    }
    const selected = current;
    const key = model + '/' + selected;
    const last = checks.get(view);
    if (last?.key === key) return last.promise;
    status.textContent = '正在检查模型和推理设备…';
    save.disabled = true;
    const pending = {key};
    checks.set(view, pending);
    const request = probeQueue.then(() => {
      if (checks.get(view) !== pending) return null;
      return api('/api/reid/resolve', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({model, device: selected}),
      });
    });
    probeQueue = request.catch(() => {});
    pending.promise = request.then(info => {
      if (info && checks.get(view) === pending) {
        status.textContent = '已就绪　' + format(info);
        save.disabled = saving || saved === selected;
        return info;
      }
      return null;
    }).catch(error => {
      if (checks.get(view) === pending) {
        checks.delete(view);
        status.textContent = error.message;
      }
      throw error;
    });
    return pending.promise;
  }

  function show(view) {
    resolve(view).catch(() => {});
  }

  async function requestDevice(view, model) {
    const info = await resolve(view);
    if (!info || field(view, 'model').value !== model || info.requested !== current) {
      throw new Error('模型或设备选择已更改，请重新提交。');
    }
    return info.requested;
  }

  for (const view of ['search', 'tr']) {
    const select = field(view, 'device');
    select.addEventListener('change', async () => {
      const chosen = select.value;
      try { await initialize(); } catch (error) { field(view, 'device-info').textContent = error.message; return; }
      current = chosen;
      checks.clear();
      for (const other of ['search', 'tr']) {
        field(other, 'device').value = current;
        field(other, 'device-save').disabled = true;
        field(other, 'device-info').textContent = '等待检查所选设备。';
      }
      show(view);
    });
    const save = field(view, 'device-save');
    save.addEventListener('click', async () => {
      if (saving) return;
      saving = true;
      save.disabled = true;
      try {
        const chosen = await requestDevice(view, field(view, 'model').value);
        const data = await api('/api/reid/preference', {
          method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({device: chosen}),
        });
        saved = data.device;
        toast('已保存工作区设备偏好：' + modes[saved] + '。');
      } catch (error) { toast(error.message); }
      finally {
        saving = false;
        for (const other of ['search', 'tr']) {
          field(other, 'device-save').disabled = saved === current || !checks.has(other);
        }
      }
    });
  }

  return {requestDevice, show, format};
})();
