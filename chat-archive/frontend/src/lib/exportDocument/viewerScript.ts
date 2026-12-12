/**
 * 压缩包里那份网页自带的一小段脚本与样式（PSU-2.179，用户在原型第 3 块选了 A）。
 *
 * 做四件事，全部只读网页旁边的相对路径，**不发任何网络请求、不引第三方**：
 *
 * 1. 点图片：页面里放大，左右翻（←/→）、滚轮缩放、Esc 关；另给「打开原文件」。
 * 2. 点语音：App 里那种气泡，点一下播、再点停；同一时刻只放一条。
 * 3. 点视频：浮层里一个 `<video controls>`。
 * 4. 探针：`附件/.here.png` 加载不到＝附件目录不在旁边（多半是没解压就在压缩包里
 *    双击打开的），这时才亮出黄条。正常解压后看不到它。
 *
 * 文件卡是普通的 `<a href>`，交给浏览器与系统，不需要脚本。
 * 有的邮箱预览、安全软件会拦脚本：那时文字与图片照样能看，只是点图不会放大。
 */

export const VIEWER_STYLE = `
.bundle-unzipped{display:none;margin:0 0 12px;padding:8px 12px;border-radius:8px;font-size:13px;
  background:var(--warn-bg,#fef4e6);border:1px solid var(--warn-border,#e7c598);color:var(--warn,#8a5610)}
.bundle-unzipped.is-shown{display:block}
img[data-bundle-src]{cursor:zoom-in}
.bundle-voice{display:inline-flex;align-items:center;gap:10px;min-width:150px;padding:8px 12px;
  border-radius:8px;border:1px solid var(--bubble-other-border,var(--rule-soft,#e9e7df));background:var(--bubble-other-bg,var(--surface,#fbfbfa));color:var(--bubble-other-ink,#18181b);cursor:pointer;user-select:none;font-size:13px}
.bundle-voice .bundle-voice-icon{width:24px;height:24px;border-radius:50%;background:var(--surface-sunken,rgb(24 24 27 / 0.08));color:var(--bubble-other-ink,#18181b);
  display:inline-grid;place-items:center;font-size:11px}
.bundle-voice .bundle-voice-wave{flex:1;height:12px;opacity:.45;
  background:repeating-linear-gradient(90deg,var(--bubble-other-ink,#52504a) 0 2px,transparent 2px 6px)}
.bundle-voice.is-playing .bundle-voice-wave{opacity:.9;
  background:repeating-linear-gradient(90deg,var(--accent-solid,#147a3d) 0 2px,transparent 2px 6px)}
.bundle-video{position:relative;display:grid;place-items:center;width:220px;height:140px;border-radius:8px;
  background:linear-gradient(160deg,#52565e,#2b2e35);color:#fff;cursor:pointer;font-size:26px}
.bundle-video .bundle-video-duration{position:absolute;right:6px;bottom:5px;font-size:11px;
  background:rgba(0,0,0,.45);border-radius:4px;padding:0 4px}
.bundle-file{text-decoration:none;color:inherit;display:block}
.bundle-missing{display:inline-block;padding:8px 11px;border:1px dashed var(--rule-strong,var(--rule,#dfdcd3));border-radius:8px;
  font-size:12.5px;color:var(--bubble-other-ink,#18181b);background:var(--bubble-other-bg,#ffffff)}
.bundle-overlay{position:fixed;inset:0;z-index:50;display:flex;flex-direction:column;align-items:center;
  justify-content:center;gap:14px;padding:24px;background:var(--scrim,rgba(24,24,27,.48));
  backdrop-filter:blur(8px);color:var(--ink,#18181b);font:13px var(--font-body,system-ui,sans-serif)}
.bundle-overlay img,.bundle-overlay video{max-width:90vw;max-height:76vh;border-radius:6px;
  background:var(--viewer-canvas,#eceae3);box-shadow:var(--shadow-pop,0 12px 30px rgba(24,24,27,.16));transition:transform .08s}
.bundle-overlay-bar{display:flex;gap:10px;align-items:center;padding:6px 12px;border-radius:999px;
  background:var(--viewer-dock-bg,var(--surface-pop,#fff));border:1px solid var(--rule,#dfdcd3);
  box-shadow:var(--shadow-sm,0 1px 2px rgba(24,24,27,.08));color:var(--viewer-dock-ink,var(--ink,#18181b))}
.bundle-overlay-bar button,.bundle-overlay-bar a{color:var(--viewer-dock-ink,var(--ink,#18181b));
  background:transparent;border:1px solid var(--rule,#dfdcd3);
  border-radius:999px;padding:4px 12px;font:inherit;cursor:pointer;text-decoration:none}
.bundle-overlay-bar button:hover,.bundle-overlay-bar a:hover{background:var(--hover-tint,rgba(24,24,27,.06))}
.bundle-overlay-close{position:absolute;top:16px;right:18px;width:36px;height:36px;display:grid;place-items:center;
  font-size:16px;background:var(--viewer-dock-bg,var(--surface-pop,#fff));border:1px solid var(--rule,#dfdcd3);
  border-radius:50%;color:var(--viewer-dock-ink,var(--ink,#18181b));box-shadow:var(--shadow-sm,0 1px 2px rgba(24,24,27,.08));cursor:pointer}
`;

