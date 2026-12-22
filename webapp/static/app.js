'use strict';

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const names = {visible: '彩色', thermal: '红外'};
const state = {status: null, query: null, record: null, busy: false, initializing: true, samples: [], galleryPage: 1, galleryPages: 1, galleryRequest: 0, stream: null, snapshot: null, crop: null, cropStart: null};
let queryUploading = false;
let toastTimer;
let networkPreview = null;
let cameraAttempt = 0;

/* Sliding pill indicator for segmented controls & main nav */
function updateIndicator(container, selector) {
  if (!container || container.hidden) return;
  let pill = container.querySelector(':scope > .seg-indicator');
  if (!pill) {
    pill = document.createElement('span');
    pill.className = 'seg-indicator';
    pill.setAttribute('aria-hidden', 'true');
    container.prepend(pill);
  }
  const active = container.querySelector(selector);
  if (!active || active.offsetWidth === 0) {
    container.classList.remove('has-indicator');
    return;
  }
  pill.style.width = active.offsetWidth + 'px';
  pill.style.transform = `translateX(${active.offsetLeft}px)`;
  container.classList.add('has-indicator');
}

function syncNavIndicator() {
  requestAnimationFrame(() => updateIndicator(document.querySelector('.main-nav'), 'a[aria-current="page"]'));
}

function pulseScan() {
  for (const id of ['ep-stage', 'query-stage']) {
    const node = $(id);
    if (!node || node.offsetParent === null) continue;
    node.classList.remove('scanning');
    void node.offsetWidth;
    node.classList.add('scanning');
    clearTimeout(node._scanTimer);
    node._scanTimer = setTimeout(() => node.classList.remove('scanning'), 620);
  }
}

/* Sync hidden <select> with clean segmented pill buttons automatically. */
const pillSyncs = [];
function bindPills(selectId, containerId) {
  const select = $(selectId);
  const container = $(containerId);
  if (!select || !container) return;
  function render() {
    const options = [...select.options];
    container.hidden = options.length <= 1;
    const existing = container.querySelector(':scope > .seg-indicator');
    const buttons = options.map(option => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'seg-btn';
      btn.textContent = option.textContent;
      btn.disabled = select.disabled || option.disabled;
      btn.setAttribute('aria-pressed', String(option.value === select.value));
      btn.onclick = () => {
        if (select.disabled || option.disabled) return;
        if (select.value !== option.value) {
          select.value = option.value;
          select.dispatchEvent(new Event('change', {bubbles: true}));
        }
        render();
      };
      return btn;
    });
    container.replaceChildren(...(existing ? [existing] : []), ...buttons);
    requestAnimationFrame(() => updateIndicator(container, '.seg-btn[aria-pressed="true"]'));
  }
  select.addEventListener('change', render);
  new MutationObserver(render).observe(select, {childList: true, subtree: true, characterData: true, attributes: true});
  pillSyncs.push(render);
  render();
}

function syncAllPills() {
  for (const fn of pillSyncs) fn();
  syncNavIndicator();
  const th = $('threshold-pills');
  if (th) requestAnimationFrame(() => updateIndicator(th, '.seg-btn[aria-pressed="true"]'));
  for (const fn of selectSyncs) fn();
}

/* Modern custom dropdown replacing native OS <select> menus */
const selectSyncs = [];
let openSelectCloser = null;

function enhanceSelect(select) {
  if (!select || select.hidden || select.dataset.enhanced === '1') return;
  select.dataset.enhanced = '1';
  const wrap = document.createElement('div');
  wrap.className = 'ui-select';
  if (select.style.minWidth) wrap.style.minWidth = select.style.minWidth;
  if (select.style.width === 'auto') wrap.style.width = 'auto';
  select.parentNode.insertBefore(wrap, select);
  wrap.append(select);
  select.classList.add('ui-select-native');
  select.tabIndex = -1;

  const trigger = document.createElement('button');
  trigger.type = 'button';
  trigger.className = 'ui-select-trigger';
  trigger.setAttribute('aria-haspopup', 'listbox');
  trigger.setAttribute('aria-expanded', 'false');
  const labelSpan = document.createElement('span');
  labelSpan.className = 'ui-select-label';
  trigger.append(labelSpan);
  trigger.insertAdjacentHTML('beforeend',
    '<svg class="ui-select-chevron" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m4 6 4 4 4-4"/></svg>');

  const menu = document.createElement('div');
  menu.className = 'ui-select-menu';
  menu.setAttribute('role', 'listbox');
  menu.hidden = true;
  wrap.append(trigger, menu);

  function close() {
    menu.hidden = true;
    trigger.setAttribute('aria-expanded', 'false');
    wrap.classList.remove('drop-up');
    if (openSelectCloser === close) openSelectCloser = null;
  }

  function render() {
    const selected = select.selectedOptions[0] || select.options[0];
    labelSpan.textContent = selected ? selected.textContent : '请选择';
    trigger.disabled = select.disabled;
    menu.replaceChildren(...[...select.options].map(option => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ui-select-option';
      btn.setAttribute('role', 'option');
      btn.disabled = option.disabled;
      btn.setAttribute('aria-selected', String(option.value === select.value && option.selected));
      btn.innerHTML = `<span>${esc(option.textContent)}</span><svg class="ui-select-check" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3.5 8.5 3 3 6-6.5"/></svg>`;
      btn.onclick = () => {
        if (option.disabled) return;
        const changed = select.value !== option.value;
        select.value = option.value;
        close();
        render();
        if (changed) select.dispatchEvent(new Event('change', {bubbles: true}));
        trigger.focus();
      };
      return btn;
    }));
  }

  trigger.addEventListener('click', (event) => {
    event.stopPropagation();
    if (select.disabled) return;
    const willOpen = menu.hidden;
    if (openSelectCloser && openSelectCloser !== close) openSelectCloser();
    if (!willOpen) return close();
    render();
    const rect = trigger.getBoundingClientRect();
    wrap.classList.toggle('drop-up', window.innerHeight - rect.bottom < 220 && rect.top > 220);
    menu.hidden = false;
    trigger.setAttribute('aria-expanded', 'true');
    openSelectCloser = close;
  });

  trigger.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') close();
  });

  select.addEventListener('change', render);
  new MutationObserver(render).observe(select, {childList: true, subtree: true, characterData: true, attributes: true});
  selectSyncs.push(render);
  render();
}

function enhanceAllSelects() {
  document.querySelectorAll('select:not([hidden])').forEach(enhanceSelect);
}

document.addEventListener('click', (event) => {
  if (openSelectCloser && !event.target.closest('.ui-select')) openSelectCloser();
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && openSelectCloser) openSelectCloser();
});

/* Advanced tools dropdown in top bar */
const toolsTrigger = $('tools-trigger');
const toolsDropdown = $('tools-dropdown');
if (toolsTrigger && toolsDropdown) {
  toolsTrigger.addEventListener('click', (event) => {
    event.stopPropagation();
    const open = toolsDropdown.hidden;
    toolsDropdown.hidden = !open;
    toolsTrigger.setAttribute('aria-expanded', String(open));
  });
  document.addEventListener('click', (event) => {
    if (!toolsDropdown.hidden && !event.target.closest('#tools-wrap')) {
      toolsDropdown.hidden = true;
      toolsTrigger.setAttribute('aria-expanded', 'false');
    }
  });
  toolsDropdown.addEventListener('click', () => {
    toolsDropdown.hidden = true;
    toolsTrigger.setAttribute('aria-expanded', 'false');
  });
}

