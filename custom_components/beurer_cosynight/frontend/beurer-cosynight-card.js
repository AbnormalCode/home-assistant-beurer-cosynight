const BEURER_ROW_ORDER = ["body", "feet"];
const BEURER_TIMER_PRESET_MINUTES = [15, 30, 45, 60, 90, 120, 180, 240, 300, 360, 480, 600, 720];

/** Normalise a configured `side` value to "left", "right" or "" (auto). */
function beurerExplicitSide(value) {
  const text = String(value === undefined || value === null ? "" : value).toLowerCase();
  if (text.includes("left")) {
    return "left";
  }
  if (text.includes("right")) {
    return "right";
  }
  return "";
}

class BeurerCosyNightCard extends HTMLElement {
  _lastSig = null;
  _pendingOptions = new WeakMap();
  _pillowInfo = [];
  _ticker = null;

  connectedCallback() {
    this._startTicker();
  }

  disconnectedCallback() {
    if (this._ticker) {
      clearInterval(this._ticker);
      this._ticker = null;
    }
  }

  _startTicker() {
    if (!this._ticker) {
      this._ticker = setInterval(() => this._tick(), 1000);
    }
  }

  /** Update the pillow countdowns once a second between state updates. */
  _tick() {
    if (!this._root) {
      return;
    }
    this._root.querySelectorAll(".pillow-time").forEach((el, index) => {
      const info = this._pillowInfo[index];
      if (!info) {
        return;
      }
      let text = info.idleText;
      let running = false;
      if (info.end !== null) {
        const seconds = Math.max(0, Math.round((info.end - Date.now()) / 1000));
        if (seconds > 0) {
          text = this._formatCountdown(seconds);
          running = true;
        }
      }
      if (el.textContent !== text) {
        el.textContent = text;
      }
      el.classList.toggle("pillow-time--running", running);
    });
  }

  _formatCountdown(totalSeconds) {
    const hours = Math.floor(totalSeconds / 3600);
    const minutes = Math.floor((totalSeconds % 3600) / 60);
    const secs = totalSeconds % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return hours > 0 ? `${hours}:${pad(minutes)}:${pad(secs)}` : `${minutes}:${pad(secs)}`;
  }

  /**
   * What a pillow shows for a side's timer: a live countdown while heating,
   * otherwise how long the next session will run for.
   */
  _pillowTimerInfo(timer) {
    if (!timer) {
      return { end: null, idleText: "" };
    }
    const sensor = timer.timer_sensor_entity ? this._hass.states[timer.timer_sensor_entity] : undefined;
    const remaining = sensor ? Number.parseFloat(sensor.state) : NaN;
    let end = null;
    if (Number.isFinite(remaining) && remaining > 0) {
      const updated = Date.parse(sensor.last_updated);
      end = (Number.isFinite(updated) ? updated : Date.now()) + remaining * 1000;
    }

    const durationEntity = timer.timer_entity || timer.timer_select_entity;
    const durationState = durationEntity ? this._hass.states[durationEntity] : undefined;
    let idleText = "";
    if (durationState) {
      const minutes = Number.parseFloat(durationState.state);
      idleText = Number.isFinite(minutes)
        ? `Next: ${this._formatMinutes(minutes)}`
        : `Next: ${durationState.state}`;
    }
    return { end, idleText };
  }

  setConfig(config) {
    this._config = config || {};
    this._lastSig = null;

    const zones = this._getZones();
    if (!zones.length) {
      throw new Error("At least one zone entity is required");
    }
  }

  set hass(hass) {
    this._hass = hass;
    if (!hass || !this._config) {
      return;
    }

    if (!this._root) {
      this._root = this.attachShadow({ mode: "open" });
    }

    // Home Assistant sets `hass` whenever any entity changes. Rebuilding the
    // shadow DOM each time closes open dropdowns and swallows button clicks, so
    // only re-render when the config or one of this card's entities changed.
    const sig = this._signature();
    if (sig === this._lastSig) {
      return;
    }

    this._render(this._lastSig === null);
    this._lastSig = sig;
  }

  /** Config plus state/attributes of every entity the card displays. */
  _signature() {
    const states = (this._hass && this._hass.states) || {};
    const ids = [];
    this._getZones().forEach((zone) => ids.push(zone.entity));
    this._getTimerControls().forEach((timer) => {
      ids.push(timer.timer_entity || timer.timer_select_entity);
      ids.push(timer.timer_sensor_entity);
      ids.push(timer.stop_button_entity);
    });
    const parts = ids
      .filter(Boolean)
      .map((id) => {
        const stateObj = states[id];
        return stateObj ? `${id}|${stateObj.state}|${JSON.stringify(stateObj.attributes)}` : `${id}|missing`;
      });
    return JSON.stringify(this._config) + "\n" + parts.join("\n");
  }

  getCardSize() {
    return 8;
  }

