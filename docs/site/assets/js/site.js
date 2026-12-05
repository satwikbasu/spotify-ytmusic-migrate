/* Ferry guide site: copy buttons, browser tabs, clip controls. */
(function () {
  "use strict";

  /* ---- Copy buttons -------------------------------------------------- */
  function fallbackCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(area);
    return ok;
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () { return true; }, function () { return fallbackCopy(text); });
    }
    return Promise.resolve(fallbackCopy(text));
  }

  var live = document.createElement("div");
  live.className = "visually-hidden";
  live.setAttribute("aria-live", "polite");
  document.body.appendChild(live);

  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    var label = btn.textContent;
    btn.addEventListener("click", function () {
      var text = btn.getAttribute("data-copy");
      copyText(text).then(function (ok) {
        if (ok) {
          btn.textContent = "Copied";
          live.textContent = "Copied to the clipboard.";
        } else {
          btn.textContent = "Select and copy";
          live.textContent = "Could not copy. Select the text and press Ctrl and C.";
          var code = btn.parentNode.querySelector("code");
          if (code && window.getSelection) {
            var range = document.createRange();
            range.selectNodeContents(code);
            var sel = window.getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
          }
        }
        setTimeout(function () { btn.textContent = label; }, 2500);
      });
    });
  });

  /* ---- Open the FAQ answer named in the address (faq.html#uninstall) -- */
  function openFromHash() {
    var id = (location.hash || "").slice(1);
    var el = id && document.getElementById(id);
    if (el && el.tagName === "DETAILS") { el.open = true; el.scrollIntoView(); }
  }
  openFromHash();
  window.addEventListener("hashchange", openFromHash);

  /* ---- Browser tabs (connect-browser page) ---------------------------- */
  var tablist = document.querySelector("[role='tablist']");
  if (tablist) {
    var tabs = Array.prototype.slice.call(tablist.querySelectorAll("[role='tab']"));
    var KEY = "ferry-browser";

    function select(tab, focus) {
      tabs.forEach(function (t) {
        var on = t === tab;
        t.setAttribute("aria-selected", on ? "true" : "false");
        t.tabIndex = on ? 0 : -1;
        var panel = document.getElementById(t.getAttribute("aria-controls"));
        if (panel) panel.hidden = !on;
      });
      if (focus) tab.focus();
      try { localStorage.setItem(KEY, tab.getAttribute("data-browser")); } catch (e) { /* storage blocked */ }
    }

    tabs.forEach(function (tab, i) {
      tab.addEventListener("click", function () { select(tab, false); });
      tab.addEventListener("keydown", function (ev) {
        var next = null;
        if (ev.key === "ArrowRight") next = tabs[(i + 1) % tabs.length];
        else if (ev.key === "ArrowLeft") next = tabs[(i - 1 + tabs.length) % tabs.length];
        else if (ev.key === "Home") next = tabs[0];
        else if (ev.key === "End") next = tabs[tabs.length - 1];
        if (next) { ev.preventDefault(); select(next, true); }
      });
    });

    var wanted = null;
    var hash = (location.hash || "").replace("#", "");
    if (["chrome", "edge", "brave"].indexOf(hash) !== -1) wanted = hash;
    if (!wanted) { try { wanted = localStorage.getItem(KEY); } catch (e) { wanted = null; } }
    if (!wanted) {
      var ua = navigator.userAgent || "";
      if (/Edg\//.test(ua)) wanted = "edge";
      else if (navigator.brave) wanted = "brave";
      else wanted = "chrome";
    }
    var start = tabs.filter(function (t) { return t.getAttribute("data-browser") === wanted; })[0] || tabs[0];
    select(start, false);
  }

  /* ---- Clips: pause button, reduced motion, pause offscreen ------------ */
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var videos = Array.prototype.slice.call(document.querySelectorAll("video[data-clip]"));

  videos.forEach(function (video) {
    var wrap = video.parentNode;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "clip-toggle";
    wrap.appendChild(btn);
    video.userPaused = false;

    function sync() {
      var playing = !video.paused;
      btn.textContent = playing ? "Pause" : "Play";
      btn.setAttribute("aria-label", (playing ? "Pause" : "Play") + " the clip: " + (video.getAttribute("aria-label") || ""));
    }

    btn.addEventListener("click", function () {
      if (video.paused) { video.userPaused = false; video.play().catch(function () {}); }
      else { video.userPaused = true; video.pause(); }
    });
    video.addEventListener("play", sync);
    video.addEventListener("pause", sync);

    if (reduce) {
      video.removeAttribute("autoplay");
      video.autoplay = false;
      video.pause();
      video.userPaused = true;
      video.controls = true;
    }
    sync();
  });

  if (!reduce && "IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        var v = en.target;
        if (en.isIntersecting) { if (!v.userPaused) v.play().catch(function () {}); }
        else if (!v.paused) { v.pause(); v.userPaused = false; }
      });
    }, { threshold: 0.25 });
    videos.forEach(function (v) { io.observe(v); });
  }
})();
