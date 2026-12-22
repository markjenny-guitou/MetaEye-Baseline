'use strict';

// Camera gallery live feed & photo detail viewer.
let cameraGalleryTimer;
let resumeCameraGallery;

function featureLabel(track) {
  return {
    ready: '可查找',
    version: '需重算',
    pending: '整理中',
    unchecked: '未核对',
  }[track.feature_status] || '';
}

function showCameraTrack(track) {
  const camera = track.camera_name === track.camera ? track.camera : `${track.camera_name}（${track.camera}）`;
  $('dialog-title').textContent = camera;
  $('detail-image').src = track.image_url;
  $('detail-image').alt = camera;
  $('detail-meta').replaceChildren();
  for (const line of [
    `时间　${formatTime(track.snapshot_at)}`,
    `类型　${names[track.modality]}`,
    ...(track.feature_status && track.feature_status !== 'ready' ? [`状态　${featureLabel(track)}`] : []),
  ]) {
    const paragraph = document.createElement('p');
    paragraph.textContent = line;
    $('detail-meta').append(paragraph);
  }
  $('detail-actions').replaceChildren();
  if (window.MetaEyeDemo) {
    window.MetaEyeDemo.frame(track);
  } else {
    const searchBtn = document.createElement('button');
    searchBtn.type = 'button';
    searchBtn.className = 'button primary';
    searchBtn.textContent = '找这个人';
    searchBtn.onclick = guarded(async () => {
      searchBtn.disabled = true;
      searchBtn.textContent = '载入中…';
      try {
        const res = await fetch(track.image_url);
        if (!res.ok) throw new Error('无法读取这张照片。');
        const blob = await res.blob();
        const file = new File([blob], 'person.jpg', {type: blob.type || 'image/jpeg'});
        const item = await uploadImage(file, {modality: track.modality || 'visible', camera: track.camera_name || '监控抓拍'});
        await setQuery(item, true, true);
        $('search-gallery').value = 'camera';
        $('search-gallery').dispatchEvent(new Event('change'));
        $('image-dialog').close();
        location.hash = 'search';
        toast('已选好照片，点「开始找人」即可。');
      } finally {
        searchBtn.disabled = false;
        searchBtn.textContent = '找这个人';
      }
    });
    $('detail-actions').append(searchBtn);

    if (track.has_local_frame) {
      for (const [resource, label] of [['frame', '带框原画面'], ['original-frame', '原画面']]) {
        const frame = document.createElement('a');
        frame.className = 'button quiet';
        frame.href = `/api/trajectory/tracks/${encodeURIComponent(track.id)}/${resource}`;
        frame.target = '_blank';
        frame.rel = 'noopener';
        frame.textContent = label;
        $('detail-actions').append(frame);
      }
    }
  }
  if (!$('image-dialog').open) $('image-dialog').showModal();
}

function cameraTile(item, fresh) {
  const tile = document.createElement('button');
  tile.type = 'button';
  tile.className = 'gallery-item camera-tile' + (fresh ? ' is-new' : '');
  tile.dataset.track = item.id;
  const image = document.createElement('img');
  image.onload = () => image.classList.toggle('landscape', image.naturalWidth > image.naturalHeight);
  image.loading = 'lazy';
  image.src = item.image_url;
  image.alt = item.camera_name;
  const time = document.createElement('time');
  time.dateTime = item.snapshot_at;
  const stamp = new Date(item.snapshot_at);
  time.textContent = stamp.toLocaleTimeString('zh-CN', {hour12: false});
  time.title = formatTime(item.snapshot_at);
  const label = document.createElement('span');
  const date = stamp.toLocaleDateString('zh-CN');
  label.textContent = date + ' · ' + item.camera_name;
  label.title = label.textContent;
  const status = document.createElement('span');
  status.className = 'feature-status';
  tile.append(image, time, label, status);
  window.MetaEyeDemo?.formatTile?.(item, time, label);
  return tile;
}

function updateCameraPage(total, pageSize) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  if (state.galleryPage > pages) {
    state.galleryPage = pages;
    loadGallery();
    return false;
  }
  state.galleryPages = pages;
  updateCameraText('gallery-summary', total.toLocaleString() + ' 张');
  updateCameraText('gallery-pagination', state.galleryPage + ' / ' + pages);
  $('gallery-prev').disabled = state.galleryPage <= 1;
  $('gallery-next').disabled = state.galleryPage >= pages;
  return true;
}

