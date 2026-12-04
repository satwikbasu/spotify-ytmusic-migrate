// Status popup. No inputs: the app and extension pair automatically.
"use strict";
const api = globalThis.browser || globalThis.chrome;
const $ = (id) => document.getElementById(id);
const YT_MUSIC = "https://music.youtube.com/";

const ICONS = {
  check: '<path d="M9.55 17.6 4.4 12.45l1.4-1.4 3.75 3.75 8.65-8.65 1.4 1.4Z"/>',
  link: '<path d="M11 17H7a5 5 0 0 1 0-10h4v2H7a3 3 0 0 0 0 6h4Zm-3-4v-2h8v2Zm5 4v-2h4a3 3 0 0 0 0-6h-4V7h4a5 5 0 0 1 0 10Z"/>',
  app: '<path d="M4 20a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2Zm0-2h16V8H4Z"/>',
  person: '<path d="M12 12a4 4 0 1 1 4-4 4 4 0 0 1-4 4Zm-8 8v-2.8a3 3 0 0 1 1.6-2.6A11.6 11.6 0 0 1 12 13a11.6 11.6 0 0 1 6.4 1.6 3 3 0 0 1 1.6 2.6V20Z"/>',
  alert: '<path d="M1 21 12 2l11 19Zm10-3h2v-2h-2Zm0-4h2v-5h-2Z"/>',
  spinner: '<path class="spinner" d="M12 2a10 10 0 1 0 10 10h-2.5A7.5 7.5 0 1 1 12 4.5Z"/>',
};

// One entry per state the background worker reports. `primary`/`secondary`
// name an action below; null hides the button.
// Precedence: connecting, app not running / unreachable, signed out of
// YouTube, app connected, then the rest.
function describe(s) {
  if (s.state === "connecting") return {
    tone: "info", icon: "spinner", title: "Connecting…",
    body: ["Reading your YouTube Music sign-in."], primary: null, secondary: null,
  };
  if (s.state === "app_not_running") return {
    tone: "warning", icon: "app", title: "Open Playlist Migrator",
    body: ["The app on this computer isn't running. Open it, then try again."],
    primary: "retry", secondary: null,
  };
  if (s.state === "host_unreachable") return {
    tone: "warning", icon: "app", title: "Can't reach the app",
    body: ["The extension can't talk to Playlist Migrator. Restarting the app usually fixes it."],
    primary: "retry", secondary: null,
  };
  if (s.signedOut || s.failure === "signed_out") return {
    tone: "warning", icon: "person", title: "Sign in to YouTube Music",
    body: ["You're not signed in to YouTube Music in this browser. Sign in there, then connect."],
    primary: "open", secondary: "connect_after_signin",
  };
  if (s.account) return {
    tone: "success", icon: "check", title: "Connected",
    body: ["YouTube Music is linked as ", { strong: s.account }, ". You can close this; the app takes it from here."],
    primary: null, secondary: "reconnect",
  };
  if (s.failure) return {
    tone: "error", icon: "alert", title: "YouTube Music said no",
    body: ["It didn't accept the sign-in from this browser. Make sure you're signed in, then try again."],
    primary: "retry", secondary: "open",
  };
  if (s.state === "connected") return {
    tone: "info", icon: "link", title: "Ready to connect",
    body: ["Link your YouTube Music sign-in to the app."], primary: "connect", secondary: null,
  };
  return {
    tone: "info", icon: "link", title: "Not connected yet",
    body: ["Open Playlist Migrator and click Connect YouTube Music, or connect from here."],
    primary: "connect", secondary: null,
  };
}

const ACTIONS = {
  connect: { label: "Connect YouTube Music", run: connect },
  connect_after_signin: { label: "I've signed in, connect", run: connect },
  retry: { label: "Try again", run: connect },
  reconnect: { label: "Connect again", run: connect },
  open: { label: "Open YouTube Music", run: () => api.tabs.create({ url: YT_MUSIC }) },
};

function setBody(parts) {
  const el = $("body");
  el.replaceChildren();
  for (const p of parts) {
    if (typeof p === "string") el.append(p);
    else { const b = document.createElement("strong"); b.textContent = p.strong; el.append(b); }
  }
}

function setButton(el, key) {
  const action = key && ACTIONS[key];
  el.hidden = !action;
  if (!action) return;
  el.textContent = action.label;
  el.onclick = action.run;
  el.disabled = false;
}

function render(s) {
  const d = describe(s || {});
  $("card").className = "card tone-" + d.tone;
  $("badge").innerHTML = '<svg viewBox="0 0 24 24" fill="currentColor">' + ICONS[d.icon] + "</svg>";
  $("title").textContent = d.title;
  setBody(d.body);
  setButton($("primary"), d.primary);
  setButton($("secondary"), d.secondary);
}

function refresh() { api.runtime.sendMessage({ type: "get_status" }).then(render, () => render({})); }

function connect() {
  $("primary").disabled = true;
  $("secondary").disabled = true;
  render({ state: "connecting" });
  api.runtime.sendMessage({ type: "connect" }).then(
    () => setTimeout(refresh, 1500),
    () => refresh());
}

refresh();
