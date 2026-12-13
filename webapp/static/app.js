'use strict';

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const names = {visible: '可见光', thermal: '红外'};
const state = {status: null, query: null, record: null, busy: false, initializing: true, samples: [], galleryPage: 1, galleryPages: 1, galleryRequest: 0, stream: null, snapshot: null, crop: null, cropStart: null};
let queryUploading = false;
let toastTimer;
let networkPreview = null;
let cameraAttempt = 0;

function saveFilters() {
  if (state.initializing) return;
  const url = new URL(location.href);
  const values = {qmod: $('query-modality').value, gallery: $('search-gallery').value,
    model: $('search-model').value, compare: $('compare-model').value,
    gsource: $('gallery-source').value, gmod: $('gallery-modality').value,
    gcammod: $('camera-gallery-modality').value === 'all' ? '' : $('camera-gallery-modality').value,
    gpage: state.galleryPage, filter: $('gallery-filter').value, image: state.query?.id || ''};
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
}

function toast(message) {
  clearTimeout(toastTimer);
  $('toast').textContent = message;
  $('toast').hidden = false;
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4500);
}

async function api(path, options = {}) {
  let response;
  try { response = await fetch(path, options); }
  catch { throw new Error('无法连接本地服务，请确认启动窗口仍在运行。'); }
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && payload.detail === '请先登录玄瞳。') location.replace('/login');
    const detail = typeof payload.detail === 'string' ? payload.detail : '请求参数不正确，请检查图像、模态和模型配置。';
    throw new Error(detail);
  }
  return payload;
}

function guarded(action) {
  return async (...args) => { try { await action(...args); } catch (error) { toast(error.message); } };
}

function route() {
  const allowed = ['search', 'devices', 'trajectory', 'gallery', 'diagnostics', 'records'];
  if (state.status?.team) allowed.push('training');
  const page = allowed.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'search';
  document.querySelectorAll('[data-page]').forEach((element) => { element.hidden = element.dataset.page !== page; });
  document.querySelectorAll('[data-nav]').forEach((element) => {
    if (element.dataset.nav === page) element.setAttribute('aria-current', 'page');
    else element.removeAttribute('aria-current');
  });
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
  document.title = `玄瞳 MetaEye | ${document.querySelector(`[data-nav="${page}"]`).textContent}`;
}

function modelOption(model) {
  return `<option value="${esc(model.id)}" ${model.ready ? '' : 'disabled'}>${esc(model.name)} · ${esc(model.ready ? model.stage : '待接入')}</option>`;
}

async function loadStatus() {
  state.status = await api('/api/status');
  if (location.hash === '#trajectory') window.MetaEyeTrajectory.maintenance();
  window.MetaEyeCollection?.show(location.hash === '#devices' && state.status.local_collection);
  if (location.hash === '#devices') window.MetaEyeRetention.open();
  const gallery = state.status.public_gallery;
  for (const id of ['search-gallery', 'gallery-source']) {
    $(id).querySelector('option[value="regdb"]').textContent = gallery.name;
  }
  $('sample-description').textContent = gallery.description || '';
  $('sample-description').hidden = Boolean(gallery.url);
  if (gallery.url) {
    $('sample-credits').href = gallery.url;
    $('sample-credits').textContent = gallery.description;
    $('sample-credits').hidden = false;
    $('sample-license').href = gallery.license;
    $('sample-license').hidden = !gallery.license;
  }
  $('sample-description').textContent = gallery.description;
  $('sample-description').hidden = Boolean(gallery.source_url);
  $('sample-credits').hidden = !gallery.source_url;
  $('sample-license').hidden = !gallery.license_url;
  if (gallery.source_url) {
    $('sample-credits').href = gallery.source_url;
    $('sample-credits').textContent = gallery.description;
  }
  if (gallery.license_url) $('sample-license').href = gallery.license_url;
  const params = new URLSearchParams(location.search);
  const previous = params.get('model') || $('search-model').value;
  const cameraModels = state.status.models.filter(item => item.trajectory_ready);
  $('home-model').replaceChildren(...cameraModels.map(item => new Option(item.name + ' · ' + item.stage, item.id)));
  if (cameraModels.some(item => item.id === $('tr-model').value)) $('home-model').value = $('tr-model').value;
  const ready = state.status.models.filter((model) => model.ready);
  $('search-model').innerHTML = ready.length ? state.status.models.map(modelOption).join('') : '<option value="">没有可用模型权重</option>';
  $('search-model').value = ready.some((item) => item.id === previous) ? previous : state.status.default_model || '';
  $('compare-model').innerHTML = '<option value="">不启用对照</option>' + state.status.models.map(modelOption).join('');
  if (ready.some((item) => item.id === params.get('compare'))) $('compare-model').value = params.get('compare');
  $('connection-status').textContent = state.status.mode === 'public' ? '云端演示已连接' : '本地服务已连接';
  $('connection-error').hidden = true;
  if (!$('page-search').hidden && $('search-gallery').value !== 'camera') window.MetaEyeDevice.show('search');
  modelNotice();
  updateContext();
  saveFilters();
}

