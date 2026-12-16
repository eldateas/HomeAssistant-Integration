# Easywave Integration Changelog

## 0.9.0 — Silent neo actuators and sensors become unavailable

### Added
- A learned Easywave neo actuator is queried once every 15 minutes. The timer
  is not registered when none is learned. A receiver that does not answer
  becomes unavailable. A NOTIFY-STATE telegram or a successful manual command
  makes it available again. The card stays locked while it is unavailable;
  a service call still sends the command when the RX11 is connected.
- An Easywave neo sensor becomes unavailable when twice the next-telegram
  interval from its last measurement passes with no new telegram. One missed
  interval is still available. A later measurement makes the sensor available
  again. A dead RX11 does not count as a missing sensor.

### Fixed
- Learning waits on the receive the listener already holds, so a second
  receive cannot supersede it. A disconnect wakes that wait instead of
  holding the RX11 until the learn timeout. A second learning session is
  rejected while the first one still has the stick.
- A receive that returns nothing backs off while the stick still reports
  connected, and marks the RX11 offline when it does not.
- Setup confirmation checks the selected USB serial, so another RX11 on the
  same port is not accepted.
- Transmitter learning ignores low-battery and learn-control telegrams.
- Target triggers follow area and group changes, and only entities that
  support the selected trigger can fire it.
- Setup waits until the RX11 connects, and refuses to enable the radio until
  Home Assistant has a country. A missing country and a forbidden frequency
  are separate repair issues. Changing the country reloads the integration.
- Gateway connect and disconnect events come from the coordinator, including
  when the gateway sensor is disabled. Reconnect polling stays active, and a
  successful reconnect is logged. Reception starts only after entities have
  restored their state.
- A one-button transmitter keeps the learned button. A neo sensor without
  temperature or humidity is rejected. USB discovery matches VID and PID only.
  The device registry does not store the placeholder serial `unknown`.
- Child devices share one entity base. Telegram dispatch and radio commands
  live beside the coordinator. Unused receiver-kind and index helpers are gone.
- Button, button-release and battery events keep firing after every entity
  of a configured transmitter or neo sensor is disabled. The listener stays
  open for configured transmitters, neo sensors and neo actuators. Battery
  events come from the coordinator, so a restored warning is not emitted again
  and a live reading is not emitted twice.
- Device lookups use `async_get_device_by_identifier` with the config entry id.
  Device triggers read `config_entry_id`. The deprecated `async_get_device` and
  `config_entries` warnings stop. Behavior stays the same through Home Assistant
  2027.8.

### Changed
- The Marketplace can list Easywave under wireless protocols, with connectivity
  `rf` and `serial`.
- Installation steps in the repository README stay on GitHub and are left out
  of the Marketplace page.

## 0.8.4 — Dead RX11 link no longer stalls Home Assistant

### Fixed
- Requires `easywave-home-control==0.4.5`. A disconnect while the health check
  is still in flight no longer waits on the dead port. Home Assistant stays
  responsive and the RX11 goes offline.
- Disconnect warnings name the port, for example
  `[port=…] Lost connection to RX11, entering offline mode`.

## 0.8.3 — Health check no longer freezes Home Assistant

### Fixed
- Requires `easywave-home-control==0.4.3`. A disconnect while the library
  health check (`PING_RCV`) is in flight finishes locally. Home Assistant
  stays responsive and the RX11 goes offline instead of stalling the event loop.

## 0.8.2 — Diagnostic battery

### Changed
- Installation is described through **Settings → Marketplace**.
- Easywave transmitter and neo sensor battery entities are diagnostic again.
  **Battery low** and **Battery normal** stay available as device triggers.

## 0.8.1 — Battery migration on the registry restore index

### Fixed
- Moving an enum battery sensor onto the binary sensor reads the restored
  state through the current Home Assistant index. Setup no longer fails when
  restored states are stored by entity registry id.

## 0.8.0 — Receiver state, neo updates, and RX11 port resolution

### Fixed
- A battery-low telegram (function byte 0x80) updates only the battery
  state. It is no longer handled as a press of button A.
- Easywave transmitters and neo sensors expose battery as a binary sensor
  with device class Battery. The device page shows it as the battery icon,
  and Home Assistant offers the standard low/normal triggers. A low flag is
  applied immediately. Clearing it takes two readings that are not low.
  An existing enum battery sensor (`ok` / `low`) is replaced by
  `binary_sensor` with the same object id. Its name, area, icon, and history
  move with it. Automations that watched `low` or `ok` need `on` or `off`.
