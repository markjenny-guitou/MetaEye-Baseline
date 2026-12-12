'use strict';

// The photo library uses image IDs. This view reads recording tracks and opens their evidence by track ID.
let cameraGalleryTimer;
let resumeCameraGallery;

function featureLabel(track) {
  return {ready: '当前版本可检索', version: '需补算当前版本', pending: '待提取特征',
    unchecked: '已有特征 · 版本未核对'}[track.feature_status] || '版本未核对';
}

function showCameraTrack(track) {
  const camera = track.camera_name === track.camera ? track.camera : `${track.camera_name}（${track.camera}）`;
  $('dialog-title').textContent = camera + ' · 行人代表图';
  $('detail-image').src = track.image_url;
  $('detail-image').alt = camera + '的行人代表图';
  $('detail-meta').replaceChildren();
  for (const line of [
    `拍摄时间　${formatTime(track.snapshot_at)}`,
    `出现时段　${formatTime(track.start)} 至 ${formatTime(track.end)}`,
    `图像模态　${names[track.modality]}`,
    `比对特征　${featureLabel(track)}`,
    ...(track.recording_id ? [`录像段　${track.recording_id}`, `段内帧号　${track.frame_index}（从 0 计）`] : []),
  ]) {
    const paragraph = document.createElement('p');
    paragraph.textContent = line;
    $('detail-meta').append(paragraph);
  }
  $('detail-actions').replaceChildren();
  if (track.has_local_frame) {
    for (const [resource, label] of [['original-frame', '查看原始整帧'], ['frame', '打开带框原帧']]) {
      const frame = document.createElement('a');
      frame.className = 'button quiet';
      frame.href = `/api/trajectory/tracks/${encodeURIComponent(track.id)}/${resource}`;
      frame.target = '_blank';
      frame.rel = 'noopener';
      frame.textContent = label;
      $('detail-actions').append(frame);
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
  image.src = item.image_url;
  image.alt = item.camera_name + '的行人代表图';
  image.loading = 'lazy';
  const time = document.createElement('time');
  time.dateTime = item.snapshot_at;
  const stamp = new Date(item.snapshot_at);
  time.textContent = stamp.toLocaleTimeString('zh-CN', {hour12: false});
  time.title = formatTime(item.snapshot_at);
  time.setAttribute('aria-label', '拍摄于 ' + time.title);
  const label = document.createElement('span');
  const date = stamp.toLocaleDateString('zh-CN');
  label.textContent = date + ' · ' + item.camera_name;
  label.title = label.textContent;
  const status = document.createElement('span');
  status.className = 'feature-status';
  tile.append(image, time, label, status);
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
  const label = $('camera-gallery-modality').value === 'all' ? '当前保留 ' : '符合条件 ';
  updateCameraText('gallery-summary', label + total.toLocaleString() + ' 张');
  updateCameraText('gallery-pagination', state.galleryPage + ' / ' + pages);
  $('gallery-prev').disabled = state.galleryPage <= 1;
  $('gallery-next').disabled = state.galleryPage >= pages;
  return true;
}

function renderEmptyCameraGallery(summary, queue) {
  const grid = $('gallery-grid');
  const heading = summary.tracklets ? '当前模态没有行人代表图' :
    summary.ingested ? '当前没有保留的行人代表图' : '尚无行人代表图';
  const firstCapture = state.status?.local_collection && !summary.recordings && queue &&
    !['recording', 'pending', 'processing', 'completed', 'failed', 'incomplete', 'expired'].some(key => queue[key] > 0);
  const action = firstCapture ? '<a class="text-button" href="#devices">前往设备管理</a>' : '';
  const markup = `<div class="empty"><h3>${heading}</h3>${action}</div>`;
  if (grid.dataset.emptyState !== markup) {
    grid.innerHTML = markup;
    grid.dataset.emptyState = markup;
  }
}

function renderCameraTracks(data, previous, grid = $('gallery-grid')) {
  delete grid.dataset.emptyState;
  // Only insert new tiles. Existing thumbnails and their click/focus state stay in place.
  const existing = new Map(Array.from(grid.children, node => [node.dataset.track, node]));
  const currentIds = new Set(data.items.map(item => item.id));
  for (const [id, node] of existing) if (!currentIds.has(id)) node.remove();
  data.items.forEach((item, index) => {
    const tile = existing.get(item.id) || cameraTile(item, Boolean(previous));
    const status = tile.querySelector('.feature-status');
    const text = featureLabel(item);
    const ready = item.feature_status === 'ready';
    const visible = ready ? '' : text;
    if (status.textContent !== visible) status.textContent = visible;
    status.dataset.state = item.feature_status;
    status.title = text;
    status.setAttribute('aria-label', text);
    tile.title = formatTime(item.snapshot_at) + ' · ' + item.camera_name + ' · ' + names[item.modality] + ' · ' + text;
    tile.onclick = () => showCameraTrack(item);
    if (grid.children[index] !== tile) grid.insertBefore(tile, grid.children[index] || null);
  });
}

function describeCaptureQueue(queue) {
  const counts = [
    ['录制中', queue.recording], ['待建库', queue.pending], ['建库中', queue.processing],
    ['处理失败', queue.failed], ['录制中断', queue.incomplete],
  ].filter(([, count]) => count > 0);
  return counts.map(([label, count]) => label + ' ' + count + ' 段').join(' · ');
}

function updateCameraText(id, text) {
  const element = $(id);
  if (element.textContent !== text) element.textContent = text;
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
  $('camera-gallery-status').textContent = '正在读取…';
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
        queueMessage('暂时无法读取本机录像队列');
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
      updateCameraText('camera-latest', data.summary.latest_at ? formatTime(data.summary.latest_at) : '暂无');
      // The one-row poll supplies current counts while the historical page stays in place.
      if (!updateCameraPage(data.total, visiblePage?.page_size || data.page_size)) return;
      if (firstRead) firstPageRead = data;
      const baseline = live && visiblePage ? visiblePage : firstPageRead;
      const all = $('camera-gallery-modality').value === 'all';
      const added = all ? data.summary.ingested - baseline.summary.ingested : data.total - baseline.total;
      const status = $('camera-gallery-status');
      if (live) {
        if (added > 0) {
          updateCameraText('camera-gallery-status', '新入库 ' + added + ' 张');
          announceUntil = Date.now() + 10000;
        } else if (Date.now() >= announceUntil || status.dataset.error) updateCameraText('camera-gallery-status', '自动更新');
      } else {
        updateCameraText('camera-gallery-status', added > 0 ? '有 ' + added + ' 张新图 · 当前为历史页' : '历史页');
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
      updateCameraText('camera-gallery-status', '暂时无法更新，正在重试');
      if (!visiblePage) {
        for (const id of ['camera-tracklets', 'camera-recordings', 'camera-latest']) $(id).textContent = '—';
        $('gallery-grid').innerHTML = '<div class="empty"><h3>读取摄像头图库失败</h3><p>' + esc(error.message) + '</p></div>';
        $('gallery-summary').textContent = '读取失败';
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


// The search page shares gallery cards but has its own request lifecycle and filters.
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
      const data = await api('/api/trajectory/gallery?modality=all&order=recent&page_size=5' + (sha ? '&sha=' + sha : ''));
      if (!active()) return;
      const grid = $('recent-grid');
      updateCameraText('recent-count', '累计 ' + data.summary.ingested.toLocaleString() + ' 张');
      renderCameraTracks(data, grid.childElementCount, grid);
      updateCameraText('recent-note', data.items.length ? '' : '暂无保留的行人图');
    } catch {
      if (active()) updateCameraText('recent-note', '图库暂时无法更新，正在重试');
    } finally {
      if (active()) recentTimer = setTimeout(read, 5000);
    }
  }
  read();
}
document.addEventListener('visibilitychange', refreshRecentCamera);
