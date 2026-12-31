# Wire Protocol & Cryptography Specification — Amazfit Helio Strap (`A2445`)

Verified on live hardware (`Model A2445`, `FCC ID: 2AC8UA2445`, `HW 0.132.27.2`, `FW 3.3.6.5`) with zero cloud traffic after one-time local `auth_key` provisioning. Every hardware address and serial identifier below is replaced with zeroed placeholder bytes (`00:00:00:00:00:00`).

---

## 1. Radio & BLE Advertisement Profile

- **Radio:** Bluetooth Low Energy `5.2` (`2402–2480 MHz`)
- **Factory Wake:** Ships in deep shelf-sleep (`0` BLE packets); wakes `~10.9 s` after contact with the 5 V magnetic charging puck.
- **Advertised Local Name:** `"Amazfit Helio Strap"` (exact string, no MAC suffix)
- **Primary Advertised Service UUID:** `0000fee0-0000-1000-8000-00805f9b34fb`
- **Manufacturer Specific Data (Company ID `0x0157` — Anhui Huami Information Technology Co., Ltd., 24 bytes):**
  ```text
  02 02 02 01  ff ff ff ff ff ff ff ff ff ff ff ff ff  03  00 00 00 00 00 00
  └─proto/flags─┘  └────────── 13 x 0xFF padding ──────────┘  │  └── 6B public MAC ──┘
                                                              └─ address tag (0x03)
  ```

---

## 2. GATT Service & Characteristic Table

| Service UUID | Characteristic UUID | Properties | Role |
|---|---|---|---|
| `0x180A` (Device Info) | `0x2A29` | `read` | Manufacturer (`"Amazfit"`) |
| `0x180A` | `0x2A27` | `read` | Hardware Revision (`"0.132.27.2"`) |
| `0x180A` | `0x2A28` | `read` | Software/Firmware Revision (`"3.3.6.5"`) |
| `0x180A` | `0x2A50` | `read` | PnP ID (`01 57 01 9d 00 03 01` → SIG `0x0157`, Product `0x009D`) |
| `0x180F` (Battery) | `0x2A19` | `read, notify` | Unencrypted 1-byte Battery Percentage (`0–100%`) |
| `0x180D` (Heart Rate) | `0x2A37` | `notify` | Standard BLE Heart Rate Measurement (multi-central when *Heart Rate Broadcast* is enabled) |
| `0xFEE0` (Huami/Zepp) | `00000016-0000-3512-2118-0009af100700` | `write-without-response, notify` | **Zepp OS Chunked Multiplexer Write (`TX`: Host → Strap)** |
| `0xFEE0` | `00000017-0000-3512-2118-0009af100700` | `write-without-response, notify` | **Zepp OS Chunked Multiplexer Read (`RX`: Strap → Host, plus `0x04` ACKs)** |
| `0xFEE0` | `00000004-0000-3512-2118-0009af100700` | `write-without-response, notify` | Legacy activity control |
| `0xFEE0` | `00000005-0000-3512-2118-0009af100700` | `notify` | **Bulk telemetry stream (`Endpoint 0x004B` data bearer; 1-byte seq prefix per packet)** |
| `0xFEE0` | `00000001-0000-3512-2118-0009af100700` | `write, notify` | Raw sensor control |
| `0xFEE0` | `00000002-0000-3512-2118-0009af100700` | `notify` | Raw sensor stream |
| `0xFEE0` | `00000025-0000-3512-2118-0009af100700` | `write-without-response, notify` | Extended Zepp channel |

---

## 3. Zepp OS Extended Chunked Multiplexer (`00000016` / `00000017`)

Every multiplexed message is segmented into chunks starting with magic byte `0x03`:

- **First chunk (`count == 0`, 11-byte header):**
  ```text
  03 | flags | 00 | handle | 00 | uint32_le(plain_len) | uint16_le(endpoint) | payload_slice...
  ```
