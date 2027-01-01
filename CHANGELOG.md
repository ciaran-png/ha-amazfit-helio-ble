# Changelog

## 0.6.1, 2027-01-01

- **The sleep sensors no longer stay at the first few minutes of a night.** The half hour between two looks at the strap's sleep record was counted with a clock that stands still while the computer sleeps. On a laptop that slept through the night, `Sleep Duration` showed 21 minutes until well after waking. It now goes by wall time.
- After a reconnect the sleep record is read too when a look is due. Before, only the periodic refresh read it, and a link that keeps dropping within a few minutes never got that far.
- Seen on the strap: the same night then read 413 minutes, matching the strap's own minute log.

## 0.6.0, 2026-12-30

- **The strap's own settings, as switches and selects.** The strap takes some readings only while a setting in its own memory is on. On the strap this was developed on, all-day blood oxygen was off and its log was empty. New on the device page, under *Configuration*:
  - switches for `Blood Oxygen Monitoring`, `Sleep Breathing Monitoring`, `High Accuracy Sleep Monitoring`, `Stress Monitoring`, `Activity Heart Rate Monitoring`, `Heart Health Monitoring` and `Automatic Activity Detection`, and a select for the `All-Day Heart Rate Interval`;
  - reminders and alerts, disabled by default: `Relaxation Reminder`, `Inactivity Reminder`, `Heart Health Quiet in Sleep`, `High Heart Rate Alert`, `Low Heart Rate Alert` and `Low Blood Oxygen Alert`.
- **Updating changes nothing on your strap.** The entities show what the strap reports. A change is written, read back, and reported as an error if the strap did not take it. More measuring uses more battery on the strap. An entity appears once the strap has listed its setting, so a strap without one has no entity for it.
- **For blood oxygen,** turn on `Blood Oxygen Monitoring` and enable the `Blood Oxygen` sensor. On a strap with FW 3.3.6.5 the first reading was stored about 25 minutes later, and then on a five-minute grid with gaps, for example while the wrist moves.
- **New sensor: `7-Day Exertion`,** the strap's own score for the last seven days. It comes with the answer `Daily Exertion` is read from, so it costs no extra request.
- **New action: `amazfit_helio_ble.read_strap_settings`,** for protocol research. It lists the settings the strap keeps, each with its code, type, value and allowed values, and its name where that is known. It only reads. Its answer holds personal settings such as your goals and heart rate zones: look through it before you attach it to an issue.
- The settings are read once each time Home Assistant opens a session with the strap. With the Continuous 1 Hz Stream off, a change connects for a moment, as `Vibrate Wrist` does. While `Pause for Phone App` is on it says so instead.
- Left out: the sleep schedule, alarms, goals, heart rate zones, and settings whose meaning is not certain. A list in the code says which settings can be written, and every request is checked against it.
- Protocol notes: the strap's settings service (endpoint `0x000A`), in the layout the [Gadgetbridge](https://gadgetbridge.org) project describes, with what the strap answered; the daily exertion record; what is known of the logs `0x27`, `0x39`, `0x3B` and `0x4A`.
- Run on a Helio Strap (A2445, FW 3.3.6.5): the action, and off and on again for blood oxygen, stress and heart health monitoring and for activity detection, and the heart rate interval to 10 minutes and back to continuous. The strap confirmed each change, most of them in under a second. Heart rate during activity was switched on. The other settings are covered by the tests and have not been changed on a strap. `7-Day Exertion` showed the value of the strap's own log.

## 0.5.0, 2026-12-29