  _esc(value) {
    return String(value === undefined || value === null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  _getZones() {
    if (Array.isArray(this._config.zones) && this._config.zones.length) {
      return this._config.zones.map((zone) => ({
        ...zone,
        colour_style: this._normaliseColourStyle(zone),
      }));
    }

    const fallback = [
      { name: "Left Body", entity: this._config.left_body_entity, colour_style: "body" },
      { name: "Right Body", entity: this._config.right_body_entity, colour_style: "body" },
      { name: "Left Feet", entity: this._config.left_feet_entity, colour_style: "feet" },
      { name: "Right Feet", entity: this._config.right_feet_entity, colour_style: "feet" },
    ];

    return fallback.filter((z) => z.entity);
  }

  _normaliseColourStyle(zone) {
    const raw = String(zone.colour_style || zone.tone || "body");
    if (raw === "feet_left" || raw === "feet_right") {
      return "feet";
    }
    return raw === "feet" ? "feet" : "body";
  }

  _colourStyleBase(colourStyle) {
    if (colourStyle === "feet") {
      return [255, 189, 64];
    }
    return [255, 193, 102];
  }

  _zoneHeatAlpha(state) {
    const value = Number.parseInt(state, 10);
    if (Number.isNaN(value)) {
      return 0.12;
    }
    return Math.max(0.12, Math.min(0.85, 0.12 + value * 0.08));
  }

  _layoutMode() {
    return String(this._config.layout || "bed").toLowerCase() === "plain" ? "plain" : "bed";
  }

  _detectSide(...values) {
    const text = values
      .filter((value) => value !== undefined && value !== null && value !== "")
      .join(" ")
      .toLowerCase();

    if (text.includes("left")) {
      return "left";
    }
    if (text.includes("right")) {
      return "right";
    }
    return null;
  }

  /**
   * Which side of the bed a timer belongs to: an explicit `side` wins, then a
   * hint in the name, then a hint in any of its entity IDs (so
   * `number.right_side_timer` lands on the right even if it is just called
   * "Timer").
   */
  _timerSide(timer) {
    return (
      this._detectSide(timer.side) ||
      this._detectSide(timer.name) ||
      this._detectSide(timer.timer_entity, timer.timer_select_entity, timer.timer_sensor_entity, timer.stop_button_entity)
    );
  }

  /**
   * The label on a pillow: the name of that side's timer row (the device name
   * for an auto-populated card), falling back to Left/Right when the timer has
   * no name of its own.
   */
  _pillowLabel(side, timer) {
    const named = timer && String(timer.name || "").trim();
    if (named && named.toLowerCase() !== "timer") {
      return named;
    }
    return this._sideLabel(side);
  }

  /** Zone heading: its configured name, or just "Body" / "Feet" if `zone_label: type`. */
  _zoneLabel(zone) {
    if (String(this._config.zone_label || "").toLowerCase() === "type") {
      return this._normaliseColourStyle(zone) === "feet" ? "Feet" : "Body";
    }
    return zone.name || zone.entity;
  }

  _sideLabel(side) {
    if (side === "left") {
      return "Left";
    }
    if (side === "right") {
      return "Right";
    }
    return "";
  }

  _entityDomain(entityId) {
    return String(entityId || "").split(".")[0];
  }

  /**
   * The timer duration is a number entity (minutes). Offer sensible presets
   * within its min/max rather than a free-text box, and always include the
   * value the entity currently holds.
   */
  _timerDurationOptions(stateObj) {
    const attrs = (stateObj && stateObj.attributes) || {};
    const min = Number.isFinite(Number(attrs.min)) ? Number(attrs.min) : 1;
    const max = Number.isFinite(Number(attrs.max)) ? Number(attrs.max) : 720;
    const current = Number.parseFloat(stateObj ? stateObj.state : "");

    const options = BEURER_TIMER_PRESET_MINUTES.filter((value) => value >= min && value <= max);
    if (Number.isFinite(current) && options.indexOf(current) === -1) {
      options.push(current);
    }
    return options.sort((a, b) => a - b);
  }

  _formatMinutes(minutes) {
    const value = Number(minutes);
    if (!Number.isFinite(value)) {
      return String(minutes);
    }
    const hours = Math.floor(value / 60);
    const mins = Math.round(value % 60);
    if (hours && mins) {
      return `${hours}h ${mins}m`;
    }
    if (hours) {
      return `${hours}h`;
    }
    return `${mins}m`;
  }

  /** Format the remaining-time sensor, which reports whole seconds. */
  _formatRemaining(stateObj) {
    if (!stateObj) {
      return "–";
    }

    const raw = String(stateObj.state);
    if (["", "unknown", "unavailable", "none"].indexOf(raw.toLowerCase()) !== -1) {
      return "–";
    }

    const total = Number.parseFloat(raw);
    if (!Number.isFinite(total)) {
      // Not a duration sensor - show whatever it reports.
      return raw;
    }
    if (total <= 0) {
      return "Off";
    }

    const seconds = Math.round(total);
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const secs = seconds % 60;

    if (hours > 0) {
      return `${hours}h ${minutes}m`;
    }
    if (minutes > 0) {
      return `${minutes}m ${secs}s`;
    }
    return `${secs}s`;
  }

  _levelInfo(stateObj) {
    const options = ((stateObj && stateObj.attributes && stateObj.attributes.options) || []).map((o) => String(o));
    const state = stateObj ? String(stateObj.state) : "unknown";
    const parsed = Number.parseInt(state, 10);
    const numericOptions = options
      .map((option) => Number.parseInt(option, 10))
      .filter((option) => !Number.isNaN(option));
    const max = numericOptions.length ? Math.max(...numericOptions) : 9;

    return {
      options,
      state,
      value: Number.isNaN(parsed) ? null : parsed,
      max: max > 0 ? max : 9,
    };
  }

  /**
   * Works out where each zone and timer sits on the bed: one column per side
   * (left/right) and one row per zone group (body above feet).
   */
  _buildLayout(zones, timers) {
    const entries = zones.map((zone) => ({
      zone,
      rowKey: this._normaliseColourStyle(zone),
      side: this._detectSide(zone.side, zone.name, zone.entity),
    }));

    const timerEntries = timers.map((timer) => ({
      timer,
      side: this._timerSide(timer),
    }));

    // A side exists if a zone or a timer is placed on it, so a timer can open
    // up the other side of the bed even when only one side has zones.
    const detected = ["left", "right"].filter(
      (side) => entries.some((entry) => entry.side === side) || timerEntries.some((entry) => entry.side === side)
    );
    const wantTwoSides = entries.length > 1 || timerEntries.length > 1;
    const sides = detected.length ? detected : wantTwoSides ? ["side-1", "side-2"] : ["side-1"];

    // Zones with no side hint are dealt out across the sides separately for
    // each row (body, feet), so the first body and first feet zone share a side.
    const cursors = {};
    entries.forEach((entry) => {
      if (!entry.side || sides.indexOf(entry.side) === -1) {
        const used = cursors[entry.rowKey] || 0;
        entry.side = sides[used % sides.length];
        cursors[entry.rowKey] = used + 1;
      }
    });

    const rowKeys = BEURER_ROW_ORDER.filter((key) => entries.some((entry) => entry.rowKey === key));
    entries.forEach((entry) => {
      if (rowKeys.indexOf(entry.rowKey) === -1) {
        rowKeys.push(entry.rowKey);
      }
    });

    const rows = [];
    rowKeys.forEach((rowKey) => {
      const inRow = entries.filter((entry) => entry.rowKey === rowKey);
      const bySide = sides.map((side) => inRow.filter((entry) => entry.side === side));
      const depth = bySide.reduce((max, list) => Math.max(max, list.length), 0);
      for (let index = 0; index < depth; index += 1) {
        rows.push(bySide.map((list) => (list[index] ? list[index].zone : null)));
      }
    });

    // Timers without a side go to whichever side has the fewest timers so far,
    // so a new timer never piles onto a side that already has one.
    const timerCounts = sides.map((side) => timerEntries.filter((entry) => entry.side === side).length);
    timerEntries.forEach((entry) => {
      if (!entry.side || sides.indexOf(entry.side) === -1) {
        let best = 0;
        timerCounts.forEach((count, index) => {
          if (count < timerCounts[best]) {
            best = index;
          }
        });
        entry.side = sides[best];
        timerCounts[best] += 1;
      }
    });

    const timersBySide = sides.map((side) =>
      timerEntries.filter((entry) => entry.side === side).map((entry) => entry.timer)
    );
    const timerDepth = timersBySide.reduce((max, list) => Math.max(max, list.length), 0);
    const timerRows = [];
    for (let index = 0; index < timerDepth; index += 1) {
      timerRows.push(timersBySide.map((list) => list[index] || null));
    }

    return { sides, rows, timerRows };
  }

  _getTimerControls() {
    // The editor keeps freshly added (still empty) timer rows in the config so
    // they survive re-renders; skip them here until an entity is chosen.
    const configured = Array.isArray(this._config.timers)
      ? this._config.timers.filter(
          (timer) => timer && (timer.timer_entity || timer.timer_select_entity || timer.timer_sensor_entity || timer.stop_button_entity)
        )
      : [];
    if (configured.length) {
      return configured;
    }

    const legacy = {
      name: this._config.timer_name || "Timer",
      timer_entity: this._config.timer_entity || this._config.timer_select_entity,
      timer_sensor_entity: this._config.timer_sensor_entity,
      stop_button_entity: this._config.stop_button_entity,
    };

    if (legacy.timer_entity || legacy.timer_sensor_entity || legacy.stop_button_entity) {
      return [legacy];
    }

    return [];
  }

  _render(rebuildLayout) {
    if (!this._hass || !this._config) {
      return;
    }

    const zones = this._getZones();
    const title = this._config.title || "Beurer CosyNight";
    const layoutMode = this._layoutMode();
    const layout = this._buildLayout(zones, this._getTimerControls());

    const renderZone = (zone) => {
      if (!zone) {
        return `<div class="zone zone--empty" aria-hidden="true"></div>`;
      }

      const stateObj = this._hass.states[zone.entity];
      const info = this._levelInfo(stateObj);
      const alpha = this._zoneHeatAlpha(info.state);
      const base = this._colourStyleBase(this._normaliseColourStyle(zone));
      const heatTop = `rgba(${base[0]}, ${Math.min(255, base[1] + 36)}, ${Math.min(255, base[2] + 48)}, ${(alpha * 0.8).toFixed(3)})`;
      const heatBottom = `rgba(${base[0]}, ${base[1]}, ${base[2]}, ${alpha.toFixed(3)})`;
      const heatGlow = `rgba(255, 138, 46, ${(Math.max(0, alpha - 0.12) * 0.85).toFixed(3)})`;
      const isOn = (info.value || 0) > 0;

      const optionsMarkup = info.options
        .map((opt) => {
          const selected = opt === info.state ? " selected" : "";
          return `<option value="${this._esc(opt)}"${selected}>${this._esc(opt)}</option>`;
        })
        .join("");

      const segmentCount = Math.min(info.max, 12);
      const filled = info.value === null ? 0 : info.value;
      const meterMarkup = Array.from({ length: segmentCount }, (_, index) =>
        `<span class="seg${index < filled ? " seg--on" : ""}"></span>`
      ).join("");

      const name = this._esc(this._zoneLabel(zone));
      const entity = this._esc(zone.entity);
      const levelText = info.value === null ? "–" : String(info.value);

      return `
        <div class="zone${isOn ? " zone--on" : ""}"
             style="--heat-top:${heatTop};--heat-bottom:${heatBottom};--heat-glow:${heatGlow};">
          <div class="quilt" aria-hidden="true"></div>
          <div class="zone-inner">
            <div class="zone-head">
              <div class="zone-name">${name}</div>
              <div class="zone-level"><span class="level-value">${levelText}</span><span class="level-max">/${info.max}</span></div>
            </div>
            <div class="meter" aria-hidden="true">${meterMarkup}</div>
            <div class="zone-controls">
              <button class="step" data-action="down" data-entity="${entity}" aria-label="Decrease ${name}">−</button>
              <select class="pick" data-entity="${entity}" aria-label="${name} level">
                ${optionsMarkup}
              </select>
              <button class="step" data-action="up" data-entity="${entity}" aria-label="Increase ${name}">+</button>
            </div>
          </div>
        </div>
      `;
    };

    const renderTimer = (timer) => {
      if (!timer) {
        return `<div class="duvet-panel duvet-panel--blank" aria-hidden="true"><span class="stitch"></span></div>`;
      }

      // timer_entity is a number entity (minutes); timer_select_entity is the
      // pre-2.0 select and is still accepted.
      const durationEntity = timer.timer_entity || timer.timer_select_entity;
      const timerSensorEntity = timer.timer_sensor_entity;
      const stopButtonEntity = timer.stop_button_entity;

      const durationState = durationEntity ? this._hass.states[durationEntity] : undefined;
      const durationDomain = this._entityDomain(durationEntity);
      let durationOptionsMarkup = "";

      if (durationDomain === "select" || durationDomain === "input_select") {
        const current = durationState ? String(durationState.state) : "";
        const options = (durationState && durationState.attributes && durationState.attributes.options) || [];
        durationOptionsMarkup = options
          .map((opt) => {
            const selected = String(opt) === current ? " selected" : "";
            return `<option value="${this._esc(opt)}"${selected}>${this._esc(opt)}</option>`;
          })
          .join("");
      } else if (durationEntity) {
        const current = Number.parseFloat(durationState ? durationState.state : "");
        durationOptionsMarkup = this._timerDurationOptions(durationState)
          .map((minutes) => {
            const selected = minutes === current ? " selected" : "";
            return `<option value="${minutes}"${selected}>${this._esc(this._formatMinutes(minutes))}</option>`;
          })
          .join("");
      }

      const timerRemaining = timerSensorEntity
        ? this._formatRemaining(this._hass.states[timerSensorEntity])
        : "";

      const name = this._esc(timer.name || "Timer");

      const controlsMarkup = [
        durationEntity
          ? `<select class="timer-pick" data-entity="${this._esc(durationEntity)}" aria-label="${name} duration">${durationOptionsMarkup}</select>`
          : "",
        stopButtonEntity
          ? `<button class="stop" data-entity="${this._esc(stopButtonEntity)}" aria-label="Stop ${name}">Stop</button>`
          : "",
      ].join("");

      return `
        <div class="duvet-panel">
          <span class="stitch" aria-hidden="true"></span>
          <div class="timer-head">
            <span class="timer-name">${name}</span>
            ${timerSensorEntity ? `<span class="timer-remaining" title="Remaining">${this._esc(timerRemaining)}</span>` : ""}
          </div>
          ${controlsMarkup ? `<div class="timer-controls">${controlsMarkup}</div>` : ""}
        </div>
      `;
    };

    const columns = layout.sides.length;
    const pillowsMarkup = layout.sides
      .map((side, index) => {
        const timer = layout.timerRows.length ? layout.timerRows[0][index] : null;
        return `<div class="pillow">${
          this._config.show_pillow_label !== false ? `<span>${this._esc(this._pillowLabel(side, timer))}</span>` : ""
        }${
          timer && this._config.show_pillow_timer !== false ? `<span class="pillow-time"></span>` : ""
        }</div>`;
      })
      .join("");
    this._pillowInfo = layout.sides.map((side, index) =>
      this._pillowTimerInfo(layout.timerRows.length ? layout.timerRows[0][index] : null)
    );
    const zonesMarkup = layout.rows.map((row) => row.map(renderZone).join("")).join("");
    const timersMarkup = layout.timerRows.map((row) => row.map(renderTimer).join("")).join("");

    if (!rebuildLayout) {
      this._updateDisplayedState(zonesMarkup, timersMarkup);
      this._tick();
      return;
    }

    this._root.innerHTML = `
      <ha-card>
        <div class="wrap" style="--cols:${columns};">
          <div class="title">${this._esc(title)}</div>
          <div class="bed bed--${layoutMode}">
            <div class="headboard" aria-hidden="true"></div>
            <div class="mattress">
              <div class="pillows">${pillowsMarkup}</div>
              <div class="zone-grid">${zonesMarkup}</div>
              <div class="duvet">${timersMarkup || `<div class="duvet-panel duvet-panel--blank" aria-hidden="true"><span class="stitch"></span></div>`}</div>
            </div>
            <div class="footboard" aria-hidden="true"></div>
          </div>
        </div>
      </ha-card>
      <style>
        :host {
          display: block;
        }

        .wrap {
          padding: 14px;
          container-type: inline-size;
        }

        .title {
          font-size: 1.15rem;
          font-weight: 700;
          margin-bottom: 12px;
          color: var(--primary-text-color);
        }

        .bed {
          --seg-off: rgba(34, 48, 63, 0.14);
          --frame: #8a6242;
          --frame-dark: #52381f;
          --sheet: #f2f5fa;
          --sheet-shade: #dde4ef;
          --ink: #22303f;
          position: relative;
          padding: 10px;
          border-radius: 26px 26px 16px 16px;
          background: linear-gradient(180deg, var(--frame) 0%, var(--frame-dark) 100%);
          box-shadow: 0 12px 24px rgba(0, 0, 0, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.2);
          color: var(--ink);
        }

        .headboard {
          height: 26px;
          margin-bottom: 9px;
          border-radius: 18px 18px 6px 6px;
          background:
            repeating-linear-gradient(90deg, rgba(0, 0, 0, 0.16) 0 2px, rgba(0, 0, 0, 0) 2px 24px),
            linear-gradient(180deg, #a2764f 0%, #7a5535 100%);
          box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.28);
        }

        .mattress {
          display: grid;
          gap: 10px;
          padding: 10px;
          border-radius: 16px;
          background: linear-gradient(180deg, var(--sheet) 0%, var(--sheet-shade) 100%);
          box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.95), 0 3px 8px rgba(0, 0, 0, 0.22);
        }

        .pillows,
        .zone-grid,
        .duvet {
          display: grid;
          grid-template-columns: repeat(var(--cols), minmax(0, 1fr));
          gap: 10px;
        }

        .pillow {
          height: 54px;
          border-radius: 24px;
          display: flex;
          flex-direction: column;
          align-items: center;
          justify-content: center;
          gap: 1px;
          font-size: 0.72rem;
          font-weight: 700;
          letter-spacing: 0.1em;
          text-transform: uppercase;
          color: rgba(34, 48, 63, 0.5);
          background: linear-gradient(180deg, #ffffff 0%, #e9eef6 100%);
          box-shadow:
            inset 0 2px 0 rgba(255, 255, 255, 0.95),
            inset 0 -8px 14px rgba(34, 48, 63, 0.07),
            0 2px 5px rgba(0, 0, 0, 0.16);
        }

        .pillow-time {
          font-size: 0.85rem;
          letter-spacing: 0.02em;
          text-transform: none;
          font-variant-numeric: tabular-nums;
          color: rgba(34, 48, 63, 0.55);
        }

        .pillow-time--running {
          font-size: 1.05rem;
          color: #d9731a;
        }

        .zone {
          position: relative;
          isolation: isolate;
          min-height: 130px;
          padding: 10px;
          box-sizing: border-box;
          border-radius: 12px;
          border: 1px solid rgba(255, 255, 255, 0.7);
          background-color: rgba(255, 255, 255, 0.72);
          background-image: linear-gradient(180deg, var(--heat-top, transparent) 0%, var(--heat-bottom, transparent) 100%);
          box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.85), 0 1px 4px rgba(0, 0, 0, 0.12);
          transition: box-shadow 0.25s ease, background-image 0.25s ease;
        }

        .zone--on {
          box-shadow:
            inset 0 1px 0 rgba(255, 255, 255, 0.85),
            0 1px 4px rgba(0, 0, 0, 0.12),
            0 0 20px var(--heat-glow, transparent);
        }

        .zone--empty {
          min-height: 0;
          background-image: none;
          background-color: rgba(255, 255, 255, 0.4);
        }

        .quilt {
          position: absolute;
          inset: 0;
          z-index: 0;
          border-radius: inherit;
          pointer-events: none;
          opacity: 0.75;
          background-image:
            repeating-linear-gradient(45deg, rgba(255, 255, 255, 0.4) 0 1px, rgba(0, 0, 0, 0) 1px 22px),
            repeating-linear-gradient(-45deg, rgba(34, 48, 63, 0.06) 0 1px, rgba(0, 0, 0, 0) 1px 22px);
        }

        .zone-inner {
          position: relative;
          z-index: 1;
          display: flex;
          flex-direction: column;
          gap: 8px;
          height: 100%;
        }

        .zone-head {
          display: flex;
          align-items: baseline;
          justify-content: space-between;
          gap: 6px;
        }

        .zone-name {
          font-weight: 700;
          font-size: 0.92rem;
        }

        .zone-level {
          white-space: nowrap;
        }

        .level-value {
          font-size: 1.5rem;
          font-weight: 700;
          line-height: 1;
        }

        .level-max {
          font-size: 0.78rem;
          opacity: 0.6;
        }

        .meter {
          display: flex;
          gap: 3px;
        }

        .seg {
          flex: 1 1 auto;
          height: 6px;
          border-radius: 3px;
          background: var(--seg-off, rgba(34, 48, 63, 0.14));
        }

        .seg--on {
          background: linear-gradient(90deg, #ffb454 0%, #ff6f1a 100%);
          box-shadow: 0 0 6px rgba(255, 122, 26, 0.55);
        }

        .zone-controls {
          margin-top: auto;
          display: grid;
          grid-template-columns: 34px 1fr 34px;
          gap: 6px;
          align-items: center;
        }

        .step {
          height: 34px;
          border-radius: 50%;
          border: 1px solid rgba(34, 48, 63, 0.18);
          background: rgba(255, 255, 255, 0.9);
          color: var(--ink);
          font-size: 1.1rem;
          font-weight: 700;
          line-height: 1;
          cursor: pointer;
        }

        .step:hover {
          background: #ffffff;
        }

        .pick {
          height: 34px;
          border-radius: 17px;
          border: 1px solid rgba(34, 48, 63, 0.18);
          background: rgba(255, 255, 255, 0.9);
          color: var(--ink);
          padding: 0 8px;
          font-size: 0.9rem;
          cursor: pointer;
        }

        .duvet-panel {
          position: relative;
          display: flex;
          flex-direction: column;
          gap: 7px;
          padding: 14px 10px 10px;
          border-radius: 11px;
          background: linear-gradient(180deg, #ffffff 0%, #e4eaf5 100%);
          box-shadow: inset 0 2px 0 rgba(255, 255, 255, 0.95), 0 -4px 10px rgba(34, 48, 63, 0.08);
        }

        .duvet-panel--blank {
          min-height: 22px;
          padding: 0;
        }

        .duvet > .duvet-panel--blank:only-child {
          grid-column: 1 / -1;
        }

        .stitch {
          position: absolute;
          left: 12px;
          right: 12px;
          top: 8px;
          height: 1px;
          background: repeating-linear-gradient(90deg, rgba(34, 48, 63, 0.25) 0 5px, rgba(0, 0, 0, 0) 5px 10px);
        }

        .duvet-panel--blank .stitch {
          top: 10px;
        }

        .timer-head {
          display: flex;
          flex-wrap: wrap;
          align-items: baseline;
          justify-content: space-between;
          gap: 2px 6px;
        }

        .timer-name {
          /* Never shrink: a name that will not fit alongside the remaining
             time pushes it onto the next line instead of being ellipsed. */
          flex: 0 0 auto;
          max-width: 100%;
          font-size: 0.78rem;
          font-weight: 700;
          letter-spacing: 0.04em;
          text-transform: uppercase;
          opacity: 0.65;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }

        .timer-remaining {
          font-size: 0.92rem;
          font-weight: 700;
          font-variant-numeric: tabular-nums;
          white-space: nowrap;
        }

        .timer-controls {
          display: flex;
          align-items: center;
          gap: 6px;
        }

        .footboard {
          height: 12px;
          margin-top: 9px;
          border-radius: 6px 6px 12px 12px;
          background: linear-gradient(180deg, #a2764f 0%, #5f4227 100%);
          box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.22);
        }

        .timer-pick {
          flex: 1 1 auto;
          min-width: 0;
          height: 30px;
          border-radius: 15px;
          border: 1px solid rgba(34, 48, 63, 0.18);
          background: rgba(255, 255, 255, 0.92);
          color: var(--ink);
          padding: 0 8px;
          font-size: 0.86rem;
          cursor: pointer;
        }

        .stop {
          flex: 0 0 auto;
          height: 30px;
          padding: 0 12px;
          border-radius: 15px;
          border: none;
          background: var(--error-color, #c0392b);
          color: #ffffff;
          font-size: 0.82rem;
          font-weight: 600;
          cursor: pointer;
        }

        .bed--plain {
          --ink: var(--primary-text-color);
          --seg-off: var(--divider-color, rgba(34, 48, 63, 0.14));
          padding: 0;
          border-radius: 0;
          background: none;
          box-shadow: none;
          color: var(--primary-text-color);
        }

        .bed--plain .headboard,
        .bed--plain .footboard,
        .bed--plain .pillows,
        .bed--plain .stitch,
        .bed--plain .duvet-panel--blank,
        .bed--plain .quilt {
          display: none;
        }

        .bed--plain .duvet-panel {
          padding: 10px;
          border-radius: 12px;
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
          border-left: 4px solid rgba(255, 138, 46, 0.85);
          background: var(--secondary-background-color, rgba(0, 0, 0, 0.04));
          box-shadow: none;
        }

        .bed--plain .timer-pick {
          background: var(--card-background-color, #ffffff);
          border-color: var(--divider-color, rgba(0, 0, 0, 0.18));
        }

        .bed--plain .mattress {
          padding: 0;
          background: none;
          box-shadow: none;
        }

        .bed--plain .zone {
          background-color: var(--card-background-color, rgba(255, 255, 255, 0.72));
          border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
          box-shadow: none;
        }

        .bed--plain .zone--on {
          box-shadow: 0 0 16px var(--heat-glow, transparent);
        }

        .bed--plain .step,
        .bed--plain .pick {
          background: var(--card-background-color, #ffffff);
          border-color: var(--divider-color, rgba(0, 0, 0, 0.18));
        }

        .bed--plain .step:hover {
          background: var(--secondary-background-color, #ffffff);
        }

        @container (max-width: 420px) {
          .zone {
            min-height: 118px;
            padding: 8px;
          }

          .zone-name {
            font-size: 0.82rem;
          }

          .level-value {
            font-size: 1.25rem;
          }

          .zone-controls {
            grid-template-columns: 30px 1fr 30px;
            gap: 4px;
          }

          .step {
            height: 30px;
          }

          .pick {
            height: 30px;
            font-size: 0.82rem;
          }

          .timer-name {
            font-size: 0.72rem;
          }

          .timer-remaining {
            font-size: 0.85rem;
          }

          .timer-pick {
            font-size: 0.8rem;
            padding: 0 6px;
          }

          .stop {
            padding: 0 10px;
            font-size: 0.78rem;
          }

          .timer-head {
            gap: 4px;
          }

          .timer-name {
            letter-spacing: 0;
          }

          .pillow {
            height: 46px;
          }
        }
      </style>
    `;

    this._root.querySelectorAll("button.step").forEach((button) => {
      button.addEventListener("click", (ev) => {
        const entity = ev.currentTarget.getAttribute("data-entity");
        const action = ev.currentTarget.getAttribute("data-action");
        this._stepLevel(entity, action === "up" ? 1 : -1);
      });
    });

    this._root.querySelectorAll("select.pick").forEach((select) => {
      select.addEventListener("change", (ev) => {
        const entity = ev.currentTarget.getAttribute("data-entity");
        const value = ev.currentTarget.value;
        this._selectOption(entity, value);
      });
    });

    this._root.querySelectorAll("select.timer-pick").forEach((timerPick) => {
      timerPick.addEventListener("change", (ev) => {
        const entity = ev.currentTarget.getAttribute("data-entity");
        this._setDuration(entity, ev.currentTarget.value);
      });
    });

    this._root.querySelectorAll("button.stop").forEach((stop) => {
      stop.addEventListener("click", (ev) => {
        const entity = ev.currentTarget.getAttribute("data-entity");
        this._hass.callService("button", "press", { entity_id: entity });
      });
    });
    this._root.querySelectorAll("select").forEach((select) => {
      select.addEventListener("blur", () => {
        if (this._pendingOptions.has(select)) {
          select.innerHTML = this._pendingOptions.get(select);
          this._pendingOptions.delete(select);
        }
      });
    });

    this._startTicker();
    this._tick();
  }

  _updateDisplayedState(zonesMarkup, timersMarkup) {
    // The config fixes the layout and control order. Reuse the render markup
    // for state updates while keeping the existing controls and their focus.
    const next = document.createElement("template");
    next.innerHTML = zonesMarkup + timersMarkup;

    const zones = this._root.querySelectorAll(".zone:not(.zone--empty)");
    next.content.querySelectorAll(".zone:not(.zone--empty)").forEach((zone, index) => {
      zones[index].className = zone.className;
      zones[index].style.cssText = zone.style.cssText;
    });

    const displaySelector = ".level-value, .level-max, .meter, .timer-remaining";
    const displays = this._root.querySelectorAll(displaySelector);
    next.content.querySelectorAll(displaySelector).forEach((display, index) => {
      if (displays[index].innerHTML !== display.innerHTML) {
        displays[index].innerHTML = display.innerHTML;
      }
    });

    const selects = this._root.querySelectorAll("select");
    next.content.querySelectorAll("select").forEach((nextSelect, index) => {
      const select = selects[index];
      const options = nextSelect.innerHTML;
      this._pendingOptions.delete(select);
      if (select.innerHTML !== options) {
        if (this._root.activeElement === select) {
          this._pendingOptions.set(select, options);
        } else {
          select.innerHTML = options;
        }
      }
    });
  }

  _stepLevel(entityId, delta) {
    const stateObj = this._hass.states[entityId];
    if (!stateObj || !stateObj.attributes || !Array.isArray(stateObj.attributes.options)) {
      return;
    }

    const options = stateObj.attributes.options.map((o) => String(o));
    const currentIndex = options.indexOf(String(stateObj.state));
    if (currentIndex === -1) {
      return;
    }

    const nextIndex = Math.min(options.length - 1, Math.max(0, currentIndex + delta));
    this._selectOption(entityId, options[nextIndex]);
  }

  _setDuration(entityId, value) {
    const domain = this._entityDomain(entityId);
    if (domain === "number" || domain === "input_number") {
      this._hass.callService(domain, "set_value", {
        entity_id: entityId,
        value: Number(value),
      });
      return;
    }
    this._selectOption(entityId, value);
  }

  _selectOption(entityId, option) {
    const domain = this._entityDomain(entityId);
    this._hass.callService(domain === "input_select" ? "input_select" : "select", "select_option", {
      entity_id: entityId,
      option: String(option),
    });
  }

  static getConfigElement() {
    return document.createElement("beurer-cosynight-card-editor");
  }

  /**
   * Pre-fill a new card from this integration's entities: one body and one
   * feet zone plus the timer controls for every device, if Home Assistant
   * exposes the entity registry. Falls back to empty rows otherwise.
   */
  static getStubConfig(hass) {
    const found = BeurerCosyNightCard._discoverDevices(hass);
    if (found.zones.length) {
      return {
        title: "Beurer CosyNight",
        layout: "bed",
        zone_label: "type",
        zones: found.zones,
        timers: found.timers,
      };
    }
    return BeurerCosyNightCard._emptyStubConfig();
  }

  static _discoverDevices(hass) {
    const result = { zones: [], timers: [] };
    const registry = hass && hass.entities;
    if (!registry || !hass.states) {
      return result;
    }

    const devices = new Map();
    Object.values(registry)
      .filter((entry) => entry && entry.platform === "beurer_cosynight" && hass.states[entry.entity_id])
      .sort((a, b) => a.entity_id.localeCompare(b.entity_id))
      .forEach((entry) => {
        const key = entry.device_id || "none";
        if (!devices.has(key)) {
          devices.set(key, []);
        }
        devices.get(key).push(entry.entity_id);
      });

    devices.forEach((ids) => {
      const label = (id) => String(hass.states[id].attributes.friendly_name || id).toLowerCase();
      const pick = (domain, text) => ids.find((id) => id.startsWith(`${domain}.`) && label(id).includes(text));
      const name = (id, suffix) => {
        const full = String(hass.states[id].attributes.friendly_name || id);
        return full.replace(new RegExp(`\\s*${suffix}\\s*$`, "i"), "").trim() || full;
      };

      const body = pick("select", "body zone");
      const feet = pick("select", "feet zone");
      if (body) {
        result.zones.push({ name: `${name(body, "zone")}`, entity: body, colour_style: "body" });
      }
      if (feet) {
        result.zones.push({ name: `${name(feet, "zone")}`, entity: feet, colour_style: "feet" });
      }

      const timer = pick("number", "timer");
      const remaining = pick("sensor", "remaining time");
      const stop = pick("button", "stop");
      if (timer || remaining || stop) {
        const base = body || feet || timer;
        const sideName = name(base, "(body|feet)? ?(zone|timer)");
        result.timers.push({
          name: sideName,
          timer_entity: timer || "",
          timer_sensor_entity: remaining || "",
          stop_button_entity: stop || "",
        });
      }
    });
    return result;
  }

  static _emptyStubConfig() {
    return {
      title: "Beurer CosyNight",
      layout: "bed",
      zones: [
        { name: "Left Body", entity: "", colour_style: "body" },
        { name: "Right Body", entity: "", colour_style: "body" },
        { name: "Left Feet", entity: "", colour_style: "feet" },
        { name: "Right Feet", entity: "", colour_style: "feet" },
      ],
      timers: [
        { name: "Left Side", timer_entity: "", timer_sensor_entity: "", stop_button_entity: "" },
        { name: "Right Side", timer_entity: "", timer_sensor_entity: "", stop_button_entity: "" },
      ],
    };
  }
}

if (!customElements.get("beurer-cosynight-card")) {
  customElements.define("beurer-cosynight-card", BeurerCosyNightCard);
}

class BeurerCosyNightCardEditor extends HTMLElement {
  set hass(hass) {
    this._hass = hass;
    this.querySelectorAll("ha-entity-picker").forEach((picker) => {
      picker.hass = hass;
    });
  }

  connectedCallback() {
    // Home Assistant loads its entity picker lazily. Ask for it, and swap the
    // plain text boxes for filtered pickers once it is defined.
    if (customElements.get("ha-entity-picker")) {
      return;
    }
    const load = async () => {
      try {
        if (window.loadCardHelpers) {
          const helpers = await window.loadCardHelpers();
          const entities = await helpers.createCardElement({ type: "entities", entities: [] });
          if (entities && entities.constructor && entities.constructor.getConfigElement) {
            await entities.constructor.getConfigElement();
          }
        }
        await Promise.race([
          customElements.whenDefined("ha-entity-picker"),
          new Promise((resolve) => setTimeout(resolve, 3000)),
        ]);
      } catch (err) {
        // Keep the text inputs.
      }
      if (customElements.get("ha-entity-picker") && this._config) {
        this._render();
      }
    };
    load();
  }

  /** A filtered entity picker, or a plain text box if the picker is not available. */
  _entityField(cssClass, idx, value, domains, placeholder, width) {
    if (customElements.get("ha-entity-picker")) {
      return `<ha-entity-picker class="${cssClass}" data-idx="${idx}" data-domains="${domains.join(",")}" style="display:block;margin-top:4px;"></ha-entity-picker>`;
    }
    return `<input type="text" class="${cssClass}" data-idx="${idx}" value="${value || ""}" style="width: ${width}px; padding: 4px; margin: 0 8px;" placeholder="${placeholder}">`;
  }

  /** Wire up any pickers just rendered: filter by domain, set value, report changes. */
  _initPickers(containerSelector, values) {
    this.querySelectorAll(`${containerSelector} ha-entity-picker`).forEach((picker) => {
      const idx = Number(picker.getAttribute("data-idx"));
      const cssClass = picker.className;
      picker.hass = this._hass;
      picker.includeDomains = picker.getAttribute("data-domains").split(",");
      picker.allowCustomEntity = true;
      picker.label = picker.getAttribute("data-label") || "";
      picker.value = values(cssClass, idx) || "";
      picker.addEventListener("value-changed", (ev) => {
        ev.stopPropagation();
        const next = ev.detail.value || "";
        if (picker.value !== next) {
          picker.value = next;
        }
        this._updateConfig();
      });
    });
  }

  setHass(hass) {
    this.hass = hass;
  }

  setConfig(config) {
    this._config = config || {};
    this._render();
  }

  get _title() {
    return this._config.title || "Beurer CosyNight";
  }

  get _zones() {
    return this._config.zones || [];
  }

  get _layout() {
    return String(this._config.layout || "bed").toLowerCase() === "plain" ? "plain" : "bed";
  }

  get _zoneLabelMode() {
    return String(this._config.zone_label || "").toLowerCase() === "type" ? "type" : "name";
  }

  get _showPillowLabel() {
    return this._config.show_pillow_label !== false;
  }

  get _showPillowTimer() {
    return this._config.show_pillow_timer !== false;
  }

  get _timerSelectEntity() {
    return this._config.timer_entity || this._config.timer_select_entity || "";
  }

  get _timerSensorEntity() {
    return this._config.timer_sensor_entity || "";
  }

  get _stopButtonEntity() {
    return this._config.stop_button_entity || "";
  }

  get _timers() {
    if (Array.isArray(this._config.timers)) {
      return this._config.timers;
    }
    if (this._config.timer_select_entity || this._config.timer_sensor_entity || this._config.stop_button_entity) {
      return [
        {
          name: this._config.timer_name || "Timer",
          timer_entity: this._config.timer_entity || this._config.timer_select_entity || "",
          timer_sensor_entity: this._config.timer_sensor_entity || "",
          stop_button_entity: this._config.stop_button_entity || "",
        },
      ];
    }
    return [];
  }

  _normaliseColourStyle(zone) {
    const raw = String(zone.colour_style || zone.tone || "body");
    if (raw === "feet_left" || raw === "feet_right") {
      return "feet";
    }
    return raw === "feet" ? "feet" : "body";
  }

  _render() {
    this.innerHTML = `
      <div style="padding: 16px;">
        <div style="margin-bottom: 16px;">
          <label>
            Card Title:
            <input type="text" id="title" value="${this._title}" 
              style="width: 200px; padding: 6px; margin-left: 8px;">
          </label>
        </div>

        <div style="margin-bottom: 16px;">
          <label>
            Layout:
            <select id="layout" style="padding: 6px; margin-left: 8px;">
              <option value="bed"${this._layout === "bed" ? " selected" : ""}>Bed (styled headboard, pillows &amp; duvet)</option>
              <option value="plain"${this._layout === "plain" ? " selected" : ""}>Plain tiles</option>
            </select>
          </label>
        </div>

        <div style="margin-bottom: 8px;">
          <label>
            <input type="checkbox" id="show-pillow-label"${this._showPillowLabel ? " checked" : ""}>
            Show the device label (or Left / Right) on the pillows
          </label>
        </div>

        <div style="margin-bottom: 16px;">
          <label>
            Zone labels:
            <select id="zone-label" style="padding: 6px; margin-left: 8px;">
              <option value="name"${this._zoneLabelMode === "name" ? " selected" : ""}>Zone name (as configured)</option>
              <option value="type"${this._zoneLabelMode === "type" ? " selected" : ""}>Just "Body" / "Feet"</option>
            </select>
          </label>
        </div>

        <div style="margin-bottom: 16px;">
          <label>
            <input type="checkbox" id="show-pillow-timer"${this._showPillowTimer ? " checked" : ""}>
            Show countdown / next duration on the pillows
          </label>
        </div>

        <div style="margin-bottom: 16px;">
          <h3>Zones</h3>
          <div id="zones-container"></div>
          <button id="add-zone" style="margin-top: 8px; padding: 6px 12px;">+ Add Zone</button>
        </div>

        <div style="margin-bottom: 16px;">
          <h3>Timers</h3>
          <div style="font-size: 0.85em; opacity: 0.75; margin-bottom: 8px;">
            Each timer sits on one side of the bed. Leave Side on Auto to place it from its name or entity IDs, or pick a side.
            A row is only shown on the card once it has an entity.
          </div>
          <div id="timers-container"></div>
          <button id="add-timer" style="margin-top: 8px; padding: 6px 12px;">+ Add Timer Row</button>
        </div>
      </div>
    `;

    const titleInput = this.querySelector("#title");
    titleInput.addEventListener("change", () => this._updateConfig());

    const layoutSelect = this.querySelector("#layout");
    layoutSelect.addEventListener("change", () => this._updateConfig());
    this.querySelector("#show-pillow-label").addEventListener("change", () => this._updateConfig());
    this.querySelector("#zone-label").addEventListener("change", () => this._updateConfig());
    this.querySelector("#show-pillow-timer").addEventListener("change", () => this._updateConfig());

    const addZoneBtn = this.querySelector("#add-zone");
    addZoneBtn.addEventListener("click", () => this._addZone());

    const addTimerBtn = this.querySelector("#add-timer");
    addTimerBtn.addEventListener("click", () => this._addTimer());

    this._renderZones();
    this._renderTimers();
  }

  _renderZones() {
    const container = this.querySelector("#zones-container");
    container.innerHTML = this._zones
      .map((zone, idx) => {
        const styles = ["body", "feet"];
        const styleOptions = styles
          .map((style) => {
            const selected = this._normaliseColourStyle(zone) === style ? " selected" : "";
            return `<option value="${style}"${selected}>${style}</option>`;
          })
          .join("");

        return `
          <div style="margin-bottom: 12px; padding: 8px; border: 1px solid #ccc; border-radius: 4px;">
            <div>
              <label>Name: <input type="text" class="zone-name" data-idx="${idx}" value="${zone.name || ""}" style="width: 150px; padding: 4px; margin: 0 8px;"></label>
            </div>
            <div>
              <label>Entity: ${this._entityField("zone-entity", idx, zone.entity, ["select", "input_select"], "select.zone", 200)}</label>
            </div>
            <div>
              <label>Colour Style: <select class="zone-colour-style" data-idx="${idx}" style="padding: 4px; margin: 0 8px;">${styleOptions}</select></label>
              <button class="remove-zone" data-idx="${idx}" style="padding: 4px 8px; margin-left: 8px;">Remove</button>
            </div>
          </div>
        `;
      })
      .join("");

    this.querySelectorAll(".zone-name, input.zone-entity, .zone-colour-style").forEach((input) => {
      input.addEventListener("change", () => this._updateConfig());
    });
    this._initPickers("#zones-container", (cssClass, idx) => (this._zones[idx] || {}).entity);

    this.querySelectorAll(".remove-zone").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        const idx = parseInt(e.currentTarget.getAttribute("data-idx"), 10);
        this._removeZone(idx);
      });
    });
  }

  _addZone() {
    // Home Assistant can hand the editor a read-only config, so copy, never mutate.
    this._config = {
      ...this._config,
      zones: [...this._zones, { name: "New Zone", entity: "", colour_style: "body" }],
    };
    this._render();
    this._updateConfig();
  }

  _renderTimers() {
    const container = this.querySelector("#timers-container");
    container.innerHTML = this._timers
      .map((timer, idx) => `
        <div style="margin-bottom: 12px; padding: 8px; border: 1px solid #ccc; border-radius: 4px;">
          <div>
            <label>Name: <input type="text" class="timer-name" data-idx="${idx}" value="${timer.name || ""}" style="width: 150px; padding: 4px; margin: 0 8px;"></label>
          </div>
          <div>
            <label>Side: <select class="timer-side" data-idx="${idx}" style="padding: 4px; margin: 0 8px;">
              ${[["", "Auto"], ["left", "Left"], ["right", "Right"]]
                .map(([value, label]) => `<option value="${value}"${beurerExplicitSide(timer.side) === value ? " selected" : ""}>${label}</option>`)
                .join("")}
            </select></label>
          </div>
          <div>
            <label>Timer Duration Entity: ${this._entityField("timer-select", idx, timer.timer_entity || timer.timer_select_entity, ["number", "input_number", "select", "input_select"], "number.left_side_timer", 240)}</label>
          </div>
          <div>
            <label>Timer Sensor Entity: ${this._entityField("timer-sensor", idx, timer.timer_sensor_entity, ["sensor"], "sensor.timer", 240)}</label>
          </div>
          <div>
            <label>Stop Button Entity: ${this._entityField("timer-stop", idx, timer.stop_button_entity, ["button", "input_button"], "button.stop", 240)}</label>
            <button class="remove-timer" data-idx="${idx}" style="padding: 4px 8px; margin-left: 8px;">Remove</button>
          </div>
        </div>
      `)
      .join("");

    this.querySelectorAll(".timer-name, .timer-side, input.timer-select, input.timer-sensor, input.timer-stop").forEach((input) => {
      input.addEventListener("change", () => this._updateConfig());
    });
    this._initPickers("#timers-container", (cssClass, idx) => {
      const timer = this._timers[idx] || {};
      return {
        "timer-select": timer.timer_entity || timer.timer_select_entity,
        "timer-sensor": timer.timer_sensor_entity,
        "timer-stop": timer.stop_button_entity,
      }[cssClass];
    });

    this.querySelectorAll(".remove-timer").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        const idx = parseInt(e.currentTarget.getAttribute("data-idx"), 10);
        this._removeTimer(idx);
      });
    });
  }

  _addTimer() {
    // Home Assistant can hand the editor a read-only config, so copy, never mutate.
    this._config = {
      ...this._config,
      timers: [
        ...this._timers,
        { name: "Timer", timer_entity: "", timer_sensor_entity: "", stop_button_entity: "" },
      ],
    };
    this._render();
    this._updateConfig();
  }

  _removeTimer(idx) {
    this._config = { ...this._config, timers: this._timers.filter((_, i) => i !== idx) };
    this._render();
    this._updateConfig();
  }

  _removeZone(idx) {
    this._config = { ...this._config, zones: this._zones.filter((_, i) => i !== idx) };
    this._render();
    this._updateConfig();
  }

  _updateConfig() {
    const title = this.querySelector("#title").value;
    const layout = this.querySelector("#layout")?.value || this._layout;
    const zoneLabelInput = this.querySelector("#zone-label");
    const zoneLabel = zoneLabelInput ? zoneLabelInput.value : this._zoneLabelMode;
    const labelToggle = this.querySelector("#show-pillow-label");
    const showPillowLabel = labelToggle ? labelToggle.checked : this._showPillowLabel;
    const pillowToggle = this.querySelector("#show-pillow-timer");
    const showPillowTimer = pillowToggle ? pillowToggle.checked : this._showPillowTimer;
    const zones = this._zones.map((zone, idx) => ({
      name: this.querySelector(`.zone-name[data-idx="${idx}"]`)?.value || zone.name,
      entity: this.querySelector(`.zone-entity[data-idx="${idx}"]`)?.value ?? zone.entity,
      colour_style: this.querySelector(`.zone-colour-style[data-idx="${idx}"]`)?.value || this._normaliseColourStyle(zone),
    }));

    const timers = this._timers.map((timer, idx) => {
      const sideInput = this.querySelector(`.timer-side[data-idx="${idx}"]`);
      const side = sideInput ? sideInput.value : beurerExplicitSide(timer.side);
      const next = {
        name: this.querySelector(`.timer-name[data-idx="${idx}"]`)?.value || timer.name || "Timer",
        timer_entity: this.querySelector(`.timer-select[data-idx="${idx}"]`)?.value ?? (timer.timer_entity || timer.timer_select_entity),
        timer_sensor_entity: this.querySelector(`.timer-sensor[data-idx="${idx}"]`)?.value ?? timer.timer_sensor_entity,
        stop_button_entity: this.querySelector(`.timer-stop[data-idx="${idx}"]`)?.value ?? timer.stop_button_entity,
      };
      if (side) {
        next.side = side;
      }
      return next;
    });

    const nextConfig = {
      ...this._config,
      title,
      layout,
      show_pillow_label: showPillowLabel,
      zone_label: zoneLabel,
      show_pillow_timer: showPillowTimer,
      zones,
      timers,
    };

    // Backward-compatible first timer mirrors legacy fields.
    if (timers[0]) {
      nextConfig.timer_name = timers[0].name;
      nextConfig.timer_entity = timers[0].timer_entity;
      nextConfig.timer_sensor_entity = timers[0].timer_sensor_entity;
      nextConfig.stop_button_entity = timers[0].stop_button_entity;
    } else {
      nextConfig.timer_name = undefined;
      nextConfig.timer_entity = undefined;
      nextConfig.timer_sensor_entity = undefined;
      nextConfig.stop_button_entity = undefined;
    }

    this._config = nextConfig;
    this.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { config: nextConfig },
        bubbles: true,
        composed: true,
      })
    );
  }
}

if (!customElements.get("beurer-cosynight-card-editor")) {
  customElements.define("beurer-cosynight-card-editor", BeurerCosyNightCardEditor);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "beurer-cosynight-card")) {
  window.customCards.push({
    type: "beurer-cosynight-card",
    name: "Beurer CosyNight Card",
    description: "Control and view Beurer CosyNight heat zones and timer.",
    preview: false,
    configurable: true,
  });
}