- **Continuation chunk (`count > 0`, 5-byte header):**
  ```text
  03 | flags | 00 | handle | count | payload_slice...
  ```
- **`flags` bitmask:**
  - `0x01`: first chunk
  - `0x02`: last chunk
  - `0x04`: ACK requested — receiver writes `04 00 <handle> 01 <last_count>` to `00000017`
  - `0x08`: encrypted payload — `plain_payload || uint32_le(enc_seq_nr) || uint32_le(crc32(plain || seq))` zero-padded to a 16-byte boundary and encrypted with **`AES-128-ECB`** using per-handle key `msg_key[i] = session_key[i] ^ handle`.

---

## 4. Mutual Authentication (`Endpoint 0x0082`, NIST `B-163` ECDH + `AES-128-ECB`)

Uses binary elliptic curve **NIST `B-163` (`sect163r2`)** over $GF(2^{163})$ with reduction polynomial $x^{163} + x^7 + x^6 + x^3 + 1$ (`24-byte` little-endian private scalar; `48-byte` `x_le || y_le` public point):

1. **Host → Strap (`EP 0x0082`, plaintext):** `04 02 00 02 || host_pub_48B` (`52 B`)
2. **Strap → Host (`EP 0x0082`, plaintext):** `10 04 01 || strap_random_16B || strap_pub_48B` (`67 B`)
3. **Key derivation:**
   - `shared_48B = ECDH_B163(host_priv_24B, strap_pub_48B)`
   - `enc_seq_nr = uint32_le(shared_48B[0:4])`
   - `session_key[i] = shared_48B[8 + i] ^ auth_key[i]` for `i = 0..15`
4. **Host → Strap (`EP 0x0082`, plaintext):**
   `05 || AES128_ECB(strap_random_16B, auth_key) || AES128_ECB(strap_random_16B, session_key)` (`33 B`)
5. **Strap → Host (`EP 0x0082`, plaintext):** `10 05 01` (`Auth Success`; `10 05 25` indicates wrong `auth_key`).

---

## 5. Supported Endpoints on `FW 3.3.6.5` (`Endpoint 0x0000` Directory)

Sending `03` on `Endpoint 0x0000` returns `28` endpoints on the Helio Strap (`A2445`):
- **Plaintext (`18`):** `0x0000, 0x000D, 0x000F, 0x0015, 0x0016, 0x001D, 0x0022, 0x0025, 0x0028, 0x0029, 0x0031, 0x0032, 0x0043, 0x0047, 0x0048, 0x0049, 0x004B, 0x0082`
- **Encrypted (`10`):** `0x000A, 0x000C, 0x0017, 0x0018, 0x0019, 0x001A, 0x0030, 0x0036, 0x004D, 0x0081`

---

## 6. Decoded Telemetry & Control Endpoints

### 6.1 `Endpoint 0x0016` — Realtime 32-Bit Steps, Distance & Active Calories (`Plaintext`)
- **Query:** `03` → `15-byte` reply: `04 <status> <flags> || uint32_le(steps) || uint32_le(distance_m) || uint32_le(active_kcal)`
- **Enable push:** `05 01` → `14-byte` live notification: `07 <flags> || uint32_le(steps) || uint32_le(distance_m) || uint32_le(active_kcal)`

### 6.2 `Endpoint 0x001A` — Silent Wrist Haptic Motor (`Encrypted`)
- **Initialize capabilities (required once per session before vibrating):** `01` → strap replies `02 01 02` (`version = 2`).
- **Start vibration:** `03` → strap replies `04 01 01`
- **Stop vibration:** `06` → strap replies `07`. Holding `2.5 s` between `03` and `06` delivers a clear, reliable wrist buzz (shorter `500 ms` holds cut off before the motor pulse completes).