function saveFilters() {
  if (window.MetaEyeDemo) return;
  if (state.initializing) return;
  const url = new URL(location.href);
  const values = {
    qmod: $('query-modality').value, gallery: $('search-gallery').value,
    model: $('search-model').value, compare: $('compare-model').value,
    gsource: $('gallery-source').value, gmod: $('gallery-modality').value,
    gcammod: $('camera-gallery-modality').value === 'all' ? '' : $('camera-gallery-modality').value,
    gpage: state.galleryPage, filter: $('gallery-filter').value, image: state.query?.id || '',
  };
  Object.entries(values).forEach(([key, value]) => value ? url.searchParams.set(key, value) : url.searchParams.delete(key));
  history.replaceState(null, '', url);
}

function restoreFilters() {
  const params = new URLSearchParams(location.search);
  [['qmod', 'query-modality'], ['gallery', 'search-gallery'], ['gsource', 'gallery-source'], ['gmod', 'gallery-modality'], ['gcammod', 'camera-gallery-modality']].forEach(([key, id]) => {
    const value = params.get(key);
    if ([...$(id).options].some((option) => option.value === value)) $(id).value = value;
  });
  state.galleryPage = Math.max(1, Math.min(100000, Number.parseInt(params.get('gpage'), 10) || 1));
  $('gallery-filter').value = params.get('filter') || '';
  syncAllPills();
}

function toast(message) {
  clearTimeout(toastTimer);
  $('toast').textContent = message;
  $('toast').hidden = false;
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 3800);
}

async function api(path, options = {}) {
  if (window.MetaEyeDemo) return window.MetaEyeDemo.request(path, options);
  let response;
  try { response = await fetch(path, options); }
  catch { throw new Error('无法连接本地服务，请确认启动窗口正在运行。'); }
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && payload.detail === '请先登录玄瞳。') location.replace('/login');
    const detail = typeof payload.detail === 'string' ? payload.detail : '操作失败，请稍后重试。';
    throw new Error(detail);
  }
  return payload;
}

function guarded(action) {
  return async (...args) => { try { await action(...args); } catch (error) { toast(error.message); } };
}

function route() {
  const allowed = ['search', 'devices', 'trajectory', 'gallery', 'diagnostics', 'records'];
  if (window.MetaEyeDemo) allowed.splice(allowed.indexOf('diagnostics'), 1);
  if (state.status?.team) allowed.push('training');
  const page = allowed.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'search';
  document.querySelectorAll('[data-page]').forEach((element) => { element.hidden = element.dataset.page !== page; });
  document.querySelectorAll('[data-nav]').forEach((element) => {
    if (element.dataset.nav === page) element.setAttribute('aria-current', 'page');
    else element.removeAttribute('aria-current');
  });
  if (toolsTrigger) {
    toolsTrigger.classList.toggle('active', ['trajectory', 'records', 'diagnostics', 'training'].includes(page));
  }
  if (page !== 'devices') stopCamera();
  refreshRecentCamera();
  window.MetaEyeCollection?.show(page === 'devices' && state.status?.local_collection);
  if (page === 'search' && state.status && $('search-gallery').value !== 'camera') window.MetaEyeDevice.show('search');
  if (page === 'devices') window.MetaEyeRetention.open();
  if (page === 'gallery') loadGallery();
  if (page === 'records') loadRecords();
  if (page === 'diagnostics') loadDiagnostics();
  if (page === 'training') window.MetaEyeTeam.loadTraining();
  if (page === 'trajectory') window.MetaEyeTrajectory.open();
  const nav = document.querySelector(`[data-nav="${page}"]`);
  document.title = nav ? `玄瞳 · ${nav.textContent}` : '玄瞳 MetaEye';
  syncNavIndicator();
  requestAnimationFrame(syncAllPills);
}

function modelOption(model) {
  return `<option value="${esc(model.id)}" ${model.ready ? '' : 'disabled'}>${esc(model.name)} · ${esc(model.ready ? model.stage : '未就绪')}</option>`;
}

async function loadStatus() {
  state.status = await api('/api/status');
  if (location.hash === '#trajectory') window.MetaEyeTrajectory.maintenance();
  window.MetaEyeCollection?.show(location.hash === '#devices' && state.status.local_collection);
  if (location.hash === '#devices') window.MetaEyeRetention.open();
  const gallery = state.status.public_gallery;
  for (const id of ['search-gallery', 'gallery-source']) {
    const opt = $(id).querySelector('option[value="regdb"]');
    if (opt) opt.textContent = gallery.name || '公开测试集';
  }
  $('sample-description').textContent = gallery.description || '';
  $('sample-description').hidden = Boolean(gallery.source_url || gallery.url);
  const srcUrl = gallery.source_url || gallery.url;
  const licUrl = gallery.license_url || gallery.license;
  $('sample-credits').hidden = !srcUrl;
  $('sample-license').hidden = !licUrl;
  if (srcUrl) {
    $('sample-credits').href = srcUrl;
    $('sample-credits').textContent = gallery.description;
  }
  if (licUrl) $('sample-license').href = licUrl;
  const params = new URLSearchParams(location.search);
  const previous = params.get('model') || $('search-model').value;
  const cameraModels = state.status.models.filter(item => item.trajectory_ready);
  $('home-model').replaceChildren(...cameraModels.map(item => new Option(item.name + ' · ' + item.stage, item.id)));
  if (cameraModels.some(item => item.id === $('tr-model').value)) $('home-model').value = $('tr-model').value;
  const ready = state.status.models.filter((model) => model.ready);
  $('search-model').innerHTML = ready.length ? state.status.models.map(modelOption).join('') : '<option value="">无可用模型</option>';
  $('search-model').value = ready.some((item) => item.id === previous) ? previous : state.status.default_model || '';
  $('compare-model').innerHTML = '<option value="">不对比</option>' + state.status.models.map(modelOption).join('');
  if (ready.some((item) => item.id === params.get('compare'))) $('compare-model').value = params.get('compare');
  $('connection-status').textContent = state.status.mode === 'public' ? '在线' : '已连接';
  $('connection-status').classList.remove('offline');
  $('connection-error').hidden = true;
  if (!$('page-search').hidden && $('search-gallery').value !== 'camera') window.MetaEyeDevice.show('search');
  modelNotice();
  updateContext();
  syncAllPills();
  saveFilters();
}

function modelNotice() {
  const model = state.status?.models.find((item) => item.id === $('search-model').value);
  const camera = $('search-gallery').value === 'camera';
  const notice = $('model-notice');
  const demoModel = model && (model.id === 'baseline-pipeline' || model.stage.includes('流程'));
  notice.hidden = !state.status || camera || Boolean(model?.ready && !demoModel);
  if (!notice.hidden) notice.textContent = model?.ready
    ? '当前使用测试权重，结果请人工核对。'
    : '还没有放好模型文件，可先浏览相册或拍录。';
  $('run-search').disabled = camera || state.busy || queryUploading || !state.query || !model?.ready;
  $('camera-search').disabled = state.busy || queryUploading || state.initializing;
  [...$('compare-model').options].forEach((option) => {
    if (!option.value) return;
    const entry = state.status?.models.find((item) => item.id === option.value);
    option.disabled = !entry?.ready || option.value === $('search-model').value;
  });
  if ($('compare-model').selectedOptions[0]?.disabled) $('compare-model').value = '';
}