- Easywave neo sensor measurements are applied again. The 0.4.2
  `should_ignore` flag was dropping the telegram, so temperature and humidity
  stayed on the last restored value. Replacing the RX11 port no longer
  reports a disconnect for the stick that was just opened.
- The RX11 port is resolved from the Home Assistant USB scan, including an
  ESPHome proxy. The stored USB serial is preferred. If that stick is gone
  and only one other compatible RX11 is present, that stick is used.
- Child devices link to the gateway with `via_device_id` when
  `DeviceRegistry.async_get_or_create` accepts it (Home Assistant 2026.11)
  and with the identifier tuple on 2026.7. Passing only `via_device_id`
  aborted entity setup on 2026.7, so configured devices were never created.
- Each Easywave neo device queries its own state once per connection, after
  its entities exist. Switches and dimmers use mode 0 for the whole device.
  Covers query each channel mode they need, and stop after the first mode
  that gets no answer. A missing actuator is capped at 2s instead of the
  generic 5s request timeout, and is not asked again per channel. The
  telegram listener stays paused for that burst.

### Changed
- Minimum Home Assistant version is 2026.11.0.
- Easywave receiver switches, heating receivers, and covers keep their last
  on/off, open/closed, or stopped state. With no stored state they stay
  unknown, and toggle still sends a command.
- A stopped cover keeps its last open/closed value, so toggle still has a
  direction after a restart.
- Cover open and close update the state only when the button command was sent.
- Requires `easywave-home-control==0.4.2` and the `usb` integration. Port
  discovery uses the Home Assistant USB scan and `serialx`; `pyserial` is no
  longer a direct requirement. The telegram listener waits until a telegram
  arrives or it is cancelled, and a timed-out listen is released by the
  library. The neo battery binary sensor follows the Table 6 battery flag.

## 0.7.11 — Transmitter trigger filtering and On/Off / Open/Close state triggers

### Fixed
- Transmitter trigger lists are filtered by entity features again, so impulse
  devices no longer show all four buttons plus gateway-connected.
- On/Off transmitters expose **Turned on** / **Turned off** (DE: Eingeschaltet /
  Ausgeschaltet) instead of button-press triggers.
- Open/Close transmitters expose **Opened** / **Closed** (DE: Geöffnet /
  Geschlossen); 3-button covers also expose **Stopped**.

### Changed
- German trigger labels: **Taste A–D betätigt**, **Nicht betätigt**,
  **Gateway verbunden** / **Gateway getrennt**, plus the state trigger names above.

## 0.7.10 — Default names use FD index for receivers

### Changed
- Suggested names for Easywave and Easywave neo receivers use the FD-serial
  index (1-based), e.g. ``Easywave Receiver 5`` / ``Easywave neo Switch 3``.
- Transmitters and neo sensors remain sequentially numbered by device count.

## 0.7.9 — Clear EWB NFILTER before learn and restore

### Fixed
- Neo learn / reconnect now clears the EWB receive filter before
  `EWB_ADD_NFILTER` (HACS 0.6 behaviour), avoiding ``ERR_FILTER_OUT_OF_MEM``
  when many neo gateway serials were restored without clearing.
- After saving a newly learned neo actuator, filters are restored with the
  telegram listener suspended so rebuild does not race with ``EWB_RCV``.

## 0.7.8 — Independent EW / EWB FD-serial pools (128 each)

### Fixed
- Neo actuator learning no longer fails with a generic timeout when many devices
  are already configured: `EWB_GET_FD_SERIAL` runs only after the telegram
  listener is suspended, and free indices with unreadable serials are skipped.
- Easywave receiver learning allocates from `EW_GET_FD_SERIAL` indices **0–127**
  (was incorrectly allowing 0–255).

### Changed
- EW receivers and EWneo actuators each have an independent pool of **128**
  factory-serial indices (`0–127`). Transmitters and neo sensors do not consume
  these slots. Existing stored indices and entity IDs are unchanged.

## 0.7.7 — Sensor Table 6 scaling (library 0.3.5)

### Changed
- Requires `easywave-home-control==0.3.5` — sensor telegrams (`EWB_RCV` type 2) use RX
  Spec **Table 6** only: type 4 = temperature (`n/20` K → °C), type 5 = humidity
  (`100·n/4095` %, rounded to **1 decimal place**). Same on RX11 and RX21/RX22.
- Humidity entity `suggested_display_precision = 1`