### 6.3 `Endpoint 0x001D` — Realtime Heart Rate Keepalive & Instant Sleep/Wake Push (`Plaintext`)
- **Active 1 Hz PPG control:** `04 01` (start), `04 02` (1 Hz keepalive), `04 00` (stop) — BPM samples arrive on standard GATT `0x2A37`.
- **Unsolicited Sleep Transition Push:**
  - `06 01` → **User fell asleep**
  - `06 00` → **User woke up**

### 6.4 `Endpoint 0x0022` — 105-Byte Daily Exertion / Training Load & HR Baseline (`Plaintext`)
- **Query:** `00` (replies `01 00 05`), followed by `0C || uint32_le(local_midnight_unix_epoch)`.
- **Reply (`105 bytes`, header `0x0D`):**
  - `offset 40..43` (`float32_le`): **Aerobic / low-intensity exertion load**
  - `offset 44..47` (`float32_le`): **Anaerobic / high-HR exertion load**
  - `offset 58..61` (`float32_le`): **Total Daily Exertion Score** (`offset_40 + offset_44`)
  - `offset 66..67` (`uint16_le`): **Resting Heart Rate Baseline (`bpm`)**
  - `offset 68..69` (`uint16_le`): **Max Heart Rate (`bpm`)**

### 6.5 `Endpoint 0x0029` — 21-Byte Battery & Last-Charge Telemetry (`Plaintext` on `FW 3.3.6.5`)
- **Query:** `03` → `21-byte` reply `04 0f <level_pct_u8> <charging_u8> ... <year_u16_le month day hour min sec tz_i8> <last_charge_pct_u8>`.

### 6.6 `Endpoint 0x004B` + `00000005` — Non-Destructive Sensor Ring-Buffer Fetcher (`Plaintext`)
- **Transaction:**
  1. Write `01 <dtype_u8> <year_u16_le> <month> <day> <hour> <min> <sec> <tz_quarters_i8> 01` to `EP 0x004B`.
  2. Strap replies `10 01 01 <count_or_len_u32_le> <start_timestamp...>` on `EP 0x004B`. The count is in records for the per-minute log (`dtype 0x01`: a run announced as 674 came as 660 and then 14 eight-byte records) and in bytes for the skin temperature and stress logs (`0x2E`, `0x13`), as seen on FW 3.3.6.5.
  3. If `count_or_len > 0`, write `02` to `EP 0x004B`; strap streams data packets on GATT `00000005` (each prefixed with a 1-byte sequence counter) and concludes with `10 02 01 <crc32_u32_le>` on `EP 0x004B`.
  4. **Critical non-destructive close:** Write **`03 00`** (NOT `03 01`) to `EP 0x004B` so the strap's internal sync cursor is preserved.
  - **A transfer can end without its checksum.** On a weak link (around `-89 dBm` at the receiver, against `-65 dBm` when all was well) the strap closes step 3 with `10 02 32 00 00 00 00` in place of the checksum, or sends no closing reply at all. It was seen part-way through a `24 kB` log (88 of about 100 packets had arrived) and after all ten packets of a `2.4 kB` one, and a user with `FW 3.27.0.1` reports it after 120 packets of a `24 kB` one. What `0x32` stands for is not known. Close with `03 00` as usual and read again later. A fetch runs from the requested time onward, so the further back it starts, the longer the transfer.
  - **A reply can come late.** The start reply normally arrives within a fraction of a second. Now and then it took longer than `2.5 s` and was still delivered, by which time the next request was out: a reader that takes the next `10 01 ..` for the answer to its newest request pairs that request with the wrong count and start time, or with another log's data. After a timeout, close with `03 00` and wait until the strap has sent nothing for a second before asking again, and check that the start time in a reply is not earlier than the time asked for.
  - **Through a Bluetooth proxy** the last data packets of a long log can arrive a moment after the closing reply; wait briefly before checking the sequence and CRC.