function modelNotice() {
  const model = state.status?.models.find((item) => item.id === $('search-model').value);
  const camera = $('search-gallery').value === 'camera';
  const notice = $('model-notice');
  const demoModel = model && (model.id === 'baseline-pipeline' || model.stage.includes('流程'));
  notice.hidden = !state.status || camera || Boolean(model?.ready && !demoModel);
  if (!notice.hidden) notice.textContent = model?.ready
    ? '当前使用演示权重，检索准确率待评测。'
    : '尚无可用的检索模型，仍可浏览图库或采集图片。';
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
  $('search-advanced').querySelector('summary').textContent = modality === 'thermal' ? '高级设置 · 红外' : '高级设置';
  $('camera-period').hidden = !camera;
  $('run-search').hidden = camera;
  $('recent-camera').hidden = !camera || !$('home-results').hidden;
  $('sample-strip').closest('.sample-section').hidden = camera || !state.samples.length;
  $('choose-sample').hidden = camera || !state.samples.length;
  $('image-results').hidden = camera;
  refreshRecentCamera();
  $('camera-search').hidden = !camera;
  $('direction-tag').textContent = camera ? '按录像时间检索' : `${names[modality]} → ${names[target]}`;
  $('query-modality-tag').textContent = names[modality];
  $('gallery-count').textContent = camera ? '摄像头录像' : state.status ? `${names[target]} / ${state.status.counts[source][target].toLocaleString()} 张` : '—';
  $('query-type').textContent = state.query ? (state.query.source === 'regdb' ? '公开样例' : state.query.camera === '本地上传' ? '本地上传' : '设备截图 / 本地场景') : '未选择';
  $('local-gallery-links').hidden = source !== 'local';
  if (source === 'local' && state.status) {
    const counts = state.status.counts.local;
    $('local-gallery-target').textContent = `可见光 ${counts.visible} 张 · 红外 ${counts.thermal} 张`;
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
  $('results-area').innerHTML = '<div class="empty result-empty"><svg class="large-icon" aria-hidden="true"><use href="#i-search"/></svg><p>等待检索</p></div>';
}

async function setQuery(item, reset = true, uploaded = false) {
  if (queryUploading && !uploaded) return;
  if (state.busy) { toast('当前检索尚未完成，请稍后更换查询。'); return; }
  if (!reset) window.CameraSearch.reset();
  state.query = item;
  $('query-image').src = item.url;
  $('query-image').hidden = false;
  $('query-empty').hidden = true;
  $('query-source').textContent = item.camera || '本地上传';
  $('query-source').hidden = false;
  $('query-label').textContent = item.label;
  $('query-detail').disabled = false;
  $('upload-query').lastChild.textContent = '更换图片';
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
  $('sample-strip').innerHTML = payload.items.map((item, index) => `<button class="sample" data-id="${esc(item.id)}" aria-label="使用${names[item.modality]}公开样例 ${index + 1}" aria-pressed="${item.id === state.query?.id}"><img src="${item.url}" alt="${esc(item.label)}" loading="lazy"><span>样例 ${index + 1}</span></button>`).join('');
  $('sample-strip').querySelectorAll('button').forEach((button) => button.addEventListener('click', guarded(() => setQuery(payload.items.find((item) => item.id === button.dataset.id)))));
  if (selectFirst && payload.items.length) await setQuery(payload.items[0]);
}

function busy(value) {
  state.busy = value;
  for (const id of ['home-model','home-window','home-start','home-end','home-threshold','home-scope','home-device']) $(id).disabled = value;
  $('run-search').setAttribute('aria-busy', String(value));
  $('run-search').querySelector('span').textContent = value ? '模型推理中…' : '开始检索';
  ['query-modality', 'search-model', 'search-device', 'compare-model', 'search-gallery', 'upload-query', 'choose-sample'].forEach((id) => { $(id).disabled = value; });
  modelNotice();
}

async function runSearch() {
  if (state.busy || queryUploading || $('search-gallery').value === 'camera') return;
  if (!state.query || !$('search-model').value) { toast('请先选择查询图与可用模型。'); return; }
  busy(true);
  $('review-panel').hidden = true;
  $('results-area').innerHTML = '<div class="empty result-empty"><svg class="large-icon" aria-hidden="true"><use href="#i-search"/></svg><h3>正在计算候选排序</h3><p>首次查询需要加载模型与图库特征。<br>本地图库首次使用时还需计算对应特征，请稍候。</p></div>';
  const modelIds = [$('search-model').value];
  if ($('compare-model').value) modelIds.push($('compare-model').value);
  const request = {query_id: state.query.id, model_ids: modelIds, gallery: $('search-gallery').value, top_k: 5};
  try {
    request.device = await window.MetaEyeDevice.requestDevice('search', modelIds[0]);
    const record = await api('/api/search', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(request)});
    renderResults(record);
    toast('检索完成，任务已保存到本机。');
  } catch (error) {
    state.record = null;
    $('results-area').innerHTML = `<div class="empty result-empty"><h3>此次检索未完成</h3><p>${esc(error.message)}</p><button class="button quiet" id="retry-search">重试检索</button></div>`;
    $('retry-search').addEventListener('click', guarded(runSearch));
  } finally { busy(false); }
}

