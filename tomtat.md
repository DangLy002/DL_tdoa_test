# Tài liệu Triển khai & Lập trình FiRa DL-TDoA cho iPhone (Qorvo QM35 + ESP32 BLE OOB + iOS Nearby Interaction)

> **Trạng thái xác minh thực tế:** Đã chạy thành công end-to-end (nhận đo đạc DL-TDoA trực tiếp trên iPhone) với cấu hình: **3 Anchor Qorvo QM35825DK-05 (`A`, `C`, `D`) + ESP32-D0WD-V3 BLE OOB (`COM7`) + iPhone chạy iOS 27.2.1 (`DLTDOAReceiver`)**.

---

## 1. Tổng quan Kiến trúc Hệ thống

Hệ thống định vị **Downlink Time-Difference-of-Arrival (DL-TDoA)** cho phép **không giới hạn số lượng iPhone** nhận tín hiệu UWB thụ động (chỉ nghe, không phát UWB) từ cụm Anchor đồng bộ thời gian với nhau.

```mermaid
flowchart LR
    subgraph Anchors["Cụm Anchor UWB (Qorvo QM35825DK-05)"]
        A["Kit A (Initiator + Time Ref)<br/>MAC: a1:a1<br/>Round 0: POLL + FINAL"]
        C["Kit C (Responder)<br/>MAC: a3:a3<br/>Round 0: RESP"]
        D["Kit D (Responder)<br/>MAC: a4:a4<br/>Round 0: RESP"]
        B["Kit B (Responder - tùy chọn)<br/>MAC: a2:a2<br/>Round 0: RESP"]
        A <-->|"UWB DS-TWR Ch9 / Pre10 / 250ms"| C
        A <-->|"UWB DS-TWR Ch9 / Pre10 / 250ms"| D
        A <-->|"UWB DS-TWR"| B
    end

    PC["Host PC (Windows)<br/>launch_4_anchors.py<br/>run_fira_dt.py<br/>advertise_dltdoa_oob.py"]
    ESP["ESP32 DevKit (COM7)<br/>esp32_fira_oob<br/>BLE MAC: 94:E6:86:0D:A1:A1"]
    IP["iPhone (iOS 27.2.1)<br/>nearbyd + Rose UWB<br/>App: DLTDOAReceiver"]

    PC -->|"FT4222 / COM UCI"| Anchors
    PC -->|"USB Serial 115200"| ESP
    ESP -->|"BLE OOB ADV_NONCONN_IND<br/>Luân phiên 0xFFF3 / 0xFFF4 (150ms)"| IP
    Anchors -.->|"UWB DL-TDoA Broadcast (SP1)<br/>POLL + RESP + FINAL + Tọa độ"| IP
```

### Vai trò các thành phần chính trong repository

| Thành phần | Đường dẫn | Chức năng |
|---|---|---|
| Launcher đa Anchor | `Samples/Python/UWB-Qorvo-Tools/scripts/fira/run_fira_dt/launch_4_anchors.py` | Tự nhận diện kit QM35 theo `SoC ID`, khởi chạy lần lượt Initiator/Responder, kiểm tra readback STS và gọi publisher BLE OOB |
| Điều khiển từng QM35 | `Samples/Python/UWB-Qorvo-Tools/scripts/fira/run_fira_dt/run_fira_dt.py` | Reset QM35 (`--reset`), cấu hình UCI `dt-anchor`, gắn tọa độ, xuất readback JSON |
| Builder & Publisher BLE OOB | `Samples/Python/UWB-Qorvo-Tools/scripts/fira/run_fira_dt/advertise_dltdoa_oob.py` | Đọc cấu hình từ log Initiator `A.stdout.log`, đóng gói TLV chuẩn FiRa (`minimal`/`fragmented`/`extended`), đẩy qua ESP32 hoặc WinRT |
| Kiểm tra đối chiếu STS | `Samples/Python/UWB-Qorvo-Tools/scripts/fira/run_fira_dt/sts_readback.py` | Đảm bảo `VendorId` và `StaticStsIv` trên chip QM35 khớp từng byte với gói BLE OOB |
| Firmware ESP32 BLE OOB | `Samples/Python/UWB-Qorvo-Tools/scripts/fira/run_fira_dt/esp32_fira_oob/src/main.cpp` | Phát gói raw BLE OOB từ 1 địa chỉ MAC công khai cố định khớp Initiator (`94:E6:86:0D:A1:A1`) |
| Ứng dụng iOS | `Samples/iOS/DLTDOAReceiver/DLTDOAReceiver/` | Khởi chạy `NISession` với `NIDLTDOAConfiguration`, nhận callback `didUpdateDLTDOA`, giải vị trí 2D bằng `DLTDOASolver` |
| Profile gỡ lỗi Apple | `NearbyInteractionLogging.mobileconfig` | Bật log `Private` và `roseEnableFirmwareLogs` để xem giá trị thật trong `nearbyd` |

