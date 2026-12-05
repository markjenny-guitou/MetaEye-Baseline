'use strict';

(() => {
  const canvas = document.getElementById('login-optics');
  const context = canvas.getContext('2d');
  const brand = document.querySelector('.login-brand');
  const scheme = getComputedStyle(canvas);
  const color = (property) => scheme.getPropertyValue(property).trim();
  const blue = [color('--optic-cold'), color('--optic-cold-light')];
  const amber = [color('--optic-warm'), color('--optic-warm-light')];
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const opening = 1550;
  let start = performance.now();
  let frame = 0;
  let width, height, ratio, center, scale;
  let targetX = 0;
  let targetY = 0;
  let x = 0;
  let y = 0;

  if (!context || !brand) return;

  function paintArc(centerX, centerY, rx, ry, rotation, colors, progress, alpha) {
    const light = context.createConicGradient(rotation - 1, centerX, centerY);
    light.addColorStop(0, 'transparent');
    light.addColorStop(0.14, colors[0]);
    light.addColorStop(0.28, colors[1]);
    light.addColorStop(0.35, colors[0]);
    light.addColorStop(0.51, 'transparent');
    light.addColorStop(0.74, colors[0]);
    light.addColorStop(0.85, colors[0]);
    light.addColorStop(1, 'transparent');
    context.beginPath();
    context.ellipse(centerX, centerY, rx, ry, rotation, 0, 2 * Math.PI);
    context.strokeStyle = light;
    context.lineWidth = 18 * scale;
    context.globalAlpha = alpha * 0.12;
    context.shadowColor = colors[0];
    context.shadowBlur = 42 * scale;
    context.stroke();
    context.lineWidth = 7 * scale;
    context.globalAlpha = alpha * 0.24;
    context.shadowBlur = 11 * scale;
    context.stroke();
    context.lineWidth = Math.max(0.8, 1.15 * scale);
    context.globalAlpha = alpha * progress;
    context.shadowBlur = 3 * scale;
    context.stroke();
  }

  function update(timestamp) {
    frame = 0;
    const elapsed = reduce.matches ? 1 : Math.max(0, Math.min(1, (timestamp - start) / opening));
    const progress = 1 - (1 - elapsed) ** 3;
    x += (targetX - x) * 0.09;
    y += (targetY - y) * 0.09;
    if (reduce.matches) x = y = 0;
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    const offset = 25 * (1 - progress) * scale;
    paintArc(center.x - offset + x, center.y + 24 * scale + y, 365 * scale, 175 * scale,
      -0.62 + 0.09 * (1 - progress), blue, progress, 0.78);
    paintArc(center.x + offset - x * 0.56, center.y - 18 * scale - y * 0.56, 353 * scale, 190 * scale,
      0.43 - 0.06 * (1 - progress), amber, progress, 0.83);
    context.globalAlpha = 1;
    if (!reduce.matches && (elapsed < 1 || Math.abs(targetX - x) + Math.abs(targetY - y) > 0.18)) requestPaint();
  }

  function requestPaint() {
    if (!frame && !document.hidden) frame = requestAnimationFrame(update);
  }

  function measure() {
    width = canvas.clientWidth;
    height = canvas.clientHeight;
    if (!width || !height) return;
    ratio = Math.min(devicePixelRatio || 1, 1.5);
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    const box = brand.getBoundingClientRect();
    center = {x: box.x + box.width * 0.47, y: box.y + box.height * 0.50};
    scale = Math.min(1.8, Math.max(0.55, Math.min(width / 1050, height / 640)));
    requestPaint();
  }

  addEventListener('resize', measure);
  document.addEventListener('visibilitychange', requestPaint);
  reduce.addEventListener('change', () => {
    start = performance.now() - opening;
    targetX = targetY = 0;
    requestPaint();
  });
  addEventListener('pointermove', (event) => {
    if (reduce.matches || event.pointerType !== 'mouse') return;
    targetX = ((event.clientX / width) - 0.5) * 34 * scale;
    targetY = ((event.clientY / height) - 0.5) * 26 * scale;
    requestPaint();
  }, {passive: true});
  measure();
})();