function searchDeviceLabel(output) {
  if (!output.runtime) return output.device || '';
  const label = window.MetaEyeDevice.format(output.runtime);
  if (!output.feature_usage) return label;
  const {inference, cache, precomputed} = output.feature_usage;
  return (inference ? '特征推理 ' + label + ' · 新提取 ' + inference + ' 张' : '编码器已就绪 ' + label)
    + ' · 复用 ' + (cache + precomputed) + ' 张特征 · CPU 排序';
}

function renderResults(record) {
  state.record = record;
  $('result-subtitle').textContent = `任务 ${record.id} / ${formatTime(record.created_at)}`;
  $('results-area').innerHTML = record.outputs.map((output, index) => `<div class="model-line"><h3>${esc(output.model_name)} <span class="tag ${output.stage.includes('流程') ? 'warn' : 'cool'}">${esc(output.stage)}</span></h3><small>Top-${output.results.length} / ${output.gallery_size.toLocaleString()} 张</small></div><div class="candidate-grid">${output.results.map((item) => `<button class="candidate ${record.review.image_id === item.id ? 'confirmed' : ''}" data-output="${index}" data-id="${esc(item.id)}" aria-label="查看第 ${item.rank} 名候选，相似度 ${item.score.toFixed(4)}"><div class="candidate-image"><img src="${item.url}" alt="第 ${item.rank} 名候选行人" loading="lazy"><span class="candidate-rank num">${String(item.rank).padStart(2, '0')}</span></div><span class="candidate-score">相似度 <b class="num">${item.score.toFixed(4)}</b></span><span class="candidate-name">${esc(item.label)}</span><span class="candidate-hint">${record.review.image_id === item.id ? '已人工标记' : '查看与复核'}</span></button>`).join('')}</div><div class="timing-line"><span>特征提取 <b class="num">${output.timing.feature_ms.toFixed(0)} ms</b></span><span>排序 <b class="num">${output.timing.ranking_ms.toFixed(1)} ms</b></span><span>总耗时 <b class="num">${(output.timing.total_ms / 1000).toFixed(2)} s</b></span><span>${esc(searchDeviceLabel(output))}</span></div>`).join('');
  $('results-area').querySelectorAll('.candidate').forEach((button) => button.addEventListener('click', () => {
    const output = record.outputs[Number(button.dataset.output)];
    showImage(output.results.find((item) => item.id === button.dataset.id), {review: true, output});
  }));
  $('review-panel').hidden = false;
  $('review-state').textContent = reviewText(record.review);
}

function reviewText(review) {
  return review.decision === 'candidate' ? '已人工标记候选，可重新复核。' : review.decision === 'no_match' ? '本次候选中未找到。' : '点击图片复核。';
}

async function saveReview(decision, imageId) {
  if (!state.record) return;
  const record = await api(`/api/records/${state.record.id}/review`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({decision, image_id: imageId || null})});
  renderResults(record);
  $('image-dialog').close();
  toast('复核结论已保存。');
}

function showImage(item, options = {}) {
  $('dialog-title').textContent = item.label;
  $('detail-image').src = item.url;
  $('detail-image').alt = item.label;
  const timeSource = {frame_received: '本机收到预览帧', browser_snapshot: '浏览器截取画面'}[item.capture_time_source];
  const captured = item.captured_at ? `${formatTime(item.captured_at)}（${timeSource || '来源未知'}）` : '未知';
  const times = `<p>画面时间　${esc(captured)}</p>` + (item.created_at ? `<p>保存时间　${esc(formatTime(item.created_at))}</p>` : '');
  $('detail-meta').innerHTML = `<p>图像模态：${names[item.modality]}</p><p>来源：${esc(item.camera || '公开数据集')}</p>${times}${options.review ? `<p>相似度：<span class="num">${item.score.toFixed(4)}</span>，不是身份确认概率。</p><p>模型：${esc(options.output.model_name)} / ${esc(options.output.stage)}</p>` : ''}`;
  $('detail-actions').innerHTML = options.review ? '<button class="button primary" id="confirm-candidate">人工标记为匹配候选</button><button class="button quiet" id="revoke-review">恢复待复核</button>' : '<button class="button primary" id="detail-query">将此图用于查询</button>';
  if (options.review) {
    $('confirm-candidate').onclick = guarded(() => saveReview('candidate', item.id));
    $('revoke-review').onclick = guarded(() => saveReview('pending'));
  } else {
    $('detail-query').onclick = guarded(async () => { await setQuery(item); $('image-dialog').close(); location.hash = 'search'; });
  }
  if (!$('image-dialog').open) $('image-dialog').showModal();
}