---

## 2. Những phát hiện cốt lõi bắt buộc phải tuân thủ (Đã kiểm chứng trên iOS 27.2.1)

Đây là 5 nguyên nhân thực tế đã chặn hệ thống trong quá trình tích hợp và cách xử lý dứt điểm:

### 2.1. Apple `nearbyd` lấy `peer_addr[0]` của Initiator từ 2 byte cuối của BLE MAC (ghi đè TLV `0x06`)
- Khi quét BLE OOB, `nearbyd` **không dùng** giá trị `DeviceMacAddress` trong TLV `0x06` mà **tự lấy 2 byte cuối của địa chỉ Bluetooth MAC của thiết bị phát BLE** làm địa chỉ ngắn (`Mac_address` / `peer_addr[0]`) của Initiator Anchor.
- **Ví dụ thực tế từ log:** ESP32 ban đầu có BT MAC mặc định `94:E6:86:0D:F0:92`. Dù TLV `0x06` ghi `a1 a1`, `nearbyd` vẫn báo:
  - `BLE Scanned OOB: Mac addr: [0xf092]`
  - `peer_addr: [f092, 0, 0, 0, 0, 0, 0, 0, 0, 0]`
  - Chip Rose thấy tín hiệu RF (`cfo_ppt ~ 2 ppm`) nhưng từ chối khung POLL (`POLL rx_status: 0x1`) và hết giờ sau `400 ms` (`SessionSyncTimeout`).
- **Quy tắc bắt buộc:** **2 byte cuối của BLE MAC thiết bị phát OOB PHẢI TRÙNG KHỚP với `DeviceMacAddress` của Initiator Anchor (Kit A)**. Trong hệ thống này:
  - ESP32 đặt BT MAC công khai: `94:E6:86:0D:A1:A1` → 2 byte cuối = `0xA1A1`.
  - Kit A đặt `--mac=a1:a1` → `0xA1A1` (đối xứng 2 byte, miễn nhiễm sai thứ tự byte LE/BE).

### 2.2. iOS `nearbyd` quét BLE passive — cần phát cả `0xFFF3` và `0xFFF4` bằng primary `ADV_NONCONN_IND`
- Windows Bluetooth adapter thông thường trên PC không hỗ trợ BLE 5.0 Extended Advertising (`is_extended_advertising_supported = False`, giới hạn 31 byte) và WinRT không cho chạy song song 2 `BluetoothLEAdvertisementPublisher` Service Data cùng lúc (báo `error=2`).
- Nếu dùng ESP32 kiểu `ADV_IND (0xFFF3)` + `SCAN_RSP (0xFFF4)`, bộ quét passive của `nearbyd` không gửi `SCAN_REQ` nên không thấy gói `0xFFF4` (`SessionId`).
- **Giải pháp đã kiểm chứng:** ESP32 phát chế độ **`ALT 150`** — dùng `ADV_TYPE_NONCONN_IND` (non-connectable primary ADV) và luân phiên cứ `150 ms` đổi payload primary giữa Packet #1 (`0xFFF3`, fragment `0xF4`) và Packet #2 (`0xFFF4`, fragment `0xF5`) từ **cùng 1 địa chỉ BLE MAC công khai tĩnh** `94:E6:86:0D:A1:A1`. `nearbyd` ghép đủ 2 mảnh trong ~1 giây.

### 2.3. Bộ tham số UWB đã xác minh khớp 100% giữa QM35 và Apple Rose (`Built FiRa localization packet V1`)

