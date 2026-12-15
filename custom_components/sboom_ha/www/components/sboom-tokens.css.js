/**
 * SBoom — общий блок дизайн-токенов `--sb-*`.
 *
 * Единственный источник палитры для панели И Lovelace-карточки. Токены
 * привязаны к нативным переменным темы Home Assistant (адаптируются к
 * светлой/тёмной/кастомной теме) с жёсткими фолбэками. Компоненты
 * ТОЛЬКО потребляют `--sb-*`, никогда не переопределяют (см. DESIGN_SPEC.md).
 *
 * Токены не пересекают границу shadow-host, поэтому каждый host (панель,
 * карточка) обязан задекларировать этот блок на своём `:host`:
 *     static get styles() { return [tokens, css`… свои стили …`]; }
 */
import { css } from "../lit-base.js";

export const tokens = css`
  :host {
    --sb-stage: var(--primary-background-color, #111418);
    --sb-elev: var(--card-background-color, var(--ha-card-background, #1c1f26));
    --sb-elev-2: var(
      --secondary-background-color,
      var(--state-icon-hover-color, #2a2f3a)
    );
    --sb-line: var(--divider-color, rgba(127, 127, 127, 0.2));
    --sb-ink: var(--primary-text-color, #e8eaed);
    --sb-ink-dim: var(--secondary-text-color, rgba(232, 234, 237, 0.65));
    --sb-ink-faint: var(--disabled-text-color, var(--secondary-text-color, rgba(232, 234, 237, 0.42)));
    --sb-accent: var(--primary-color, #03a9f4);
    --sb-glow: var(--primary-color, #03a9f4);
    --sb-glow-soft: color-mix(in srgb, var(--sb-glow) 20%, transparent);
    --sb-like: var(--primary-color, #ff5c8a);
    --sb-radius: var(--ha-card-border-radius, 12px);
    --sb-radius-sm: 8px;
    --sb-button-height: 36px;
    --sb-head-height: 44px;
    --sb-frost: rgba(12, 15, 21, .62);
    --sb-frost-edge: inset 0 0 0 1px rgba(255,255,255,.14);
    --sb-control-font: 500 13px/1.35 system-ui, "Segoe UI", Roboto, sans-serif;
    --sb-gap: 16px;
    --sb-disp: "SF Pro Display", "Inter", system-ui, sans-serif;
    --sb-mono: ui-monospace, "SF Mono", "Roboto Mono", monospace;
  }
`;

// Одинаковые переключатели разделов, фильтры истории и пресеты эквалайзера.
export const choiceStyles = css`
  button[aria-pressed], .action {
    box-sizing: border-box;
    min-height: var(--sb-button-height);
    padding: 7px 12px;
    font: var(--sb-control-font);
    color: var(--sb-ink-dim);
    background: transparent;
    border: 1px solid var(--sb-line);
    border-radius: var(--sb-radius-sm);
    cursor: pointer;
    transition: color .15s, background-color .15s, border-color .15s;
  }
  :is(button[aria-pressed], .action):enabled:hover {
    color: var(--sb-ink);
    background: var(--sb-elev-2);
  }
  button[aria-pressed="true"], button[aria-pressed="true"]:enabled:hover {
    color: var(--sb-ink);
    background: color-mix(in srgb, var(--sb-accent) 12%, var(--sb-elev));
    border-color: color-mix(in srgb, var(--sb-accent) 66%, var(--sb-line));
  }
  :is(button, select):focus-visible {
    outline: 2px solid var(--sb-accent);
    outline-offset: 2px;
  }
  button:disabled { opacity: .48; cursor: default; }
  @media (prefers-reduced-motion: reduce) {
    button[aria-pressed], .action { transition: none; }
  }
`;

export const disclosureStyles = css`
  .disclosure {
    box-sizing: border-box;
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    min-height: var(--sb-head-height);
    padding: 10px 6px;
    background: transparent;
    border: none;
    border-radius: var(--sb-radius-sm);
    color: var(--sb-ink-dim);
    font: var(--sb-control-font);
    font-weight: 600;
    letter-spacing: .4px;
    text-transform: uppercase;
    cursor: pointer;
    user-select: none;
    list-style: none;
  }
  .disclosure::-webkit-details-marker { display: none; }
  .disclosure::marker { content: ""; }
  .disclosure:hover { color: var(--sb-ink); background: var(--sb-elev-2); }
  .disclosure:focus-visible { outline: 2px solid var(--sb-accent); outline-offset: -2px; }
  .disclosure svg {
    width: 18px;
    height: 18px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.8;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .disclosure .chevron { margin-left: auto; transition: transform .18s ease; }
  details[open] .chevron, .disclosure[aria-expanded="true"] .chevron { transform: rotate(180deg); }
  @media (prefers-reduced-motion: reduce) {
    .disclosure .chevron { transition: none; }
  }
`;
