// Runs extension/background.js against a stubbed browser API and prints a
// JSON list of {name, status} for the popup-state scenarios. No cookie values
// are involved: the stub only answers "exists or not".
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync(process.argv[2], "utf8");

async function scenario(name, { cookies, messages }) {
  let onMsg = null;
  let hostHandler = null;
  const port = {
    postMessage() {}, disconnect() {},
    onMessage: { addListener(f) { hostHandler = f; } },
    onDisconnect: { addListener() {} },
  };
  const chrome = {
    runtime: {
      id: "x", lastError: null,
      getManifest: () => ({ version: "1" }),
      connectNative: () => port,
      onMessage: { addListener(f) { onMsg = f; } },
      onInstalled: { addListener() {} }, onStartup: { addListener() {} },
    },
    alarms: { create() {}, onAlarm: { addListener() {} } },
    cookies: { get: async ({ name }) => (cookies.includes(name) ? { name } : null) },
  };
  const ctx = { chrome, navigator: { userAgent: "Chrome/1" }, setTimeout, clearTimeout,
    setInterval: () => 0, clearInterval() {}, Date, console };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(src, ctx);
  for (const m of messages) hostHandler(m);
  const status = await new Promise((res) => onMsg({ type: "get_status" }, null, res));
  return { name, status };
}

(async () => {
  const hello = { type: "hello_ack", app_connected: true };
  const out = [
    await scenario("app_connected_signed_in", { cookies: ["SAPISID"],
      messages: [hello, { type: "app_status", youtube_connected: true, account_name: "Ann" }] }),
    await scenario("app_connected_signed_out", { cookies: [],
      messages: [hello, { type: "app_status", youtube_connected: true, account_name: "Ann" }] }),
    await scenario("app_not_connected_signed_in", { cookies: ["__Secure-3PAPISID"],
      messages: [hello, { type: "app_status", youtube_connected: false, account_name: "" }] }),
    await scenario("disconnect_push_clears", { cookies: ["SAPISID"],
      messages: [hello, { type: "app_status", youtube_connected: true, account_name: "Ann" },
                 { type: "app_status", youtube_connected: false, account_name: "" }] }),
    await scenario("app_not_running", { cookies: [], messages: [{ type: "app_unavailable" }] }),
  ];
  console.log(JSON.stringify(out));
})();