| Tham số | Giá trị trên QM35 (`A.readback.json`) | TLV trong BLE OOB | Giá trị Apple Rose đã nhận (`log13_19.pdf`) |
|---|---|---|---|
| `ChannelNumber` | `9` (`0x09`) | `0x04` = `09` | `channel: 1` (tức kênh 9) |
| `PreambleCodeIndex` | `10` (`0x0A`) | `0x14` = `0a` | `preamble: 1` (tức preamble 10) |
| `SfdId` | `2` (`0x02`) | mặc định FiRa | `sfd_id: 2` |
| `RframeConfig` | `1` (SP1) | mặc định DL-TDoA | SP1 |
| `StsConfig` | `0` (Static STS) | `0x02 0x00` (Profile) | Static STS |
| `PrfMode` / `PsduDataRate` | `0` (BPRF 62.4MHz) / `0` (6.81Mbps) | mặc định BPRF | BPRF / 6.81Mbps |
| `PreambleDuration` / `StsLength` / `NumberOfStsSegments` | `1` (64 sym) / `1` (64 sym) / `1` | mặc định BPRF | 64 / 64 / 1 |
| `SlotDuration` | `2400` RSTU (`2 ms`) | `0x08` = `60 09` (LE) | `nrstus_per_slot: 2400` |
| `SlotsPerRr` | `10` (`0x0A`) | `0x1B` = `0a` | `nslots_per_round: 10` |
| `RangingDuration` | `250` ms (`0xFA`) | `0x09` = `fa 00 00 00` (LE) | `interval_ms: 250` (`nrounds_per_block: 12`) |
| `DlTdoaRangingMethod` | `1` (DS-TWR: POLL + RESP + FINAL) | mặc định | `POLL` + `resp` + `FINAL` |
| `DlTdoaTxTimestampConf` | `0x03` (64-bit, Common time base) | mặc định | Hợp lệ |
| `InitiatorRoundIndex` | Round `0` (`[(0,init)]`) | `0x52` = `00` | `Round_index: [0]` |
| `SessionId` / `networkIdentifier` | `707406378` (`0x2A2A2A2A`) | `0x9F` = `2a 2a 2a 2a` | `uwb_ses_id: 0x2a2a2a2a` |
| `VendorId` | `[0x07, 0x07]` | `0x27` = `07 07` | `vendor_id: 0x707` (`1799`) |
| `StaticStsIv` | `[1, 1, 1, 1, 1, 1]` | `0x28` = `01 01 01 01 01 01` | `static_sts_iv: [01, 01, 01, 01, 01, 01]` |
| `DeviceMacAddress` (Kit A) | `a1:a1` (`0xA1A1`) | `0x06` = `a1 a1` + **BLE MAC `...:A1:A1`** | `peer_addr: [a1a1, 0, ...]` |

> **Lưu ý về `--symmetric-ids`:** Dùng các giá trị đối xứng (`0x2A2A2A2A`, `0x0707`, `01:01:01:01:01:01`, `a1:a1`..`a4:a4`) giúp loại trừ hoàn toàn lỗi đảo thứ tự byte (Little Endian vs Big Endian) giữa QM35 UCI, BLE OOB và iOS.

### 2.4. Luôn gửi `CORE_DEVICE_RESET` (`--reset`) cho QM35 trước khi `session_init`
- Nếu phiên chạy trước bị ngắt đột ngột, QM35 có thể vẫn giữ session cũ chạy ngầm gây đụng khe thời gian hoặc lệch `session_handle`.
- `launch_4_anchors.py` đã tự truyền `--reset` vào `run_fira_dt.py` (gọi `client.reset()` rồi chờ `0.45s` trước `session_init`).

### 2.5. Xóa cache `nearbyd` khi đổi cấu hình Anchor
- `nearbyd` giữ cache các anchor đã quét BLE OOB trong cửa sổ **2 phút** (`round-robin oldest in 2min window`).
- Mỗi khi thay đổi MAC/Session/Timing của Anchor hoặc ESP32, nên **tắt hẳn app iOS (swipe kill) rồi mở lại** (hoặc chờ hết phiên cũ) trước khi bấm Start.

