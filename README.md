<h1 align="center">Amazfit Helio Strap — Local BLE for Home Assistant</h1>

<p align="center">
  <b>100% local Bluetooth Low Energy integration for the screenless Amazfit Helio Strap (<code>Model A2445</code>)</b><br>
  <sub>Zero cloud polling (one optional Zepp sign-in at setup) · Zero subscription · Works directly over Home Assistant Bluetooth & ESPHome BLE Proxies</sub>
</p>

<p align="center">
  <img alt="Home Assistant" src="https://img.shields.io/badge/Home%20Assistant-local__push-41BDF5">
  <img alt="BLE" src="https://img.shields.io/badge/BLE-Zepp%20OS%20%2B%20GATT-18BCF2">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-2ea44f">
</p>

<p align="center">
  <img src="docs/images/card-demo.png" width="420" alt="The Helio Strap card with invented data: heart rate 74, a 30 minute heart rate line, steps, stress and calories">
  <br>
  <sub>The card that comes with the integration, shown with invented data.</sub>
</p>

<p align="center">
  <img src="docs/images/ha-device-page.png" width="380" alt="The Amazfit Helio Strap device page in Home Assistant: Worn on Wrist, Asleep, Charging, Vibrate Wrist, Heart Rate, Resting Heart Rate Baseline, Stress Score, Daily Exertion, Steps, Distance, Active Calories, Movement Intensity, Activity State and Battery">
  <br>
  <sub>The strap's device page in Home Assistant, read straight off the strap over local Bluetooth.</sub>
</p>

## Highlights

