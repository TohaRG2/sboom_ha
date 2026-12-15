/**
 * SBoom — общий базовый класс с data-feed логикой.
 *
 * Наследуется И полностраничной панелью (`sboom-panel`), И Lovelace-карточкой
 * (`sboom-card`). Владеет источником состояния: push-подпиской `sboom/subscribe`
 * на координатор с деградацией до 5-сек поллинга, списком колонок
 * (`sboom/devices`) и адресацией по `entry_id` или `pair_id`, а также релеем
 * @seek/@toast от дочерних компонентов.
 *
 * Presentation-слой (раскладка, glow, idle, версия) остаётся в подклассе.
 * Точки расширения (хуки, по умолчанию no-op):
 *   _onStateApplied(state)  — после применения нового состояния (панель: glow);
 *   _onDeviceSelected(id)   — после переключения колонки (панель: сброс glow).
 */
import { LitElement } from "../lit-base.js";
import { targetFields, channelLabel } from "./sboom-target.js";

export class SboomFeedBase extends LitElement {
  static get properties() {
    return {
      hass: { type: Object },
      _state: { type: Object },
      _error: { type: String },
      _devices: { type: Array },
      _entryId: { type: String },
      _pairs: { type: Array },
      _pairId: { type: String },
      _targetReady: { type: Boolean },
    };
  }

  constructor() {
    super();
    this._state = null;
    this._error = "";
    this._devices = [];
    this._entryId = null;
    this._pairs = [];
    this._pairId = null;
    // Старые карточки знают только entry_id и не должны выбрать пару автоматически.
    this._supportsPairs = false;
    this._targetReady = false;
    this._generation = 0;
    this._stateRequest = 0;
    this._unsub = null; // отписка от push-подписки
    this._subscribing = false;
    this._retryTimer = null;
  }

  connectedCallback() {
    super.connectedCallback();
    this._ensureFeed();
  }

  disconnectedCallback() {
    this._closePicker();
    super.disconnectedCallback();
    this._teardownFeed();
  }

  _closePicker() {
    this._picker = false;
    if (this._outsidePicker) window.removeEventListener("click", this._outsidePicker);
  }

  _togglePicker(event) {
    event?.stopPropagation();
    if (this._picker) return this._closePicker();
    this._picker = true;
    this._outsidePicker ??= () => this._closePicker();
    window.addEventListener("click", this._outsidePicker);
  }