---

## 3. Đặc tả Gói BLE OOB (FiRa Untracked Navigation Profile `0x02 / 0x00`)

Gói BLE OOB sử dụng 2 Service Data 16-bit UUID của FiRa:
- **Packet #1 — UUID `0xFFF3`** (LE: `f3 ff`), fragment header **`0xF4`** (mảnh đầu, có tiếp theo)
- **Packet #2 — UUID `0xFFF4`** (LE: `f4 ff`), fragment header **`0xF5`** (mảnh cuối)

### 3.1. Chuỗi byte đã xác minh hoạt động với iOS 27.2.1

**Packet #1 (`UUID 0xFFF3`, tổng 31 byte AD):**
```text
1e 16 f3 ff f4 5f 1f 02 00 06 02 a1 a1 04 01 09 14 01 0a 27 02 07 07 28 06 01 01 01 01 01 01
```
Giải mã từng phần:
- `1e` (30B) `16` (AD Type: Service Data 16-bit UUID) `f3 ff` (UUID `0xFFF3`)
- `f4`: Fragment Header (First fragment of multi-packet FiRa OOB)
- `5f 1f`: FiRa UWB Configuration Sub-Element Header (`Type 0x05`, length = `0x0F + 0x1F = 46` bytes)
- `02 00`: Profile ID `0x02` (Untracked Navigation / DL-TDoA), Config ID `0x00`
- `06 02 a1 a1`: Tag `0x06` (`DeviceMacAddress`) = `a1 a1`
- `04 01 09`: Tag `0x04` (`ChannelNumber`) = `9`
- `14 01 0a`: Tag `0x14` (`PreambleCodeIndex`) = `10`
- `27 02 07 07`: Tag `0x27` (`VendorId`) = `07 07`
- `28 06 01 01 01 01 01 01`: Tag `0x28` (`StaticStsIv`) = `01 01 01 01 01 01`

**Packet #2 (`UUID 0xFFF4`, tổng 27 byte AD):**
```text
1a 16 f4 ff f5 08 02 60 09 1b 01 0a 09 04 fa 00 00 00 52 01 00 9f 04 2a 2a 2a 2a
```
Giải mã từng phần:
- `1a` (26B) `16` (AD Type: Service Data 16-bit UUID) `f4 ff` (UUID `0xFFF4`)
- `f5`: Fragment Header (Last fragment)
- `08 02 60 09`: Tag `0x08` (`SlotDuration`) = `0x0960` = `2400` RSTU (LE)
- `1b 01 0a`: Tag `0x1B` (`SlotsPerRr`) = `10`
- `09 04 fa 00 00 00`: Tag `0x09` (`RangingDuration`) = `250` ms (LE)
- `52 01 00`: Tag `0x52` (`InitiatorRoundIndex`) = `0`
- `9f 04 2a 2a 2a 2a`: Tag `0x9F` (`SessionId`) = `0x2A2A2A2A` = `707406378` (LE)

---

## 4. Triển khai Firmware ESP32 BLE OOB (`esp32_fira_oob`)

### 4.1. Cấu hình dự án PlatformIO
Thư mục: `Samples/Python/UWB-Qorvo-Tools/scripts/fira/run_fira_dt/esp32_fira_oob`

File `platformio.ini`:
```ini
[env:esp32dev]
platform = espressif32@6.9.0
board = esp32dev
framework = arduino
monitor_speed = 115200
upload_speed = 460800
```

### 4.2. Thiết lập BLE MAC khớp Initiator Anchor
Trong `src/main.cpp`, trước khi gọi `btStart()`, firmware gọi `esp_base_mac_addr_set()` (chỉ ghi RAM, không ghi eFuse). Trên ESP32, `ESP_MAC_BT = base_mac + 2`, vì vậy:
```cpp
// base_mac kết thúc bằng A1:9F -> ESP_MAC_BT = 94:E6:86:0D:A1:A1 -> short MAC 0xA1A1
uint8_t base_mac[6] = {0x94, 0xE6, 0x86, 0x0D, 0xA1, 0x9F};
esp_base_mac_addr_set(base_mac);
```
> Nếu sau này triển khai nhiều cụm Anchor (mỗi cụm 1 ESP32 hoặc 1 BLE beacon tích hợp trên Initiator), chỉ cần đặt 2 byte cuối BLE MAC của mỗi Initiator trùng với `DeviceMacAddress` của chính Initiator đó (lưu ý byte cuối `base_mac[5] = target_bt_lsb - 2`).