function updateContext() {
  const modality = $('query-modality').value;
  const target = modality === 'visible' ? 'thermal' : 'visible';
  const source = $('search-gallery').value;
  const camera = source === 'camera';
  $('image-search-settings').hidden = camera;
  $('home-options').hidden = !camera;
  const sourceLabel = source === 'camera' ? '' : source === 'local' ? ' · 手动相册' : ' · 公开集';
  const modLabel = modality === 'thermal' ? ' · 红外' : '';
  $('search-advanced').querySelector('summary').textContent = '更多选项' + sourceLabel + modLabel;
  $('camera-period').hidden = !camera;
  $('run-search').hidden = camera;
  $('recent-camera').hidden = !camera || !$('home-results').hidden;
  $('sample-strip').closest('.sample-section').hidden = camera || !state.samples.length;
  $('choose-sample').hidden = camera || !state.samples.length;
  $('image-results').hidden = camera;
  refreshRecentCamera();
  $('camera-search').hidden = !camera;
  $('direction-tag').textContent = camera ? '监控录像' : `${names[modality]} → ${names[target]}`;
  $('query-modality-tag').textContent = names[modality];
  $('query-modality-tag').hidden = modality === 'visible';
  $('gallery-count').textContent = camera ? '监控录像' : state.status ? `${names[target]} ${state.status.counts[source][target].toLocaleString()} 张` : '—';
  $('query-type').textContent = state.query ? (state.query.source === 'regdb' ? '样例' : state.query.camera === '本地上传' ? '上传' : '截图') : '未选';
  $('local-gallery-links').hidden = source !== 'local';
  if (source === 'local' && state.status) {
    const counts = state.status.counts.local;
    $('local-gallery-target').textContent = `彩色 ${counts.visible} 张 · 红外 ${counts.thermal} 张`;
  }
}

function clearResults() {
  state.record = null;
  window.CameraSearch.reset();
  $('review-panel').hidden = true;
  if ($('search-gallery').value === 'camera') {
    $('result-subtitle').textContent = '';
    $('results-area').replaceChildren();
    return;
  }
  $('result-subtitle').textContent = '';
  $('results-area').innerHTML = '<div class="empty result-empty"><svg class="large-icon" aria-hidden="true"><use href="#i-search"/></svg><h3>选张照片点「开始找人」</h3></div>';
}

async function setQuery(item, reset = true, uploaded = false) {
  if (queryUploading && !uploaded) return;
  if (state.busy) { toast('正在查找，请稍等一下。'); return; }
  if (!reset) window.CameraSearch.reset();
  state.query = item;
  $('query-image').src = item.url;
  $('query-image').hidden = false;
  $('query-stage').classList.add('has-image');
  $('query-empty').hidden = true;
  $('query-source').textContent = item.camera || '本地照片';
  $('query-source').hidden = false;
  $('query-meta-bar').hidden = false;
  $('query-label').textContent = item.label;
  $('query-detail').disabled = false;
  $('upload-query').querySelector('span').textContent = '换一张';
  const changedModality = $('query-modality').value !== item.modality;
  $('query-modality').value = item.modality;
  if (changedModality) await loadSamples(false);
  document.querySelectorAll('.sample').forEach((button) => button.setAttribute('aria-pressed', String(button.dataset.id === item.id)));
  if (reset) clearResults();
  modelNotice();
  updateContext();
  saveFilters();
}

async function loadSamples(selectFirst = false) {
  const modality = $('query-modality').value;
  const payload = await api(`/api/samples?modality=${modality}`);
  if ($('query-modality').value !== modality) return;
  state.samples = payload.items;
  $('choose-sample').hidden = !payload.items.length || $('search-gallery').value === 'camera';
  $('sample-strip').closest('.sample-section').hidden = !payload.items.length || $('search-gallery').value === 'camera';
  $('sample-strip').innerHTML = payload.items.map((item, index) => `<button class="sample" data-id="${esc(item.id)}" aria-label="样例 ${index + 1}" aria-pressed="${item.id === state.query?.id}"><img src="${item.url}" alt="${esc(item.label)}" loading="lazy"><span>样例 ${index + 1}</span></button>`).join('');
  $('sample-strip').querySelectorAll('button').forEach((button) => button.addEventListener('click', guarded(() => setQuery(payload.items.find((item) => item.id === button.dataset.id)))));
  if (selectFirst && payload.items.length) await setQuery(payload.items[0]);
}

function busy(value) {
  state.busy = value;
  for (const id of ['home-model', 'home-window', 'home-start', 'home-end', 'home-threshold', 'home-scope', 'home-device']) $(id).disabled = value;
  $('run-search').setAttribute('aria-busy', String(value));
  $('run-search').querySelector('span').textContent = value ? '正在找…' : '开始找人';
  ['query-modality', 'search-model', 'search-device', 'compare-model', 'search-gallery', 'upload-query', 'choose-sample'].forEach((id) => { $(id).disabled = value; });
  syncAllPills();
  modelNotice();
}

async function runSearch() {
  if (state.busy || queryUploading || $('search-gallery').value === 'camera') return;
  if (!state.query || !$('search-model').value) { toast('请先选照片。'); return; }
  busy(true);
  $('review-panel').hidden = true;
  $('results-area').innerHTML = '<div class="empty result-empty"><svg class="large-icon" aria-hidden="true"><use href="#i-search"/></svg><h3>正在找人…</h3></div>';
  const modelIds = [$('search-model').value];
  if ($('compare-model').value) modelIds.push($('compare-model').value);
  const request = {query_id: state.query.id, model_ids: modelIds, gallery: $('search-gallery').value, top_k: 5};
  try {
    request.device = await window.MetaEyeDevice.requestDevice('search', modelIds[0]);
    const record = await api('/api/search', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(request)});
    renderResults(record);
    toast('找好啦');
  } catch (error) {
    state.record = null;
    $('results-area').innerHTML = `<div class="empty result-empty"><h3>没找到</h3><p>${esc(error.message)}</p><button class="button quiet" id="retry-search">重试</button></div>`;
    $('retry-search').addEventListener('click', guarded(runSearch));
  } finally { busy(false); }
}

function searchDeviceLabel(output) {
  if (!output.runtime) return output.device || '';
  return window.MetaEyeDevice.format(output.runtime);
}

function renderResults(record) {
  state.record = record;
  $('result-subtitle').textContent = formatTime(record.created_at);
  $('results-area').innerHTML = record.outputs.map((output, index) => `<div class="model-line"><h3>${esc(output.model_name)} <span class="tag ${output.stage.includes('流程') ? 'warn' : 'cool'}">${esc(output.stage)}</span></h3><small>${output.gallery_size.toLocaleString()} 张中选前 ${output.results.length}</small></div><div class="candidate-grid">${output.results.map((item) => `<button class="candidate ${record.review.image_id === item.id ? 'confirmed' : ''}" data-output="${index}" data-id="${esc(item.id)}"><div class="candidate-image"><img src="${item.url}" alt="第 ${item.rank} 名" loading="lazy"><span class="candidate-rank num">#${item.rank}</span></div><span class="candidate-score">像 <b class="num">${Math.round(item.score * 100)}%</b></span><span class="candidate-name">${esc(item.label)}</span><span class="candidate-hint">${record.review.image_id === item.id ? '已确认' : '点击核对'}</span></button>`).join('')}</div><div class="timing-line"><span>耗时 <b class="num">${(output.timing.total_ms / 1000).toFixed(2)}s</b></span><span>${esc(searchDeviceLabel(output))}</span></div>`).join('');
  $('results-area').querySelectorAll('.candidate').forEach((button) => button.addEventListener('click', () => {
    const output = record.outputs[Number(button.dataset.output)];
    showImage(output.results.find((item) => item.id === button.dataset.id), {review: true, output});
  }));
  $('review-panel').hidden = false;
  $('review-state').textContent = reviewText(record.review);
}

function reviewText(review) {
  return review.decision === 'candidate' ? '已标为同一个人' : review.decision === 'no_match' ? '已标为都不是' : '点照片核对';
}

async function saveReview(decision, imageId) {
  if (!state.record) return;
  const record = await api(`/api/records/${state.record.id}/review`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({decision, image_id: imageId || null})});
  renderResults(record);
  $('image-dialog').close();
  toast('已保存');
}

