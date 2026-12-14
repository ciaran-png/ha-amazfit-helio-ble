# Bench Capture & Verification Methodology — Amazfit Helio Strap (`A2445`)

This document records the reproducible five-stage bench procedure used to verify the Amazfit Helio Strap's BLE advertisement structure, GATT services, Zepp OS multiplexed endpoints, multi-central *Heart Rate Broadcast* mode, and standalone local `NIST B-163` ECDH session on hardware (`Model A2445`, `HW 0.132.27.2`, `FW 3.3.6.5`).

---

## Stage 0 — Out-of-Box Factory Shelf-Sleep Baseline
1. Scan passively for 45 seconds before connecting the 5 V magnetic charging puck:
   ```bash
   python3 tools/helio_ble_probe.py scan --duration 45 --out .local-stage0-shelf.jsonl
   ```
2. **Result:** `0` BLE packets emitted; the strap ships radio-dark in deep shelf-sleep.

## Stage 1 — Magnetic Charger Wake & Unpaired GATT Discovery
1. Seat the Helio Strap onto a powered 5 V USB magnetic charging puck (before opening or pairing in the Zepp mobile app).
2. **Result:** First `0x0157` BLE advertisement appears `~10.9 s` after charger contact (`~1.79 s` cadence, advertising service `0xFEE0` and local name `"Amazfit Helio Strap"`).
3. Dump the unpaired GATT table:
   ```bash
   python3 tools/helio_ble_probe.py gatt --out .local-stage1-unpaired-gatt.json
   ```
4. **Result:** Standard `0x180F` / `0x2A19` Battery Level and `0x180A` Device Information (`Amazfit`, `HW 0.132.27.2`, `FW 3.3.6.5`, PnP ID `01 57 01 9d 00 03 01`) are readable without pairing or authentication.

## Stage 2 — Mobile HCI Capture (`.pklg`) During Pairing & Feature Exercise
1. Record iOS Bluetooth HCI traffic while pairing the strap (`Band → The Band Has No Screen`), toggling **Heart Rate Broadcast** (`OFF → ON`), triggering **Find Device** vibration (`start → stop`), and syncing the dashboard:
   ```bash
   python3 tools/helio_ble_probe.py sniff-ios --duration 240 --pklg .local-stage2.pklg
   python3 tools/helio_ble_probe.py parse-pklg .local-stage2.pklg
   ```
2. **Result:** Exposes `0x03` chunked multiplexer traffic on `00000016` (TX) / `00000017` (RX), `Endpoint 0x001A` haptic control (`0x01` capabilities → `0x03` start → `0x06` stop), `Endpoint 0x0022` 105-byte daily exertion float32 summary, and `Endpoint 0x004B` + `00000005` ring-buffer transfers (`0x01` wearing/intensity, `0x13` auto-stress, `0x4C` `zlib` 1-second HR log).

## Stage 3 — Simultaneous Multi-Central *Heart Rate Broadcast* Check
1. With *Heart Rate Broadcast* enabled and the strap worn on the wrist while still connected to a phone, connect a second BLE central:
   ```bash
   python3 tools/helio_ble_probe.py gatt --listen-hr 20
   ```
2. **Result:** Concurrent `0x2A37` notifications stream live BPM (and RR-intervals when present) alongside `0x2A19` battery % without dropping the phone connection and without requiring an `auth_key`.

## Stage 4 — Standalone Zero-App `NIST B-163` Session & `2.5 s` Wrist Haptic Verification
1. Terminate the mobile app so the `0xFEE0` link is free, set `HELIO_AUTH_KEY` to the device's 16-byte pairing key, and run:
   ```bash
   HELIO_AUTH_KEY="000102030405060708090a0b0c0d0e0f" \
     python3 tools/helio_ble_probe.py live-session --buzz --duration 15
   ```
2. **Result:** Completes mutual `Endpoint 0x0082` `B-163` ECDH authentication in `< 1.0 s`, enumerates all `28` endpoints via `0x0000`, reads live 21-byte battery state (`0x0029`), 32-bit steps/distance/calories (`0x0016`), streams 1 Hz wrist BPM (`0x001D` + `0x2A37`), and delivers a `2.5 s` encrypted wrist haptic buzz (`0x001A`).

## Stage 5 — Home Assistant Integration Verification
Deploy `custom_components/amazfit_helio_ble` to Home Assistant and confirm all entities populate over local Bluetooth / ESPHome `bluetooth_proxy` nodes:
- `sensor.amazfit_helio_strap_heart_rate`, `sensor.amazfit_helio_strap_hrv_rmssd`, `sensor.amazfit_helio_strap_resting_heart_rate_baseline`
- `sensor.amazfit_helio_strap_stress_score`, `sensor.amazfit_helio_strap_daily_exertion`
- `sensor.amazfit_helio_strap_steps`, `sensor.amazfit_helio_strap_distance`, `sensor.amazfit_helio_strap_active_calories`
- `sensor.amazfit_helio_strap_movement_intensity`, `sensor.amazfit_helio_strap_activity_state`
- `sensor.amazfit_helio_strap_battery`, `sensor.amazfit_helio_strap_last_charge_level`, `sensor.amazfit_helio_strap_signal_strength`
- `binary_sensor.amazfit_helio_strap_worn_on_wrist`, `binary_sensor.amazfit_helio_strap_asleep`, `binary_sensor.amazfit_helio_strap_charging`, `binary_sensor.amazfit_helio_strap_in_bluetooth_range`
- `button.amazfit_helio_strap_vibrate_wrist` (`2.5 s` buzz), `button.amazfit_helio_strap_sync_now`, `switch.amazfit_helio_strap_continuous_1_hz_stream`

## Stage 6 — Overnight Per-Minute Log Check (`0x004B` / `0x01`)
1. Wear the strap overnight with **Continuous 1 Hz Stream** on.
2. In the morning call the `amazfit_helio_ble.dump_sensor_log` action (Developer Tools → Actions) with `hours` reaching back past bedtime. Each call returns one contiguous run of minutes (`first_unit_at`, `declared_units`, `raw_hex` and a `category_histogram`); call again from the end of a run until the present is reached.
3. **Result (two nights, 2,840 minutes on `FW 3.3.6.5`):** every minute the strap logged as sleep carries low nibble `0x8` in the category byte (`0x78`, sometimes `0x58` / `0x68` for the first minute or two of a run), `0x40` minutes are brisk movement and never sleep, and each `0x001D` sleep or wake push lands two to three seconds after the end of the first minute whose flag changed.