### 4.3. Giao thức lệnh USB Serial (`115200 baud`, kết thúc bằng `\n`)
| Lệnh | Mô tả | Phản hồi |
|---|---|---|
| `ADV <hex>` | Nạp payload gói #1 (1..31 byte) | `OK ADV_SET <len>` |
| `RSP <hex>` hoặc `RSP` | Nạp payload gói #2 (0..31 byte; để trống để xóa) | `OK RSP_SET <len>` |
| `ALT <ms>` | Chu kỳ luân phiên primary ADV (`150` cho fragmented; `0` = tắt luân phiên) | `OK ALT_SET <ms>` |
| `ADVTYPE AUTO\|NONCONN\|SCAN\|IND` | Kiểu PDU BLE (`AUTO` tự chọn `NONCONN` cho single/ALT, `SCAN` cho ADV+SCAN_RSP) | `OK ADVTYPE_SET <type>` |
| `APPLY` | Dừng phát cũ, nạp cấu hình mới và bắt đầu phát | `OK ADV_STARTED` |
| `STOP` | Dừng phát BLE | `OK ADV_STOPPED` |
| `STATUS` | In trạng thái, BLE MAC, độ dài, `alt_ms`, `adv_type`, `ADV=`, `RSP=` | `STATUS active=...` |

### 4.4. Lệnh biên dịch & nạp firmware cho ESP32
*(Đảm bảo không có script Python nào đang mở cổng `COM7` trước khi nạp)*
```powershell
& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" run `
  -d "d:\QM35\qm35-sdk\Samples\Python\UWB-Qorvo-Tools\scripts\fira\run_fira_dt\esp32_fira_oob" `
  -t upload --upload-port COM7
```

---

## 5. Triển khai Cụm Anchor QM35 trên Host PC

### 5.1. Ánh xạ phần cứng (`KITS` trong `launch_4_anchors.py`)
`launch_4_anchors.py` tự động quét các cổng `FT4222` và `COM` (VID `0x2DE0` / PID `0x1337`), đọc `SoC ID` bằng `get_device_info.py` rồi gán vai trò chính xác cho từng kit:

| Kit | `SoC ID` | Vai trò Round 0 | MAC (`--symmetric-ids`) | Time Ref |
|---|---|---|---|---|
| **A** | `ce7740285be6bfdd0073d80cb012a208` | `init` (Initiator) | `a1:a1` | Có (`--is-time-ref`) |
| **B** | `3b9d9e377a67cc11e3853d079199e8fd` | `resp` (Responder) | `a2:a2` | Không |
| **C** | `e44abf0e89e3ace5b7dc32f548d995c9` | `resp` (Responder) | `a3:a3` | Không |
| **D** | `f94c7c6bf3269b7c7c5632d72389371` | `resp` (Responder) | `a4:a4` | Không |

### 5.2. Quy ước đơn vị tọa độ
- Tham số truyền cho `launch_4_anchors.py` (`--location-a x,y,z`, `--location-b`, `--location-c`, `--location-d`) dùng **đơn vị mét (m)** (ví dụ `3.200,3.360,0`).
- Bên trong `launch_4_anchors.py`, tọa độ tương đối được đổi sang **milimét (mm)** khi truyền xuống `--dl-tdoa-anchor-location=1,1,x_mm,y_mm,z_mm` cho `run_fira_dt.py` (`presence=1, coord_type=1 (Relative)`).
- Nếu muốn phát tọa độ địa lý WGS-84 (`coord_type=0`), thêm cờ `--geodetic`.

### 5.3. Lệnh chạy thực tế