function showImage(item, options = {}) {
  $('dialog-title').textContent = item.label;
  $('detail-image').src = item.url;
  $('detail-image').alt = item.label;
  const timeSource = {frame_received: '监控帧', browser_snapshot: '摄像头截图'}[item.capture_time_source];
  const captured = item.captured_at ? `${formatTime(item.captured_at)}${timeSource ? '（' + timeSource + '）' : ''}` : '';
  const metaLines = [
    `类型　${names[item.modality]}`,
    `来源　${item.camera || '公开集'}`,
    ...(captured ? [`时间　${captured}`] : []),
    ...(options.review ? [`像　${Math.round(item.score * 100)}%（${item.score.toFixed(3)}）`] : []),
  ];
  $('detail-meta').innerHTML = metaLines.map(line => `<p>${esc(line)}</p>`).join('');
  $('detail-actions').innerHTML = options.review
    ? '<button class="button primary" id="confirm-candidate">是同一个人</button><button class="button quiet" id="revoke-review">取消标记</button>'
    : '<button class="button primary" id="detail-query">找这个人</button>';
  if (options.review) {
    $('confirm-candidate').onclick = guarded(() => saveReview('candidate', item.id));
    $('revoke-review').onclick = guarded(() => saveReview('pending'));
  } else {
    $('detail-query').onclick = guarded(async () => { await setQuery(item); $('image-dialog').close(); location.hash = 'search'; });
  }
  if (!$('image-dialog').open) $('image-dialog').showModal();
}

async function uploadImage(file, {modality, label = '', camera = '本地上传', gallery = false, capturedAt, timeSource}) {
  if (file.size > 12 * 1024 * 1024) throw new Error('照片太大啦（需小于 12 MB）。');
  const form = new FormData();
  form.append('file', file, file.name || 'camera-crop.png');
  form.append('modality', modality);
  form.append('label', label);
  form.append('camera', camera);
  form.append('in_gallery', String(gallery));
  if (capturedAt) {
    form.append('captured_at', capturedAt);
    form.append('capture_time_source', timeSource);
  }
  const result = await api('/api/images', {method: 'POST', body: form});
  if (gallery) await refreshCounts().catch(() => {});
  return result;
}

async function refreshCounts() {
  const payload = await api('/api/status');
  if (state.status) state.status.counts = payload.counts;
  else state.status = payload;
  updateContext();
}

async function loadGallery() {
  saveFilters();
  const version = ++state.galleryRequest;
  const source = $('gallery-source').value;
  const camera = source === 'camera';
  $('still-gallery-mode').hidden = camera;
  $('camera-gallery-mode').hidden = !camera;
  $('gallery-name-search').hidden = camera;
  $('gallery-upload').hidden = camera;
  $('camera-overview').hidden = !camera;
  $('camera-feed-head').hidden = !camera;
  $('gallery-grid').classList.toggle('camera-grid', camera);
  clearTimeout(cameraGalleryTimer);
  $('gallery-grid').innerHTML = '<div class="empty" style="grid-column:1/-1"><p>读取中…</p></div>';
  $('gallery-prev').disabled = $('gallery-next').disabled = true;
  $('gallery-pagination').textContent = '—';
  $('gallery-summary').textContent = '';
  syncAllPills();
  if (camera) return refreshCameraGallery(version);
  const params = new URLSearchParams({source, modality: $('gallery-modality').value, page: state.galleryPage, q: $('gallery-filter').value, size: 24});
  try {
    const payload = await api(`/api/gallery?${params}`);
    if (version !== state.galleryRequest) return;
    state.galleryPages = payload.pages;
    $('gallery-summary').textContent = `${payload.total.toLocaleString()} 张`;
    $('gallery-pagination').textContent = `${payload.page} / ${payload.pages}`;
    $('gallery-prev').disabled = payload.page <= 1;
    $('gallery-next').disabled = payload.page >= payload.pages;
    $('gallery-grid').innerHTML = payload.items.length
      ? payload.items.map((item) => `<button class="gallery-item" data-id="${esc(item.id)}"><img src="${item.url}" alt="${esc(item.label)}" loading="lazy"><span>${esc(item.label)}</span></button>`).join('')
      : '<div class="empty" style="grid-column:1/-1"><h3>没有照片</h3></div>';
    $('gallery-grid').querySelectorAll('button').forEach((button) => button.addEventListener('click', () => showImage(payload.items.find((item) => item.id === button.dataset.id))));
  } catch (error) {
    if (version !== state.galleryRequest) return;
    $('gallery-grid').innerHTML = `<div class="empty" style="grid-column:1/-1"><h3>读取失败</h3><p>${esc(error.message)}</p></div>`;
    $('gallery-pagination').textContent = '—';
  }
}

function formatTime(value) {
  return window.MetaEyeDemo?.relativeTime?.(value) ?? new Date(value).toLocaleString('zh-CN', {hour12: false});
}
function percent(value) { return Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : '—'; }

function recordRow(record) {
  const failed = record.status === 'failed';
  const reviewLabel = record.review.decision === 'candidate' ? '已确认' : record.review.decision === 'no_match' ? '都不是' : '未核对';
  const stateLabel = failed ? `<span class="team-error">${esc(record.error)}</span>` : esc(reviewLabel);
  const loadButton = failed ? '—' : `<button class="text-button" type="button" data-record="${esc(record.id)}">打开</button>`;
  const gallery = record.gallery === 'regdb' ? state.status?.public_gallery?.name || '公开集' : '手动相册';
  const models = record.outputs.map((output) => esc(output.model_name)).join(' + ') || esc(record.model_ids.join(' + '));
  return `<tr><td><div class="record-query"><img src="${esc(record.query.url)}" alt="">
    <div>${esc(record.query.label)}<small>${esc(gallery)}</small></div></div></td>
    <td class="num">${esc(formatTime(record.created_at))}</td>
    <td><details><summary>${failed ? '失败' : reviewLabel}</summary>${names[record.query.modality]} → ${names[record.target_modality]}<br>${models}<br>${stateLabel}</details></td>
    <td>${loadButton}</td></tr>`;
}

