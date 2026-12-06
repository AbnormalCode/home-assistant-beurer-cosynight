# Changelog

This fork tracks upstream (damonkohler/home-assistant-beurer-cosynight) and adds
a bundled Lovelace card.

## [3.2.0] - 2026-12-06

### Fixed

- Card: zones with no Left/Right hint in their name (for example "Morgan's Side")
  put every body zone on one side and every feet zone on the other. They are now
  paired up per side.

### Added

- Card: the label on each pillow is now that side's timer name (the device name
  on an auto-populated card), falling back to Left/Right. New option
  `zone_label: type` (and a dropdown in the editor) shows just "Body" / "Feet"
  on the zones instead of the full zone name.
- Card: a new card is pre-filled with your Beurer entities (body and feet zones,
  timer, remaining time and stop button for each device), and the editor's
  entity fields are now Home Assistant entity pickers filtered to the right
  domain instead of free-text boxes.
- Card: each pillow now shows a live countdown while that side is heating, and
  "Next: 1h" (the chosen duration) when idle, so it is clear how long a level
  change will heat for. Turn it off with `show_pillow_timer: false` or the new
  checkbox in the card editor. The Left/Right pillow label can likewise be hidden
  with `show_pillow_label: false`.

### Changed

- A rejected email and password (the login server answering `invalid_grant`)
  opens re-authentication and is remembered in the stored login state, so no
  further password login is sent, even after a restart, until you
  re-authenticate. Other login errors (outages, rate limits, `invalid_client`)
  are no longer mistaken for bad credentials and still retry.
- The setup and re-authentication forms name the cause: wrong credentials, an
  unconfirmed, locked or deleted account, or an account with no CosyNight
  blankets (sign in to the CosyNight app 1.8 or later once).
- The stored login state is written privately (0600) through a temporary file,
  redirects from Beurer's servers are refused, and removing the integration
  deletes the stored login state.

Ported from upstream (damonkohler/home-assistant-beurer-cosynight 3.0.0).

### Internal

- Ruff configuration (`py313`), pre-commit hooks and markdownlint settings; the
  code base is formatted with ruff.

## [3.1.0] - 2026-12-06

### Added

- **Schedule calendar:** one calendar entity per device that shows its enabled
  heating schedules as weekly repeating events (for example "Heating: Body 6,
  Feet 4"), so they can be browsed in the Calendar dashboard or a calendar card.
  It is on while a heating period is in progress. Events can be created, edited
  and deleted, and the changes are saved to the Beurer account. Only weekly
  repeats are supported, so single occurrences can't be changed on their own.
  Schedules that are switched off are not shown.

### Changed

- The Firmware and Firmware update entities no longer show `installed_firmware`
  or `available_firmware` attributes with a null value when Beurer's servers
  don't report a firmware version for a device (some accounts don't). The
  Firmware sensor still shows "unknown" in that case.

## [3.0.5] - 2026-12-05

### Fixed

- Lovelace card dropdowns stay open during unrelated Home Assistant updates,
  and the first click on a heat-level or timer stop button after leaving a
  dropdown is handled even if the timer updated while it had focus.

## [3.0.4] - 2026-12-03

### Fixed

- Card editor: "Add Timer Row" did nothing. Home Assistant hands the editor a
  read-only config, and the add/remove buttons tried to modify it in place, which
  threw. Adding and removing timer rows and zones now works on a copy. (The
  earlier 2.1.1 fix only covered rows being dropped, not this.)

## [3.0.3] - 2026-12-02

### Fixed

- Energy statistics were 1000x too high: the API reports daily consumption in
  watt-hours, not kWh, so the energy sensors now divide by 1000 (23 Wh at a
  tariff of 0.26/kWh costs 0.00598, as the cost sensors already showed). Energy
  sensors display three decimals.

## [3.0.2] - 2026-12-01

### Fixed

- Card editor: "Visual editor not supported - this._detectSide is not a
  function". The new per-timer **Side** dropdown called a helper that only the
  card (not the editor) has. The editor is now covered by tests that render it.

## [3.0.1] - 2026-12-01

### Changed

- **Adaptive polling:** idle devices are polled every 5 minutes (configurable),
  heating devices every 60 seconds, and for five minutes after a command from
  Home Assistant polling steps up to 15 s then 30 s to confirm it took effect.
  The options now have separate heating and idle intervals (30-3600 s).
- The timer now goes up to 12 hours (720 minutes, was 240), matching what the
  device supports. The card's duration presets include 12 hours.

## [3.0.0] - 2026-12-01

Support for the Beurer CosyNight app 1.8.0 backend. **Beurer retired the old
cloud (`cosynight.azurewebsites.net`); versions before 3.0.0 no longer work.**

### Changed

- Sign-in now uses Beurer's single sign-on server (`sso.connect.beurer.com`,
  standard OpenID Connect) and the device API moved to
  `cosynight.connect.beurer.com/api/v2`. Existing config entries keep working:
  the old token file is ignored and the integration signs in again with the
  stored credentials.
