# Govee H6870 Local Protocol Reference

Hardware and protocol behavior verified empirically on a **Govee H6870** (*Christmas Sparkle String Lights*, 66 ft, 250 RGBWIC UNI-IC LEDs, 5V 3A, Wi-Fi HW/SW `1.04.02 / 1.03.08`, BLE HW/SW `3.06.01 / 1.01.15`).

---

## 1. Local LAN UDP (`4001` / `4002` / `4003`)

Enable **LAN Control** once in the Govee Home app (**Device Settings -> LAN Control**). After that, all control is local over LAN UDP with no cloud dependency.

| Port | Direction | Purpose |
| --- | --- | --- |
| UDP `4001` | Host -> Multicast `239.255.255.250` / Broadcast | Discovery (`{"msg":{"cmd":"scan","data":{"account_topic":"reserve"}}}`) |
| UDP `4002` | Device -> Host | `scan` and `devStatus` JSON responses |
| UDP `4003` | Host -> Device (unicast) | `devStatus`, `turn`, `brightness`, `colorwc`, `razer`, `ptReal` |

### Standard JSON Commands (UDP `4003`)

| Command | Payload | Behavior |
| --- | --- | --- |
| `turn` | `{"msg":{"cmd":"turn","data":{"value":1}}}` | Power on (`1`) or off (`0`). |
| `brightness` | `{"msg":{"cmd":"brightness","data":{"value":1..100}}}` | **Scales output in hardware even while `razer` streaming is active**, preserving full 8-bit per-channel color depth when dimmed. |
| `colorwc` | `{"msg":{"cmd":"colorwc","data":{"color":{"r":0,"g":0,"b":0},"colorTemInKelvin":2700}}}` | Sets solid RGB when `colorTemInKelvin == 0`, or drives the dedicated RGBWIC white diode mix when `colorTemInKelvin > 0` (`2000-9000K`). |
| `devStatus` | `{"msg":{"cmd":"devStatus","data":{}}}` | Requests current power, brightness, RGB, and Kelvin status (replied on UDP `4002`). |

---

## 2. Real-Time Per-LED Streaming (`razer` over UDP `4003`)

Implemented in `govee_h6870/protocol/lan.py`. The controller strictly requires the JSON envelope below (raw binary UDP datagrams are ignored):

```json
{"msg":{"cmd":"razer","data":{"pt":"<base64>"}}}
```

### Binary Frame Format (`0xBB` Magic + Trailing XOR Checksum)

All `razer` payloads begin with `0xBB` and end with the XOR checksum of every preceding byte:

| Frame | Hex / Layout | Notes |
| --- | --- | --- |
| Arm streaming | `BB 00 01 B1 01 0A` | Enters `razer` streaming mode and blanks the strand. |
| Disarm streaming | `BB 00 01 B1 00 0B` | Exits `razer` mode before switching back to `colorwc` or `ptReal`. |
| Pixel frame (`B0`) | `BB <len_hi> <len_lo> B0 <mode> <count> (R G B)*count <xor>` | `len = 2 + 3 * count` (16-bit big-endian byte count after `B0`, excluding `<xor>`). |

### Verified Hardware Limits & Exact `243 -> 250` LED Mapping

- **Hard UDP receive buffer cap:** **1024 bytes**.
  - `count = 243`: `736` binary bytes -> `984` base64 chars -> **`1023`-byte JSON** (no trailing NUL) -> **accepted**.
  - `count = 244`: **`1028`-byte JSON** -> **dropped**.
- **Frame rate:** Smooth up to **50+ FPS** at `count = 243`.
- **Exact physical LED distribution** for `125 <= count <= 243` (where `rem = 250 - count`):
  - Front `ceil(rem / 2)` entries map to **2 physical LEDs each**
  - Middle entries map **1-to-1** to individual physical LEDs
  - Tail `floor(rem / 2)` entries map to **2 physical LEDs each**

At `count = 243` (`rem = 7`):