let recordRequest = 0;
async function loadRecords() {
  const request = ++recordRequest;
  const camera = $('record-source').value === 'camera';
  $('still-export').hidden = camera;
  $('record-policy').hidden = camera;
  $('record-count').textContent = '';
  $('records-content').innerHTML = '<p class="muted">读取中…</p>';
  syncAllPills();
  try {
    if (camera) {
      const {items} = await api('/api/trajectory/queries');
      if (request !== recordRequest) return;
      $('record-count').textContent = items.length + ' 条';
      $('records-content').innerHTML = items.length ? items.map(item => `
        <div class="trace-record"><img loading="lazy" alt="" src="${window.MetaEyeDemo ? esc(item.image) : '/api/trajectory/queries/' + encodeURIComponent(item.id) + '/image'}">
          <div><strong>${esc(formatTime(item.created_at))}</strong>
          <p class="help">${esc(formatTime(item.start))} – ${esc(formatTime(item.end))}</p></div>
          <button class="text-button" data-trace="${esc(item.id)}">查看 →</button></div>`).join('') :
        '<div class="empty"><h3>还没有记录</h3><a class="button primary" href="#search">去找人</a></div>';
      $('records-content').querySelectorAll('[data-trace]').forEach(button => {
        button.onclick = () => window.MetaEyeTrajectory.inspect(button.dataset.trace);
      });
      return;
    }
    const {items, limit} = await api('/api/records');
    if (request !== recordRequest) return;
    $('record-count').textContent = limit ? `${items.length} / ${limit} 条` : `${items.length} 条`;
    $('records-content').innerHTML = items.length
      ? `<div class="table-wrap"><table><thead><tr><th scope="col">照片</th><th scope="col">时间</th><th scope="col">状态</th><th scope="col"></th></tr></thead><tbody>${items.map(recordRow).join('')}</tbody></table></div>`
      : '<div class="empty"><h3>还没有记录</h3><a class="button primary" href="#search">去找人</a></div>';
    $('records-content').querySelectorAll('[data-record]').forEach((button) => button.addEventListener('click', guarded(async () => {
      const record = items.find((item) => item.id === button.dataset.record);
      if (state.busy) throw new Error('请等当前查找完成。');
      await setQuery(record.query, false);
      $('search-gallery').value = record.gallery;
      if (state.status.models.some((entry) => entry.ready && entry.id === record.model_ids[0])) $('search-model').value = record.model_ids[0];
      $('compare-model').value = record.model_ids[1] || '';
      modelNotice(); updateContext(); renderResults(record); location.hash = 'search';
      toast('已打开历史记录');
    })));
  } catch (error) {
    if (request !== recordRequest) return;
    $('records-content').innerHTML = `<div class="empty"><h3>读取失败</h3><p>${esc(error.message)}</p></div>`;
  }
}

async function loadDiagnostics() {
  $('diagnostics-content').innerHTML = '<p class="muted">读取中…</p>';
  try {
    const payload = await api('/api/diagnostics');
    const v = payload.verification;
    const select = $('analysis-model');
    const previous = select.value;
    select.replaceChildren(...payload.runs.map((run, i) => new Option(run.stage ? `${run.name} · ${run.stage}` : run.name, i)));
    if (previous && select.options[previous]) select.value = previous;
    else select.selectedIndex = Math.max(0, payload.runs.findIndex(run => run.ready));
    select.disabled = !payload.runs.length;
    const verification = `<article class="diagnostic-block"><div class="section-line"><h2>RAHSM 验证</h2><span class="tag cool">${esc(v.date)} / ${esc(v.result)}</span></div><div class="diagnostic-body"><div class="verification-row"><div><b class="num">${v.rahsm_checks}</b><p>RAHSM 检查</p></div><div><b class="num">${v.existing_baseline_checks}</b><p>基线检查</p></div><div><b>合成数据</b><p>公式与流程验证</p></div></div></div></article>`;
    const progress = `<article class="diagnostic-block"><div class="section-line"><h2>研究模块</h2></div><div class="diagnostic-body"><div class="table-wrap"><table><thead><tr><th scope="col">模块</th><th scope="col">状态</th></tr></thead><tbody>${payload.extensions.map((extension) => `<tr><td>${esc(extension.name)}</td><td>${esc(extension.state)}</td></tr>`).join('')}</tbody></table></div></div></article>`;
    const metrics = run => `<article class="diagnostic-block"><div class="section-line"><h2>${esc(run.name)}</h2><span class="tag ${run.stage.includes('流程') ? 'warn' : 'ok'}">${esc(run.stage)} · ${run.ready ? '可用' : '未就绪'}</span></div><div class="diagnostic-body">${run.metrics ? `<div class="table-wrap"><table><thead><tr><th scope="col">方向</th><th scope="col">Rank-1</th><th scope="col">mAP</th><th scope="col">mINP</th></tr></thead><tbody>${[['visible_to_thermal','彩色 → 红外'],['thermal_to_visible','红外 → 彩色']].map(([key,label]) => `<tr><td>${label}</td><td class="num">${percent(run.metrics[key]?.rank1)}</td><td class="num">${percent(run.metrics[key]?.mAP)}</td><td class="num">${percent(run.metrics[key]?.mINP)}</td></tr>`).join('')}</tbody></table></div>` : '<p class="muted">暂无评测数据</p>'}${run.epochs.length ? `<details class="options detail-log"><summary>训练日志 (${run.epochs.length} 轮)</summary><pre>${esc(JSON.stringify(run.epochs, null, 2))}</pre></details>` : ''}</div></article>`;
    const show = () => {
      const run = payload.runs[select.value];
      $('diagnostics-content').innerHTML = (run ? metrics(run) : '<p class="muted">暂无模型</p>') +
        '<details class="options"><summary>软件验证与进度</summary>' + verification + progress + '</details>';
    };
    select.onchange = show;
    show();
  } catch (error) {
    $('diagnostics-content').innerHTML = `<div class="empty"><h3>读取失败</h3><p>${esc(error.message)}</p></div>`;
  }
}

/* Camera preview & crop */
async function connectCamera() {
  stopCamera();
  hideCapture();
  const attempt = cameraAttempt;
  $('device-message').textContent = '';
  $('connect-camera').disabled = true;
  $('stop-camera').disabled = false;
  try {
    if ($('camera-type').value === 'network') await connectNetworkCamera(attempt);
    else await connectLocalCamera(attempt);
  } catch (error) {
    if (attempt !== cameraAttempt) return;
    stopCamera();
    $('device-message').textContent = error.message;
  } finally {
    if (attempt === cameraAttempt) $('connect-camera').disabled = Boolean(networkPreview || state.stream);
  }
}

async function connectLocalCamera(attempt) {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error('浏览器不支持摄像头，请在本机 Chrome 或 Edge 打开。');
  $('camera-state').textContent = '等待授权…';
  try {
    const id = $('camera-select').value;
    const stream = await navigator.mediaDevices.getUserMedia({video: id ? {deviceId: {exact: id}} : {width: {ideal: 1280}, height: {ideal: 720}}, audio: false});
    if (attempt !== cameraAttempt) { stream.getTracks().forEach((track) => track.stop()); return; }
    state.stream = stream;
    $('camera-video').srcObject = stream;
    showLivePreview(false);
    stream.getVideoTracks()[0].addEventListener('ended', () => {
      if (state.stream !== stream) return;
      stopCamera();
      $('device-message').textContent = '摄像头已断开。';
    });
    const devices = (await navigator.mediaDevices.enumerateDevices()).filter((device) => device.kind === 'videoinput');
    if (state.stream !== stream) return;
    $('camera-select').innerHTML = devices.map((device, index) => `<option value="${esc(device.deviceId)}">${esc(device.label || `摄像头 ${index + 1}`)}</option>`).join('');
    $('camera-select').value = stream.getVideoTracks()[0].getSettings().deviceId || '';
  } catch (error) {
    const message = error.name === 'NotAllowedError' ? '请允许浏览器使用摄像头。' : error.name === 'NotFoundError' ? '没找到摄像头。' : error.name === 'NotReadableError' ? '摄像头正被其他软件占用。' : '连接失败，请重试。';
    throw new Error(message);
  }
}