- Rejected passwords (HTTP 400 from the SSO server) are now reported as
  authentication failures, so re-auth is offered instead of "cannot connect".
- Responses are parsed tolerantly: unknown fields are ignored and the status
  payload no longer needs the (removed) `requieresUpdate` field.
- The device now reports its installed firmware version to Home Assistant.

### Fixed

- Card: a second timer can now be placed on the other side of the bed. Timers
  with no side hint used to start from the left again, so a "Timer" added next
  to "Left Side" stacked on the left. They now go to the side with the fewest
  timers, the side is also read from the timer's entity IDs, and the editor has
  a **Side** (Auto/Left/Right) dropdown per timer.

### Added

- **Gentler polling:** the default status poll interval is now 60 s (was 30 s) and
  can be changed in the integration options (30-3600 s). Polls are jittered by
  +/-10%, and the client backs off on HTTP 429/5xx replies, honouring
  `Retry-After` (otherwise 30 s doubling to 15 min). Commands are never held back.
- **Schedules (timetables):** one switch per schedule to enable or disable it,
  plus `set_timetable`, `delete_timetable` and `set_all_timetables_active`
  services. Schedules created or removed in the Beurer app appear and disappear
  automatically.
- **Statistics:** latest-day and this-month energy (kWh) and cost sensors, and an
  `Electricity tariff` number that writes the tariff used for the cost figures.
- **Firmware:** `Firmware` sensor and `Firmware update` binary sensor (installing
  firmware still needs the Beurer app, which uses Bluetooth).
- **Account actions:** `Active device` binary sensor, `Set as active device`
  button, and `set_active_device`, `rename_device` and `remove_device` services.
- Post-login account/app registration, as the official app performs.

## [2.1.1] - 2026-10-10

### Fixed

- Card editor: "Add Timer Row" now keeps the new row, so a second timer (for the
  other side of the bed) can be added. Empty timer rows are skipped when the
  card renders rather than being dropped from the config.

## [2.1.0] - 2026-09-04

Upstream 2.0.0, plus this fork's bundled dashboard card.

### Added

- Bundled `custom:beurer-cosynight-card` Lovelace card, served and registered by
  the integration itself -- no manual resource setup. Bed-shaped layout with a
  headboard, a pillow per side, quilted zone tiles and each side's timer built
  into the duvet fold at the foot. `layout: plain` renders unstyled tiles instead.
- Tests for the card's static-path and Lovelace resource registration.

### Changed

- Adopted the upstream 2.0.0 integration wholesale, replacing this fork's own
  select-platform implementation. Zone entity IDs are unchanged; the timer is now
  `number.<device>_timer`, remaining time is `sensor.<device>_remaining_time`, and
  stop is `button.<device>_stop` (previously all mis-registered under `select.`).
- Card config takes `timer_entity` for the number entity; the older
  `timer_select_entity` is still accepted.

## [2.0.0] - 2026-04-05

### Breaking Changes

- **Timer entity changed from Select to Number.** The timer is now a `NumberEntity` with a 1-240 minute range (step 1) instead of a `SelectEntity` with fixed 30-minute increments. Existing entity customizations (name overrides, area assignments) are preserved automatically via unchanged unique IDs.
- **Quickstart service `timer` parameter changed from string to integer.** The `timer` parameter now accepts an integer (minutes) instead of a string label. For example, `timer: "1 hour"` becomes `timer: 60`. Automations calling `beurer_cosynight.quickstart` with the old string format will need to be updated.

### Added

- `RestoreEntity` support for the timer -- last-set value persists across HA restarts

## [1.1.0] - 2026-04-05

### Added

- Reauth flow -- re-authenticate directly from the HA UI when credentials expire
- `beurer_cosynight.quickstart` service for automation and script use, with lock serialization

### Fixed

- TOCTOU race: read coordinator state inside lock in select entity
- Proactive token refresh and retry on auth failure
- Type annotations for zone constructors and `HttpClient` protocol

### Changed

- Migrated from `requests` to `aiohttp` for native async HTTP
- Extracted `QUICKSTART_SCHEMA` to module level
- Added pre-commit hooks
- Replaced fragile zone-label test heuristic with call counter
- Code quality improvements

## [1.0.0] - 2026-03-22

Initial release.

- Config flow setup via the HA UI
- Auto-discovers all mattress pads linked to your Beurer account
- Per-device controls: body zone (0-9), feet zone (0-9), timer, stop button, and remaining time sensor
- `beurer_cosynight.quickstart` service for automation and script use

[2.0.0]: https://github.com/damonkohler/home-assistant-beurer-cosynight/releases/tag/v2.0.0
[1.1.0]: https://github.com/damonkohler/home-assistant-beurer-cosynight/releases/tag/v1.1.0
[1.0.0]: https://github.com/damonkohler/home-assistant-beurer-cosynight/releases/tag/v1.0.0
