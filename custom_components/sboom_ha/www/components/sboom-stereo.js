/** Stereo membership and per-device settings. Playback stays addressed to the pair. */
import "./sboom-bluetooth.js";
import { LitElement, css, html, nothing } from "../lit-base.js";
import { channelLabel } from "./sboom-target.js";

const STATUS = {
  confirmed: "Стереопара",
  incomplete: "Стереопара: неполные данные",
  unresolved: "Стереопара: партнёр не найден",
  conflict: "Стереопара: проверьте настройки",
};

class SboomStereo extends LitElement {
  static get properties() {
    return {
      hass: { type: Object }, stereo: { type: Object }, devices: { type: Array },
      connected: { type: Boolean }, showEqualizer: { type: Boolean }, _expanded: { state: true },
    };
  }
  constructor() {
    super();
    this.hass = null;
    this.stereo = null;
    this.devices = [];
    this.showEqualizer = true;
    this._expanded = null;
  }
  get _partnerName() {
    const stereo = this.stereo || {};
    return this.hass?.states?.[stereo.stereo_partner_entity_id]?.attributes?.friendly_name
      || this.devices.find((device) => device.entry_id === stereo.stereo_partner_entry_id)?.name
      || stereo.stereo_partner_entity_id || stereo.stereo_pair_device || "Партнёр неизвестен";
  }
  static get styles() {
    return css`
      :host { display: block; }
      .pair {
        margin-top: 10px;
        padding: 4px 0;
        color: var(--sb-ink);
        font: var(--sb-control-font);
        line-height: 1.5;
        overflow-wrap: anywhere;
      }
      .details { color: var(--sb-ink-dim); font-weight: 400; }
      .members { display: flex; gap: 8px; }
      button {
        display: flex;
        align-items: center;
        gap: 6px;
        min-width: 0;
        flex: 1;
        min-height: var(--sb-head-height);
        cursor: pointer;
        color: inherit;
        background: transparent;
        border: 0;
        border-radius: var(--sb-radius-sm);
        padding: 4px 8px;
        text-align: left;
        font: inherit;
      }
      button span { min-width: 0; }
      button .details { display: block; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
      button:focus-visible { outline: 2px solid var(--sb-accent); outline-offset: -2px; }
      button:enabled:hover, button[aria-expanded="true"] { background: var(--sb-elev-2); }
      button:disabled { cursor: default; opacity: .6; }
      svg { margin-left: auto; width: 18px; height: 18px; flex: none; color: var(--sb-ink-dim); }
      button[aria-expanded="true"] svg { transform: rotate(180deg); }
      .settings { margin: 4px 0; padding: 4px; border-top: 1px solid var(--sb-line); }
      .blocked { margin-top: 6px; color: var(--sb-ink-dim); }
    `;
  }
  _renderMembers(members) {
    const devices = members.map(({ entry_id, channel }) => ({
      entry_id, channel, device: this.devices.find(d => d.entry_id === entry_id),
    }));
    const selected = devices.find(d => d.entry_id === this._expanded)?.device;
    return html`
      <div class="members" role="group" aria-label="Колонки стереопары">
        ${devices.map(({ entry_id, channel, device }) => html`
          <button ?disabled=${!device} aria-expanded=${String(this._expanded === entry_id)}
            title=${device?.name || "Колонка недоступна"}
            @click=${() => { this._expanded = this._expanded === entry_id ? null : entry_id; }}>
            <span>${channelLabel(channel)}<span class="details">${device?.name || "Не подключена"}</span></span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
              stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
          </button>`)}
      </div>
      ${selected ? html`<div class="settings">
        ${this.showEqualizer && selected.serial ? html`<sboom-equalizer
          .hass=${this.hass} .serial=${selected.serial}></sboom-equalizer>` : nothing}
        <sboom-bluetooth .hass=${this.hass} .entryId=${selected.entry_id}
          .connected=${!!this.connected}></sboom-bluetooth>
      </div>` : nothing}
    `;
  }
  render() {
    const stereo = this.stereo;
    if (!stereo || !STATUS[stereo.stereo_pair_status]) return nothing;
    const channel = stereo.stereo_pair_channel && channelLabel(stereo.stereo_pair_channel);
    return html`<div class="pair">
      ${stereo.members?.length ? this._renderMembers(stereo.members) : html`
        <strong>${STATUS[stereo.stereo_pair_status]}</strong>
        <div class="details">${channel ? html`${channel} · ` : nothing}${this._partnerName}</div>`}
      ${!stereo.replace_track_id && stereo.stereo_playback_blocked
        ? html`<div class="blocked" role="status">${stereo.stereo_playback_block_reason || "Запуск временно недоступен. Проверьте партнёра стереопары."}</div>`
        : nothing}
    </div>`;
  }
}
if (!customElements.get("sboom-stereo")) customElements.define("sboom-stereo", SboomStereo);
