'use strict';

// The photo library uses image IDs. This view reads recording tracks and opens their evidence by track ID.
let cameraGalleryTimer;
let resumeCameraGallery;

function featureLabel(track) {
  return track.feature_status === 'ready' ? '可检索' : '待提取特征';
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
  image.src = item.image_url;
  image.alt = item.camera_name + '的行人代表图';
  image.loading = 'lazy';
  const time = document.createElement('time');
  time.dateTime = item.snapshot_at;
  time.textContent = formatTime(item.snapshot_at);
  const label = document.createElement('span');
  label.textContent = item.camera_name + ' · ' + names[item.modality];
  const status = document.createElement('span');
  status.className = 'feature-status';
  tile.append(image, time, label, status);
  return tile;
}

function renderCameraTracks(data, previous) {
  const grid = $('gallery-grid');
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  if (data.page > pages) {
    state.galleryPage = pages;
    loadGallery();
    return;
  }
  state.galleryPages = pages;
  $('gallery-summary').textContent = '当前筛选共 ' + data.total.toLocaleString() + ' 张代表图';
  $('gallery-pagination').textContent = data.page + ' / ' + pages;
  $('gallery-prev').disabled = data.page <= 1;
  $('gallery-next').disabled = data.page >= pages;
  if (!data.items.length) {
    const heading = !data.summary.recordings ? '等待第一段录像建库' :
      data.summary.tracklets ? '这个模态暂无代表图' : '录像已建库，尚无行人代表图';
    const help = !data.summary.recordings ? '在采集电脑启动录制与建库，或在「轨迹回溯」导入录像索引。' :
      data.summary.tracklets ? '选择「全部模态」查看已有图片。' : '一段录像检测到行人并形成轨迹后，代表图会自动出现在这里。';
    if (grid.dataset.emptyState !== heading) {
      grid.innerHTML = `<div class="empty"><h3>${heading}</h3><p>${help}</p></div>`;
      grid.dataset.emptyState = heading;
    }
    return;
  }
  delete grid.dataset.emptyState;
  // Only insert new tiles. Existing thumbnails and their click/focus state stay in place.
  const existing = new Map(Array.from(grid.children, node => [node.dataset.track, node]));
  const currentIds = new Set(data.items.map(item => item.id));
  for (const [id, node] of existing) if (!currentIds.has(id)) node.remove();
  data.items.forEach((item, index) => {
    const tile = existing.get(item.id) || cameraTile(item, Boolean(previous));
    const status = tile.querySelector('.feature-status');
    const text = featureLabel(item);
    if (status.textContent !== text) status.textContent = text;
    tile.onclick = () => showCameraTrack(item);
    if (grid.children[index] !== tile) grid.insertBefore(tile, grid.children[index] || null);
  });
}

function describeCaptureQueue(queue) {
  if (!queue.registered) return '本机尚无录像队列';
  const counts = [
    ['录制中', queue.recording], ['待建库', queue.pending], ['建库中', queue.processing],
    ['处理失败', queue.failed], ['录制中断', queue.incomplete],
  ].filter(([, count]) => count > 0);
  return counts.length ? counts.map(([label, count]) => label + ' ' + count + ' 段').join(' · ') : '本机录像队列空闲';
}

function updateCameraText(id, text) {
  const element = $(id);
  if (element.textContent !== text) element.textContent = text;
}

function refreshCameraGallery(version) {
  let visiblePage;
  let nextQueueRead = 0;
  let announceUntil = 0;
  let running = false;
  const onPage = () => version === state.galleryRequest && !$('page-gallery').hidden && !document.hidden;
  const read = (page, size) => api('/api/trajectory/gallery?' + new URLSearchParams({
    modality: $('camera-gallery-modality').value, order: 'recent', page, page_size: size,
  }));
  const latest = $('camera-feed-latest');
  latest.hidden = state.galleryPage === 1;
  $('camera-gallery-status').textContent = '正在读取…';
  delete $('gallery-grid').dataset.emptyState;

  async function tick() {
    if (!onPage() || running) return;
    running = true;
    clearTimeout(cameraGalleryTimer);
    if (Date.now() >= nextQueueRead) {
      nextQueueRead = Date.now() + 15000;
      api('/api/trajectory/capture-status').then(queue => {
        if (onPage()) updateCameraText('camera-gallery-queue', describeCaptureQueue(queue));
      }).catch(() => { if (onPage()) updateCameraText('camera-gallery-queue', '录像队列暂时无法读取'); });
    }
    try {
      const firstRead = !visiblePage;
      let data = firstRead ? await read(state.galleryPage, 24) : await read(1, 1);
      if (!onPage()) return;
      const live = state.galleryPage === 1;
      const featuresChanged = !firstRead && data.summary.feature_revision !== visiblePage.summary.feature_revision;
      const changed = firstRead || data.total !== visiblePage.total ||
        data.items[0]?.id !== visiblePage.items[0]?.id ||
        (!data.total && data.summary.recordings !== visiblePage.summary.recordings);
      const refreshTiles = firstRead || live && (changed || featuresChanged) ||
        featuresChanged && data.total === visiblePage.total;
      if (!firstRead && refreshTiles) {
        data = await read(state.galleryPage, 24);
        if (!onPage()) return;
      }
      updateCameraText('camera-tracklets', data.summary.ingested.toLocaleString() + ' 张');
      updateCameraText('camera-recordings', data.summary.recordings.toLocaleString() + ' 段');
      updateCameraText('camera-latest', data.summary.latest_at ? formatTime(data.summary.latest_at) : '暂无');
      const added = firstRead ? 0 : data.total - visiblePage.total;
      const status = $('camera-gallery-status');
      if (live) {
        if (added > 0) {
          status.textContent = '新入库 ' + added + ' 张 · 实时更新中';
          announceUntil = Date.now() + 10000;
        } else if ((Date.now() >= announceUntil || status.dataset.error) && status.textContent !== '每 2 秒自动更新') {
          status.textContent = '每 2 秒自动更新';
        }
      } else {
        const note = added > 0 ? '有 ' + added + ' 张新图，当前停在历史页' : '正在浏览历史页';
        if (status.textContent !== note) status.textContent = note;
      }
      delete status.dataset.error;
      if (refreshTiles) {
        renderCameraTracks(data, visiblePage);
        visiblePage = data;
      }
    } catch (error) {
      if (!onPage()) return;
      $('camera-gallery-status').dataset.error = '1';
      $('camera-gallery-status').textContent = '暂时无法更新，正在重试';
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
