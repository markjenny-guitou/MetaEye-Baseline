'use strict';

window.MetaEyeRetention = (() => {
  const form = document.getElementById('camera-retention');
  const summary = document.getElementById('retention-message');
  const button = form.querySelector('button');
  let loaded = false;
  async function open() {
    if (loaded || !state.status || state.status.team || state.status.mode === 'public') return;
    form.hidden = false;
    try {
      const data = await api('/api/capture/retention');
      if (!loaded) {
        for (const name of ['evidence_days', 'video_days']) form.elements[name].value = data[name];
        loaded = true;
        button.disabled = false;
      }
    } catch (error) { summary.textContent = error.message; }
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    button.disabled = true;
    try {
      const data = Object.fromEntries(['evidence_days', 'video_days'].map(name => [name, form.elements[name].valueAsNumber]));
      await api('/api/capture/retention', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)});
      summary.textContent = '已保存，后台将按新期限清理到期数据。';
    } catch (error) { summary.textContent = error.message; }
    finally { button.disabled = false; }
  });
  return {open};
})();