| `razer` Index Range | Physical LED Range | Mapping |
| --- | --- | --- |
| `0..3` (4 entries) | `0..7` (8 LEDs) | 4 pairs (2 LEDs per entry) |
| `4..239` (236 entries) | `8..243` (236 LEDs) | 1:1 individual LEDs |
| `240..242` (3 entries) | `244..249` (6 LEDs) | 3 pairs (2 LEDs per entry) |

`map_250_to_243()` averages each edge pair when converting a 250-LED frame down to the 243-entry `razer` packet.

---

## 3. Built-in Scenes & Custom Onboard Synthesis (`ptReal` over UDP `4003`)

Implemented in `govee_h6870/scenes/catalog.py`. `ptReal` tunnels raw 20-byte Govee BLE frames (`0x33` / `0xA3`, zero-padded to 19 bytes, byte 19 = XOR checksum) over Wi-Fi UDP `4003` **without requiring a BLE encryption handshake**:

```json
{"msg":{"cmd":"ptReal","data":{"command":["<base64_20B_frame>", ...]}}}
```

All **161 official H6870 scenes** are cached offline in `govee_h6870/scenes/scenes_h6870_raw.json` (originally fetched once from Govee's unauthenticated static SKU catalog `https://app2.govee.com/appsku/v1/light-effect-libraries?sku=H6870`) and fall into 3 families:

| `sceneType` | Count | Packet Format |
| --- | --- | --- |
| `0` | 15 | Single activation frame: `33 05 04 <code_lo> <code_hi> ... <xor>` |
| `2` | 80 | `A3` multipart upload (first frame `A3 00 01 <n_frames> 02 <payload...>`, middle `A3 <idx>`, last `A3 FF`) followed by `33 05 04 <code_lo> <code_hi>` |
| `5` | 66 | Strip leading `0x49` from `scenceParam`, upload via `A3` multipart with header `0x58`, followed by `33 05 04 <code_lo> <code_hi>` |

### Live Custom Onboard Synthesis (`type=5` / `0x49` Engine)

Single-layer `type=5` payloads (such as *Christmas Stripe B*, *Rainbow B*, and *Aurora B*) follow the structure:

```text
49 <len_u16_le> <layers> <effect_id> <dir> <speed_0_100> ... <color_count> (R G B)*color_count
```

Patching `<speed_0_100>`, `<color_count>`, and the RGB palette bytes — then updating `<len_u16_le>` — lets the H6870 controller run custom-colored, custom-speed animations **autonomously on its own MCU** with zero ongoing LAN traffic.

---

## 4. Encrypted Direct BLE GATT (`govee_h6870/protocol/ble.py`)

Direct BLE control and capture decryption are implemented in `govee_h6870/protocol/ble.py` (optional `[ble]` extra: `bleak`, `cryptography`).

- **GATT Service:** `00010203-0405-0607-0809-0a0b0c0d1910`
  - **Write characteristic:** `00010203-0405-0607-0809-0a0b0c0d2b11`
  - **Notify characteristic:** `00010203-0405-0607-0809-0a0b0c0d2b10`
- **Cipher:** AES-128-ECB on every full 16-byte block + RC4 (reinitialized per packet) on remaining tail bytes, using the same 16-byte key. Plaintext ends with the XOR checksum of all preceding bytes.
- **Handshake sequence:**
  1. Send `e7 01 <17 random bytes> <xor>` encrypted with PSK `"MakingLifeSmarte"`.
  2. Device replies `e7 01 <16-byte session_key> 00 <xor>` (decrypt with PSK to extract `session_key` from bytes `2..17`).
  3. Send `e7 02 <17 random bytes> <xor>` encrypted with PSK and wait for the `e7 02` reply.
  4. Switch the cipher key to `session_key` for all subsequent `aa` status queries, `33` commands, and `a4` multi-part **250/250-LED onboard DIY drawings** (`a4 ...` + `a4 ff ff <xor>` terminator + `33 05 0a 20 03 03` activate).