- **New switch: Pause for Phone App.** The strap takes one connection with its key at a time, so the Zepp app could not sync while Home Assistant had it ([issue 2](https://github.com/ciaran-png/ha-amazfit-helio-ble/issues/2)). The switch makes Home Assistant let go at once, also in the middle of a read or of the live stream, and stay away for 15 minutes. Then it turns itself off, and Home Assistant carries on where it was and fills in the minutes in between (`Stress Score` only after a longer gap). It reads the strap's logs without clearing them, so the Zepp app still gets everything.
- While the pause is on, `Sync Now` and `Vibrate Wrist` say so instead of connecting, on the card too.
- README: how to use the Zepp app as well.
- Run on a Helio Strap (A2445, FW 3.3.6.5) through an ESPHome Bluetooth proxy: let go within 0.2 seconds, out of the live stream and out of a running sync. Left alone, the switch turned itself off after 15 minutes both times, and no connection was made to the strap in between. Ended by hand, the next complete sync was there 11 and 12 seconds later, and no minute was missing from the history. The Zepp app itself was not part of this test.

## 0.4.1, 2026-12-26

Covered by the tests, not run on a strap.

- **Fixed: a strap that left while the Continuous 1 Hz Stream was on could stay in range.** Home Assistant reports a strap it no longer hears once. If that came while the strap was connected, and the link dropped later, `In Bluetooth Range` stayed on and `Heart Rate` kept its last reading. Both now change about half a minute after the link is lost, unless the strap is heard again.
- **Fixed: a key changed with Reconfigure could load the strap twice** and put a warning about an update listener in the log. It is loaded once.
- README: the Marketplace steps for Home Assistant 2026.11 and later, and the two options.
- The manifest names the integration's category, health and wellbeing.

## 0.4.0, 2026-12-24

- **The time away is filled in.** The strap logs a record a minute wherever it is. With an `auth_key`, the minutes Home Assistant missed, because the strap was out of range or Home Assistant was off, are now read from the strap's logs over the next polls and written into the history at the time the strap logged them: Heart Rate (the average of each minute), Activity State, Movement Intensity, Worn on Wrist, Asleep, Skin Temperature and Stress Score. Up to two days back. Until now the graphs kept a gap.
- The values go into the history only, not through the entity's state: no automation runs on a reading that is hours old.
- Every full hour that has passed gets its long-term statistics (mean, minimum, maximum) from that hour's minutes, for Heart Rate, Skin Temperature, Stress Score and Movement Intensity. An hour in which the Continuous 1 Hz Stream supplied the heart rate keeps Home Assistant's own figures.
- Nothing to set up. The first poll after this update reads back up to two days. Entities the recorder leaves out are left out.
- Steps, Distance and Active Calories are not filled in: their current values come back as before.
- Statistics are added the way Home Assistant offers for it. For a past state it offers none, so those are handed to the recorder directly; if a release changes how the recorder takes them, one error is logged and everything else carries on.
- Run on a Helio Strap (A2445, FW 3.3.6.5) through an ESPHome Bluetooth proxy: two days of logs were in the history after six polls, and a restart read nothing twice. The tests read back what Home Assistant's recorder kept.
- Protocol notes: the reply to a read of the per-minute log announces records, the other logs announce bytes.

## 0.3.1, 2026-12-23

- **Blood Oxygen sensor, experimental and off by default.** It shows the newest reading in the strap's blood oxygen log for up to an hour. The layout comes from a log shared from a strap with firmware 3.27.0.1 in [issue 1](https://github.com/ciaran-png/ha-amazfit-helio-ble/issues/1); on the strap this was developed on that log is empty, so the sensor has not been run against real readings here. Enable it on the strap's device page. While it is disabled its log is not read and nothing else changes.
- The same report says the sleep score, deep sleep, overnight HRV and breathing rate match the Zepp app closely on firmware 3.27.0.1. The README now says so.

## 0.3.0, 2026-12-23

- **Your night, from the strap itself.** New sensors for the last night: Sleep Score, Sleep Duration, Light, Deep and REM Sleep, Awake During Sleep, Fell Asleep, Woke Up, Sleep Skin Temperature, Sleep Breathing Rate and Sleep HRV. The Sleep Duration sensor lists every stage with its start and end in its `stages` attribute. They read the strap's own records without moving the strap's sync position.
- **Skin Temperature** shows the newest minute the strap logged while it is on your wrist.
- Blood oxygen is not included: on the strap this was developed on every stored reading was the same, so there was nothing real to show. See the README.
- **Fixed: a late reply could be paired with the wrong read.** When the strap answered a log read after the integration had given up on it, the reply was taken for the answer to the next read. The integration now waits for the strap to fall quiet after a failed read, and the new sleep and skin temperature reads check each reply against what was asked.
- Checked on one strap with firmware 3.3.6.5, against the strap's own minute-by-minute log. Not compared side by side with the Zepp app.
- With the Continuous 1 Hz Stream off, the Heart Rate sensor no longer shows an old reading after the strap comes off or goes on the charger. The strap's 1-second heart rate log is now used only if the strap is not known to be off the wrist and the newest reading in it is no more than about 3 minutes old. Before, the last reading taken on the wrist could stay on screen for up to about 15 minutes. The 3-minute check relies on the strap's clock agreeing with Home Assistant's and has not yet been checked on a strap.

## 0.2.3, 2026-12-17

Changed after review in the HACS store submission.

- The card is added to the dashboard resources only when you add a strap. Before, a strap shown in Discovered, the Add integration dialog opening, or pressing Ignore on a discovered strap already added it, so an ignored, cancelled or unfinished setup left a resource behind that nothing removed. Removing the last strap still removes it.
- Removing the last strap now removes the resource even if another strap was ignored in Discovered. Before, the ignored one counted as a strap and kept the resource.
- If an earlier version showed a strap in Discovered and you never added it, **Settings > Dashboards > Resources** may hold an entry for `/amazfit_helio_ble/frontend/amazfit-helio-card.js` with no strap set up. It is safe to delete by hand: open it and choose **Delete**. With no strap set up there is nothing the integration can run to clean it up.

## 0.2.2, 2026-12-17

Changed after review in the HACS store submission.

- The strap key field is now a password field in setup, Reconfigure and the new key prompt, so a pasted key shows as dots instead of in clear on screen. It works the same way as the Zepp password field.
- The HACS steps in the README now start with searching for the integration in HACS. Adding it as a custom repository is kept for before it is in the HACS default list.

## 0.2.1, 2026-12-17

Changed after review in the HACS store submission.

- Adding the card to a dashboard during setup now only ever appends it. If the dashboard already has this strap's card, nothing is added. Otherwise the card goes at the end of the dashboard's first view that can hold cards, and every card already there is left exactly as it was. Before, a card left behind by a removed strap was pointed at the new one, which changed a card the setup screen had not mentioned. The setup screen now says what happens.

## 0.2.0, 2026-12-17

- **Sign in to Zepp once and you are done.** Setup can get your strap's key from your Zepp account, so you no longer need a command-line tool. Your email and password are used once, sent only to Zepp's own servers over HTTPS, and not saved. Only the strap's key is kept. You can still paste a key, or use heart rate and battery only.
- **The key is checked on the strap before setup finishes,** and a wrong one gives you a clear way forward.
- **A dashboard card comes with the integration:** live heart rate, a 30 minute line with your resting rate, steps, stress, calories, awake or asleep, on wrist, and buttons to buzz and sync. Setup can put it on a dashboard for you.
- **Last Sync** is a new sensor.
- Existing straps keep working with the same entity ids. A key saved in the options moves to the main settings by itself.

Good to know:
- The Zepp sign-in was checked on one real US account with an email and password. Accounts that sign in with Google, Apple or Xiaomi need to paste the key. Other regions are untested.
- Zepp does not publish this sign-in, so it can stop working if they change it.
- Once, in testing, a wrong key did not bring up the sign-in prompt. It could not be repeated. If your strap stops updating and nothing asks for the key, use Reconfigure.

## 0.1.3 and earlier

See the [releases page](https://github.com/ciaran-png/ha-amazfit-helio-ble/releases).
