Forked from https://github.com/damonkohler/home-assistant-beurer-cosynight

# Unofficial Beurer CosyNight Home Assistant Integration

Home Assistant custom integration for controlling [Beurer CosyNight](https://www.beurer.com/) heated mattress covers via the Beurer cloud API, bundled with a dashboard card shaped like the bed.

## Features

- Add Beurer CosyNight devices via the Home Assistant UI
- Control body and feet zone levels (0–9) per side
- Session timer, remaining-time sensor and a stop button per device
- A bundled Lovelace card — no extra cards or resources to install
- `quickstart` service for setting both zones in a single API call
- Heating schedules: enable/disable, create, update and delete (same as the app)
- Energy and cost statistics, and the electricity tariff
- Firmware version and update-available indicators

## Installation

### HACS (recommended)

1. Open HACS in Home Assistant
2. Go to **Integrations** → **Custom repositories**
3. Add this repository URL: `https://github.com/Mpercy-Git/home-assistant-beurer-cosynight`
4. Select **Integration** as the category
5. Install **Beurer CosyNight** and restart Home Assistant

### Manual

1. Copy the `custom_components/beurer_cosynight` folder into your `config/custom_components/` directory
2. Restart Home Assistant

## Configuration

Setup is done entirely through the Home Assistant UI. No YAML configuration is required.

1. Go to **Settings** → **Devices & services** → **Add integration**
2. Search for **Beurer CosyNight**
3. Enter your Beurer account email and password

### Polling and rate limiting

The Beurer cloud has no push channel for Home Assistant, so the integration polls it. To be kind to Beurer's servers:

- Device status polling adapts to what the device is doing, in **Settings → Devices & services → Beurer CosyNight → Configure**:
  - **Idle** (nothing heating, no timer running): every **5 minutes** by default.
  - **Heating** (a zone is on or a timer is running): every **60 seconds** by default.
  - **Just after a command from Home Assistant:** every 15 s for the first minute, then every 30 s until five minutes have passed, then back to the normal rate. These quick steps never go slower than your heating interval.
  - Both intervals can be set from 30 to 3600 s (the idle interval is never faster than the heating one). Commands you send from Home Assistant always update immediately. Heating that is started from the Beurer app is noticed at the next idle poll, so lower the idle interval if you want that picked up sooner.
- Schedules and firmware are refreshed every 5 minutes and statistics every 30 minutes.
- Every poll is scheduled ±10% early or late at random, so installs don't hit the servers in lockstep.
- If Beurer replies HTTP 429 or a 5xx error, polling pauses: for the `Retry-After` time if the server gives one (at most an hour), otherwise 30 s doubling up to 15 minutes. Heating commands (zones, timer, stop) are still sent during a pause, and a successful reply ends it.

### Re-authentication

If your Beurer account credentials change or expire, the integration detects the authentication failure and prompts you to re-authenticate:

1. A "Re-authenticate" notification appears in **Settings** → **Devices & services**
2. Click **Re-authenticate** and enter your updated email and password
3. The integration validates the new credentials and resumes normal operation

If Beurer rejects your email and password, the integration stops sending login attempts until you re-authenticate, so it cannot lock your Beurer account. The form names the cause (wrong credentials, unconfirmed, locked or deleted account, or no CosyNight blankets on the account).

If the new credentials belong to a different account than the original setup, re-authentication is aborted to prevent accidental account switching.

## Entities

Each connected mattress pad creates the following entities, named after the device (a device is typically one side of the bed, e.g. "Left Side"):

| Entity | Type | Example entity ID | Description |
|--------|------|-------------------|-------------|
| **Body Zone** | Select (0–9) | `select.left_side_body_zone` | Heating level for the body zone. `0` is off. |
| **Feet Zone** | Select (0–9) | `select.left_side_feet_zone` | Heating level for the feet zone. `0` is off. |
| **Timer** | Number (1–720 min) | `number.left_side_timer` | Session duration in minutes. Defaults to 60. |
| **Remaining Time** | Sensor (seconds) | `sensor.left_side_remaining_time` | Time remaining in the current heating session. |
| **Stop** | Button | `button.left_side_stop` | Immediately stops the active heating session. |
| **Schedule …** | Switch | `switch.left_side_schedule_mon_fri_23_00_03_00` | One per heating schedule; switches it on or off. Attributes list the days and periods. |
| **Schedule** | Calendar | `calendar.left_side_schedule` | Your enabled heating schedules as weekly repeating events. You can add, edit and delete events here and the changes are saved to your Beurer account (see [Editing schedules from the calendar](#editing-schedules-from-the-calendar)). On while a heating period is in progress. |
| **Energy (latest day)** / **Cost (latest day)** | Sensor | `sensor.left_side_energy_latest_day` | Usage reported for the most recent day (kWh, and cost in your Home Assistant currency). |
| **Energy (this month)** / **Cost (this month)** | Sensor | `sensor.left_side_energy_this_month` | Total for the latest month with data. |
| **Electricity tariff** | Number (per kWh) | `number.left_side_electricity_tariff` | The price per kWh used for the cost figures. Setting it updates your Beurer account. |
| **Firmware** | Sensor (diagnostic) | `sensor.left_side_firmware` | Installed firmware; the `available_firmware` attribute shows the latest one. Shows "unknown" if Beurer's servers don't report a version for your device. |
| **Firmware update** | Binary sensor (diagnostic) | `binary_sensor.left_side_firmware_update` | On when Beurer has a newer firmware. Install it from the Beurer app (Bluetooth). |
| **Active device** | Binary sensor (diagnostic) | `binary_sensor.left_side_active_device` | On when this is the device selected in the Beurer app. |
| **Set as active device** | Button (config) | `button.left_side_set_as_active_device` | Makes this the device selected in the Beurer app. |

Changing a zone level or timer starts (or updates) a heating session on the device. The **Stop** button sets both zones to 0 and ends the session.

## Dashboard Card (Lovelace)

A visual card is bundled with the integration as `custom:beurer-cosynight-card`. No extra Lovelace cards or manual resources are required.

It provides:

- Bed-shaped layout: headboard, a pillow per side, quilted mattress zones, and each side's timer built into the turned-down duvet at the foot
- Zones placed on the bed by side and area — left/right columns, body zones above feet zones
- Current level for each zone (0–9), with a heat meter and a warm glow that tracks the level
- Multiple ways to change levels:
	- +/- buttons for quick level stepping
	- Per-zone dropdown for direct level selection
	- Timer duration, remaining time and stop, per side
- **GUI configuration** — configure zones and timer entities in the visual dashboard editor

### Setup

1. **Restart Home Assistant** after installing/updating the integration (to load and auto-register the bundled card).

2. Create a new card on your dashboard:
   - Click **+ Create card**
   - Type: `custom:beurer-cosynight-card`
   - Click the card to open the **visual editor** and configure:
     - Card title
     - Layout (bed or plain tiles)
     - Zone names & entity IDs
     - Timer, remaining-time and stop entities (optional)

3. Alternatively, use YAML config (paste into a Manual card):

```yaml
type: custom:beurer-cosynight-card
title: Beurer CosyNight
layout: bed # "bed" (default) or "plain" for unstyled tiles
zone_label: name # "name" (default) or "type" to show just "Body" / "Feet" on the zones
show_pillow_label: true # the timer/device name (or Left / Right) on the pillows (default true)
show_pillow_timer: true # countdown / next duration on the pillows (default true)
zones:
  - name: Left Body
    entity: select.left_side_body_zone
    colour_style: body
  - name: Right Body
    entity: select.right_side_body_zone
    colour_style: body
  - name: Left Feet
    entity: select.left_side_feet_zone
    colour_style: feet
  - name: Right Feet
    entity: select.right_side_feet_zone
    colour_style: feet
timers:
  - name: Left Side
    timer_entity: number.left_side_timer
    timer_sensor_entity: sensor.left_side_remaining_time
    stop_button_entity: button.left_side_stop
  - name: Right Side
    timer_entity: number.right_side_timer
    timer_sensor_entity: sensor.right_side_remaining_time
    stop_button_entity: button.right_side_stop
```

### Layout notes

- Each zone is placed on the bed from its config: the **side** comes from `left`/`right` in the zone name (or an explicit `side: left` / `side: right`), and the **row** comes from `colour_style` — `body` zones sit below the pillows, `feet` zones at the foot of the bed.
- Zones with no side in their name are spread across the columns in config order.
- Timers sit in the duvet fold at the foot of the bed, in the column of the side they control. A timer's side comes from, in order: an explicit `side: left` / `side: right` (the **Side** dropdown in the editor), `left`/`right` in its name, then `left`/`right` in any of its entity IDs. A timer with no hint goes to the side that has the fewest timers, so a second timer lands on the other side of the bed.
- A timer row only appears on the card once it has an entity (the editor keeps empty rows so you can fill them in).
- `timer_entity` accepts the `number` timer entity; the card offers duration presets within the entity's own min/max. A `select` entity is still accepted (as `timer_entity` or the older `timer_select_entity`) for custom setups.
- Set `layout: plain` if you would rather have simple tiles without the bed frame, pillows and duvet.

Find your entities under **Settings → Devices & Services → Beurer CosyNight**.

## Services

### `beurer_cosynight.quickstart`

Start heating with explicit body and feet zone levels in a single API call. This is the preferred method for automations that need to set both zones simultaneously, as it avoids race conditions from concurrent zone updates.

| Parameter | Required | Description |
|-----------|----------|-------------|
| `device_id` | Yes | The HA device ID of the Beurer CosyNight device. |
| `body` | Yes | Heating level for the body zone (0–9). |
| `feet` | Yes | Heating level for the feet zone (0–9). |
| `timer` | No | Session duration in minutes (1–720, i.e. up to 12 hours). Defaults to 60. |

**Example automation:**

```yaml
- action: beurer_cosynight.quickstart
  data:
    device_id: your_device_id_here
    body: 3
    feet: 3
    timer: 90
```

**Why use quickstart instead of zone selects?** Calling `select.select_option` on the body and feet zones sequentially sends a separate API request for each, and the second can race with the first, overwriting the body setting. The quickstart service sets both zones in a single request. Both paths take the same per-device lock to prevent interleaving with other operations.

### Schedules

Schedules are the weekly heating plans from the Beurer app. Every schedule shows
up as a switch; the switch's attributes (`timetable_id`, `weekdays`, `body`,
`feet`) describe it.

#### `beurer_cosynight.set_timetable`

Creates a schedule for a device, or replaces an existing one when you pass its
switch as `entity_id`. Each period sets the body and feet level (0–9) between
two times; a period may run past midnight.

```yaml
action: beurer_cosynight.set_timetable
data:
  device_id: <device>
  weekdays: [mon, tue, wed, thu, fri]
  slots:
    - { start: "22:00", end: "23:30", body: 6, feet: 6 }
    - { start: "23:30", end: "06:30", body: 3, feet: 4 }
  active: true            # optional
```

#### Editing schedules from the calendar

The **Schedule** calendar (`calendar.<device>_schedule`) shows each heating
period as an event that repeats weekly, and edits made there are saved to your
Beurer account. Schedules that are switched off aren't shown.

- **Title:** `Body 6, Feet 4` (levels 0-9). A zone you leave out is set to 0, and a
  bare number such as `5` sets both zones.
- **Repeat:** must be weekly, on the days you choose. Intervals, end dates and
  counts can't be stored by Beurer, and neither can one-off events.
- **Times:** local Home Assistant time, shorter than 24 hours; a period may run past
  midnight. Periods in one schedule can't overlap.
- **Editing and deleting:** work on the whole repeating event ("all events").
  Changing a single occurrence, or "this and following", is refused. Deleting the
  last period of a schedule deletes the schedule. Moving one period of a
  multi-period schedule to different days splits it into its own schedule.

#### `beurer_cosynight.delete_timetable`

```yaml
action: beurer_cosynight.delete_timetable
data:
  entity_id: switch.left_side_schedule_mon_fri_22_00_06_30
```

#### `beurer_cosynight.set_all_timetables_active`

Switches every schedule on the account on or off (`active: true | false`).

### Device management

| Service | Fields | Description |
|---------|--------|-------------|
| `beurer_cosynight.rename_device` | `device_id`, `name` | Renames the device in your Beurer account (the app shows the new name too). |
| `beurer_cosynight.set_active_device` | `device_id` | Selects the device in the Beurer app. |
| `beurer_cosynight.remove_device` | `device_id` | Removes the device from your Beurer account. It has to be paired again in the app to use it. |

### What stays in the Beurer app

Adding a new device (Wi-Fi/Bluetooth pairing) and installing firmware both need
a Bluetooth connection to the mattress cover, so they can't be done from Home
Assistant.

## Development

```bash
pip install -r requirements-dev.txt
pytest
```

## Credits

Based on https://github.com/damonkohler/home-assistant-beurer-cosynight

## License

[Apache 2.0](LICENSE)