- **50 local entities (41 enabled by default) read over local Bluetooth, with no subscription:** Live Heart Rate (`bpm`), Resting Heart Rate Baseline, Auto-Stress Score (`1–100`), Daily and 7-Day Exertion Score, 32-bit Steps, Distance (`m`/`ft`), Active Calories (`kcal`), Wrist Movement Intensity, Activity State (`enum`), **Worn on Wrist** detection, **Sleep-Onset / Wake** binary sensor, Battery %, Charging state, Last Charge %, **Silent Wrist Haptic Vibration** (`button`), plus opt-in BLE RSSI, `0x2A37` RR-interval HRV (`RMSSD ms`) and an experimental Blood Oxygen sensor.
- **The strap's own settings, from Home Assistant:** switch its blood oxygen, breathing, stress and heart health monitoring on or off, and choose how often it measures the heart rate. See [The strap's own settings](#the-straps-own-settings).
- **Your night, from the strap itself:** sleep score, light, deep, REM and awake minutes, when you fell asleep and woke up, and skin temperature, breathing rate and HRV over the night.
- **Two flexible operating modes:**
  1. **Full Standalone Zepp OS Mode (16-byte `auth_key`, zero phone app required):** Authenticates locally over BLE using **NIST `B-163` (`sect163r2`) Elliptic-Curve Diffie-Hellman + `AES-128-ECB`** (`Endpoint 0x0082`) to unlock all 50 entities, sleep/wake events, and silent wrist haptics.
  2. **Zero-Key Broadcast Mode (no `auth_key` required):** Turn on *Heart Rate Broadcast* in Zepp once and choose **Heart rate and battery only** at setup — Home Assistant reads standard `0x180F` Battery % and streams `0x180D` / `0x2A37` live BPM & RR-interval HRV **simultaneously alongside your phone**.
- **Battery-conscious polling + on-demand 1 Hz streaming:** Defaults to periodic polling (every 3 minutes) and reads the strap's internal `zlib`-compressed 1-second heart-rate ring buffer (`0x004B` / `0x4C`) non-destructively (`0x03 0x00`) with CRC-32 verification. Flip **`Continuous 1 Hz Stream`** **ON** anytime during workouts, desk sessions, or bedtime for real-time 1 Hz BPM & instant `0x001D` sleep-onset push triggers *(while it is ON, Home Assistant holds the strap and the Zepp app cannot sync: see [Using the Zepp app as well](#using-the-zepp-app-as-well))*.
- **Keeps recording away from home, and the gap is filled in:** The strap writes one record per minute to its own memory with nothing connected. Back in range, with an `auth_key`, its counters catch up and the minutes Home Assistant missed are written into its history. See [Away from Home Assistant](#away-from-home-assistant).

---

## Installation

### Option 1: Marketplace or HACS (Recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ciaran-png&repository=ha-amazfit-helio-ble&category=integration)

From Home Assistant 2026.11 on, the **Marketplace** replaces HACS:

1. Go to **Settings → Marketplace** and search for **Amazfit Helio Strap**, or click the button above. Open it and choose **Install**.
2. If Home Assistant asks for a restart, restart it.

On earlier versions, with HACS:

1. Open **HACS** and search for **Amazfit Helio Strap**, or click the button above. Open it, then click **Download**.
2. Restart Home Assistant.

Your Helio Strap will then appear automatically under **Settings → Devices & services → Discovered** (or click **Add Integration → Amazfit Helio Strap**).

### Option 2: Manual Copy

Copy `custom_components/amazfit_helio_ble` into your Home Assistant `/config/custom_components/` directory and restart Home Assistant.

---

## Set up

1. Charge the strap and keep it near a Bluetooth adapter or proxy that can connect.
2. Open **Settings > Devices and services**. The strap shows up under **Discovered**. Choose **Add**.
3. Pick one of three ways:
   - **Sign in to Zepp once (recommended).** Enter the email and password you use in the Zepp app. Home Assistant signs in, reads your strap's key, signs out, and forgets the password. It then checks the key with the strap before saving anything. This turns on every sensor.
   - **I already have the key.** Paste the 32-character key from Gadgetbridge or [`huami-token`](https://codeberg.org/argrento/huami-token). It is checked with the strap the same way.
   - **Heart rate and battery only.** No key. Turn on **Heart Rate Broadcast** for the strap in the Zepp app.
4. Last, Home Assistant offers to put the strap's card on a dashboard. Pick one, or **Not now**. The done screen says where the card went. Only dashboards you have edited yourself are offered, so a dashboard Home Assistant builds for you is never replaced. The card is added at the end of that dashboard's first view that can hold cards, and nothing else on the dashboard is changed.

To add or change the key later, open the integration, then the three-dot menu on the row with the gear, and choose **Reconfigure**. If the strap stops accepting its key (for example after pairing it again in the Zepp app), Home Assistant asks you to fix it with the same three choices. Nothing needs to be removed and added again.

**Options** (the gear on the same row): **Live heart rate every second** does the same as the `Continuous 1 Hz Stream` switch, and **Check in every** sets how often everything else is read from the strap, from 30 to 3600 seconds (180 by default).

**About the Zepp sign-in.** This is the only time the integration talks to the internet, and only if you pick it.
- Only the strap key is kept. The email, password and account tokens are used once, sent only to Zepp's own servers, and never saved, logged or shown in diagnostics.
- It works for Zepp accounts with an email and password. If you sign in to Zepp with Google or Apple, add a password to your account in the Zepp app, or paste the key instead.
- It uses the sign-in steps documented by [`huami-token`](https://codeberg.org/argrento/huami-token) (MIT, Kirill Snezhko), written again here for Home Assistant. If sign-in stops working, paste the key instead. After a sign-in from Home Assistant, the Zepp app on your phone may ask you to sign in again.
- This is not an official Zepp interface. Use it at your own discretion. If you prefer not to use it, paste the key instead.

---

## The dashboard card

<p align="center">
  <img src="docs/images/card-demo.png" width="480" alt="Demo of the Helio Strap card with invented data: heart rate 74 with a pulsing heart, a 30 minute heart rate line, steps, stress and calories, awake and on wrist, and Buzz wrist, Sync now and Live buttons">
  <br>
  <sub>Demo with invented data, from a test Home Assistant. Not a real strap or a real person.</sub>
</p>

The integration brings its own card. There is nothing to download. When you add a strap, it adds the card to **Settings > Dashboards > Resources** by itself (one entry, updated on each version, removed with the last strap). A strap that is only shown in Discovered, ignored, or not finished in the setup dialog changes nothing there. If your resources are set in YAML, it loads the card another way instead.

If you chose a dashboard during setup, the card is already on it. To add it yourself:

1. Open a dashboard, choose **Edit**, then **Add card**. It opens on **By entity**.
2. Pick any of the strap's sensors. The cards for it appear on the right: scroll down past **Suggestions** to **Helio Strap** under **Community**, and choose it. Or choose **By card** and search for **Helio Strap**.
3. The card finds the strap by itself. If you have more than one, pick it under **Strap**.

**When to refresh.** A browser tab reads the card list once, the first time it shows a dashboard. If the tab showed a dashboard (or was opened at the main address, which starts on one) before the strap was set up, refresh it once. A tab that stayed in Settings until setup finished needs no refresh. With resources set in YAML, a tab opened before the first strap was added needs one refresh.

What it shows:
- Heart rate, large, with a heart that beats along while the reading is fresh.
- A heart rate line for the last 15, 30, 60 or 120 minutes, read from Home Assistant's history, with your resting rate as a dashed line. Time the strap was off the wrist stays a gap. Time it was out of range is filled in once it is back, see [Away from Home Assistant](#away-from-home-assistant).
- Steps with distance, stress and active calories, then asleep or awake and on wrist.
- **Buzz wrist**, **Sync now** and a **Live** switch for heart rate every second.
- Tap any number to open its history.

If the strap was added without its key, the card shows heart rate and battery and a row that takes you to add the key. Parts that a strap does not report, or that you turned off, are left out instead of shown empty.

Settings in the card editor: **Strap**, **Name**, **Layout** (Full, or Compact for heart rate and battery only), **Heart rate history**, and **Hide the buttons**. In YAML:

```yaml
type: custom:amazfit-helio-card
device: <device id, picked for you in the editor>
layout: full          # or compact
trace_minutes: "30"   # 15, 30, 60 or 120
hide_actions: false
```

Notes:
- The card follows your theme, light and dark, and works in YAML dashboards too.
- "Configuration error" where the card should be means that page was open before the install. Refresh it. In the phone app, close the app fully and open it again.
- The heart rate line needs the History integration, which is on by default.
- Google Cast displays load dashboard resources, so the card should show there in the default setup. This has not been tried. With resources set in YAML, Cast does not get the card.
- After an update, restart Home Assistant and reload the browser once to get the new card.

---

## Entities (50 Total)

With an `auth_key`, on a strap that has all the settings described [below](#the-straps-own-settings). A setting the strap does not have gets no entity.

| Entity | Type | Unit / Class | Mode | Description |
|---|---|---|---|---|
| `Heart Rate` | `sensor` | `bpm` | Both | Live 1 Hz `0x2A37` stream or `0x4C` 1-second internal buffer |
| `HRV (RMSSD)` | `sensor` | `ms` | Both | Rolling 120 s RMSSD across `0x2A37` RR-intervals (disabled by default; `FW 3.3.6.5` sends BPM-only `0x2A37`) |
| `Battery` | `sensor` | `%` (`battery`) | Both | Live battery percentage (`0x2A19` / `0x0029`) |
| `In Bluetooth Range` | `binary_sensor` | `connectivity` | Both | Passive BLE presence across local adapters & ESPHome proxies |
| `Signal Strength` | `sensor` | `dBm` | Both | Passive BLE RSSI (diagnostic, disabled by default) |
| `Continuous 1 Hz Stream` | `switch` | config | Both | Toggle persistent 1 Hz stream vs. periodic battery-saver polling |
| `Pause for Phone App` | `switch` | config | `auth_key` | Leaves the strap to the Zepp app for 15 minutes, then turns itself off. See [Using the Zepp app as well](#using-the-zepp-app-as-well) |
| `Sync Now` | `button` | config | Both | Trigger immediate on-demand BLE poll |
| `Stress Score` | `sensor` | `1–100` | `auth_key` | On-device 5-minute automatic HRV stress score (`0x004B` / `0x13`) |
| `Daily Exertion` | `sensor` | load | `auth_key` | Cumulative daily aerobic + high-HR training load (`0x0022`) |
| `7-Day Exertion` | `sensor` | load | `auth_key` | The strap's own score for the last seven days: what each day added, less what has worn off since (`0x0022`) |
| `Resting Heart Rate Baseline` | `sensor` | `bpm` | `auth_key` | On-device resting heart rate baseline (`0x0022`) |
| `Steps` | `sensor` | `steps` | `auth_key` | 32-bit daily step count (`0x0016`) |
| `Distance` | `sensor` | `m` (`distance`) | `auth_key` | 32-bit daily distance (`0x0016`, auto-converts to `ft`/`mi` in HA) |
| `Active Calories` | `sensor` | `kcal` | `auth_key` | 32-bit daily active kilocalories (`0x0016`) |
| `Movement Intensity` | `sensor` | `0–255` | `auth_key` | Per-minute wrist accelerometer movement index (`0x004B` / `0x01`) |
| `Skin Temperature` | `sensor` | `°C` (`temperature`) | `auth_key` | Newest minute of the strap's skin temperature log (`0x004B` / `0x2E`); unknown while the strap is off the wrist. Skin on the wrist runs several degrees below body temperature |
| `Blood Oxygen` | `sensor` | `%` | `auth_key` | **Experimental, disabled by default.** Newest reading of the strap's blood oxygen log (`0x004B` / `0x25`), shown for up to an hour. The strap takes readings only while `Blood Oxygen Monitoring` is on. See [About blood oxygen](#about-blood-oxygen-experimental) |
| `Blood Oxygen Monitoring` | `switch` | config | `auth_key` | The strap's own setting for taking blood oxygen readings through the day. See [About blood oxygen](#about-blood-oxygen-experimental) |
| `Sleep Breathing Monitoring`, `High Accuracy Sleep Monitoring`, `Stress Monitoring`, `Activity Heart Rate Monitoring`, `Heart Health Monitoring`, `Automatic Activity Detection` | `switch` ×6 | config | `auth_key` | What else the strap measures by itself. See [The strap's own settings](#the-straps-own-settings) |
| `All-Day Heart Rate Interval` | `select` | config | `auth_key` | How often the strap measures the heart rate through the day |
| `Relaxation Reminder`, `Inactivity Reminder`, `Heart Health Quiet in Sleep` | `switch` ×3 | config | `auth_key` | **Disabled by default.** Reminders on the wrist, and quiet for one kind of alert during sleep |
| `High Heart Rate Alert`, `Low Heart Rate Alert`, `Low Blood Oxygen Alert` | `select` ×3 | config | `auth_key` | **Disabled by default.** From which value on the strap alerts on the wrist |
| `Sleep Score` | `sensor` | `1–100` | `auth_key` | The strap's own score for the last night (`0x004B` / `0x48`) |
| `Sleep Duration` | `sensor` | `min` (`duration`) | `auth_key` | Light, deep and REM sleep of the last night added up; the `stages` attribute lists every stage with its start and end |
| `Light Sleep`, `Deep Sleep`, `REM Sleep`, `Awake During Sleep` | `sensor` ×4 | `min` (`duration`) | `auth_key` | Minutes per stage in the last night, as the strap analysed it |
| `Fell Asleep`, `Woke Up` | `sensor` ×2 | `timestamp` | `auth_key` | Start and end of the last night |
| `Sleep Skin Temperature` | `sensor` | `°C` (`temperature`) | `auth_key` | Median skin temperature over the last night |
| `Sleep Breathing Rate` | `sensor` | `br/min` | `auth_key` | Average breathing rate over the last night (`0x004B` / `0x38`) |
| `Sleep HRV` | `sensor` | `ms` | `auth_key` | Average heart rate variability over the last night (`0x004B` / `0x49`) |
| `Activity State` | `sensor` | `enum` | `auth_key` | `charging_off_wrist`, `unworn`, `resting_awake`, `active`, `sleeping`, `unknown`; the strap's own per-minute code is in the `raw_category` attribute |
| `Worn on Wrist` | `binary_sensor` | boolean | `auth_key` | `on` when strap detects active skin/wrist wear |
| `Asleep` | `binary_sensor` | boolean | `auth_key` | `on` while the strap reports sleep: flips at once on the `0x001D` (`06 01` / `06 00`) push and is confirmed every poll by the sleep flag in the per-minute log |
| `Charging` | `binary_sensor` | `battery_charging` | `auth_key` | `on` when seated on the 5 V magnetic charging puck (`0x0029`) |
| `Last Charge Level` | `sensor` | `%` | `auth_key` | Battery percentage reached on last charge (`0x0029`) |
| `Vibrate Wrist` | `button` | action | `auth_key` | Fires a 2.5 s silent encrypted haptic buzz (`0x001A`) on your wrist |
| `Last Sync` | `sensor` | `timestamp` | Both | Time of the last successful read from the strap (diagnostic) |

---

### About the sleep sensors

- They show the newest night the strap has on file. The strap files a night some time after you wake up (a minute later on one morning, three hours later on another), and the integration looks for it every half hour. After a day without a main sleep the night before stays on show, so check `Woke Up` for the date. Daytime naps are not shown.
- After a restart of Home Assistant they are unknown until the strap is next read, and a night that ended more than about three days earlier is not picked up again.
- **Checked on one strap** (`FW 3.3.6.5`): on two nights the minutes of each stage add up to the strap's own totals, and 161 of the 167 minutes it marks awake are also awake in its minute-by-minute log.
- **Reported from a second strap** (`FW 3.27.0.1`, in [issue 1](https://github.com/ciaran-png/ha-amazfit-helio-ble/issues/1)): the sleep score, deep sleep, overnight HRV and breathing rate match the Zepp app closely. The author has not compared the numbers side by side with the Zepp app.
- These are wellness figures, not medical ones.

### The strap's own settings

The strap decides by itself what it measures and when it vibrates, by settings it keeps in its memory. With an `auth_key`, those whose meaning is known are entities on its device page, under *Configuration*. They show what the strap reports, and changing one changes it on the strap.

| Entity | Setting | What it does | In Home Assistant |
|---|---|---|---|
| `All-Day Heart Rate Interval` | `0x01` | How often the heart rate is measured through the day: continuously, every 1, 5, 10 or 30 minutes, or off | enabled |
| `Activity Heart Rate Monitoring` | `0x04` | Measures the heart rate more closely during activity | enabled |
| `High Accuracy Sleep Monitoring` | `0x11` | Uses the heart rate to follow sleep | enabled |
| `Sleep Breathing Monitoring` | `0x12` | Follows breathing during sleep, and is understood to be the switch for blood oxygen during sleep too | enabled |
| `Stress Monitoring` | `0x13` | Stress scores through the day | enabled |
| `Blood Oxygen Monitoring` | `0x31` | Blood oxygen readings through the day | enabled |
| `Heart Health Monitoring` | `0x21` | Understood to be the strap's heart rhythm measurement. Home Assistant shows no result of it | enabled |
| `Automatic Activity Detection` | `0x40`, workout group | The strap notices by itself that an activity has begun | enabled |
| `Relaxation Reminder` | `0x14` | Suggests a break when stress is high | disabled |
| `Inactivity Reminder` | `0x41` | Suggests to get up after sitting for long | disabled |
| `Heart Health Quiet in Sleep` | `0x22` | Understood to hold back heart health alerts during sleep | disabled |
| `High Heart Rate Alert`, `Low Heart Rate Alert`, `Low Blood Oxygen Alert` | `0x02`, `0x03`, `0x32` | From which value on the strap alerts | disabled |

- **Nothing changes by installing or updating.** Every setting stays as it is on your strap until you change it. *Enabled* and *disabled* above is about the entity in Home Assistant: a disabled one is on the device page among the disabled entities, and enabling it does not switch the setting on.
- **More measuring uses more battery** on the strap. This goes for a shorter heart rate interval and for each measurement you switch on.
- **How sure the names are.** Most are the ones the [Gadgetbridge](https://gadgetbridge.org) project uses for this service. `0x21`, `0x22` and the entry that `0x40` takes are named as the phone app is understood to use them. The strap's own lists of allowed values agree with the names that have one.
- **What was tried on a strap** (`FW 3.3.6.5`): `0x04`, `0x21`, `0x31` and switching `0x40` on. Each was accepted and read back. The others are written in the same way.
- **An entity appears once the strap has listed its setting,** at the first sync with the key. A strap without a setting has no entity for it, and the selects offer only the values the strap lists as allowed. If something you expect is missing, run the `amazfit_helio_ble.read_strap_settings` action (Developer Tools → Actions): it lists what your strap has, and it only reads. **Look through its answer before you attach it to an issue:** it holds personal settings, such as your goals and your heart rate zones, readable and in the hex.
- **Every change is checked.** Home Assistant reads the setting, writes it, reads it back, and gives an error if the strap did not take it. With the `Continuous 1 Hz Stream` off it connects to the strap for a moment, as `Vibrate Wrist` does. A change made in the Zepp app shows the next time Home Assistant connects.
- **Left out on purpose:** the sleep schedule and its alarm, your goals, heart rate zones, the times of reminders, and every setting whose meaning is not certain. Settings of the strap's system and Bluetooth groups are never written. The code refuses anything that is not on its list.

### About blood oxygen (experimental)

- **The strap measures blood oxygen through the day only while its own monitoring setting is on.** With the setting off, its blood oxygen log stays empty and the `Blood Oxygen` sensor stays unknown.
- **Turn the setting on with the `Blood Oxygen Monitoring` switch,** on the strap's device page under *Configuration*.
- **Then enable the `Blood Oxygen` sensor.** It is off by default: find it among the disabled entities on the device page and enable it. While it is disabled its log is not read. It shows the strap's newest reading for up to an hour, and is unknown after that.
- **Expect more battery use** on the strap while the monitoring is on.
- **When the first reading comes.** After the setting was switched on, a strap with firmware `3.3.6.5` stored its first reading about 25 minutes later. After that readings come on a five-minute grid with gaps, for example while the wrist moves.
- **The log's layout** was first taken from one shared from a strap with `FW 3.27.0.1` in [issue 1](https://github.com/ciaran-png/ha-amazfit-helio-ble/issues/1). The first readings of the development strap (`FW 3.3.6.5`: 96, 97 and 97 %) are stored in the same layout. A note there on whether the sensor matches the Zepp app on your strap is welcome.
- **No such switch?** See [The strap's own settings](#the-straps-own-settings).
- The strap keeps a second blood oxygen log for the night (`0x26`). On the development strap all 44 entries over three weeks were identical, so it is not used.
- A wellness figure, not a medical one.

## Using the Zepp app as well

The strap takes one connection with its key at a time. While Home Assistant has it, the Zepp app cannot sync, and while the Zepp app has it, Home Assistant waits.

1. Turn on **Pause for Phone App** on the strap's device page, under *Configuration*. Home Assistant lets go of the strap at once, also in the middle of a read or of the live stream.
2. Sync in the Zepp app. If it does not sync right away, force close the app and open it again ([reported from Android](https://github.com/ciaran-png/ha-amazfit-helio-ble/issues/2)).
3. After 15 minutes the switch turns itself off and Home Assistant carries on, with the live stream too if it was on. Turn it off earlier if you are done.

Meanwhile `Sync Now`, `Vibrate Wrist` and the strap's own settings only say that the strap is left to your phone. The Zepp app still gets everything, because Home Assistant reads the strap's logs without clearing them. Afterwards Home Assistant [fills in the minutes it missed](#away-from-home-assistant), with one heart rate a minute. `Stress Score` is only filled in after a gap of half an hour or more.

- **To sync at a fixed time,** turn the switch on from an automation. The Zepp app still has to sync in those 15 minutes: open it if it does not do so by itself.
- **Right after setting up, and after updating from a version before 0.4.0,** Home Assistant reads back up to two days and has the strap most of the time for the first 20 minutes or so.
- **If the Zepp app keeps holding the strap,** `Last Sync` stands still. Close the app, or turn off Bluetooth on the phone for a moment.
- **Heart rate and battery only** needs none of this: without a key, Home Assistant and the Zepp app work side by side.

## Away from Home Assistant

The strap does not need Home Assistant, a phone or the Zepp app in range to keep recording. It writes one record per minute to its own memory (heart rate, steps, movement and the wear / sleep flag), and that log is still there when it comes back.

When the strap is back in Bluetooth range:

- **The integration reconnects by itself.** It is not instant: expect anything from a few seconds to several minutes, and occasionally longer.
- **The strap's own counters catch up.** With an `auth_key`, `Steps`, `Distance` and `Active Calories` come from the strap's own daily counters (`0x0016`), so they come back at their current values, time away included.
- **Home Assistant's history is filled in.** With an `auth_key`, the minutes Home Assistant missed are read from the strap's logs over the next polls and written into the history, at the time the strap logged them. That covers time the strap was away and time Home Assistant was off, up to two days back.

| Entity | Filled in with |
| --- | --- |
| `Heart Rate` | The average of each minute, from the per-minute log |
| `Activity State`, `Movement Intensity` | Each minute, when the value changed |
| `Worn on Wrist`, `Asleep` | Each change of the strap's wear and sleep flag |
| `Skin Temperature` | Each minute of the skin temperature log, when it changed |
| `Stress Score` | Each minute of the stress log that has a score, when it changed |

- **Nothing to set up.** It happens at the polls after the strap is back. A long gap takes several: one poll brought back seven to eleven hours of each log on the strap this was run on.
- **In the history, not as a change of state.** A past value shows up in each entity's graph and in the History panel, where the gap was. The entity itself goes straight to what the strap says now, so no automation, template or anything else that reacts to a state runs on a reading that is hours old.
- **Statistics too.** Every full hour that has passed gets its mean, minimum and maximum from that hour's minutes, for `Heart Rate`, `Skin Temperature`, `Stress Score` and `Movement Intensity`. An hour in which the `Continuous 1 Hz Stream` supplied the heart rate keeps the figures Home Assistant made from that.
- **With the `Continuous 1 Hz Stream` on**, a minute in which Home Assistant heard the heart rate live is not written again from the log.
- **The first poll after installing or updating** reads back up to two days, so the history starts before the strap was added.
- **Entities the recorder is told to leave out** are left out here too, and nothing older than the recorder keeps is written.
- Not filled in: `Steps`, `Distance` and `Active Calories` (their current values come back, and their graphs step up at that point), `HRV (RMSSD)`, `Daily Exertion`, `7-Day Exertion`, `Battery` and `Blood Oxygen`.

Home Assistant has a documented way to add the statistics of a past hour, and that is used. It has none for a past state, so those are handed to the recorder directly, the way the state machine hands it a new one. If a release changes how the recorder takes them, one error is logged and everything else carries on.

- **The raw minutes can still be read** with the `amazfit_helio_ble.dump_sensor_log` action. It needs an `auth_key` and the **`Continuous 1 Hz Stream`** switch on, and it answers with an error until the session is back.

```yaml
action: amazfit_helio_ble.dump_sensor_log
data:
  hours: 3
response_variable: strap_log
```

The reply is close to raw. `raw_hex` holds 8 bytes per minute, starting at `first_unit_at`, in the layout described in [`docs/01-WIRE-PROTOCOL-SPEC.md`](docs/01-WIRE-PROTOCOL-SPEC.md): `[category, movement_intensity, steps, avg_hr, ...]`. `category_histogram` counts the minutes per category byte. One reply is one unbroken run of minutes. The run ends at `first_unit_at` plus one minute for every 16 characters of `raw_hex`. If it stops short of now, call the action again with `hours` set to the time from the end of the run to now. Reading the log does not move the strap's sync position.

In Zero-Key Broadcast Mode (no `auth_key`) only `Heart Rate` and `Battery` come back, and nothing is filled in. The counters and the stored minutes need the `auth_key` session.

What this does not do:

- **There is no summary of an outing.** The minutes are in the history; nothing adds them up into a workout.
- **Nothing finer than a minute for the time away.** The per-minute log has one average heart rate a minute.
- **No route.** The strap has no GPS of its own.

Checked on a Helio Strap (A2445) with outings of about 45 minutes and two hours: every minute away came back with a heart-rate value. The log has been read back about two days. How much longer the strap keeps it has not been measured.

Filling the history was run on that strap (FW 3.3.6.5) through an ESPHome Bluetooth proxy. Added to a Home Assistant that had never seen it, the strap's last two days were in the history after six polls: 1,854 heart rate values, the hourly statistics of 45 hours, and the wear, sleep, activity, movement, skin temperature and stress values of the same time. After a restart of Home Assistant nothing was read or written twice. It has not been run with the `Continuous 1 Hz Stream` on; that part is covered by the tests, which also read back what Home Assistant's recorder kept.

---

## Example Automations

### Shut off bedroom lights automatically when you fall asleep

```yaml
automation:
  - alias: "Bedtime — Lights off on Helio sleep onset"
    triggers:
      - trigger: state
        entity_id: binary_sensor.amazfit_helio_strap_asleep
        from: "off"
        to: "on"
    conditions:
      - condition: state
        entity_id: binary_sensor.amazfit_helio_strap_worn_on_wrist
        state: "on"
    actions:
      - action: light.turn_off
        target:
          area_id: bedroom
```

### Silent wrist haptic buzz when a 3D print or laundry cycle finishes

```yaml
automation:
  - alias: "Silent wrist buzz when print finishes"
    triggers:
      - trigger: state
        entity_id: sensor.printer_print_status
        to: "finish"
    actions:
      - action: button.press
        target:
          entity_id: button.amazfit_helio_strap_vibrate_wrist
```

---

## Protocol Documentation & Security Notes

- [`docs/01-WIRE-PROTOCOL-SPEC.md`](docs/01-WIRE-PROTOCOL-SPEC.md) — Complete wire-protocol specification (`NIST B-163` ECDH `0x0082`, chunked framing, `0x0016` 32-bit activity, `0x0022` IEEE-754 exertion floats, `0x004B/0x01` wearing records, `0x004B/0x13` stress, `0x004B/0x4C` `zlib` 1-second continuous HR buffer, and the strap's settings service `0x000A`).
- [`docs/02-BENCH-CAPTURE-PLAYBOOK.md`](docs/02-BENCH-CAPTURE-PLAYBOOK.md) — Five-stage bench capture & verification methodology.
- [`tools/helio_ble_probe.py`](tools/helio_ble_probe.py) — Standalone CLI scanner, GATT inspector, `.pklg` dissector, and zero-app authenticated session tester.
- **`amazfit_helio_ble.dump_sensor_log` action** — Returns a raw run of the strap's per-minute log as hex over the live session, without moving the strap's sync position (Developer Tools → Actions). Attach its output to a bug report when a state looks wrong.
- **`amazfit_helio_ble.read_strap_settings` action** — Returns the settings the strap keeps, group by group: each with its code, type, value and allowed values, the name where one is known, and the strap's answers as hex. It only reads. It needs an `auth_key`; with the `Continuous 1 Hz Stream` off it connects for a moment. Useful in a report about a strap with another firmware version, but **look through it first:** it holds personal settings, such as your goals and heart rate zones.
- **`amazfit_helio_ble.reset_bluetooth_cache` action** — Clears the cached Bluetooth service table for the strap and reconnects. Home Assistant and ESPHome Bluetooth proxies cache a device's services per adapter; if a copy is ever stored incomplete, connections through that adapter succeed but the strap's data channel is missing. The integration now detects this ("characteristic not found"), clears the cache and reconnects by itself; the action is the manual version.
- **Security & privacy notes:**
  - Like all Home Assistant config-entry credentials, an optional `auth_key` is stored inside Home Assistant's local `.storage/core.config_entries` file; protect host backups accordingly.
  - Standard *Heart Rate Broadcast* (`0x180D` / `0x2A37`) is unauthenticated by Bluetooth SIG specification — any nearby BLE central can read broadcast BPM while that setting is enabled on the strap.
  - Authenticated Zepp OS framing uses `AES-128-ECB` with per-handle key masking and sequence/CRC-32 trailers as required by the strap's stock firmware.
  - **Not a medical device:** Telemetry exposed by this integration is for personal smart-home automation and fitness tracking only, never for medical diagnosis or clinical monitoring.

---

## Credits, License & Legal Notice

Released under the [MIT License](LICENSE). Copyright (c) 2026 Ciarán Trevino ([@ciaran-png](https://github.com/ciaran-png)).

Prior open-source research into the Huami / Zepp OS BLE ecosystem by the [Gadgetbridge](https://gadgetbridge.org/) and [`huami-token`](https://codeberg.org/argrento/huami-token) contributors is gratefully acknowledged.

*Amazfit*, *Helio*, *Zepp* and *Zepp OS* are trademarks of their owners. This project is not affiliated with or endorsed by Zepp Health or Amazfit. The names are used only to identify the hardware it works with.