async function uploadImage(file, {modality, label = '', camera = '本地上传', gallery = false, capturedAt, timeSource}) {
  if (file.size > 12 * 1024 * 1024) throw new Error('图片超过 12 MB，请裁剪或压缩后上传。');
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
  if (gallery) await refreshCounts().catch(() => toast('图片已保存，图库数量可在图库页刷新。'));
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
  $('gallery-grid').innerHTML = '<div class="empty"><p>正在读取图像…</p></div>';
  $('gallery-prev').disabled = $('gallery-next').disabled = true;
  $('gallery-pagination').textContent = '读取中';
  $('gallery-summary').textContent = '读取图库…';
  if (camera) return refreshCameraGallery(version);
  const params = new URLSearchParams({source, modality: $('gallery-modality').value, page: state.galleryPage, q: $('gallery-filter').value, size: 20});
  try {
    const payload = await api(`/api/gallery?${params}`);
    if (version !== state.galleryRequest) return;
    state.galleryPages = payload.pages;
    $('gallery-summary').textContent = `共 ${payload.total.toLocaleString()} 张`;
    $('gallery-pagination').textContent = `${payload.page} / ${payload.pages}`;
    $('gallery-prev').disabled = payload.page <= 1;
    $('gallery-next').disabled = payload.page >= payload.pages;
    $('gallery-grid').innerHTML = payload.items.length ? payload.items.map((item) => `<button class="gallery-item" data-id="${esc(item.id)}"><img src="${item.url}" alt="${esc(item.label)}" loading="lazy"><span>${esc(item.label)}</span></button>`).join('') : '<div class="empty"><h3>当前条件下没有图像</h3><p>调整筛选条件，或点击“添加本地行人图”。</p></div>';
    $('gallery-grid').querySelectorAll('button').forEach((button) => button.addEventListener('click', () => showImage(payload.items.find((item) => item.id === button.dataset.id))));
  } catch (error) {
    if (version !== state.galleryRequest) return;
    $('gallery-grid').innerHTML = `<div class="empty"><h3>图库读取失败</h3><p>${esc(error.message)}</p></div>`;
    $('gallery-pagination').textContent = '—';
    $('gallery-summary').textContent = '读取失败';
  }
}

function formatTime(value) { return new Date(value).toLocaleString('zh-CN', {hour12: false}); }
function percent(value) { return Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : '—'; }

function recordRow(record) {
  const failed = record.status === 'failed';
  const kind = (record.type || (record.query.source === 'regdb' ? 'test' : 'query')) === 'test' ? '测试' : '查询';
  const reviewLabel = record.review.decision === 'candidate' ? '已标记候选' :
    record.review.decision === 'no_match' ? '本次候选中未找到' : '待复核';
  const stateLabel = failed ? `<span class="record-error">${esc(record.error)}</span>` : esc(reviewLabel);
  const loadButton = failed ? '—' : `<button class="text-button" type="button" data-record="${esc(record.id)}">载入任务</button>`;
  const gallery = record.gallery === 'regdb' ? state.status?.public_gallery?.name || '公开图库' : '个人图库';
  const models = record.outputs.map((output) => esc(output.model_name)).join(' + ') || esc(record.model_ids.join(' + '));
  return `<tr><td><div class="record-query"><img src="${esc(record.query.url)}" alt="查询缩略图">
    <div>${esc(record.query.label)}<small>${esc(gallery)}</small></div></div></td>
    <td class="num">${esc(formatTime(record.created_at))}</td>
    <td><details><summary>${failed ? '失败' : '详细信息'}</summary>${kind} ${esc(record.id)}<br>
    ${names[record.query.modality]} → ${names[record.target_modality]}<br>${models}<br>${stateLabel}</details></td>
    <td>${loadButton}</td></tr>`;
}