  async _onPickerKey(event) {
    const root = event.currentTarget;
    if (event.key === "Escape" && this._picker) {
      event.preventDefault();
      event.stopPropagation();
      this._closePicker();
      root.querySelector(".brand").focus();
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    if (!this._picker && !root.querySelector(".brand.switch")) return;
    event.preventDefault();
    if (!this._picker) {
      this._togglePicker(event);
      await this.updateComplete;
    }
    const items = [...root.querySelectorAll('[role="menuitemradio"]')];
    if (!items.length) return;
    const i = items.indexOf(event.target);
    const last = items.length - 1;
    const up = event.key === "ArrowUp";
    if (event.key === "Home") items[0].focus();
    else if (event.key === "End") items[last].focus();
    else if (i < 0) items[up ? last : 0].focus();
    else items[(i + (up ? -1 : 1) + items.length) % items.length].focus();
  }

  updated(changed) {
    if (changed.has("hass") && this.hass) this._ensureFeed();
  }

  static targetOptions(devices = [], pairs = []) {
    const channels = new Map();
    const options = [];
    for (const pair of pairs) {
      if (!targetFields(null, pair.pair_id) || options.some(d => d.pair_id === pair.pair_id)) continue;
      const labels = (pair.members || []).map(({ entry_id, channel }) => {
        channels.set(entry_id, channelLabel(channel));
        const device = devices.find(d => d.entry_id === entry_id);
        return `${channelLabel(channel)} · ${device?.name || "не подключён"}`;
      });
      const name = pair.name || "Стереопара";
      const title = /стереопара/i.test(name) ? name : `Стереопара · ${name}`;
      options.push({ ...pair, name: title, label: [title, ...labels].join(" · ") });
    }
    for (const device of devices) {
      const suffix = channels.get(device.entry_id) ||
        (devices.some(other => other !== device && other.name === device.name) ? device.entry_id.slice(-6) : "");
      const label = [device.name, suffix].filter(Boolean).join(" · ");
      options.push({ ...device, name: label, label });
    }
    return options;
  }

  static defaultTarget(devices = [], pairs = []) {
    const ids = new Set(pairs[0]?.members?.map(m => m.entry_id));
    if (pairs.length === 1 && devices.length === 2 && ids.size === 2 &&
        devices.every(d => ids.has(d.entry_id)) && targetFields(null, pairs[0].pair_id)) {
      return { pair_id: pairs[0].pair_id };
    }
    return targetFields(devices[0]?.entry_id);
  }

  get _targets() {
    return SboomFeedBase.targetOptions(this._devices, this._pairs);
  }

  get _selectedTarget() {
    return this._targets.find(d => this._pairId ? d.pair_id === this._pairId : d.entry_id === this._entryId);
  }

  targetFields() {
    return this._targetReady ? targetFields(this._entryId, this._pairId) : null;
  }

  async _ensureFeed() {
    if (!this.hass || this.isConnected === false || this._unsub || this._retryTimer || this._subscribing) return;
    const generation = this._generation;
    let subscribing = false;
    this._subscribing = true;
    try {
      const result = await this.hass.callWS({ type: "sboom/devices" });
      if (generation !== this._generation) return;
      this._devices = result?.devices || [];
      this._pairs = this._supportsPairs ? result?.pairs || [] : [];
      if (!this._entryId && !this._pairId) {
        const target = SboomFeedBase.defaultTarget(this._devices, this._pairs);
        this._entryId = target?.entry_id || null;
        this._pairId = target?.pair_id || null;
      }
      if (this._pairId && !Array.isArray(result?.pairs)) {
        throw new Error("Стереопара недоступна. Обновите SBoom и перезагрузите страницу.");
      }
      if (!this._selectedTarget || !targetFields(this._entryId, this._pairId)) {
        throw new Error(this._pairId ? "Стереопара недоступна" : "Колонка недоступна");
      }
      if (this._pairId && !["controls", "browse", "history"].every(
        name => customElements.get("sboom-" + name)?.properties?.pairId
      )) throw new Error("Стереопара недоступна. Обновите страницу для загрузки компонентов SBoom.");
      subscribing = true;
      this._targetReady = true;
      const unsubscribe = await this.hass.connection.subscribeMessage(
        msg => {
          if (generation === this._generation) this._applyState(msg);
        },
        { type: "sboom/subscribe", ...this.targetFields() }
      );
      if (generation === this._generation) this._unsub = unsubscribe;
      else unsubscribe();
    } catch (error) {
      if (generation !== this._generation) return;
      // При недоступной подписке перечитываем и состояние, и состав каждые 5 с.
      if (subscribing) await this._fetchState();
      else {
        this._targetReady = false;
        this._state = null;
        this._error = error.message || String(error);
      }
      if (generation === this._generation) this._retryFeed(5000);
    } finally {
      if (generation === this._generation) this._subscribing = false;
    }
  }

  _retryFeed(delay) {
    this._retryTimer = setTimeout(() => {
      this._retryTimer = null;
      this._ensureFeed();
    }, delay);
  }

  _teardownFeed() {
    this._generation++;
    this._stateRequest++;
    this._subscribing = false;
    this._targetReady = false;
    this._state = null;
    this._error = "";
    this._unsub?.();
    this._unsub = null;
    clearTimeout(this._retryTimer);
    this._retryTimer = null;
  }

  _applyState(state) {
    if (state?.terminated || state?.topology_changed) {
      this._teardownFeed();
      this._onDeviceSelected();
      if (state.topology_changed) this._ensureFeed();
      else this._retryFeed(2000);
      return;
    }
    if (!state || (state.pair_id || null) !== this._pairId) return;
    this._stateRequest++;
    if (this._pairId) {
      const pair = this._selectedTarget;
      const stereo = state.stereo || {};
      const blocked = stereo.stereo_playback_blocked ?? !pair.can_start;
      // Снимок подписки свежее списка устройств. До его получения старт закрыт.
      this._state = { ...state, stereo: {
        ...stereo,
        members: stereo.members || pair.members,
        stereo_playback_blocked: blocked,
        stereo_playback_block_reason: blocked ? stereo.stereo_playback_block_reason || pair.block_reason : null,
      } };
    } else {
      this._state = state;
    }
    this._error = "";
    this._onStateApplied(this._state);
  }

  // хук presentation-слоя (панель: ambient glow из обложки)
  _onStateApplied(_state) {}

  async _fetchState() {
    const target = this.targetFields();
    if (!this.hass || !target) return;
    const request = ++this._stateRequest;
    try {
      const state = await this.hass.callWS({ type: "sboom/state", ...target });
      if (request === this._stateRequest) this._applyState(state);
    } catch (error) {
      if (request !== this._stateRequest) return;
      this._teardownFeed();
      this._error = error.message || String(error);
      this._retryFeed(5000);
    }
  }

  _selectDevice(entryId = null, pairId = null) {
    if (entryId === this._entryId && pairId === this._pairId) return;
    this._teardownFeed();
    this._entryId = entryId;
    this._pairId = pairId;
    this._onDeviceSelected(entryId);
    this._ensureFeed();
  }

  _onDeviceSelected(_entryId) {}

  // доминирующий цвет обложки (Pillow на бэкенде, кеш по URL). Возвращает
  // hex-строку или null; запись в CSS-var — забота подкласса.
  async fetchCoverColor(url) {
    if (!url || !this.hass) return null;
    try {
      const resp = await this.hass.callWS({ type: "sboom/cover_color", url });
      return resp?.color || null;
    } catch {
      return null;
    }
  }

  // ── релей событий дочерних компонентов ─────────────────────────────────
  _onToast(e) {
    const toast = this.shadowRoot?.querySelector("sboom-toast");
    if (toast) toast.show(e.detail.message, e.detail.type);
  }

  async _onSeek(e) {
    const target = this.targetFields();
    if (!this.hass || !target || this.isConnected === false) return;
    const trackId = this._state?.stereo?.control_track_id;
    if (target.pair_id && (!trackId || trackId !== String(this._state?.track?.track_id))) return;
    try {
      await this.hass.callWS({
        type: "sboom/command",
        action: "seek",
        ...(target.pair_id ? { track_id: trackId } : {}),
        value: Math.round(e.detail.value),
        ...target,
      });
    } catch (err) {
      this._onToast({
        detail: {
          message: `Ошибка перемотки: ${err.message || err}`,
          type: "error",
        },
      });
    }
  }
}