export const VIEWER_SCRIPT = `(function () {
  "use strict";
  var doc = document;
  var banner = doc.querySelector(".bundle-unzipped");
  var probe = doc.body.getAttribute("data-bundle-probe");
  if (banner && probe) {
    var check = new Image();
    check.onerror = function () { banner.classList.add("is-shown"); };
    check.src = probe;
  }

  var overlay = null;
  var keyHandler = null;
  function close() {
    if (overlay) { overlay.remove(); overlay = null; }
    if (keyHandler) { doc.removeEventListener("keydown", keyHandler); keyHandler = null; }
  }
  function open(build) {
    close();
    overlay = doc.createElement("div");
    overlay.className = "bundle-overlay";
    overlay.setAttribute("role", "dialog");
    var shut = doc.createElement("button");
    shut.className = "bundle-overlay-close";
    shut.setAttribute("aria-label", "关闭");
    shut.textContent = "✕";
    shut.onclick = close;
    overlay.appendChild(shut);
    overlay.addEventListener("click", function (event) { if (event.target === overlay) close(); });
    build(overlay);
    doc.body.appendChild(overlay);
  }

  var images = Array.prototype.slice.call(doc.querySelectorAll("img[data-bundle-src]"));
  function showImage(index) {
    open(function (layer) {
      var scale = 1;
      var big = doc.createElement("img");
      var bar = doc.createElement("div");
      bar.className = "bundle-overlay-bar";
      var prev = doc.createElement("button");
      prev.textContent = "‹ 上一张";
      var count = doc.createElement("span");
      var next = doc.createElement("button");
      next.textContent = "下一张 ›";
      var file = doc.createElement("a");
      file.textContent = "打开原文件";
      file.target = "_blank";
      file.rel = "noopener noreferrer";
      function go(to) {
        index = (to + images.length) % images.length;
        scale = 1;
        big.style.transform = "";
        big.src = images[index].getAttribute("data-bundle-src");
        file.href = big.src;
        count.textContent = (index + 1) + " / " + images.length;
      }
      prev.onclick = function () { go(index - 1); };
      next.onclick = function () { go(index + 1); };
      big.addEventListener("wheel", function (event) {
        event.preventDefault();
        scale = Math.min(6, Math.max(1, scale * (event.deltaY < 0 ? 1.15 : 1 / 1.15)));
        big.style.transform = "scale(" + scale + ")";
      });
      if (images.length > 1) { bar.appendChild(prev); bar.appendChild(count); bar.appendChild(next); }
      bar.appendChild(file);
      layer.appendChild(big);
      layer.appendChild(bar);
      keyHandler = function (event) {
        if (event.key === "Escape") close();
        else if (event.key === "ArrowLeft") go(index - 1);
        else if (event.key === "ArrowRight") go(index + 1);
      };
      doc.addEventListener("keydown", keyHandler);
      go(index);
    });
  }
  images.forEach(function (image, index) {
    image.addEventListener("click", function () { showImage(index); });
  });

  var playing = null;
  var player = null;
  function stopVoice() {
    if (player) { player.pause(); player = null; }
    if (playing) { playing.classList.remove("is-playing"); playing = null; }
  }
  Array.prototype.forEach.call(doc.querySelectorAll("[data-bundle-audio]"), function (voice) {
    voice.addEventListener("click", function () {
      var again = playing === voice;
      stopVoice();
      if (again) return;
      playing = voice;
      voice.classList.add("is-playing");
      player = new Audio(voice.getAttribute("data-bundle-audio"));
      player.onended = stopVoice;
      player.onerror = stopVoice;
      var started = player.play();
      if (started && typeof started.catch === "function") started.catch(stopVoice);
    });
  });

  Array.prototype.forEach.call(doc.querySelectorAll("[data-bundle-video]"), function (tile) {
    tile.addEventListener("click", function () {
      stopVoice();
      open(function (layer) {
        var video = doc.createElement("video");
        video.controls = true;
        video.autoplay = true;
        video.src = tile.getAttribute("data-bundle-video");
        layer.appendChild(video);
        keyHandler = function (event) { if (event.key === "Escape") close(); };
        doc.addEventListener("keydown", keyHandler);
      });
    });
  });
})();`;