let recordRequest = 0;
async function loadRecords() {
  const request = ++recordRequest;
  const camera = $('record-source').value === 'camera';
  $('still-export').hidden = camera;
  $('record-policy').hidden = camera;
  $('record-count').textContent = '';
  $('records-content').innerHTML = '<p class="muted">正在读取记录…</p>';
  try {
    if (camera) {
      const {items} = await api('/api/trajectory/queries');
      if (request !== recordRequest) return;
      $('record-count').textContent = items.length + ' 条录像检索';
      $('records-content').innerHTML = items.length ? items.map(item => `
        <div class="trace-record"><img loading="lazy" alt="查询图" src="/api/trajectory/queries/${encodeURIComponent(item.id)}/image">
          <div><strong>${esc(formatTime(item.created_at))}</strong>
          <p class="help">检索时段　${esc(formatTime(item.start))} 至 ${esc(formatTime(item.end))}</p></div>
          <button class="text-button" data-trace="${esc(item.id)}">查看结果 →</button></div>`).join('') :
        '<div class="empty result-empty"><h3>还没有录像检索记录</h3><a href="#search">前往行人检索</a></div>';
      $('records-content').querySelectorAll('[data-trace]').forEach(button => {
        button.onclick = () => window.MetaEyeTrajectory.inspect(button.dataset.trace);
      });
      return;
    }
    const {items, limit} = await api('/api/records');
    if (request !== recordRequest) return;
    $('record-count').textContent = limit ? `${items.length} / ${limit} 条任务记录` : `${items.length} 条任务记录`;
    $('records-content').innerHTML = items.length ? `<div class="table-wrap"><table><thead><tr><th scope="col">任务与查询</th><th scope="col">时间</th><th scope="col">详情</th><th scope="col">操作</th></tr></thead><tbody>${items.map(recordRow).join('')}</tbody></table></div>` : '<div class="empty result-empty"><svg class="large-icon" aria-hidden="true"><use href="#i-search"/></svg><h3>还没有检索任务</h3><a class="button quiet" href="#search">前往行人检索</a></div>';
    $('records-content').querySelectorAll('[data-record]').forEach((button) => button.addEventListener('click', guarded(async () => {
      const record = items.find((item) => item.id === button.dataset.record);
      if (state.busy) throw new Error('请等待当前检索完成。');
      await setQuery(record.query, false);
      $('search-gallery').value = record.gallery;
      if (state.status.models.some((entry) => entry.ready && entry.id === record.model_ids[0])) $('search-model').value = record.model_ids[0];
      $('compare-model').value = record.model_ids[1] || '';
      modelNotice(); updateContext(); renderResults(record); location.hash = 'search';
      toast('已载入保存的历史结果。点击“开始检索”可重新查询当前图库。');
    })));
  } catch (error) { if (request !== recordRequest) return; $('records-content').innerHTML = `<div class="empty"><h3>记录读取失败</h3><p>${esc(error.message)}</p></div>`; }
}

async function loadDiagnostics() {
  $('diagnostics-content').innerHTML = '<p class="muted">正在读取离线记录…</p>';
  try {
    const payload = await api('/api/diagnostics');
    const v = payload.verification;
    const select = $('analysis-model');
    const previous = select.value;
    select.replaceChildren(...payload.runs.map((run, i) => new Option(run.name, i)));
    if (previous && select.options[previous]) select.value = previous;
    else select.selectedIndex = Math.max(0, payload.runs.findIndex(run => run.ready));
    select.disabled = !payload.runs.length;
    const verification = `<article class="diagnostic-block"><div class="section-line"><h2>RAHSM 公式与软件验证</h2><span class="tag cool">${esc(v.date)} / ${esc(v.result)}</span></div><div class="diagnostic-body"><div class="verification-row"><div><b class="num">${v.rahsm_checks}</b><p>RAHSM 组件检查</p></div><div><b class="num">${v.existing_baseline_checks}</b><p>原基线检查</p></div><div><b>合成数据</b><p>数值、梯度与程序衔接验证</p></div></div><p class="diagnostic-note">合成数据仅验证程序，RegDB 精度待评测。</p></div></article>`;
    const progress = `<article class="diagnostic-block"><div class="section-line"><h2>后续研究模块</h2><span class="tag">当前进度</span></div><div class="diagnostic-body"><div class="table-wrap"><table><thead><tr><th scope="col">研究模块</th><th scope="col">接入状态</th></tr></thead><tbody>${payload.extensions.map((extension) => `<tr><td>${esc(extension.name)}</td><td>${esc(extension.state)}</td></tr>`).join('')}</tbody></table></div></div></article>`;
    const metrics = run => `<article class="diagnostic-block"><div class="section-line"><h2>${esc(run.name)}</h2><span class="tag ${run.stage.includes('流程') ? 'warn' : ''}">${esc(run.stage)} / ${run.ready ? '已接入' : '待接入'}</span></div><div class="diagnostic-body">${run.metrics ? `<div class="table-wrap"><table><thead><tr><th scope="col">评测方向</th><th scope="col">Rank-1</th><th scope="col">mAP</th><th scope="col">mINP</th></tr></thead><tbody>${[['visible_to_thermal','可见光 → 红外'],['thermal_to_visible','红外 → 可见光']].map(([key,label]) => `<tr><td>${label}</td><td class="num">${percent(run.metrics[key]?.rank1)}</td><td class="num">${percent(run.metrics[key]?.mAP)}</td><td class="num">${percent(run.metrics[key]?.mINP)}</td></tr>`).join('')}</tbody></table></div><p class="diagnostic-note">${run.stage.includes('流程') ? '仅两轮流程验证，正式性能待评测。' : '指标来自该模型目录的 metrics.json，请结合配置与日志解读。'}</p>` : '<p class="muted">暂无评测数据。</p>'}${run.epochs.length ? `<details class="detail-log"><summary>查看 ${run.epochs.length} 轮实际训练日志</summary><pre>${esc(JSON.stringify(run.epochs, null, 2))}</pre></details>` : ''}</div></article>`;
    const show = () => {
      const run = payload.runs[select.value];
      $('diagnostics-content').innerHTML = (run ? metrics(run) : '<p>暂无模型记录</p>') +
        '<details class="options"><summary>软件验证与研究进度</summary>' + verification + progress + '</details>';
    };
    select.onchange = show;
    show();
  } catch (error) { $('diagnostics-content').innerHTML = `<div class="empty"><h3>日志读取失败</h3><p>${esc(error.message)}</p></div>`; }
}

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
  if (!navigator.mediaDevices?.getUserMedia) throw new Error('当前浏览器无法访问摄像头，请在本机 Chrome 或 Edge 打开工作台的本机地址。');
  $('camera-state').textContent = '预览等待设备授权';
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
      $('device-message').textContent = '摄像头已断开，请重新连接。';
    });
    const devices = (await navigator.mediaDevices.enumerateDevices()).filter((device) => device.kind === 'videoinput');
    if (state.stream !== stream) return;
    $('camera-select').innerHTML = devices.map((device, index) => `<option value="${esc(device.deviceId)}">${esc(device.label || `摄像头 ${index + 1}`)}</option>`).join('');
    $('camera-select').value = stream.getVideoTracks()[0].getSettings().deviceId || '';
  } catch (error) {
    const message = error.name === 'NotAllowedError' ? '摄像头权限被拒绝，请在浏览器地址栏允许后重试。' : error.name === 'NotFoundError' ? '未检测到可用摄像头，可先导入本地图片验证框选。' : error.name === 'NotReadableError' ? '摄像头被其他程序占用，请关闭占用程序后重试。' : '设备连接失败，请检查设备或选择其他摄像头。';
    throw new Error(message);
  }
}

