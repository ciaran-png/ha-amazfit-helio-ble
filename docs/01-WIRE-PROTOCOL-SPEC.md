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
  2. Strap replies `10 01 01 <count_or_len_u32_le> <start_timestamp...>` on `EP 0x004B`.
  3. If `count_or_len > 0`, write `02` to `EP 0x004B`; strap streams data packets on GATT `00000005` (each prefixed with a 1-byte sequence counter) and concludes with `10 02 01 <crc32_u32_le>` on `EP 0x004B`.
  4. **Critical non-destructive close:** Write **`03 00`** (NOT `03 01`) to `EP 0x004B` so the strap's internal sync cursor is preserved.
- **Verified `dtype` Buckets:**
  - **`dtype = 0x01` (`8 bytes / minute`):** `[category_u8, movement_intensity_u8, steps_u8, avg_hr_u8, b4, b5, b6, b7]`, one record per minute, stamped at the start of the minute. Checked against 2,840 consecutive minutes covering two full nights.
    - `category` is two nibbles. **Low nibble = wear / sleep flag:**
      - `0x_0`: worn and awake
      - `0x_3`: not worn (`avg_hr == 0xFF` once the strap has been off for a minute)
      - `0x_6`: on the charger (`avg_hr == 0xFF` after the first minute)
      - `0x_8`: **asleep**. Sleep settles at `0x78`; the first minute or two of a sleep run can still carry the class of the awake minutes before it (`0x58`, `0x68`).
    - **High nibble = movement class while worn:** `0x4_` brisk movement (walking pace, steps in most minutes), `0x5_` still, `0x6_` light movement, `0x7_` unclassified / transition (the first minutes after the strap goes on, and the class most not-worn, charging and sleep minutes carry). `0x1_` to `0x3_` did not occur.
    - `b5` sits near `7` while awake, climbs as sleep approaches and holds at `55` while asleep; `b6` and `b7` are `0x00` awake and `0x80` asleep (from the second minute of a sleep run on). No sleep-stage information was seen in this record.
    - The `0x001D` `06 01` / `06 00` pushes land two to three seconds after the end of the first minute whose flag changed.
  - **One reply = one contiguous run.** A fetch answers with the run of records that starts at or after the requested timestamp and stops at the first minute missing from the log, even when newer records exist. Request again from the end of the run (`first record + count`) to continue; a reader that wants the current minute has to follow the runs to the end.
  - **`dtype = 0x13` (`1 byte / minute`):** **Auto-Stress Score (`1–100`)**, `0xFF` when unmeasured.
  - **`dtype = 0x4C` (`zlib` stream, `78 01` header):** **1-Second Continuous Internal Heart Rate Buffer** — decompresses to packed `5-byte` records `[uint32_le unix_epoch, uint8_t heart_rate_bpm]`, giving 1-second-resolution heart rate during periodic battery-saver polls without holding a continuous BLE connection.