function renderEmptyCameraGallery(summary, queue) {
  const grid = $('gallery-grid');
  const heading = summary.tracklets ? '这个分类还没有照片' : '还没有拍到人';
  const firstCapture = state.status?.local_collection && !summary.recordings && queue &&
    !['recording', 'pending', 'processing', 'completed', 'failed', 'incomplete', 'expired'].some(key => queue[key] > 0);
  const action = firstCapture ? '<a class="button primary" href="#devices">去打开摄像头</a>' : '';
  const markup = `<div class="empty" style="grid-column:1/-1"><h3>${heading}</h3>${action}</div>`;
  if (grid.dataset.emptyState !== markup) {
    grid.innerHTML = markup;
    grid.dataset.emptyState = markup;
  }
}

function renderCameraTracks(data, previous, grid = $('gallery-grid')) {
  delete grid.dataset.emptyState;
  const existing = new Map(Array.from(grid.children, node => [node.dataset.track, node]));
  const currentIds = new Set(data.items.map(item => item.id));
  for (const [id, node] of existing) if (!currentIds.has(id)) node.remove();
  const initial = existing.size === 0;
  data.items.forEach((item, index) => {
    const tile = existing.get(item.id) || cameraTile(item, Boolean(previous));
    if (initial) {
      tile.classList.add('stagger-in');
      tile.style.setProperty('--i', index);
    }
    const status = tile.querySelector('.feature-status');
    const text = featureLabel(item);
    const ready = item.feature_status === 'ready';
    const visible = ready ? '' : text;
    if (status.textContent !== visible) status.textContent = visible;
    status.dataset.state = item.feature_status;
    tile.title = formatTime(item.snapshot_at) + ' · ' + item.camera_name;
    tile.onclick = () => showCameraTrack(item);
    if (grid.children[index] !== tile) grid.insertBefore(tile, grid.children[index] || null);
  });
}

function describeCaptureQueue(queue) {
  const counts = [
    ['拍录中', queue.recording], ['待整理', queue.pending], ['整理中', queue.processing],
    ['失败', queue.failed],
  ].filter(([, count]) => count > 0);
  return counts.map(([label, count]) => label + ' ' + count).join(' · ');
}

function updateCameraText(id, text) {
  const element = $(id);
  if (element && element.textContent !== text) element.textContent = text;
}