**Chạy 3 Anchor (`A`, `C`, `D`) + ESP32 BLE OOB trên `COM7` (đã xác minh chạy ra số trên iPhone):**
```powershell
& "D:\QM35\qm35-sdk\Samples\Python\UWB-Qorvo-Tools\.venv\Scripts\python.exe" `
  "D:\QM35\qm35-sdk\Samples\Python\UWB-Qorvo-Tools\scripts\fira\run_fira_dt\launch_4_anchors.py" `
  --anchors A C D `
  --ble-oob --esp32-port COM7 --oob-mode fragmented --esp32-alt-ms 150 `
  --timing-profile android-oob --symmetric-ids --audit-readback `
  --location-a 3.200,3.360,0 `
  --location-c 0.000,3.360,0 `
  --location-d 3.200,0.000,0
```

**Chạy đủ 4 Anchor (`A`, `B`, `C`, `D`) khi cắm thêm Kit B:**
```powershell
& "D:\QM35\qm35-sdk\Samples\Python\UWB-Qorvo-Tools\.venv\Scripts\python.exe" `
  "D:\QM35\qm35-sdk\Samples\Python\UWB-Qorvo-Tools\scripts\fira\run_fira_dt\launch_4_anchors.py" `
  --anchors A B C D `
  --ble-oob --esp32-port COM7 --oob-mode fragmented --esp32-alt-ms 150 `
  --timing-profile android-oob --symmetric-ids --audit-readback `
  --location-a 4.092,3.360,0 `
  --location-b 0.000,0.559,0 `
  --location-c 0.892,3.360,0 `
  --location-d 4.092,0.000,0
```
*(Thay tọa độ thực tế theo phép đo hiện trường của bạn; có thể dùng `--anchors auto` để tự chạy mọi kit đang cắm, tối thiểu gồm Kit A và ít nhất 1 Responder.)*

---

## 6. Lập trình Phía iOS (`DLTDOAReceiver`)

### 6.1. Yêu cầu hệ thống & Quyền (`Info.plist`)
- **Thiết bị & OS:** iPhone có chip UWB hỗ trợ DL-TDoA (`NISession.deviceCapabilities.supportsDLTDOAMeasurement == true`), chạy **iOS 26.0+** (khuyến nghị **iOS 27.2.1+** — trên iOS 27+, Apple không yêu cầu entitlement riêng cho `NIDLTDOAConfiguration`, và đã khắc phục lỗi crash firmware `hmd.c:5723` của bản beta sớm).
- **Bắt buộc trong `Info.plist`** (`Samples/iOS/DLTDOAReceiver/DLTDOAReceiver/Info.plist`):
  - `NSLocationWhenInUseUsageDescription`: Bắt buộc để `nearbyd` kiểm tra quyền vị trí (`Location TCC`) trước khi mở UWB DL-TDoA.
  - `NSNearbyInteractionUsageDescription`: Mô tả quyền Nearby Interaction.
  - `NSBluetoothAlwaysUsageDescription`: Mô tả quyền Bluetooth.
- **Điều kiện chạy:** App phải đang ở trạng thái **Foreground Active** (`UIApplication.shared.applicationState == .active`) và người dùng đã cấp quyền Location (`authorizedWhenInUse` hoặc `authorizedAlways`).

### 6.2. Khởi tạo `NISession` với `NIDLTDOAConfiguration`
Tham khảo triển khai thực tế tại `Samples/iOS/DLTDOAReceiver/DLTDOAReceiver/DLTDOAManager.swift`:

```swift
import CoreLocation
import NearbyInteraction

// 1. Kiểm tra phần cứng hỗ trợ
guard #available(iOS 26.0, *),
      NISession.deviceCapabilities.supportsDLTDOAMeasurement else {
    return
}

// 2. Tạo NISession, gắn delegate & serial queue riêng
let niQueue = DispatchQueue(label: "com.yourapp.NISessionDelegate")
let session = NISession()
session.delegateQueue = niQueue
session.delegate = self