function showLivePreview(network) {
  $('network-preview').hidden = !network;
  $('camera-video').hidden = network;
  $('capture-image').hidden = true;
  $('crop-rectangle').hidden = true;
  $('capture-placeholder').hidden = true;
  $('camera-state').textContent = '预览已连接';
  $('capture-title').textContent = '实时画面';
  const trackLabel = state.stream?.getVideoTracks()[0]?.label;
  const source = network ? networkPreview.source : (trackLabel ? `本机摄像头 ${trackLabel}` : '本机摄像头');
  setPreviewSource(`画面来源：${source}`);
  $('crop-tools').hidden = true;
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
    $('stream-options').open = true;
    throw new Error(message);
  }
  const address = $('camera-address').value.trim();
  const port = Number($('camera-port').value);
  const username = $('camera-user').value.trim();
  if (!address || !username) throw new Error('请填写摄像头 IP 和设备用户名。');
  if (!Number.isInteger(port) || port < 1 || port > 65535) invalidStream('RTSP 端口须为 1 到 65535 的整数。');
  const mode = $('camera-channel').value;
  if (mode === 'path') {
    const stream_path = $('camera-path').value.trim();
    if (!stream_path.startsWith('/') || stream_path.startsWith('//')) invalidStream('请输入以单个 / 开头的设备取流路径。');
    return {address, port, username, stream_path};
  }
  const channel = Number(mode === 'number' ? $('camera-number').value : mode);
  if (!Number.isSafeInteger(channel) || channel < 1) invalidStream('通道编号须为正整数。');
  return {address, port, username, channel};
}

async function connectNetworkCamera(attempt) {
  const connection = cameraConnectionFields();
  const passwordField = $('camera-password');
  if (!passwordField.value) throw new Error('请填写摄像头密码。');
  // The source label follows a screenshot into the gallery. Keep custom paths and query strings private.
  const stream = connection.channel ? '码流 ' + connection.channel : '自定义码流';
  const source = `网络摄像头 ${connection.address}:${connection.port} / ${stream}`;
  $('camera-state').textContent = '预览等待首帧';
  setPreviewSource(`连接目标：${source}`);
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
      if (performance.now() - preview.lastFrameAt > 16000) throw new Error('等待摄像头画面超时，请核对设备是否启用 RTSP，以及当前账号能否读取所选码流。');
    } else if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(typeof error.detail === 'string' ? error.detail : '视频连接已中断，请重新连接。');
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
  $('camera-state').textContent = '预览未连接';
  if (!state.snapshot || $('capture-image').hidden) hideCapture();
}

function setPreviewSource(message) {
  $('preview-source').textContent = message;
  $('preview-source').hidden = !message;
}

