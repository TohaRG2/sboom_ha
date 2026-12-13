import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const id = "504644658c6af35ed0548beb";
const devices = [{ entry_id: "L", name: "Окно" }, { entry_id: "R", name: "Стол" }];
const members = [{ entry_id: "L", channel: "left" }, { entry_id: "R", channel: "right" }];
const pair = { pair_id: id, name: "Зал", members, can_start: false, block_reason: "Нет свежего состояния" };
const stereo = { members, stereo_pair_status: "confirmed", stereo_playback_blocked: false };
const state = { pair_id: id, stereo, connected: true, track: { title: "На правой", playing: true } };
const tick = () => new Promise(setImmediate);

function load() {
  const registry = new Map(), timers = new Set(), calls = [], subscriptions = [];
  class Element extends EventTarget {
    connectedCallback() {}
    disconnectedCallback() {}
    requestUpdate() {}
  }
  const template = (strings, ...values) => ({ strings, values });
  const context = vm.createContext({
    LitElement: Element, html: template, css: template, svg: template, nothing: null, CustomEvent, choiceStyles: "", disclosureStyles: "",
    customElements: { define: (k, v) => registry.set(k, v), get: (k) => registry.get(k) },
    setTimeout: fn => timers.add(fn) && fn, clearTimeout: fn => timers.delete(fn),
    setInterval: fn => timers.add(fn) && fn, clearInterval: fn => timers.delete(fn),
    window: { matchMedia: () => ({ matches: true }) }, tokens: [],
  });
  for (const name of ["components/sboom-target", "components/sboom-feed-base", "components/sboom-controls",
      "components/sboom-browse", "components/sboom-history", "components/sboom-stereo", "sboom-panel"]) {
    const source = readFileSync(new URL("../../custom_components/sboom_ha/www/" + name + ".js", import.meta.url), "utf8")
      .replace(/^import .*;\s*$/gm, "").replace(/^export /gm, "")
      .replace(/^const _historyVersion = .*;\s*$/gm, "").replace(/^await import\(.*;\s*$/gm, "")
      .replace(/const _v = new URL[^]*?^\]\);/m, 'const _v = "";');
    vm.runInContext(source, context);
  }
  const api = {
    devices: { devices, pairs: [pair] }, calls, subscriptions, timers,
    hass: {
      user: { id: "alice" },
      callWS: async msg => {
        calls.push({ ...msg });
        if (msg.type === "sboom/devices") return api.devices;
        if (msg.type === "sboom/state") return state;
        return { success: true };
      },
      connection: {
        subscribeMessage: async (cb, msg) => {
          const sub = { cb, msg: { ...msg }, active: true };
          subscriptions.push(sub);
          return () => { sub.active = false; };
        },
      },
    },
    view: name => Object.assign(new (registry.get("sboom-" + name))(), { hass: api.hass }),
    retry: async () => {
      for (const timer of [...timers]) { timers.delete(timer); timer(); }
      await tick();
    },
  };
  return api;
}

function flatten(value) {
  if (value == null || typeof value === "function") return "";
  if (Array.isArray(value)) return value.map(flatten).join("");
  if (value.strings) return value.strings.map((part, i) => part + flatten(value.values[i])).join("");
  return String(value);
}

test("Panel keeps the missing pair selected and never starts on a surviving speaker", async () => {
  const api = load();
  const panel = api.view("panel");
  await panel._ensureFeed();
  const sub = api.subscriptions[0];
  assert.deepEqual(sub.msg, { type: "sboom/subscribe", pair_id: id });
  sub.cb(state);
  panel._idle = true;
  panel._picker = true;
  assert.equal(panel._state.track.title, "На правой");
  assert.doesNotMatch(flatten(panel.render()), /sboom-bluetooth/);
  assert.match(flatten(panel.render()), new RegExp(`<sboom-equalizer[^>]*\\.pairId=${id}`));
  assert.match(flatten(panel.render()), /Окно.*Стол/s);
  api.calls.length = 0;
  await panel._onSeek({ detail: { value: 7 } });
  assert.equal(api.calls.length, 0);
  api.devices = { devices: devices.slice(0, 1), pairs: [] };
  sub.cb({ topology_changed: true });
  await tick();
  sub.cb(state);
  assert.equal(sub.active, false);
  assert.equal(panel._state, null);
  assert.doesNotMatch(flatten(panel.render()), /sboom-bluetooth|sboom-equalizer/);
  assert.equal(panel.targetFields(), null);
  assert.match(flatten(panel.render()), /Стереопара недоступна/);
  assert.doesNotMatch(flatten(panel.render()), /sboom-controls|sboom-browse/);
  api.calls.length = 0;
  await panel._onSeek({ detail: { value: 99 } });
  assert.equal(api.calls.length, 0);
  api.devices = { devices, pairs: [{ ...pair, pair_id: "123456789012345678901234" }] };
  await api.retry();
  assert.equal(api.subscriptions.length, 1);
  api.devices = { devices, pairs: [pair] };
  await api.retry();
  assert.deepEqual(api.subscriptions.at(1).msg, sub.msg);
  api.subscriptions.at(1).cb({ ...state, track: null, stereo: { members, stereo_pair_status: "confirmed" } });
  assert.equal(panel._state.stereo.stereo_playback_block_reason, pair.block_reason);
  const summary = Object.assign(api.view("stereo"), { stereo: panel._state.stereo, devices });
  assert.match(flatten(summary.render()), /Левый канал.*Окно.*Правый канал.*Стол.*Нет свежего состояния/s);
  panel.disconnectedCallback();
  assert.equal(api.subscriptions.at(-1).active, false);
  assert.equal(api.timers.size, 0);
});

