# Govee H6870 Local Protocol Reference

[Documentation](README.md) / H6870 protocol

The hardware observations below come from a 250-LED Govee H6870 with Wi-Fi hardware/firmware `1.04.02 / 1.03.08` and BLE hardware/firmware `3.06.01 / 1.01.15`.

## 1. Local LAN UDP (`4001` / `4002` / `4003`)

Enable **LAN Control** once in the Govee Home app (**Device Settings -> LAN Control**). The commands in this section travel directly between the host and the strand.

| Port | Direction | Purpose |
| --- | --- | --- |
| UDP `4001` | Host -> Multicast `239.255.255.250` / Broadcast | Discovery (`{"msg":{"cmd":"scan","data":{"account_topic":"reserve"}}}`) |
| UDP `4002` | Device -> Host | `scan` and `devStatus` JSON responses |
| UDP `4003` | Host -> Device (unicast) | `devStatus`, `turn`, `brightness`, `colorwc`, `razer`, `ptReal` |

### Standard JSON Commands (UDP `4003`)

| Command | Payload | Behavior |
| --- | --- | --- |
| `turn` | `{"msg":{"cmd":"turn","data":{"value":1}}}` | Power on (`1`) or off (`0`). |
| `brightness` | `{"msg":{"cmd":"brightness","data":{"value":50}}}` | Sets controller brightness (1–100), including during `razer` streaming. |
| `colorwc` | `{"msg":{"cmd":"colorwc","data":{"color":{"r":0,"g":0,"b":0},"colorTemInKelvin":2700}}}` | Sets solid RGB when `colorTemInKelvin == 0`, or drives the dedicated RGBWIC white diode mix when `colorTemInKelvin > 0` (`2000-9000K`). |
| `devStatus` | `{"msg":{"cmd":"devStatus","data":{}}}` | Requests current power, brightness, RGB, and Kelvin status (replied on UDP `4002`). |

## 2. Real-Time Per-LED Streaming (`razer` over UDP `4003`)

The [LAN client](../packages/govee-h6870-control/src/protocol/lan.py) sends the binary frame as Base64 inside this JSON envelope.

```json
{"msg":{"cmd":"razer","data":{"pt":"<base64>"}}}
```

### Binary Frame Format (`0xBB` Magic + Trailing XOR Checksum)

A `razer` payload starts with `0xBB` and ends with the XOR of the preceding bytes.

| Frame | Hex / Layout | Notes |
| --- | --- | --- |
| Arm streaming | `BB 00 01 B1 01 0A` | Enters `razer` streaming mode and blanks the strand. |
| Disarm streaming | `BB 00 01 B1 00 0B` | Exits `razer` mode before switching back to `colorwc` or `ptReal`. |
| Pixel frame (`B0`) | `BB <len_hi> <len_lo> B0 <mode> <count> (R G B)*count <xor>` | `len = 2 + 3 * count` (16-bit big-endian byte count after `B0`, excluding `<xor>`). |

### Datagram size and pixel mapping

| Entries | Binary frame | Base64 text | Compact JSON, without trailing NUL | Observed result |
| --- | --- | --- | --- | --- |
| 243 | 736 bytes | 984 characters | 1,024 bytes | Accepted |
| 244 | 739 bytes | 988 characters | 1,028 bytes | Dropped |

The engine uses 243 entries. Its frame rate cap defaults to 50 FPS. Sustained throughput depends on the host and workload.

For entry counts from 125 through 243, the observed layout pairs physical LEDs at both ends and assigns the middle entries one LED each. With `rem = 250 - count`, the front has `ceil(rem / 2)` pairs and the tail has `floor(rem / 2)` pairs.

The engine uses the following mapping at `count = 243` (`rem = 7`).

| `razer` Index Range | Physical LED Range | Mapping |
| --- | --- | --- |
| `0..3` (4 entries) | `0..7` (8 LEDs) | 4 pairs (2 LEDs per entry) |
| `4..239` (236 entries) | `8..243` (236 LEDs) | 1:1 individual LEDs |
| `240..242` (3 entries) | `244..249` (6 LEDs) | 3 pairs (2 LEDs per entry) |

[`map_250_to_243()`](../packages/govee-h6870-control/src/protocol/layout.py) averages each edge pair when converting a 250-LED frame down to the 243-entry `razer` packet.

## 3. Built-in Scenes & Custom Onboard Synthesis (`ptReal` over UDP `4003`)

`ptReal` carries 20-byte scene frames over LAN UDP `4003`. The first 19 bytes contain the command and any zero padding. The last byte is their XOR. See the [scene encoder](../packages/govee-h6870-control/src/protocol/catalog.py).

```json
{"msg":{"cmd":"ptReal","data":{"command":["<base64_20B_frame>"]}}}
```

The [bundled catalog](../packages/govee-h6870-control/src/protocol/scenes_h6870_raw.json) contains 161 scenes from the [Govee H6870 SKU catalog](https://app2.govee.com/appsku/v1/light-effect-libraries?sku=H6870).

| `sceneType` | Count | Packet Format |
| --- | --- | --- |
| `0` | 15 | Single activation frame: `33 05 04 <code_lo> <code_hi> ... <xor>` |
| `2` | 80 | `A3` multipart upload (first frame `A3 00 01 <n_frames> 02 <payload...>`, middle `A3 <idx>`, last `A3 FF`) followed by `33 05 04 <code_lo> <code_hi>` |
| `5` | 66 | Strip leading `0x49` from `scenceParam`, upload via `A3` multipart with header `0x58`, followed by `33 05 04 <code_lo> <code_hi>` |

### Speed and palette overrides for type 5 scenes

Single-layer `type=5` payloads (such as *Christmas Stripe B*, *Rainbow B*, and *Aurora B*) use this payload layout.

```text
49 <len_u16_le> <layers> <effect_id> <dir> <speed_0_100> ... <color_count> (R G B)*color_count
```

The scene encoder can replace the speed and RGB palette and update the payload length. After activation, the controller runs the scene without a host frame stream.

## 4. Encrypted Direct BLE GATT (`packages/govee-h6870-control/src/protocol/ble.py`)

Direct BLE control and capture decryption are implemented in `packages/govee-h6870-control/src/protocol/ble.py` (optional `[ble]` extra: `bleak`, `cryptography`).

- **GATT Service:** `00010203-0405-0607-0809-0a0b0c0d1910`
  - **Write characteristic:** `00010203-0405-0607-0809-0a0b0c0d2b11`
  - **Notify characteristic:** `00010203-0405-0607-0809-0a0b0c0d2b10`
- **Cipher:** AES-128-ECB on every full 16-byte block + RC4 (reinitialized per packet) on remaining tail bytes, using the same 16-byte key. Plaintext ends with the XOR checksum of all preceding bytes.
- **Handshake sequence:**
  1. Send `e7 01 <17 random bytes> <xor>` encrypted with PSK `"MakingLifeSmarte"`.
  2. Device replies `e7 01 <16-byte session_key> 00 <xor>` (decrypt with PSK to extract `session_key` from bytes `2..17`).
  3. Send `e7 02 <17 random bytes> <xor>` encrypted with PSK and wait for the `e7 02` reply.
  4. Switch the cipher key to `session_key` for all subsequent `aa` status queries, `33` commands, and `a4` multi-part **250/250-LED onboard DIY drawings** (`a4 ...` + `a4 ff ff <xor>` terminator + `33 05 0a 20 03 03` activate).