function hideCapture() {
  $('crop-tools').hidden = true;
  $('saved-capture-link').hidden = true;
  $('capture-image').hidden = true;
  $('crop-rectangle').hidden = true;
  $('capture-placeholder').hidden = false;
  $('capture-title').textContent = '设备画面';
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
  $('connect-camera').textContent = network ? '开始网络预览' : '开始本机预览';
  $('device-message').textContent = '';
}

async function showSnapshot(url, label, source = '导入的本地图片', capturedAt = null, timeSource = null) {
  const decoded = new Image();
  decoded.src = url;
  try { await decoded.decode(); }
  catch { throw new Error('无法读取场景图片，请选择有效的图片文件。'); }
  $('capture-image').src = url;
  await $('capture-image').decode();
  state.snapshot = {label, capturedAt, timeSource, width: $('capture-image').naturalWidth, height: $('capture-image').naturalHeight};
  $('saved-capture-link').hidden = true;
  state.crop = null;
  $('capture-image').hidden = false;
  $('camera-video').hidden = true;
  $('capture-placeholder').hidden = true;
  $('crop-rectangle').hidden = true;
  $('capture-query').disabled = false;
  $('capture-gallery').disabled = false;
  $('reset-crop').disabled = false;
  $('capture-title').textContent = '截图与行人选区';
  setPreviewSource(`截图来源：${source}${capturedAt ? ' · 画面时间 ' + formatTime(capturedAt) : ''}`);
  $('crop-help').textContent = '框选一名行人，未框选时使用全图。';
  $('crop-tools').hidden = false;
}

async function snapshotCamera() {
  const preview = networkPreview;
  if (preview?.frame) {
    const url = $('network-preview').toDataURL('image/png');
    $('take-snapshot').disabled = true;
    await showSnapshot(url, $('camera-label').value || '网络摄像头截图', preview.source, preview.receivedAt, 'frame_received');
    if (networkPreview === preview) {
      $('network-preview').hidden = true;
      $('resume-preview').hidden = false;
      $('device-message').textContent = '';
    }
    return;
  }
  const video = $('camera-video');
  if (!video.videoWidth || !state.stream) throw new Error('画面还未就绪，请等待设备输出图像。');
  const canvas = document.createElement('canvas');
  canvas.width = video.videoWidth; canvas.height = video.videoHeight;
  canvas.getContext('2d').drawImage(video, 0, 0);
  const capturedAt = new Date().toISOString();
  const localSource = state.stream.getVideoTracks()[0]?.label || '本机摄像头';
  await showSnapshot(canvas.toDataURL('image/png'), $('camera-label').value || '摄像头截图', localSource, capturedAt, 'browser_snapshot');
  stopCamera();
  $('device-message').textContent = '本机摄像头已释放。';
}

function fittedImageRect() {
  const box = $('capture-image').getBoundingClientRect();
  const scale = Math.min(box.width / state.snapshot.width, box.height / state.snapshot.height);
  const width = state.snapshot.width * scale;
  const height = state.snapshot.height * scale;
  return {
    left: box.left + (box.width - width) / 2,
    top: box.top + (box.height - height) / 2,
    width,
    height,
  };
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
  $('crop-help').textContent = `选区 ${Math.round(state.crop.width * state.snapshot.width)} × ${Math.round(state.crop.height * state.snapshot.height)} 像素`;
}

async function cropFile() {
  if (!state.snapshot) throw new Error('请先截图或导入一张图片。');
  const crop = state.crop || {x: 0, y: 0, width: 1, height: 1};
  const {width, height} = state.snapshot;
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(crop.width * width));
  canvas.height = Math.max(1, Math.round(crop.height * height));
  if (canvas.width < 8 || canvas.height < 8) throw new Error('选区过小，请重新框选完整行人。');
  canvas.getContext('2d').drawImage($('capture-image'), crop.x * width, crop.y * height, crop.width * width, crop.height * height, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
  if (!blob) throw new Error('截图编码失败，请重新截图。');
  return new File([blob], 'person-crop.png', {type: 'image/png'});
}

async function useCapture(gallery) {
  if (state.busy) throw new Error('请等待当前检索完成后再提交截图。');
  $('capture-query').disabled = true; $('capture-gallery').disabled = true;
  try {
    const snapshot = state.snapshot;
    const modality = $('camera-modality').value;
    const camera = $('camera-label').value || '本机截图';
    const file = await cropFile();
    const item = await uploadImage(file, {modality, label: snapshot.label, camera, gallery, capturedAt: snapshot.capturedAt, timeSource: snapshot.timeSource});
    if (gallery) {
      const link = $('saved-capture-link');
      link.href = '?' + new URLSearchParams({gsource: 'local', gmod: item.modality, saved: item.id}) + '#gallery';
      link.hidden = false;
      $('device-message').textContent = `已保存到手动图库（${names[item.modality]}）。`;
    } else { await setQuery(item); location.hash = 'search'; toast('已设为查询图。'); }
  } finally {
    $('capture-query').disabled = $('capture-image').hidden;
    $('capture-gallery').disabled = $('capture-image').hidden;
  }
}