// 3. Tạo cấu hình DL-TDoA với networkIdentifier = Session ID của cụm Anchor (vd: 707406378)
// Mặc định dùng BLE OOB discovery (nearbyd tự quét 0xFFF3 / 0xFFF4)
let config = NIDLTDOAConfiguration(networkIdentifier: 707406378)
session.run(config)
```

### 6.3. Nhận đo đạc trong `NISessionDelegate`
Mỗi chu kỳ ranging thành công, `nearbyd` trả về danh sách `NIDLTDOAMeasurement` (gồm các gói `.poll`, `.response`, `.final` từ các Anchor):

```swift
extension DLTDOAManager: NISessionDelegate {
    @available(iOS 26.0, *)
    nonisolated func session(_ session: NISession, didUpdateDLTDOA measurements: [NIDLTDOAMeasurement]) {
        for m in measurements {
            let anchorAddress = m.address           // UInt64/UInt16 short MAC (vd: 0xA1A1, 0xA3A3, 0xA4A4)
            let type = m.measurementType            // .poll, .response, .final
            let isRelative = (m.coordinatesType == .relative)
            let coords = m.coordinates              // SIMD3<Double> (x, y, z)
            let txTime = m.transmitTime             // Thời điểm Anchor phát (common time base)
            let rxTime = m.receiveTime              // Thời điểm iPhone nhận
            let rssi = m.signalStrength             // Cường độ tín hiệu (dBm)
            // -> Đưa tập đo đạc (từ >= 3 Anchor để giải 2D, >= 4 Anchor để giải 3D) vào TDoA solver
        }
    }

    nonisolated func sessionWasSuspended(_ session: NISession) {
        // Hệ thống tạm dừng phiên (ví dụ app xuống nền)
    }

    nonisolated func sessionSuspensionEnded(_ session: NISession) {
        // Khi app quay lại foreground active -> invalidate session cũ và tạo mới session.run(config)
    }

    nonisolated func session(_ session: NISession, didInvalidateWith error: Error) {
        // Phiên bị hủy do lỗi quyền, phần cứng hoặc người dùng gọi invalidate()
    }
}
```

### 6.4. Luồng xử lý vị trí trong `DLTDOAManager.swift` & `DLTDOASolver.swift`
1. Gom các bản ghi `AnchorObservation` mới nhất theo `m.address` (`observationsByAddress[obs.address] = obs`).
2. Gọi `DLTDOASolver.solve2D(observations: allObs)` để giải bài toán giao cắt hypebol từ hiệu khoảng cách $c \cdot \Delta(t_{\text{rx}} - t_{\text{tx}})$ của tối thiểu 3 Anchor (khuyến nghị 4 Anchor để khử nghiệm ảo và tăng độ ổn định hình học GDOP).
3. **Vòng đời (Lifecycle):** Khi nhận `sessionWasSuspended` → `sessionSuspensionEnded`, không chạy tiếp trên session bị treo mà đợi `UIApplication.didBecomeActiveNotification`, gọi `oldSession?.invalidate()` rồi tạo `NISession` mới với `configuredNetworkID`.

---

## 7. Quy trình Kiểm tra, Debug & Xử lý Sự cố

### 7.1. Kiểm tra sóng BLE OOB thực tế từ PC (Passive Scan)
Xác nhận ESP32 đang phát đúng MAC `94:E6:86:0D:A1:A1` và đủ cả `0xFFF3` + `0xFFF4` trên passive scan:
```powershell
& "D:\QM35\qm35-sdk\Samples\Python\UWB-Qorvo-Tools\.venv\Scripts\python.exe" -c "
import asyncio
from bleak import BleakScanner
async def main():
    seen = {}
    def cb(dev, adv):
        for u, d in adv.service_data.items():
            if u.startswith('0000fff3') or u.startswith('0000fff4'):
                seen.setdefault(dev.address.upper(), {}).setdefault(u, set()).add(d.hex(' '))
    s = BleakScanner(detection_callback=cb, scanning_mode='passive')
    await s.start(); await asyncio.sleep(3); await s.stop()
    for mac, items in seen.items():
        print('MAC=', mac)
        for u, vs in sorted(items.items()):
            for v in sorted(vs): print(' ', u, ':', v)