test("Switching target drops pending subscriptions, device and state responses", async () => {
  const api = load();
  const panel = api.view("panel");
  let release, old, disposed = false;
  const subscribe = api.hass.connection.subscribeMessage;
  api.hass.connection.subscribeMessage = cb => new Promise(resolve => {
    old = cb;
    release = () => resolve(() => { disposed = true; });
  });
  const pending = panel._ensureFeed();
  await tick();
  api.hass.connection.subscribeMessage = subscribe;
  panel._selectDevice("R");
  await tick();
  release();
  await pending;
  old(state);
  assert.equal(disposed, true);
  assert.equal(panel._state, null);
  assert.deepEqual(api.subscriptions[0].msg, { type: "sboom/subscribe", entry_id: "R" });
  await panel._onSeek({ detail: { value: 7 } });
  assert.deepEqual(api.calls.at(-1), { type: "sboom/command", action: "seek", value: 7, entry_id: "R" });
  const call = api.hass.callWS;
  api.hass.callWS = () => new Promise(resolve => { release = resolve; });
  const late = panel._fetchState();
  api.hass.callWS = call;
  panel._selectDevice(null, id);
  await tick();
  api.subscriptions.at(-1).cb(state);
  release({ track: { title: "Устаревший" } });
  await late;
  assert.equal(panel._state.track.title, "На правой");
  panel.disconnectedCallback();
  api.hass.callWS = () => new Promise(resolve => { release = resolve; });
  const loading = panel._ensureFeed();
  panel.disconnectedCallback();
  release({ devices: [], pairs: [] });
  await loading;
  assert.equal(api.subscriptions.length, 2);
  assert.equal(api.timers.size, 0);
});

test("Pair requests carry one selector and respect blocked starts, with pause still available", async () => {
  const api = load();
  const controls = Object.assign(api.view("controls"), { pairId: id, state });
  const browse = Object.assign(api.view("browse"), { pairId: id, stereo });
  const history = Object.assign(api.view("history"), { pairId: id });
  await controls._togglePlay();
  await controls._command("volume", 10);
  await browse._fetchQueue();
  await browse._play("abc", "track", true);
  await history._load();
  history._confirmClear = true;
  await history._clear();
  assert.deepEqual(api.calls.map(m => m.action || m.type), ["pause", "sboom/queue", "sboom/play", "sboom/history"]);
  assert.doesNotMatch(flatten(controls.render()), /Громкость|Следующий трек|Найти пульт/);
  for (const call of api.calls) {
    assert.equal(call.pair_id, id);
    assert.equal("entry_id" in call, false);
  }
  api.calls.length = 0;
  browse.stereo = { ...stereo, stereo_playback_blocked: true, stereo_playback_block_reason: "Партнёр играет" };
  controls.state = { ...state, stereo: browse.stereo, track: null };
  await controls._togglePlay();
  await browse._playTrack({ id: "123" });
  browse._onHistoryPlay({ detail: { id: "42", kind: "track" } });
  assert.equal(browse._pendingId, null);
  assert.equal(api.calls.length, 0);
  controls.pairId = null;
  browse.pairId = null;
  browse.stereo = null;
  await controls._command("pause");
  await browse._play("abc", "track");
  await browse._fetchQueue();
  assert.equal(api.calls.length, 0);
});

