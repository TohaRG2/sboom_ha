import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

function component(file, tag) {
  const registry = new Map();
  class Element extends EventTarget { requestUpdate() {} }
  const code = readFileSync(new URL(`../../custom_components/sboom_ha/www/components/${file}`, import.meta.url), "utf8").replace(/^import .*;\s*$/gm, "");
  const template = (strings, ...values) => ({ strings, values });
  const targets = readFileSync(new URL("../../custom_components/sboom_ha/www/components/sboom-target.js", import.meta.url), "utf8").replace(/^export /gm, "");
  vm.runInNewContext(targets + "\n" + code, { LitElement: Element, html: template, svg: template, css: template, nothing: null, CustomEvent, customElements: { define: (name, klass) => registry.set(name, klass), get: (name) => registry.get(name) } });
  return new (registry.get(tag))();
}
function flatten(value) {
  if (value == null) return "";
  if (Array.isArray(value)) return value.map(flatten).join("");
  if (value.strings) return value.strings.map((part, i) => part + flatten(value.values[i])).join("");
  return typeof value === "function" ? "" : String(value);
}
const stereo = { stereo_pair_status: "confirmed", stereo_pair_channel: "left", stereo_partner_entry_id: "b", stereo_partner_entity_id: "media_player.right", stereo_playback_blocked: true, stereo_playback_block_reason: "Партнёр воспроизводит. Сначала поставьте его на паузу." };

test("Stereo summary shows channel, renamed partner and blocked-start explanation", () => {
  const view = component("sboom-stereo.js", "sboom-stereo");
  view.stereo = stereo;
  view.devices = [{ entry_id: "b", name: "Старое имя" }];
  view.hass = { states: { "media_player.right": { attributes: { friendly_name: "Новая колонка" } } } };
  const rendered = flatten(view.render());
  assert.match(rendered, /Стереопара/);
  assert.match(rendered, /Левый/);
  assert.match(rendered, /Новая колонка/);
  assert.match(rendered, /Сначала поставьте его на паузу/);
  assert.match(rendered, /role="status"/);
});

test("Unpaired speaker does not display stale pair details", () => {
  const view = component("sboom-stereo.js", "sboom-stereo");
  view.stereo = { stereo_pair_status: "unpaired" };
  assert.equal(flatten(view.render()), "");
});

test("Blocked start leaves pause and volume commands operational", async () => {
  const view = component("sboom-controls.js", "sboom-controls");
  const calls = [];
  view.entryId = "a";
  view.hass = { callWS: async (message) => { calls.push(message); } };
  view.state = { connected: true, stereo, track: { playing: false } };
  await view._togglePlay();
  assert.equal(calls.length, 0);
  const template = view.render();
  const disabledIndex = template.strings.findIndex((part) => part.endsWith("?disabled="));
  assert.ok(disabledIndex >= 0);
  assert.equal(template.values[disabledIndex], true);
  view.state = { ...view.state, track: { playing: true } };
  await view._togglePlay();
  view._onVolume({ target: { value: "35" } });
  await new Promise(setImmediate);
  assert.equal(calls[0].action, "pause");
  assert.equal(calls[1].action, "volume");
  assert.equal(calls[1].value, 35);
  const playingTemplate = view.render();
  assert.equal(playingTemplate.values[disabledIndex], false);
});