asyncio.run(main())
"
```
**Kết quả đạt chuẩn:**
- `MAC= 94:E6:86:0D:A1:A1`
- Có đủ cả `0000fff3-0000-1000-8000-00805f9b34fb` (`f4 5f 1f ...`) và `0000fff4-0000-1000-8000-00805f9b34fb` (`f5 08 02 ...`).

### 7.2. Chạy bộ kiểm thử đơn vị phía Host PC
```powershell
& "D:\QM35\qm35-sdk\Samples\Python\UWB-Qorvo-Tools\.venv\Scripts\python.exe" `
  -m unittest discover `
  -s "d:\QM35\qm35-sdk\Samples\Python\UWB-Qorvo-Tools\scripts\fira\run_fira_dt" `
  -p "test_*.py" -v
```
*(Kỳ vọng: `Ran 28 tests ... OK`.)*

### 7.3. Gỡ lỗi sâu `nearbyd` trên macOS Console.app (Mở `<private>`)
Nếu cần xem giá trị thật của `Built FiRa localization packet V1` và `GOT DTM`:
1. AirDrop file `NearbyInteractionLogging.mobileconfig` (hạn tới `2027-07-17`, tự hết hạn sau 3 ngày kể từ lúc cài) sang iPhone.
2. Trên iPhone: **Cài đặt → Cài đặt chung → Quản lý VPN & Thiết bị** → Cài đặt → **Khởi động lại iPhone**.
3. Cắm iPhone vào Mac, mở **Console.app**, bật **Action → Include Info Messages** và **Include Debug Messages**, lọc `process:nearbyd`.
4. Theo dõi 3 mốc log quan trọng:
   - `#dltdoa-ble-oob,Started BLE OOB scanning for FiRa DL-TDOA service` → App đã kích hoạt quét BLE OOB.
   - `#ses-loc,BLE Scanned OOB: Mac addr: [0xa1a1], uwb session id: [0x2a2a2a2a]` → Đã nhận & ghép đủ gói BLE OOB.
   - `Built FiRa localization packet V1` + `GOT DTM` → Kiểm tra toàn bộ thông số UWB & trạng thái nhận POLL/RESP/FINAL.

### 7.4. Bảng tra cứu sự cố nhanh

| Hiện tượng | Nguyên nhân điển hình | Cách khắc phục |
|---|---|---|
| `nearbyd` chỉ dừng ở `Started BLE OOB scanning`, không có `BLE Scanned OOB` | Gói `0xFFF4` nằm trong `SCAN_RSP` hoặc chỉ phát 1 mảnh; hoặc `networkIdentifier` trên iPhone khác `SessionId` | Dùng ESP32 với `--oob-mode fragmented --esp32-alt-ms 150`; kiểm tra `BleakScanner(scanning_mode='passive')` thấy đủ `0xFFF3` + `0xFFF4`; nhập đúng `707406378` trên iPhone |
| `BLE Scanned OOB` có, `RangingDidStart` chạy đúng `400 ms` rồi `Fault: 0xe2` / `SessionSyncTimeout` | `peer_addr[0]` trên iPhone lệch MAC của Kit A (do 2 byte cuối BLE MAC khác `a1:a1`), hoặc lệch Channel/Preamble/SFD/STS | Kiểm tra `peer_addr` trong `Built FiRa localization packet V1` phải khớp `DeviceMacAddress` Kit A (`a1a1`); tắt mở lại app để xóa cache `nearbyd` 2 phút |
| Log `A.stdout.log` báo `RangingRxTimeout` hoặc có 2 `session handle` | Phiên cũ trên QM35 chưa được dọn sạch hoặc 1 Responder chưa vào mạng | Đảm bảo chạy qua `launch_4_anchors.py` (tự gửi `--reset` và khởi động Responder trước Initiator); kiểm tra đuôi `A/C/D.stdout.log` có `status: Ok (0x0)` |
| Nạp ESP32 báo không mở được `COM7` | Tiến trình `advertise_dltdoa_oob.py` / `launch_4_anchors.py` vẫn đang giữ cổng `COM7` | Nhấn `Ctrl+C` ở terminal đang chạy `launch_4_anchors.py` trước khi chạy `pio run -t upload` |
| App iOS không gọi `didUpdateDLTDOA` dù mọi thứ đang chạy | Chưa cấp quyền Location When-In-Use hoặc app không ở trạng thái Active | Vào Cài đặt → Quyền riêng tư → Dịch vụ định vị cấp quyền *Khi dùng ứng dụng* cho `DLTDOAReceiver`, mở app foreground rồi bấm Start |