test("Late queue, album and play replies cannot replace the new target's content", async () => {
  const api = load();
  const browse = Object.assign(api.view("browse"), { pairId: id, stereo });
  const replies = [];
  browse.hass.callWS = () => new Promise(resolve => replies.push(resolve));
  const pending = [browse._fetchQueue(), browse._drillAlbum({ id: "1" }), browse._playTrack({ id: "2" })];
  browse.pairId = null;
  browse.entryId = "R";
  browse.hass.callWS = async () => ({ queue: [{ id: "new" }] });
  browse.updated(new Map([["pairId", id], ["entryId", null]]));
  for (const resolve of replies) resolve({ queue: [{ id: "old" }], success: true });
  await Promise.all(pending);
  assert.equal(browse._queue[0].id, "new");
  assert.equal(browse._active.kind, "queue");
  assert.equal(browse._pendingId, null);
  assert.equal(browse._historyRevision, 0);
  let error;
  browse.addEventListener("toast", e => { error = e.detail.message; });
  browse.hass.callWS = async () => { throw new Error("Колонка отклонила запуск"); };
  await browse._playTrack({ id: "3" });
  assert.equal(browse._pendingId, null);
  assert.match(error, /Колонка отклонила запуск/);
});

test("Polling refreshes membership before state and preserves a missing explicit target", async () => {
  const api = load();
  const panel = api.view("panel");
  api.hass.connection.subscribeMessage = async () => { throw new Error("push disabled"); };
  await panel._ensureFeed();
  assert.equal(panel._state.track.title, state.track.title);
  assert.deepEqual(api.calls.at(-1), { type: "sboom/state", pair_id: id });
  api.devices = { devices, pairs: [] };
  api.calls.length = 0;
  await api.retry();
  assert.equal(panel._state, null);
  assert.equal(panel.targetFields(), null);
  assert.deepEqual(api.calls, [{ type: "sboom/devices" }]);
  assert.match(panel._error, /Стереопара недоступна/);
  panel.disconnectedCallback();
  assert.equal(api.timers.size, 0);
});

test("Automatic selection is deterministic for extra speakers with duplicate names", async () => {
  const api = load();
  const panel = api.view("panel");
  api.devices = { devices: [...devices, { entry_id: "extra1", name: "Дом" }, { entry_id: "extra2", name: "Дом" }], pairs: [pair] };
  await panel._ensureFeed();
  assert.deepEqual({ ...panel.targetFields() }, { entry_id: "L" });
  assert.equal(panel._targets.length, 5);
  assert.equal(new Set(panel._targets.map(d => d.label)).size, 5);
  panel.disconnectedCallback();
});

test("Panel ignores placeholder version and auto-hides pair controls", async () => {
  const api = load();
  const panel = api.view("panel");
  panel.panel = { config: { version: "0" } };
  assert.equal(panel._version, "");
  await panel._ensureFeed();
  api.subscriptions[0].cb({ ...state, version: "0.42.0-beta.9" });
  panel._idle = true;
  assert.equal(panel._version, "0.42.0-beta.9");
  assert.match(flatten(panel.render()), /player idle/);
  panel._wake();
  assert.doesNotMatch(flatten(panel.render()), /player idle/);
  panel.disconnectedCallback();
});

test("Pair uses current song for feedback and cycles all repeat modes", async () => {
  const api = load();
  const controls = Object.assign(api.view("controls"), { pairId: id, state: {
    track: { track_id: "77" }, state: { volume_percent: 28 },
    stereo: { ...stereo, shared_volume: true, control_track_id: "77" },
  } });
  for (const repeat of ["off", "playlist", "track"]) {
    controls.state.track.repeat = repeat;
    controls._cycleRepeat();
  }
  assert.deepEqual(api.calls.map(m => m.value), ["all", "one", "none"]);
  controls._toggleShuffle();
  controls._toggleLike();
  controls.state.track.liked = true;
  controls._toggleLike();
  assert.deepEqual(api.calls.slice(-3).map(m => m.action), ["shuffle", "like", "remove_like"]);
  assert.ok(api.calls.every(m => m.pair_id === id && !m.entry_id && m.track_id === "77"));
  controls.state.track.track_id = "88";
  await controls._dislike();
  assert.equal(api.calls.length, 6);
});

test("A detached catalogue cannot issue a delayed command through its old target", async () => {
  const api = load();
  const browse = Object.assign(api.view("browse"), { pairId: id, stereo, isConnected: false });
  await browse._playTrack({ id: "42" });
  assert.equal(api.calls.length, 0);
  assert.equal(browse._pendingId, null);
});

test("A blocked pair recovered by push does not keep its obsolete block reason", async () => {
  const api = load();
  const panel = api.view("panel");
  await panel._ensureFeed();
  api.subscriptions[0].cb(state);
  assert.equal(panel._state.stereo.stereo_playback_blocked, false);
  assert.equal(panel._state.stereo.stereo_playback_block_reason, null);
  panel.disconnectedCallback();
});

