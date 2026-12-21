// Falling snow + fairy lights. Include with <script src="/static/festive.js" defer>.
(() => {
  // Fill every .lights strip with bulbs.
  document.querySelectorAll(".lights").forEach(el => {
    const n = Math.max(8, Math.round(el.clientWidth / 42));
    el.innerHTML = "<i></i>".repeat(n);
  });

  const canvas = document.createElement("canvas");
  canvas.id = "snow";
  document.body.prepend(canvas);
  const ctx = canvas.getContext("2d");
  let w, h, flakes;

  function resize() {
    w = canvas.width = innerWidth;
    h = canvas.height = innerHeight;
    const count = Math.round((w * h) / 9000);
    flakes = Array.from({ length: count }, () => ({
      x: Math.random() * w,
      y: Math.random() * h,
      r: Math.random() * 2.5 + .8,
      s: Math.random() * .8 + .3,
      d: Math.random() * Math.PI * 2,
    }));
  }

  function tick() {
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "rgba(255,255,255,.85)";
    ctx.beginPath();
    for (const f of flakes) {
      f.d += .01;
      f.y += f.s + f.r * .15;
      f.x += Math.sin(f.d) * .4;
      if (f.y > h + 5) { f.y = -5; f.x = Math.random() * w; }
      ctx.moveTo(f.x, f.y);
      ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
    }
    ctx.fill();
    requestAnimationFrame(tick);
  }

  addEventListener("resize", resize);
  resize();
  tick();
})();
