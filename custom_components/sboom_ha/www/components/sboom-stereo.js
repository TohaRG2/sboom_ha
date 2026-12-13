/** Read-only native stereo topology; playback safety stays on the server. */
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
    return { hass: { type: Object }, stereo: { type: Object }, devices: { type: Array } };
  }
  constructor() {
    super();
    this.hass = null;
    this.stereo = null;
    this.devices = [];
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
        padding: 12px 16px;
        background: var(--sb-elev);
        border: 1px solid var(--sb-line);
        border-radius: var(--sb-radius);
        color: var(--sb-ink);
        font: var(--sb-control-font);
        line-height: 1.55;
        overflow-wrap: anywhere;
      }
      .details { color: var(--sb-ink-dim); font-weight: 400; }
      .members { display: flex; flex-wrap: wrap; gap: 2px 20px; margin-top: 3px; }
      .members .details { flex: 1 1 150px; }
      .blocked { margin-top: 6px; color: var(--warning-color, #ffcb73); }
    `;
  }
  render() {
    const stereo = this.stereo;
    if (!stereo || !STATUS[stereo.stereo_pair_status]) return nothing;
    const channel = stereo.stereo_pair_channel && channelLabel(stereo.stereo_pair_channel);
    return html`<div class="pair">
      <strong>${STATUS[stereo.stereo_pair_status]}</strong>
      ${stereo.members?.length ? html`
        <div class="members">${stereo.members.map(({ entry_id, channel }) => html`<div class="details">
          ${channelLabel(channel)} · ${this.devices.find(d => d.entry_id === entry_id)?.name || "не подключён"}
        </div>`)}</div>
        ${stereo.shared_volume ? nothing : html`<div class="details">Для настройки громкости выберите отдельную колонку.</div>`}
      ` : html`<div class="details">${channel ? html`${channel} · ` : nothing}${this._partnerName}</div>`}
      ${stereo.replace_track_id ? html`<div class="details">Сменить трек можно прямо в каталоге.</div>` :
        stereo.stereo_playback_blocked ? html`<div class="blocked" role="status">${stereo.stereo_playback_block_reason || "Запуск временно недоступен. Проверьте партнёра стереопары."}</div>` : nothing}
    </div>`;
  }
}
if (!customElements.get("sboom-stereo")) customElements.define("sboom-stereo", SboomStereo);