function showLivePreview(network) {
  $('network-preview').hidden = !network;
  $('camera-video').hidden = network;
  $('capture-image').hidden = true;
  $('crop-rectangle').hidden = true;
  $('capture-placeholder').hidden = true;
  $('camera-state').textContent = '实时画面';
  $('camera-state').className = 'tag ok';
  $('capture-title').textContent = '实时画面';
  const trackLabel = state.stream?.getVideoTracks()[0]?.label;
  const source = network ? networkPreview.source : (trackLabel || '电脑摄像头');
  setPreviewSource(source);
  $('crop-tools').hidden = true;
  $('selection-actions').hidden = true;
  $('saved-capture-link').hidden = true;
  $('take-snapshot').disabled = false;
  $('resume-preview').hidden = true;
  $('stop-camera').disabled = false;
  $('capture-query').disabled = true;
  $('capture-gallery').disabled = true;
  $('reset-crop').disabled = true;
  $('device-message').textContent = '';
}

function closeNetworkPreview(id) {
  return fetch(`/api/network-camera/${id}`, {method: 'DELETE', keepalive: true}).catch(() => {});
}

function cameraConnectionFields() {
  function invalidStream(message) {
    $('device-pro-options').open = true;
    $('stream-options').open = true;
    throw new Error(message);
  }
  const address = $('camera-address').value.trim();
  const port = Number($('camera-port').value);
  const username = $('camera-user').value.trim();
  if (!address || !username) throw new Error('请填写摄像头地址和账号。');
  if (!Number.isInteger(port) || port < 1 || port > 65535) invalidStream('端口需为 1–65535 的整数。');
  const mode = $('camera-channel').value;
  if (mode === 'path') {
    const stream_path = $('camera-path').value.trim();
    if (!stream_path.startsWith('/') || stream_path.startsWith('//')) invalidStream('路径须以单个 / 开头。');
    return {address, port, username, stream_path};
  }
  const channel = Number(mode === 'number' ? $('camera-number').value : mode);
  if (!Number.isSafeInteger(channel) || channel < 1) invalidStream('通道编号须为正整数。');
  return {address, port, username, channel};
}

async function connectNetworkCamera(attempt) {
  const connection = cameraConnectionFields();
  const passwordField = $('camera-password');
  if (!passwordField.value) throw new Error('请输入密码。');
  const stream = connection.channel ? '码流 ' + connection.channel : '自定义码流';
  const source = `${connection.address}:${connection.port} · ${stream}`;
  $('camera-state').textContent = '连接中…';
  setPreviewSource(source);
  const body = JSON.stringify({...connection, password: passwordField.value});
  passwordField.value = '';
  const {id} = await api('/api/network-camera', {method: 'POST', headers: {'Content-Type': 'application/json'}, body});
  if (attempt !== cameraAttempt) { await closeNetworkPreview(id); return; }
  const preview = {id, source, connection, frame: 0, timer: null, lastFrameAt: performance.now()};
  networkPreview = preview;
  await pollNetworkCamera(preview);
}

async function pollNetworkCamera(preview) {
  try {
    const response = await fetch(`/api/network-camera/${preview.id}/frame?after=${preview.frame}`, {cache: 'no-store'});
    if (networkPreview !== preview) return;
    if (response.status === 204) {
      if (performance.now() - preview.lastFrameAt > 16000) throw new Error('连接超时，请检查摄像头地址、账号密码。');
    } else if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(typeof error.detail === 'string' ? error.detail : '画面已断开。');
    } else {
      const bitmap = await createImageBitmap(await response.blob());
      try {
        if (networkPreview !== preview) return;
        const canvas = $('network-preview');
        if (canvas.width !== bitmap.width) canvas.width = bitmap.width;
        if (canvas.height !== bitmap.height) canvas.height = bitmap.height;
        canvas.getContext('2d').drawImage(bitmap, 0, 0);
        if (!preview.frame) showLivePreview(true);
        preview.frame = Number(response.headers.get('X-Camera-Frame'));
        preview.receivedAt = response.headers.get('X-Frame-Received-At');
        preview.lastFrameAt = performance.now();
      } finally { bitmap.close(); }
    }
    preview.timer = setTimeout(() => pollNetworkCamera(preview), 110);
  } catch (error) {
    if (networkPreview !== preview) return;
    stopCamera();
    $('device-message').textContent = error.message;
  }
}

function stopCamera() {
  cameraAttempt++;
  if (networkPreview) {
    clearTimeout(networkPreview.timer);
    closeNetworkPreview(networkPreview.id);
    networkPreview = null;
  }
  if (state.stream) state.stream.getTracks().forEach((track) => track.stop());
  state.stream = null;
  $('camera-video').srcObject = null;
  $('camera-video').hidden = true;
  $('network-preview').hidden = true;
  $('resume-preview').hidden = true;
  $('take-snapshot').disabled = true;
  $('stop-camera').disabled = true;
  $('connect-camera').disabled = false;
  $('camera-state').textContent = '未连接';
  $('camera-state').className = 'tag';
  if (!state.snapshot || $('capture-image').hidden) hideCapture();
}

function setPreviewSource(message) {
  $('preview-source').textContent = message;
  $('preview-source').hidden = !message;
}

function hideCapture() {
  $('crop-tools').hidden = true;
  $('selection-actions').hidden = true;
  $('saved-capture-link').hidden = true;
  $('capture-image').hidden = true;
  $('crop-rectangle').hidden = true;
  $('capture-placeholder').hidden = false;
  $('capture-title').textContent = '画面';
  $('capture-query').disabled = true;
  $('capture-gallery').disabled = true;
  $('reset-crop').disabled = true;
  setPreviewSource('');
}

function changeCameraType() {
  stopCamera();
  hideCapture();
  const network = $('camera-type').value === 'network';
  $('network-fields').hidden = !network;
  $('local-fields').hidden = network;
  const label = $('camera-label');
  if (['网络摄像头', '本机摄像头'].includes(label.value)) {
    label.value = network ? '网络摄像头' : '本机摄像头';
  }
  $('camera-password').value = '';
  $('device-message').textContent = '';
}

async function showSnapshot(url, label, source = '本地图片', capturedAt = null, timeSource = null) {
  const decoded = new Image();
  decoded.src = url;
  try { await decoded.decode(); }
  catch { throw new Error('图片打不开，请换一张。'); }
  $('capture-image').src = url;
  await $('capture-image').decode();
  state.snapshot = {label, capturedAt, timeSource, width: $('capture-image').naturalWidth, height: $('capture-image').naturalHeight};
  $('saved-capture-link').hidden = true;
  state.crop = null;
  $('capture-image').hidden = false;
  $('camera-video').hidden = true;
  $('capture-placeholder').hidden = true;
  $('crop-rectangle').hidden = true;
  $('selection-actions').hidden = false;
  $('capture-query').disabled = false;
  $('capture-gallery').disabled = false;
  $('reset-crop').disabled = false;
  $('capture-title').textContent = '框出想找的人';
  setPreviewSource(`${source}${capturedAt ? ' · ' + formatTime(capturedAt) : ''}`);
  $('crop-help').textContent = '在画面上拖动框出一个人（不框就用整张图）';
  $('crop-tools').hidden = false;
}