window.addEventListener('hashchange', route);
window.addEventListener('pagehide', stopCamera);
window.addEventListener('resize', () => {
  state.cropStart = null;
  if (state.crop) {
    state.crop = null;
    $('crop-rectangle').hidden = true;
    $('crop-help').textContent = '画面尺寸已变化，请重新框选。';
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
$('query-modality').addEventListener('change', guarded(async () => { state.query = null; $('upload-query').lastChild.textContent = '上传图片'; $('query-image').hidden = true; $('query-empty').hidden = false; $('query-source').hidden = true; $('query-label').textContent = '尚未选择查询图'; $('query-detail').disabled = true; clearResults(); await loadSamples($('search-gallery').value !== 'camera'); updateContext(); modelNotice(); }));
$('choose-sample').addEventListener('click', () => { $('sample-strip').scrollIntoView({block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'}); $('sample-strip').querySelector('button')?.focus({preventScroll: true}); });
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
    toast('图片已载入，可发起检索。');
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
$('image-dialog').addEventListener('click', (event) => { if (event.target === $('image-dialog')) { const rect = $('image-dialog').getBoundingClientRect(); if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) $('image-dialog').close(); } });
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
  if (location.hash === '#gallery') loadGallery();
  else { saveFilters(); location.hash = 'gallery'; }
}));
let filterTimer;
$('gallery-filter').addEventListener('input', () => { clearTimeout(filterTimer); filterTimer = setTimeout(() => { state.galleryPage = 1; loadGallery(); }, 250); });
$('gallery-prev').addEventListener('click', () => { if (state.galleryPage > 1) { state.galleryPage--; loadGallery(); } });
$('gallery-next').addEventListener('click', () => { if (state.galleryPage < state.galleryPages) { state.galleryPage++; loadGallery(); } });
$('gallery-upload').addEventListener('click', () => $('gallery-file').click());
$('gallery-file').addEventListener('change', guarded(async (event) => { const file = event.target.files[0]; if (!file) return; try { await uploadImage(file, {modality: $('gallery-modality').value, gallery: true}); $('gallery-source').value = 'local'; state.galleryPage = 1; await loadGallery(); toast('已按当前筛选模态添加到本地图库。'); } finally { event.target.value = ''; } }));
$('still-record-link').onclick = () => { $('record-source').value = 'still'; };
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
$('scene-file').addEventListener('change', guarded(async (event) => { const file = event.target.files[0]; if (!file) return; let url; try { if (file.size > 12 * 1024 * 1024) throw new Error('图片超过 12 MB，请压缩后重试。'); stopCamera(); url = URL.createObjectURL(file); await showSnapshot(url, file.name); $('device-message').textContent = ''; } finally { event.target.value = ''; if (url) URL.revokeObjectURL(url); } }));
$('reset-crop').addEventListener('click', () => { state.crop = null; $('crop-rectangle').hidden = true; $('crop-help').textContent = '当前使用全图，可以重新拖动框选行人。'; });
$('capture-query').addEventListener('click', guarded(() => useCapture(false)));
$('capture-gallery').addEventListener('click', guarded(() => useCapture(true)));
$('capture-stage').addEventListener('pointerdown', (event) => { if (!state.snapshot || $('capture-image').hidden || event.button !== 0) return; state.cropStart = cropPoint(event); $('capture-stage').setPointerCapture(event.pointerId); event.preventDefault(); });
$('capture-stage').addEventListener('pointermove', (event) => { if (state.cropStart) drawCrop(state.cropStart, cropPoint(event)); });
$('capture-stage').addEventListener('pointerup', () => { if (state.crop && (state.crop.width < .01 || state.crop.height < .01)) { state.crop = null; $('crop-rectangle').hidden = true; $('crop-help').textContent = '选区过小，当前使用全图。请重新拖动框选。'; } state.cropStart = null; });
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
  }
  catch (error) { $('connection-status').textContent = '本地服务未连接'; $('connection-error').textContent = `${error.message} 请通过“启动玄瞳网页.cmd”启动后刷新页面。`; $('connection-error').hidden = false; $('model-notice').textContent = '等待本地服务连接。'; $('sample-strip').innerHTML = '<p class="muted">样例暂时无法读取。</p>'; }
  finally {
    state.initializing = false;
    modelNotice();
    if ($('search-gallery').value === 'camera' && !state.record) clearResults();
    saveFilters();
  }
  const saved = new URL(location.href).searchParams.get('saved');
  if (saved && location.hash === '#gallery') {
    try {
      const item = await api('/api/images/' + encodeURIComponent(saved));
      if (item.source !== 'local' || !item.in_gallery) throw new Error('这张图片尚未加入本地手动图库。');
      if (location.hash === '#gallery') showImage(item);
    } catch (error) { toast(error.message); }
  }
}
init();