## 0.7.6 — Neo actuator command and restore fixes

### Changed
- Requires `easywave-home-control==0.3.1` (dual/quad motor summary exposes `position`).

### Fixed
- Dual/quad neo **switches**: send `MultiSwitchChangeCommand` on mode 0 (was `SwitchChangeCommand`).
- Dual/quad neo **motors**: send `MultiMotorMoveCommand` on mode 0; read position from mode-0 summary via library 0.3.1.
- Neo switch/dimmer **state restore** after restart: query mode 0 once entities exist (coordinator bulk restore ran too early).
- Motors keep full-mode restore (`0` / `2` / `10` / `18` / `26`) for **runtime measurement** (`SET_POSITION`).
- Gateway status sensor: use `async_listen` for `homeassistant_started` to avoid “Unable to remove unknown job listener” on unload.

## 0.7.5 — Area selection when learning devices

### Added
- Optional **area** picker on the learn confirm step for transmitters, neo sensors, receivers, and neo actuators.
- Best-effort preselection when Home Assistant provides an area in the flow context (e.g. add from an area).

### Changed
- The chosen area is applied once via the **device registry**; it is **not** stored in `CONF_DEVICES` bucket data, so HACS→CORE storage stays schema-compatible.

## 0.7.4 — Clean delete for integration and subentries

### Fixed
- Deleting the integration or a device-bucket subentry no longer revives devices from archived JSON under `config/easywave/migrated/`.
- Removed devices are purged from recorder/logbook history, removed from the device registry, and not restored from registry tombstones.

### Changed
- One-shot JSON migration sets `json_migration_done` on the hub entry after the first run.
- Removing the integration deletes the `config/easywave` data directory (live + migrated archives).

## 0.7.2 — Device info, translations, and delete cleanup

### Fixed
- Crash on setup under Home Assistant **2026.3.x**: `ConfigEntry.get_subentries_of_type` does not exist yet (added later). Use a compatible iterator over `entry.subentries` so migration and device buckets work on the advertised minimum version.
- Receiver operating-mode menu texts no longer use developer jargon (“Optimistic …”); wording matches **0.6.x** again (DE/EN/FR).
- Receiver learn flow again shows the prepare → send Code A → LED acknowledgement steps for **all** receiver kinds (was skipping straight to naming).

### Changed
- Device **model** strings in the device info panel match **0.6.10** again (localized type designation, e.g. `Easywave Empfänger, EIN/AUS`). Radio serial numbers are not shown on child devices.
- Manufacturer label (“von Eldat” / “by ELDAT”) is no longer set on child devices.

### Added
- When deleting a device via the three-dot menu, **recorder/logbook history** for that device’s entities is purged (`keep_days: 0`), as in 0.6.10. Storage remains CORE-compatible.

## 0.7.1 — Fix 0.6.10 hub upgrade

### Fixed
- Config entry **VERSION** set to **2** (same as HACS 0.6.x). VERSION 1 rejected existing hubs with “version higher than current”, so the RX11 never loaded and JSON→subentry migration never ran.
- Hub unique_id `rx11_*` normalized to CORE-style `easywave_*`.
- JSON migration can recover devices from `config/easywave/migrated/` if live JSON was already archived.

## 0.7.0 — CORE storage architecture (breaking)

### Breaking changes
- Device persistence moved from JSON files (`registered_devices.json` / `managed_devices.json`) to **Home Assistant config subentries** (CORE-compatible bucket model).
- Entity unique IDs are now **serial-stable** (`transmitter_{serial}_…`, `receiver_{serial}_…`, `ewneo_*_{serial}_…`). Automations and device triggers must be recreated.
- Protocol stack is now the PyPI library `easywave-home-control` (in-tree `transceivers/` removed).

### Migration
- On first setup after upgrade, existing devices are imported from JSON into subentries once.
- Legacy JSON files are archived under `config/easywave/migrated/`.
- A repair issue reminds you to recreate automations/triggers.

### Features (parity with previous HACS device surface)
- Subentry buckets: transmitter, neo sensor, **receiver**, **neo actuator**
- Platforms: sensor, binary_sensor, button, switch, light, cover, device triggers
- EW receivers: impulse, switch, cover, motor, heating, universal
- EWneo actuators: switch / dimmer / motor (1/2/4 channel)
- Expanded transmitter config flow (1/2/3-button operating types, grouping, switch mode)

### Requirements
- `easywave-home-control==0.3.0`
- `pyserial==3.5`