async function snapshotCamera() {
  const preview = networkPreview;
  if (preview?.frame) {
    const url = $('network-preview').toDataURL('image/png');
    $('take-snapshot').disabled = true;
    await showSnapshot(url, $('camera-label').value || '摄像头截图', preview.source, preview.receivedAt, 'frame_received');
    if (networkPreview === preview) {
      $('network-preview').hidden = true;
      $('resume-preview').hidden = false;
      $('device-message').textContent = '';
    }
    return;
  }
  const video = $('camera-video');
  if (!video.videoWidth || !state.stream) throw new Error('画面还没出来，等一下再截。');
  const canvas = document.createElement('canvas');
  canvas.width = video.videoWidth; canvas.height = video.videoHeight;
  canvas.getContext('2d').drawImage(video, 0, 0);
  const capturedAt = new Date().toISOString();
  const localSource = state.stream.getVideoTracks()[0]?.label || '电脑摄像头';
  await showSnapshot(canvas.toDataURL('image/png'), $('camera-label').value || '摄像头截图', localSource, capturedAt, 'browser_snapshot');
  stopCamera();
}

function fittedImageRect() {
  const box = $('capture-image').getBoundingClientRect();
  const scale = Math.min(box.width / state.snapshot.width, box.height / state.snapshot.height);
  const width = state.snapshot.width * scale;
  const height = state.snapshot.height * scale;
  return {left: box.left + (box.width - width) / 2, top: box.top + (box.height - height) / 2, width, height};
}

function cropPoint(event) {
  const rect = fittedImageRect();
  return {
    x: Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)),
    y: Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height)),
  };
}

function drawCrop(start, end) {
  const imageRect = fittedImageRect();
  const stageRect = $('capture-stage').getBoundingClientRect();
  const left = Math.min(start.x, end.x), top = Math.min(start.y, end.y);
  const width = Math.abs(start.x - end.x), height = Math.abs(start.y - end.y);
  const rectangle = $('crop-rectangle');
  rectangle.hidden = false;
  Object.assign(rectangle.style, {
    left: `${imageRect.left - stageRect.left + left * imageRect.width}px`,
    top: `${imageRect.top - stageRect.top + top * imageRect.height}px`,
    width: `${width * imageRect.width}px`,
    height: `${height * imageRect.height}px`,
  });
  state.crop = {x: left, y: top, width, height};
  $('crop-help').textContent = `已框选 ${Math.round(state.crop.width * state.snapshot.width)} × ${Math.round(state.crop.height * state.snapshot.height)}`;
}

async function cropFile() {
  if (!state.snapshot) throw new Error('请先截一张或选本地图。');
  const crop = state.crop || {x: 0, y: 0, width: 1, height: 1};
  const {width, height} = state.snapshot;
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(crop.width * width));
  canvas.height = Math.max(1, Math.round(crop.height * height));
  if (canvas.width < 8 || canvas.height < 8) throw new Error('框太小了，请框住完整的人。');
  canvas.getContext('2d').drawImage($('capture-image'), crop.x * width, crop.y * height, crop.width * width, crop.height * height, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
  if (!blob) throw new Error('截图失败，请重试。');
  return new File([blob], 'person-crop.png', {type: 'image/png'});
}

async function useCapture(gallery) {
  if (state.busy) throw new Error('请等当前查找完成。');
  $('capture-query').disabled = true; $('capture-gallery').disabled = true;
  try {
    const snapshot = state.snapshot;
    const modality = $('camera-modality').value;
    const camera = $('camera-label').value || '摄像头截图';
    const file = await cropFile();
    const item = await uploadImage(file, {modality, label: snapshot.label, camera, gallery, capturedAt: snapshot.capturedAt, timeSource: snapshot.timeSource});
    if (gallery) {
      const link = $('saved-capture-link');
      link.href = '?' + new URLSearchParams({gsource: 'local', gmod: item.modality, saved: item.id}) + '#gallery';
      link.hidden = false;
      toast('已存进手动相册');
    } else {
      await setQuery(item);
      location.hash = 'search';
      toast('已选好，点「开始找人」即可');
    }
  } finally {
    $('capture-query').disabled = $('capture-image').hidden;
    $('capture-gallery').disabled = $('capture-image').hidden;
  }
}

/* Bind segmented pills & modern custom selects */
bindPills('home-window', 'window-pills');
bindPills('gallery-source', 'gallery-source-pills');
bindPills('camera-gallery-modality', 'camera-mod-pills');
bindPills('gallery-modality', 'still-mod-pills');
bindPills('camera-type', 'camera-type-pills');
bindPills('record-source', 'record-source-pills');
enhanceAllSelects();