- **Verified `dtype` Buckets:**
  - **`dtype = 0x01` (`8 bytes / minute`):** `[category_u8, movement_intensity_u8, steps_u8, avg_hr_u8, b4, b5, b6, b7]`, one record per minute, stamped at the start of the minute. Checked against 2,840 consecutive minutes covering two full nights.
    - `category` is two nibbles. **Low nibble = wear / sleep flag:**
      - `0x_0`: worn and awake
      - `0x_3`: not worn (`avg_hr == 0xFF` once the strap has been off for a minute)
      - `0x_6`: on the charger (`avg_hr == 0xFF` after the first minute)
      - `0x_8`: **asleep**. Sleep settles at `0x78`; the first minute or two of a sleep run can still carry the class of the awake minutes before it (`0x58`, `0x68`).
    - **High nibble = movement class while worn:** `0x4_` brisk movement (walking pace, steps in most minutes), `0x5_` still, `0x6_` light movement, `0x7_` unclassified / transition (the first minutes after the strap goes on, and the class most not-worn, charging and sleep minutes carry). `0x1_` to `0x3_` did not occur.
    - `b5` sits near `7` while awake, climbs as sleep approaches and holds at `55` while asleep; `b6` and `b7` are `0x00` awake and `0x80` asleep (from the second minute of a sleep run on). Sleep stages are not in this record; they are in `dtype = 0x48`.
    - The `0x001D` `06 01` / `06 00` pushes land two to three seconds after the end of the first minute whose flag changed.
  - **One reply = one contiguous run.** A fetch answers with the run of records that starts at or after the requested timestamp and stops at the first minute missing from the log, even when newer records exist. Request again from the end of the run (`first record + count`) to continue; a reader that wants the current minute has to follow the runs to the end.
  - **`dtype = 0x13` (`1 byte / minute`):** **Auto-Stress Score (`1–100`)**, `0xFF` when unmeasured.
  - **`dtype = 0x4C` (`zlib` stream, `78 01` header):** **1-Second Continuous Internal Heart Rate Buffer** — decompresses to packed `5-byte` records `[uint32_le unix_epoch, uint8_t heart_rate_bpm]`, giving 1-second-resolution heart rate during periodic battery-saver polls without holding a continuous BLE connection.
  - **`dtype = 0x48` (`594 bytes / night`): sleep record.** Little-endian. Checked on two nights: the minutes per stage equal the four totals, and 161 of 167 stage-`7` minutes covered by the per-minute log are flagged awake there.
    - `0`: `uint32` time the record was saved. `4`: `uint32` local midnight of the day the night is filed under.
    - `10`, `12`: `uint16` start and end of the main sleep, in minutes from local midnight **one day before** the value at `4`; end is exclusive. `0` and `0xFFFF` mean no main sleep.
    - `14`, `16`: a second `uint16` pair on the same scale, starting `11` and `30` minutes earlier than the pair at `10` on the two nights and ending `0` and `1` minutes later. Not used.
    - `21`: not identified (`58` on one night, `0` on the other). `22`: `uint8` sleep score.
    - `23`: number of naps. From `24`, `5 bytes` each: `uint16` first minute, `uint16` last minute, `uint8` length in minutes. Seen once: a 48-minute nap, in which the per-minute log flags 38 of the 48 minutes asleep and none in the half hour either side. Not used.
    - `84`: `uint8` number of stages. From `86`, `5 bytes` each: `uint16` first minute, `uint16` last minute (inclusive), `uint8` stage: `4` light, `5` deep, `7` awake, `8` REM.
    - `586`, `588`, `590`, `592`: `uint16` total minutes of REM, light, deep and awake.
    - **Worked example** (night into 2026-12-21, strap clock at UTC−5). Bytes `0–23`: `18 50 29 6b 50 b2 28 6b 01 01 aa 05 87 07 8c 05 88 07 01 01 00 3a 54 00`. The day is `0x6b28b250`, midnight on 2026-12-21; start `0x05aa` = `1450` minutes after midnight on 2026-12-20, so 00:10; end `0x0787` = `1927`, so 08:07; score `0x54` = `84`. Byte `84` is `0x1f`: 31 stages, starting `aa 05 bf 05 04` (light, `1450–1471`), `c0 05 c4 05 05` (deep, `1472–1476`), `c5 05 c7 05 04` (light, `1477–1479`). Bytes `586–593`: `57 00 48 01 3d 00 01 00`: REM `87`, light `328`, deep `61`, awake `1`, which add up to the 477 minutes between start and end.
    - A day without a main sleep still has a record (start `0`, end `0xFFFF`, no stages), and so does the day that has just begun.
    - The day before is taken as 24 hours before the value at `4`. Across a clock change that is an hour off; no such night has been recorded.
  - **`dtype = 0x2E` (`8 bytes / minute`): skin temperature.** `int16` at byte `2`, hundredths of a degree Celsius. Bytes `0–1` were always `0x7FFF` and bytes `4–7` always `0x5A`. Medians over three days: `34.8` asleep, `30.7` awake, `24.8` on the charger.
  - **`dtype = 0x38` (`8 bytes`): breathing rate during sleep.** `uint32` time, `int8` UTC offset in quarter hours, `uint8` breaths per minute, two unidentified bytes. 98 % of 604 records fell in minutes the per-minute log flags asleep.
  - **`dtype = 0x49` (`6 bytes`): HRV during sleep.** `uint32` time, `int8` UTC offset, `uint8` value. Same share asleep. The record carries no unit; the integration labels it milliseconds, the unit HRV is normally given in.
  - **`dtype = 0x3A` (`6 bytes`): resting heart rate,** same layout as `0x49`. Its newest value equals the baseline from `0x0022`, which is what the integration shows.
  - **`dtype = 0x25` (`1 version byte, then 65 bytes`): blood oxygen readings.** The version byte is `2`. Each record is a `uint32` time (seconds since 1970, UTC), then the reading in percent at byte `4` with its top bit as a flag, then 60 more bytes. This log was empty on the development strap (`FW 3.3.6.5`), whose all-day blood oxygen monitoring was off (section 6.7). The layout is from a 72-hour log shared from a strap with `FW 3.27.0.1`: it announced `24,311` bytes (`1 + 374 × 65`), and the three records shared began `5e 5c 5e`, `5e 5d 5e` and `60 5e 60` after the time (94, 94 and 96 %), ten and five minutes apart, with zeros after that. What the two bytes after the reading hold is not known. The integration shows the newest reading, and only reads this log while its sensor is enabled.
  - **`dtype = 0x26` (`1 version byte, then 30 bytes`): blood oxygen during sleep.** `uint32` time, then the reading at byte `4`. All 44 records in three weeks were identical apart from the time (`64 40 64 64 ...`), so this log is not used. The three records shared from the `FW 3.27.0.1` strap, half an hour apart, held the same bytes; its owner reports that the log varies elsewhere.
  - **Present but not decoded:** `0x0D` (`204-byte` records of mostly `float32` values, one a day, stamped 23:59), `0x3B` (one protobuf message of about `1.2 kB` for the current day), `0x4A` (`1448 bytes` a day: an 8-byte header, then one byte per minute, all but two of them zero on this strap) and `0x2C` (announced 60,880 bytes for three days and never sent its closing reply).
  - **Every `dtype` was asked once.** The strap answers the start command with `10 01 01` for `0x01`, `0x02`, `0x08`, `0x0B`, `0x0D`, `0x11`–`0x13`, `0x1E`, `0x25`–`0x27`, `0x2C`, `0x2E`–`0x30`, `0x34`–`0x3B`, `0x3D`–`0x40`, `0x42`, `0x46`–`0x4C` and `0x52`, and with `10 01 03` for every other value (`0x05`–`0x07` were not asked). Of the known ones, `0x02`, `0x08`, `0x0B`, `0x11`, `0x12`, `0x1E`, `0x25`, `0x27`, `0x2F`, `0x30`, `0x34`–`0x37`, `0x39`, `0x3D`–`0x40`, `0x42`, `0x46`, `0x47`, `0x4B` and `0x52` held nothing over three days of ordinary wear.
  - The layouts of `0x25`, `0x26`, `0x2E`, `0x38`, `0x3A`, `0x48` and `0x49` agree with the ones [Gadgetbridge](https://codeberg.org/Freeyourgadget/Gadgetbridge) documents for related devices.

### 6.7 `Endpoint 0x000A` — The Strap's Settings (`Encrypted`)

The strap keeps its settings in groups, and each group has a version. The layout of this service is the one [Gadgetbridge](https://gadgetbridge.org) describes (`ZeppOsConfigService`). The exchanges below are what a Helio Strap with `FW 3.3.6.5` answered over an authenticated session.

- **Groups:** `01` → `02 03 05 00 0b 08 09 0a`. `02` marks the answer, `05` is the number of groups, and the groups are `0x00`, `0x0B`, `0x08`, `0x09` and `0x0A`. The second byte (`03`) is not interpreted here.
- **Read:** `03 <constraints 0|1> <group> <count> <code>...`. A count of `0` asks for every setting of the group. The answer is `04 <status, 01 = ok> <group> <group version> <constraints included 0|1> <count>`, then `<code> <type> <value>` for each setting.
  - `03 00 08 02 31 32` → `04 01 08 03 00 02 31 0b 00 32 10 00`: group `0x08`, version `3`, two settings, `0x31` a bool that is false and `0x32` a byte that is `0`.
  - `03 00 08 02 04 31` → `04 01 08 03 00 02 04 0b 00 31 0b 01` (`0x31` was on by then).
- **Types.** Numbers are little-endian. With constraints, the allowed values follow each value:

  | Type | Value | With constraints |
  |---|---|---|
  | `0x0B` bool | 1 byte | nothing more |
  | `0x10` byte | 1 byte | a count byte, then that many allowed values |
  | `0x01` short | 2 bytes | the lowest and the highest value, 2 bytes each |
  | `0x03` int | 4 bytes | the lowest and the highest value, 4 bytes each |
  | `0x30` time | an hour byte and a minute byte | nothing more |
  | `0x02` short list | a count byte, then that many shorts | not seen |
  | `0x11` byte list | a count byte, then that many bytes (seen with a count of `0` only) | not seen |

  The layout Gadgetbridge describes has further types, among them `0x20` (a string, UTF-8 and NUL-terminated), `0x21` (a string list) and `0x40` (a timestamp). This strap sent none of them. The integration decodes the seven types in the table and a string without constraints, and stops at the first setting it cannot decode.
- **Write:** `05 <group> <group version> 00 <count>`, then `<code> <type> <value>` for each setting. What the byte after the version stands for is not known. The strap answers `06 <status>`, and `06 01` means it accepted the change.
  - `05 08 03 00 01 31 0b 01` → `06 01`. The read after it, `03 00 08 02 31 32`, answered `04 01 08 03 00 02 31 0b 01 32 10 00`.
- **What the integration sends.** When a sync or the live stream opens a session, the integration reads `0x31` with the request `03 00 08 02 31 32`. For the `Blood Oxygen Monitoring` switch it reads the same again, writes `0x31` with the group version from that answer, and reads once more. Anything but `06 01` followed by the new value is reported as a failure. No other setting is written. The `amazfit_helio_ble.read_strap_settings` action asks for the groups and reads each one with and without constraints; it writes nothing.

**Group `0x08`, health, version `3`.** The whole group without constraints (`03 00 08 00`, with `0x31` still off) and with them (`03 01 08 00`, with `0x31` on), 31 settings each:

```text
04010803001f0110fe021000031000040b00830b01110b01120b01130b01140b00150b00160b01170b00181001310b00321000410b014230080043301500440b0145300c0046300e00510b015203401f000053012c015403580200005501e00156010c0057011e00711000210b00220b00
04010803011f0110fe0600fe01050a1e0210000700646e78828c960310000400282d32040b00830b01110b01120b01130b01140b00150b00160b01170b00181001060001050a0f1e310b01321000040050555a410b014230080043301500440b0145300c0046300e00510b015203401f0000d00700003075000053012c01c800b80b54035802000058020000a08c00005501e0010000a00556010c000600100057011e0005005a00711000020001210b00220b00
```

| Code | Type | Value | Allowed | Name, from Gadgetbridge |
|---|---|---|---|---|
| `0x01` | byte | `254` | `0`, `254`, `1`, `5`, `10`, `30` | heart rate all-day monitoring |
| `0x02` | byte | `0` | `0`, `100`, `110`, `120`, `130`, `140`, `150` | high heart rate alert |
| `0x03` | byte | `0` | `0`, `40`, `45`, `50` | low heart rate alert |
| `0x04` | bool | false | | activity heart rate monitoring |
| `0x83` | bool | true | | not identified |
| `0x11` | bool | true | | high-accuracy sleep monitoring |
| `0x12` | bool | true | | sleep breathing quality monitoring |
| `0x13` | bool | true | | stress monitoring |
| `0x14` | bool | false | | relaxation reminder |
| `0x15` | bool | false | | not identified |
| `0x16` | bool | true | | not identified |
| `0x17` | bool | false | | not identified |
| `0x18` | byte | `1` | `0`, `1`, `5`, `10`, `15`, `30` | not identified |
| `0x31` | bool | false in the first answer, true in the second | | SpO2 all-day monitoring |
| `0x32` | byte | `0` | `0`, `80`, `85`, `90` | SpO2 low alert |
| `0x41` | bool | true | | inactivity warnings |
| `0x42` | time | 08:00 | | inactivity warnings |
| `0x43` | time | 21:00 | | inactivity warnings |
| `0x44` | bool | true | | inactivity warnings |
| `0x45` | time | 12:00 | | inactivity warnings |
| `0x46` | time | 14:00 | | inactivity warnings |
| `0x51` | bool | true | | goals |
| `0x52` | int | `8000` | `2000` to `30000` | goals |
| `0x53` | short | `300` | `200` to `3000` | goals |
| `0x54` | int | `600` | `600` to `36000` | goals |
| `0x55` | short | `480` | `0` to `1440` | goals |
| `0x56` | short | `12` | `6` to `16` | goals |
| `0x57` | short | `30` | `5` to `90` | goals |
| `0x71` | byte | `0` | `0`, `1` | not identified |
| `0x21` | bool | false | | not identified |
| `0x22` | bool | false | | not identified |

`0x41` to `0x46` and `0x51` to `0x57` are named as families only; which one is which is not set down here.

**The other groups,** each read whole without constraints. None of their settings is identified here:

```text
03 00 09 00 → 04010901000b0410010502065000640078008c00a000b4000602066200760089009d00b100c50007014100201000300b0031301100401100421001501000511000
03 00 0a 00 → 04010a010003090b012c0b012d0b00
03 00 0b 00 → 04010b010003010b00020b00030b00
03 00 00 00 → 0401000100030b0b010c0b00100b01
```

- `0x09`, version `1`, 11 settings: `0x04` byte `1`; `0x05` short list `80, 100, 120, 140, 160, 180`; `0x06` short list `98, 118, 137, 157, 177, 197`; `0x07` short `65`; `0x20` byte `0`; `0x30` bool false; `0x31` time 17:00; `0x40` an empty byte list; `0x42` byte `1`; `0x50` byte `0`; `0x51` byte `0`.
- `0x0A`, version `1`: `0x09` true, `0x2C` true, `0x2D` false.
- `0x0B`, version `1`: `0x01`, `0x02` and `0x03`, all false.
- `0x00`, version `1`: `0x0B` true, `0x0C` false, `0x10` true.
