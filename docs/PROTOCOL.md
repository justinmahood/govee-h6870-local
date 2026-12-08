# Govee H6870 Local Protocol Reference

Hardware & protocol findings verified empirically on a **Govee H6870** (*Christmas Sparkle String Lights* — 66 ft, 250 RGBWIC UNI-IC LEDs, 5V 3A, Wi-Fi HW/SW `1.04.02 / 1.03.08`, BLE HW/SW `3.06.01 / 1.01.15`).

---

## 1. Local LAN UDP (`4001` / `4002` / `4003`)

Requires toggling **LAN Control ON** once in the Govee Home app (Device Settings). After that, all control is 100% local with zero cloud dependency.

| Port | Direction | Purpose |
| --- | --- | --- |
| UDP `4001` | Multicast `239.255.255.250` / Broadcast | Discovery (`{"msg":{"cmd":"scan","data":{"account_topic":"reserve"}}}`) |
| UDP `4002` | Device → Host | `scan` and `devStatus` JSON responses |
| UDP `4003` | Host → Device (unicast) | `devStatus`, `turn`, `brightness`, `colorwc`, **`razer`**, **`ptReal`** |

### Standard Commands
- `turn`: `{"msg":{"cmd":"turn","data":{"value":1}}}`
- `brightness`: `{"msg":{"cmd":"brightness","data":{"value":1..100}}}` — **scales output in hardware even while `razer` streaming is active**, preserving full 8-bit per-channel color depth when dimmed.
- `colorwc`: `{"msg":{"cmd":"colorwc","data":{"color":{"r":0,"g":0,"b":0},"colorTemInKelvin":2700}}}` — drives the dedicated RGBWIC white diode mix when `colorTemInKelvin > 0` (`2000–9000K`).

---

## 2. Real-Time Per-LED Streaming (`razer` over UDP `4003`)

JSON envelope (strictly requires JSON; raw binary UDP packets are ignored):
```json
{"msg":{"cmd":"razer","data":{"pt":"<base64>"}}}
```

### Binary Frames (`BB` magic byte + trailing XOR checksum)
- **Arm streaming (blanks strand):** `BB 00 01 B1 01 0A`
- **Disarm streaming:** `BB 00 01 B1 00 0B`
- **Pixel frame (`B0`):**
  ```text
  BB <len_hi> <len_lo> B0 <mode> <count> (R G B)*count <xor>
  ```
  where `len = 2 + 3 * count` (16-bit big-endian byte count after `B0`, excluding checksum).

### Verified Hardware Limits & Exact 243 → 250 Mapping
- **UDP receive buffer:** **1024 bytes** hard cap.
  - `count = 243` → `736` binary bytes → `984` base64 chars → **`1023`-byte JSON** (no trailing NUL) → **accepted**.
  - `count = 244` → **`1028`-byte JSON** → **dropped**.
- **Frame rate:** Smooth all the way up to **50+ FPS** at `count = 243`.
- **Exact physical LED distribution** for `125 <= count <= 243` (`rem = 250 - count`):
  - Front `ceil(rem / 2)` entries map to **2 physical LEDs each**
  - Middle entries map **1-to-1** to individual LEDs
  - Tail `floor(rem / 2)` entries map to **2 physical LEDs each**
  - At `count = 243` (`rem = 7`):
    - Indices `0..3` → physical LEDs `0..7` (4 pairs)
    - Indices `4..239` → physical LEDs `8..243` (**236 individual 1:1 LEDs**)
    - Indices `240..242` → physical LEDs `244..249` (3 pairs)

---

## 3. Built-in Scenes & Custom Onboard Synthesis (`ptReal` over UDP `4003`)

`ptReal` tunnels raw 20-byte Govee BLE frames (`0x33` / `0xA3`, zero-padded, byte 19 = XOR checksum) over Wi-Fi UDP `4003` **with no BLE encryption handshake**:
```json
{"msg":{"cmd":"ptReal","data":{"command":["<base64_20B_frame>", ...]}}}
```

All **161 official H6870 scenes** (cached offline in `scenes_h6870_raw.json`, originally fetched once from the unauthenticated static catalog `https://app2.govee.com/appsku/v1/light-effect-libraries?sku=H6870`) fall into 3 families:

| `sceneType` | Count | Packet Format |
| --- | --- | --- |
| `0` | 15 | Single activation frame: `33 05 04 <code_lo> <code_hi> ... <xor>` |
| `2` | 80 | `A3` multipart upload (first frame `A3 00 01 <n_frames> 02 <payload...>`, middle `A3 <idx>`, last `A3 FF`) + `33 05 04 <code_lo> <code_hi>` |
| `5` | 66 | Strip leading `0x49` from `scenceParam`, upload via `A3` multipart with header `0x58` + `33 05 04 <code_lo> <code_hi>` |

### Live Custom Onboard Synthesis (`type=5` / `0x49` Engine)
Single-layer `type=5` payloads (e.g., *Christmas Stripe B*) have the layout:
```text
49 <len_u16_le> <layers> <effect_id> <dir> <speed_0_100> ... <color_count> (R G B)*color_count
```
Mutating `speed`, `color_count`, the RGB palette bytes, and updating `<len_u16_le>` lets the H6870 controller run custom-colored, custom-speed animations **autonomously on its own MCU** with zero ongoing network traffic.

---

## 4. Encrypted Direct BLE GATT (`govee_ble_h6870.py`)

- **Service:** `00010203-0405-0607-0809-0a0b0c0d1910` (`2b11` write, `2b10` notify)
- **Cipher:** AES-128-ECB on each full 16-byte block + RC4 (restarted per packet) on remaining tail bytes, using the same 16-byte key.
- **Handshake:**
  1. Send `e7 01 <17 random bytes> <xor>` encrypted with PSK `"MakingLifeSmarte"`.
  2. Device replies `e7 01 <16-byte session_key> 00 <xor>` (decrypted with PSK).
  3. Send `e7 02 <17 random bytes> <xor>` encrypted with PSK; wait for `e7 02` reply.
  4. Switch cipher key to `session_key` for all subsequent `aa` queries, `33` commands, and `a4` multi-part **250/250-LED onboard DIY drawings** (`a4 ...` + `33 05 0a 20 03 03`).