window.addEventListener('hashchange', route);
window.addEventListener('pagehide', stopCamera);
window.addEventListener('resize', () => {
  syncAllPills();
  state.cropStart = null;
  if (state.crop) {
    state.crop = null;
    $('crop-rectangle').hidden = true;
    $('crop-help').textContent = '窗口变了，请重新框选。';
  }
});
$('camera-search').addEventListener('click', window.CameraSearch.search);
$('run-search').addEventListener('click', guarded(runSearch));
$('search-model').addEventListener('change', () => { modelNotice(); clearResults(); saveFilters(); window.MetaEyeDevice.show('search'); });
$('search-device').addEventListener('change', clearResults);
$('search-gallery').addEventListener('change', () => {
  modelNotice(); updateContext(); clearResults(); saveFilters();
  if ($('search-gallery').value !== 'camera') window.MetaEyeDevice.show('search');
});
$('compare-model').addEventListener('change', () => { clearResults(); saveFilters(); });
$('search-advanced').addEventListener('toggle', () => { if ($('search-advanced').open) syncAllPills(); });
$('query-modality').addEventListener('change', guarded(async () => {
  state.query = null;
  $('upload-query').querySelector('span').textContent = '选照片';
  $('query-image').hidden = true;
  $('query-stage').classList.remove('has-image');
  $('query-empty').hidden = false;
  $('query-source').hidden = true;
  $('query-meta-bar').hidden = true;
  $('query-label').textContent = '未选照片';
  $('query-detail').disabled = true;
  clearResults();
  await loadSamples($('search-gallery').value !== 'camera');
  updateContext();
  modelNotice();
}));
$('choose-sample').addEventListener('click', () => {
  $('sample-strip').scrollIntoView({block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
  $('sample-strip').querySelector('button')?.focus({preventScroll: true});
});
$('query-empty').addEventListener('click', () => $('upload-query').click());
$('upload-query').addEventListener('click', () => $('query-file').click());
const dropZone = document.querySelector('.query-stage');
dropZone.addEventListener('dragover', event => {
  if (!event.dataTransfer.types.includes('Files')) return;
  event.preventDefault();
  dropZone.classList.add('dragging');
});
dropZone.addEventListener('dragleave', () => dropZone.classList.remove('dragging'));
dropZone.addEventListener('drop', guarded(async event => {
  event.preventDefault();
  dropZone.classList.remove('dragging');
  await uploadQuery(event.dataTransfer.files[0]);
}));
$('query-file').addEventListener('change', guarded(event => uploadQuery(event.target.files[0])));

async function uploadQuery(file) {
  if (!file || queryUploading || state.busy) return;
  queryUploading = true;
  const modality = $('query-modality').value;
  const ids = ['query-modality', 'upload-query', 'choose-sample'];
  ids.forEach(id => { $(id).disabled = true; });
  modelNotice();
  try {
    const item = await uploadImage(file, {modality});
    await setQuery(item, true, true);
    toast('照片已放好');
  } finally {
    queryUploading = false;
    $('query-file').value = '';
    ids.forEach(id => { $(id).disabled = false; });
    modelNotice();
  }
}

$('query-detail').addEventListener('click', () => { if (state.query) showImage(state.query); });
$('close-dialog').addEventListener('click', () => $('image-dialog').close());
$('image-dialog').addEventListener('close', () => {
  const url = new URL(location.href);
  if (url.searchParams.has('saved')) {
    url.searchParams.delete('saved');
    history.replaceState(null, '', url);
  }
});
$('image-dialog').addEventListener('click', (event) => {
  if (event.target === $('image-dialog')) {
    const rect = $('image-dialog').getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) $('image-dialog').close();
  }
});
$('no-match').addEventListener('click', guarded(() => saveReview('no_match')));
['gallery-source', 'gallery-modality', 'camera-gallery-modality'].forEach((id) => $(id).addEventListener('change', () => {
  if (id === 'gallery-source' && $('gallery-source').value === 'local') {
    const counts = state.status?.counts.local;
    const modality = $('gallery-modality');
    const other = modality.value === 'thermal' ? 'visible' : 'thermal';
    if (counts && !counts[modality.value] && counts[other]) modality.value = other;
  }
  state.galleryPage = 1;
  loadGallery();
}));
$('gallery-refresh').addEventListener('click', loadGallery);
$('camera-feed-latest').addEventListener('click', () => { state.galleryPage = 1; loadGallery(); });
document.querySelectorAll('[data-browse]').forEach((link) => link.addEventListener('click', (event) => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const source = link.dataset.browse;
  $('gallery-source').value = source;
  state.galleryPage = 1;
  if (source === 'camera') $('camera-gallery-modality').value = 'all';
  else {
    const counts = state.status?.counts.local;
    $('gallery-modality').value = counts?.thermal && !counts.visible ? 'thermal' : 'visible';
    $('gallery-filter').value = '';
  }
  syncAllPills();
  if (location.hash === '#gallery') loadGallery();
  else { saveFilters(); location.hash = 'gallery'; }
}));
let filterTimer;
$('gallery-filter').addEventListener('input', () => { clearTimeout(filterTimer); filterTimer = setTimeout(() => { state.galleryPage = 1; loadGallery(); }, 250); });
$('gallery-prev').addEventListener('click', () => { if (state.galleryPage > 1) { state.galleryPage--; loadGallery(); } });
$('gallery-next').addEventListener('click', () => { if (state.galleryPage < state.galleryPages) { state.galleryPage++; loadGallery(); } });
$('gallery-upload').addEventListener('click', () => $('gallery-file').click());
$('gallery-file').addEventListener('change', guarded(async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  try {
    await uploadImage(file, {modality: $('gallery-modality').value, gallery: true});
    $('gallery-source').value = 'local';
    state.galleryPage = 1;
    await loadGallery();
    toast('已上传到相册');
  } finally { event.target.value = ''; }
}));
$('still-record-link').onclick = () => { $('record-source').value = 'still'; syncAllPills(); };
$('record-source').addEventListener('change', loadRecords);
$('refresh-diagnostics').addEventListener('click', loadDiagnostics);
$('camera-type').addEventListener('change', changeCameraType);
$('camera-channel').addEventListener('change', () => {
  const mode = $('camera-channel').value;
  $('camera-number-field').hidden = mode !== 'number';
  $('camera-path-field').hidden = mode !== 'path';
});
$('camera-password').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !$('connect-camera').disabled) $('connect-camera').click();
});
$('connect-camera').addEventListener('click', guarded(connectCamera));
$('stop-camera').addEventListener('click', () => {
  stopCamera();
  $('device-message').textContent = '';
});
$('resume-preview').addEventListener('click', () => {
  if (networkPreview?.frame) showLivePreview(true);
});
$('take-snapshot').addEventListener('click', guarded(snapshotCamera));
$('import-scene').addEventListener('click', () => $('scene-file').click());
$('scene-file').addEventListener('change', guarded(async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  let url;
  try {
    if (file.size > 12 * 1024 * 1024) throw new Error('图片需小于 12 MB。');
    stopCamera();
    url = URL.createObjectURL(file);
    await showSnapshot(url, file.name);
    $('device-message').textContent = '';
  } finally { event.target.value = ''; if (url) URL.revokeObjectURL(url); }
}));
$('reset-crop').addEventListener('click', () => {
  state.crop = null;
  $('crop-rectangle').hidden = true;
  $('crop-help').textContent = '已恢复整张图，可重新框选。';
});
$('capture-query').addEventListener('click', guarded(() => useCapture(false)));
$('capture-gallery').addEventListener('click', guarded(() => useCapture(true)));
$('capture-stage').addEventListener('pointerdown', (event) => {
  if (!state.snapshot || $('capture-image').hidden || event.button !== 0) return;
  state.cropStart = cropPoint(event);
  $('capture-stage').setPointerCapture(event.pointerId);
  event.preventDefault();
});
$('capture-stage').addEventListener('pointermove', (event) => { if (state.cropStart) drawCrop(state.cropStart, cropPoint(event)); });
$('capture-stage').addEventListener('pointerup', () => {
  if (state.crop && (state.crop.width < 0.01 || state.crop.height < 0.01)) {
    state.crop = null;
    $('crop-rectangle').hidden = true;
    $('crop-help').textContent = '框太小了，请重新拖动框选。';
  }
  state.cropStart = null;
});
$('capture-stage').addEventListener('pointercancel', () => { state.cropStart = null; });

async function init() {
  const savedImage = new URLSearchParams(location.search).get('image');
  restoreFilters();
  route();
  try {
    await loadStatus();
    if (state.status.team) {
      await window.MetaEyeTeam.start();
      if (location.hash === '#training') route();
    }
    const autoSample = $('search-gallery').value !== 'camera';
    await loadSamples(autoSample && !savedImage);
    if (savedImage) {
      try { await setQuery(await api(`/api/images/${encodeURIComponent(savedImage)}`)); }
      catch (error) { toast(error.message); if (autoSample) await loadSamples(true); }
    }
  } catch (error) {
    $('connection-status').textContent = '未连接';
    $('connection-status').classList.add('offline');
    $('connection-error').textContent = `${error.message}`;
    $('connection-error').hidden = false;
    $('sample-strip').innerHTML = '<p class="muted">暂时无法读取</p>';
  } finally {
    state.initializing = false;
    modelNotice();
    if ($('search-gallery').value === 'camera' && !state.record) clearResults();
    saveFilters();
  }
  const saved = new URL(location.href).searchParams.get('saved');
  if (saved && location.hash === '#gallery') {
    try {
      const item = await api('/api/images/' + encodeURIComponent(saved));
      if (item.source !== 'local' || !item.in_gallery) throw new Error('这张照片不在手动相册里。');
      if (location.hash === '#gallery') showImage(item);
    } catch (error) { toast(error.message); }
  }
}

if (window.MetaEyeDemo) window.MetaEyeDemo.start();
else init();