test("Idle pair explains missing media source inline and clears it on new playback", async () => {
  const api = load();
  const browse = Object.assign(api.view("browse"), { pairId: id, stereo });
  const toasts = [];
  browse.addEventListener("toast", e => toasts.push(e.detail.message));
  browse.hass.callWS = async () => { throw { code: "stereo_source_unknown", message: "Нет актуального трека пары." }; };
  await browse._fetchQueue();
  assert.match(flatten(browse._renderQueue()), /Нет актуального трека пары/);
  assert.equal(toasts.length, 0);
  browse.hass.callWS = async () => ({ queue: [] });
  await browse._fetchQueue();
  assert.doesNotMatch(flatten(browse._renderQueue()), /Нет актуального трека пары/);
});

test("A change of metadata source invalidates the queue and played history for the same track", async () => {
  const api = load();
  const browse = Object.assign(api.view("browse"), {
    pairId: id, currentTrackId: "1", stereo: { ...stereo, source_entry_id: "R" },
  });
  browse._queue = [{ id: "L" }];
  browse.hass.callWS = async () => ({ queue: [{ id: "R" }] });
  browse.updated(new Map([["stereo", { ...stereo, source_entry_id: "L" }]]));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(browse._queue[0].id, "R");
  assert.equal(browse._historyRevision, 1);
  const history = Object.assign(api.view("history"), { pairId: id, _scope: "played", _items: [{ id: "L" }] });
  history.hass.callWS = async () => { throw { code: "stereo_source_unknown", message: "Нет трека" }; };
  await history._load();
  assert.equal(history._items.length, 0);
});

test("Pair plays a selection in one click and ignores stale replacement IDs", async () => {
  const api = load();
  const active = { ...stereo, shared_volume: true, stereo_playback_blocked: true, replace_track_id: "77" };
  const browse = Object.assign(api.view("browse"), { pairId: id, stereo: active, currentTrackId: "77" });
  await browse._playTrack({ title: "Новый трек", id: "88" });
  await browse._playTrack({ title: "Новый трек", id: "88" });
  assert.equal(api.calls.length, 1);
  assert.equal(api.calls[0].type, "sboom/play");
  assert.equal(api.calls[0].pair_id, id);
  assert.equal(api.calls[0].replace_track_id, "77");
  assert.equal(api.calls[0].content_id, "88");
  assert.equal("entry_id" in api.calls[0], false);
  browse._onHistoryPlay({ detail: { title: "Другой", id: "99", kind: "track" } });
  assert.equal(api.calls[1].replace_track_id, "77");
  browse.stereo = { ...active, replace_track_id: "100" };
  await browse._playTrack({ id: "101" });
  assert.equal(api.calls.length, 2);
});

test("Pair keeps the album when choosing a specific track in its track list", async () => {
  const api = load();
  const browse = Object.assign(api.view("browse"), {
    pairId: id, currentTrackId: "77", stereo: { ...stereo, replace_track_id: "77" },
  });
  Object.defineProperty(browse, "_active", { value: { kind: "album", data: { id: "19" } } });
  await browse._playTrack({ id: "42", title: "Test" });
  assert.equal(api.calls[0].release_id, "19");
  assert.equal(api.calls[0].content_id, "42");
  assert.equal(api.calls[0].replace_track_id, "77");
  browse._active.data = { id: "20", tracks: [{ id: "43" }] };
  await browse._playTrack({ id: "43", title: "Single" });
  assert.equal(api.calls[1].content_id, "43");
  assert.ok(!("release_id" in api.calls[1]));
});

test("Paused skip pins the shared track and ignores stale controls", async () => {
  const api = load();
  const controls = Object.assign(api.view("controls"), { pairId: id, state: {
    ...state, track: { track_id: "77", playing: false },
    stereo: { ...stereo, shared_volume: true, control_track_id: "77", can_skip_paused: true, replace_track_id: null },
  } });
  await controls._command("next");
  controls.state.track.track_id = "88";
  await controls._command("prev");
  assert.deepEqual(api.calls, [
    { type: "sboom/command", action: "next", track_id: "77", pair_id: id },
  ]);
});

test("Pair shows one shared volume and sends skip only while synchronized", async () => {
  const api = load();
  const controls = Object.assign(api.view("controls"), { pairId: id, state: {
    ...state, state: { volume_percent: 28 }, stereo: { ...stereo, shared_volume: true, replace_track_id: "77" },
  } });
  const html = flatten(controls.render());
  assert.equal(html.match(/type="range"/g)?.length, 1);
  assert.match(html, /Громкость стереопары/);
  assert.match(html, /Предыдущий трек/);
  assert.match(html, /Следующий трек/);
  await controls._command("volume", 25);
  await controls._command("volume", 102);
  await controls._command("prev");
  await controls._command("next");
  controls.state.stereo.replace_track_id = null;
  await controls._command("next");
  assert.deepEqual(api.calls, [
    { type: "sboom/command", action: "volume", value: 25, pair_id: id },
    { type: "sboom/command", action: "prev", pair_id: id },
    { type: "sboom/command", action: "next", pair_id: id },
  ]);
});
