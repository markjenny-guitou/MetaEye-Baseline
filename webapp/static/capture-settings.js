'use strict';

window.MetaEyeCaptureSettings = (() => {
  const form = document.getElementById('collection-settings');
  const panel = document.getElementById('collection-settings-panel');
  const fields = form.querySelector('fieldset');
  const note = document.getElementById('collection-settings-note');
  const applied = document.getElementById('collection-applied');
  const ratioKeys = ['min_width_ratio', 'min_height_ratio'];
  const percent = ratio => Number((ratio * 100).toFixed(4));
  let models = [];
  let saved;
  let dirty = false;
  let loading;
  let saving;

  function describe() {
    const ready = models.filter(model => model.ready);
    if (!saved.model && ready.length === 1) return '';
    if (!saved.model && ready.length > 1) return '请在建库设置中选择模型，选好前先存图。';
    if (!saved.model) return '等待人物比对权重，采集时先保存行人图。';
    const selected = models.find(model => model.id === saved.model);
    return selected?.ready ? '' : '模型 ' + saved.model + ' 未就绪，先存图。';
  }

  function populate(data) {
    models = data.models;
    saved = data.settings;
    const select = form.elements.model;
    select.replaceChildren(new Option('自动（仅一个模型就绪时使用）', ''));
    for (const model of models) {
      select.add(new Option(model.id + ' · ' + model.stage + (model.ready ? '' : ' · 等待权重'), model.id));
    }
    if (saved.model && !models.some(m => m.id === saved.model)) {
      select.add(new Option(saved.model + ' · 当前未登记', saved.model));
    }
    select.value = saved.model || '';
    for (const key of ['fps', 'confidence']) form.elements[key].value = saved[key];
    for (const key of ratioKeys) form.elements[key].value = percent(saved[key]);
    fields.disabled = false;
    note.textContent = describe();
  }

  function open() {
    if (loading || saving || dirty) return loading;
    loading = api('/api/collection/settings').then(data => {
      if (!dirty) populate(data);
    }).catch(error => {note.textContent = error.message;}).finally(() => {loading = null;});
    return loading;
  }

  async function saveEdits() {
    if (saving) return saving;
    if (loading) await loading;
    if (!dirty) return;
    form.elements.confidence.setCustomValidity(form.elements.confidence.valueAsNumber > 0 ? '' : '置信度必须大于 0。');
    if (!form.checkValidity()) {
      const pro = document.getElementById('device-pro-options');
      if (pro) pro.open = true;
      panel.open = true;
      form.reportValidity();
      throw new Error('请核对建库参数。');
    }
    const data = {model: form.elements.model.value || null, fps: form.elements.fps.valueAsNumber,
      confidence: form.elements.confidence.valueAsNumber};
    for (const key of ratioKeys) {
      const value = form.elements[key].valueAsNumber;
      data[key] = value === percent(saved[key]) ? saved[key] : value / 100;
    }
    fields.disabled = true;
    saving = api('/api/collection/settings', {method: 'PUT', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(data)}).then(result => {
      saved = result;
      dirty = false;
      note.textContent = '已保存。' + describe();
    }).finally(() => {fields.disabled = false; saving = null;});
    return saving;
  }

  function renderWorker(last) {
    applied.hidden = !last;
    if (!last) return;
    const time = new Date(last.updated_at).toLocaleString('zh-CN', {hour12: false});
    const model = last.loaded_model || ((last.model || '自动') + '（尚未加载）');
    applied.textContent = '最近生效（' + time + '） · 模型 ' + model +
      ' · ' + last.fps + ' 帧/秒 · 置信度 ' + last.confidence + ' · 最小宽 ' +
      percent(last.min_width_ratio) + '%、高 ' + percent(last.min_height_ratio) + '%';
  }

  form.addEventListener('input', () => {
    dirty = true;
    form.elements.confidence.setCustomValidity('');
    note.textContent = '建库设置已修改，保存或开始采集时生效。';
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    saveEdits().catch(error => {note.textContent = error.message;});
  });
  panel.addEventListener('toggle', () => {if (panel.open) open();});
  return {open, saveEdits, renderWorker};
})();
