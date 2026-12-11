'use strict';

// The photo library uses image IDs. This view reads recording tracks and opens their evidence by track ID.
let cameraGalleryTimer;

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
  ]) {
    const paragraph = document.createElement('p');
    paragraph.textContent = line;
    $('detail-meta').append(paragraph);
  }
  $('detail-actions').replaceChildren();
  if (track.has_local_frame) {
    const frame = document.createElement('a');
    frame.className = 'button quiet';
    frame.href = `/api/trajectory/tracks/${encodeURIComponent(track.id)}/frame`;
    frame.target = '_blank';
    frame.rel = 'noopener';
    frame.textContent = '打开带框原帧';
    $('detail-actions').append(frame);
  }
  if (!$('image-dialog').open) $('image-dialog').showModal();
}

function renderCameraTracks(data) {
  const grid = $('gallery-grid');
  const pages = Math.max(1, Math.ceil(data.total / data.page_size));
  if (data.page > pages) {
    state.galleryPage = pages;
    loadGallery();
    return;
  }
  state.galleryPages = pages;
  $('gallery-summary').textContent = `当前筛选共 ${data.total.toLocaleString()} 张代表图`;
  $('gallery-pagination').textContent = `${data.page} / ${pages}`;
  $('gallery-prev').disabled = data.page <= 1;
  $('gallery-next').disabled = data.page >= pages;
  // Leave the focused tile and its loaded image in place when a refresh returns the same rows.
  const key = JSON.stringify([data.items, data.summary.recordings, data.summary.tracklets]);
  if (grid.dataset.cameraPage === key) return;
  grid.dataset.cameraPage = key;
  if (!data.items.length) {
    let title = '当前模态没有代表图';
    let help = '选择「全部模态」查看已入库的行人。';
    if (!data.summary.tracklets) {
      title = data.summary.recordings ? '录像已建库，尚无行人代表图' : '尚无已建库录像';
      help = data.summary.recordings ? '检测并形成行人轨迹后，代表图会出现在这里。' :
        '在采集电脑启动录像与建库任务，或在「轨迹回溯」导入已有录像索引。';
    }
    grid.innerHTML = `<div class="empty"><h3>${title}</h3><p>${help}</p></div>`;
    return;
  }
  grid.replaceChildren(...data.items.map((item) => {
    const tile = document.createElement('button');
    tile.type = 'button';
    tile.className = 'gallery-item';
    const image = document.createElement('img');
    image.src = item.image_url;
    image.alt = item.camera_name + '的行人代表图';
    image.loading = 'lazy';
    const camera = document.createElement('span');
    camera.textContent = item.camera_name + ' · ' + names[item.modality];
    const time = document.createElement('time');
    time.dateTime = item.snapshot_at;
    time.textContent = formatTime(item.snapshot_at);
    tile.append(image, camera, time);
    tile.addEventListener('click', () => showCameraTrack(item));
    return tile;
  }));
}

function describeCaptureQueue(queue) {
  if (!queue.registered) return '本机尚无录像队列。';
  const counts = [
    ['录制中', queue.recording], ['待建库', queue.pending], ['建库中', queue.processing],
    ['处理失败', queue.failed], ['录制中断', queue.incomplete],
  ].filter(([, count]) => count > 0);
  return counts.length ? '本机录像队列 · ' + counts.map(([label, count]) => `${label} ${count} 段`).join(' · ') :
    '本机录像队列当前空闲。';
}

async function refreshCameraGallery(version, showItems) {
  clearTimeout(cameraGalleryTimer);
  const params = new URLSearchParams({
    modality: showItems ? $('camera-gallery-modality').value : 'all',
    page: showItems ? state.galleryPage : 1,
    page_size: showItems ? 24 : 1,
  });
  const [gallery, queue] = await Promise.allSettled([
    api('/api/trajectory/gallery?' + params), api('/api/trajectory/capture-status'),
  ]);
  if (version !== state.galleryRequest || $('page-gallery').hidden) return;
  if (gallery.status === 'fulfilled') {
    const {summary} = gallery.value;
    $('camera-recordings').textContent = summary.recordings.toLocaleString() + ' 段';
    $('camera-tracklets').textContent = summary.tracklets.toLocaleString() + ' 张';
    $('camera-latest').textContent = summary.latest_at ? formatTime(summary.latest_at) : '暂无';
    $('camera-gallery-status').textContent = '统计包括本机自动建库和手动导入的录像索引，每条行人轨迹保留一张代表图。';
    if (showItems) renderCameraTracks(gallery.value);
  } else {
    for (const id of ['camera-recordings', 'camera-tracklets', 'camera-latest']) $(id).textContent = '—';
    $('camera-gallery-status').textContent = '摄像头图库读取失败。' + gallery.reason.message;
    if (showItems) {
      delete $('gallery-grid').dataset.cameraPage;
      $('gallery-grid').innerHTML = '<div class="empty"><h3>摄像头图库暂时无法读取</h3><p>点击上方「刷新」重试。</p></div>';
      $('gallery-pagination').textContent = '—';
      $('gallery-summary').textContent = '读取失败';
      $('gallery-prev').disabled = $('gallery-next').disabled = true;
    }
  }
  $('camera-gallery-queue').textContent = queue.status === 'fulfilled' ? describeCaptureQueue(queue.value) : '本机录像队列暂时无法读取。';
  if (version === state.galleryRequest) {
    cameraGalleryTimer = setTimeout(() => {
      if (!document.hidden && !$('page-gallery').hidden) refreshCameraGallery(version, showItems);
    }, 15000);
  }
}

document.addEventListener('visibilitychange', () => {
  if (!document.hidden && !$('page-gallery').hidden) loadGallery();
});