function refreshCameraGallery(version) {
  let visiblePage;
  let emptySummary;
  let queue;
  let firstPageRead;
  let nextQueueRead = 0;
  let announceUntil = 0;
  let running = false;
  const onPage = () => version === state.galleryRequest && !$('page-gallery').hidden && !document.hidden;
  const read = (page, size) => api('/api/trajectory/gallery?' + new URLSearchParams({
    ...(window.MetaEyeDevice.galleryVersion() ? {sha: window.MetaEyeDevice.galleryVersion()} : {}),
    modality: $('camera-gallery-modality').value, order: 'recent', page, page_size: size,
  }));
  const latest = $('camera-feed-latest');
  latest.hidden = state.galleryPage === 1;
  $('camera-gallery-status').textContent = '读取中…';
  delete $('gallery-grid').dataset.emptyState;
  function queueMessage(message) {
    $('camera-gallery-queue').hidden = !message;
    updateCameraText('camera-gallery-queue', message);
    if (emptySummary) renderEmptyCameraGallery(emptySummary, queue);
  }
  queueMessage('');

  async function tick() {
    if (!onPage() || running) return;
    running = true;
    clearTimeout(cameraGalleryTimer);
    if (Date.now() >= nextQueueRead) {
      nextQueueRead = Date.now() + 15000;
      api('/api/trajectory/capture-status').then(result => {
        if (!onPage()) return;
        queue = result;
        queueMessage(describeCaptureQueue(queue));
      }).catch(() => {
        if (!onPage()) return;
        queue = null;
        queueMessage('');
      });
    }
    try {
      const firstRead = !visiblePage;
      let data = firstRead ? await read(state.galleryPage, 24) : await read(1, 1);
      if (!onPage()) return;
      const live = state.galleryPage === 1;
      const featuresChanged = !firstRead && (data.summary.feature_revision !== visiblePage.summary.feature_revision ||
        data.summary.version !== visiblePage.summary.version);
      const changed = firstRead || data.total !== visiblePage.total ||
        data.items[0]?.id !== visiblePage.items[0]?.id ||
        (!data.total && data.summary.recordings !== visiblePage.summary.recordings);
      const refreshTiles = firstRead || live && (changed || featuresChanged) || data.total < visiblePage.total ||
        featuresChanged && data.total === visiblePage.total;
      if (!firstRead && refreshTiles) {
        data = await read(state.galleryPage, 24);
        if (!onPage()) return;
      }
      updateCameraText('camera-tracklets', data.summary.ingested.toLocaleString() + ' 张');
      updateCameraText('camera-recordings', data.summary.recordings.toLocaleString() + ' 段');
      updateCameraText('camera-latest', data.summary.latest_at ? formatTime(data.summary.latest_at) : '—');
      if (!updateCameraPage(data.total, visiblePage?.page_size || data.page_size)) return;
      if (firstRead) firstPageRead = data;
      const baseline = live && visiblePage ? visiblePage : firstPageRead;
      const all = $('camera-gallery-modality').value === 'all';
      const added = all ? data.summary.ingested - baseline.summary.ingested : data.total - baseline.total;
      const status = $('camera-gallery-status');
      if (live) {
        if (added > 0) {
          updateCameraText('camera-gallery-status', '+' + added + ' 新图');
          announceUntil = Date.now() + 10000;
        } else if (Date.now() >= announceUntil || status.dataset.error) updateCameraText('camera-gallery-status', '实时');
      } else {
        updateCameraText('camera-gallery-status', added > 0 ? '+' + added + ' 新图' : '历史页');
      }
      delete status.dataset.error;
      emptySummary = data.total ? null : data.summary;
      if (emptySummary) renderEmptyCameraGallery(emptySummary, queue);
      if (refreshTiles) {
        if (data.items.length) renderCameraTracks(data, visiblePage);
        visiblePage = data;
      }
    } catch (error) {
      if (!onPage()) return;
      $('camera-gallery-status').dataset.error = '1';
      updateCameraText('camera-gallery-status', '重连中…');
      if (!visiblePage) {
        for (const id of ['camera-tracklets', 'camera-recordings', 'camera-latest']) $(id).textContent = '—';
        $('gallery-grid').innerHTML = '<div class="empty" style="grid-column:1/-1"><h3>读取失败</h3><p>' + esc(error.message) + '</p></div>';
        $('gallery-summary').textContent = '';
        $('gallery-pagination').textContent = '—';
      }
    } finally {
      running = false;
      if (onPage()) cameraGalleryTimer = setTimeout(tick, 2000);
    }
  }
  resumeCameraGallery = tick;
  return tick();
}

document.addEventListener('visibilitychange', () => {
  if (document.hidden) clearTimeout(cameraGalleryTimer);
  else if (!$('page-gallery').hidden && $('gallery-source').value === 'camera') resumeCameraGallery?.();
});

// Home page recent preview (6 clean cards).
let recentTimer;
let recentRevision = 0;
function refreshRecentCamera() {
  const revision = ++recentRevision;
  clearTimeout(recentTimer);
  const active = () => revision === recentRevision && !document.hidden &&
    !$('page-search').hidden && !$('recent-camera').hidden && state.status;
  async function read() {
    if (!active()) return;
    try {
      const sha = window.MetaEyeDevice.galleryVersion();
      const data = await api('/api/trajectory/gallery?modality=all&order=recent&page_size=6' + (sha ? '&sha=' + sha : ''));
      if (!active()) return;
      const grid = $('recent-grid');
      updateCameraText('recent-count', data.summary.ingested.toLocaleString() + ' 张');
      renderCameraTracks(data, grid.childElementCount, grid);
      updateCameraText('recent-note', data.items.length ? '' : '还没有拍到人，先去「摄像头」开启吧。');
    } catch {
      if (active()) updateCameraText('recent-note', '正在重连…');
    } finally {
      if (active()) recentTimer = setTimeout(read, 5000);
    }
  }
  read();
}
document.addEventListener('visibilitychange', refreshRecentCamera);
