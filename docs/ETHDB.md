# Hướng dẫn sử dụng: ETH Database từ file CAN DBC

Kiến trúc mới: nhiều node CAN cũ (trong các file DBC) được **gộp thành một ECU mới chạy Ethernet** (zone ECU, HPC…),
ECU đó **không còn bus CAN**. Tool đọc các file DBC và sinh cho mỗi ECU mới một **System Description** (ETH database,
ARXML) để import vào DaVinci Configurator **thay cho các file DBC**:

- message chạy trên Ethernet (SoAd, UDP, header ID), từng message **bật / tắt** được;
- PDU và signal lên **Com** đầy đủ (ComIPdu, ComSignal, timeout, kiểu gửi…), **cùng tên** như khi import DBC, nên
  SWC / RTE **không phải sửa** (port, data mapping giữ nguyên);
- người gửi gửi **thẳng 1:N** tới mọi ECU nhận, không đi vòng qua gateway;
- message mà người gửi và người nhận đều nằm trong cùng ECU mới thì **không lên Ethernet**: tool chỉ liệt kê để bạn
  nối SWC trong composition của ECU.

Mở: nút **ETH Database…** trên thanh công cụ cửa sổ chính (`run.bat gateway`), hoặc `run.bat ethdb [network.json]`.

---

## 0. Chuẩn bị

| Cần | Ghi chú |
|---|---|
| Python 3.10+, `lxml`, `cantools` | như generator gateway |
| **Vector DBC converter** `LegacyDb2SystemDescrConverter.exe` | có sẵn trong SIP (`…/Misc/LegacyDb2SystemDescrConverter/Application/`). Tool tự tìm cạnh DVCfgCmd đã chọn trong EcucStudio; không thấy thì chọn ở **Options…** |
| Các file DBC của mạng cũ | thứ tự file = thứ tự import trong DaVinci (signal trùng tên: file đầu thắng) |

Tool chạy converter **của Vector** một lần cho tất cả DBC (giống DaVinci khi import DBC) rồi chép nguyên các phần tử
nó tạo ra (PDU, I-SIGNAL, SYSTEM-SIGNAL, COMPU-METHOD, DATA-CONSTR, UNIT, kiểu dữ liệu…). Vì vậy tên và giá trị khớp
100 % với import DBC. Kết quả converter được cache theo nội dung DBC (`%LOCALAPPDATA%\EcucStudio\vlc`), lần sau mở
nhanh.

## 1. Cửa sổ (một trang)

Bên trái: **1 DBC files** và **2 Ethernet ECUs**; bên phải: **3 Messages** của ECU đang chọn; trên cùng: *Open…*,
*Save*, *Options…* và **Generate <ECU>**.

Làm theo thứ tự:

1. **DBC files → Add…**: chọn các file DBC của mạng cũ. Tool đọc và chạy converter ở nền (lỗi / warning hiện ở khung
   log dưới cùng).
2. **Ethernet ECUs**: lần đầu tool **tự tạo** một ECU Ethernet cho mỗi ECU của DBC (thuộc tính node `ECU`, không có thì
   tên node), IP / port tự đánh số.
   - **Gộp**: chọn các ECU sẽ thành một ECU mới (Ctrl+click) → **Merge** → đặt tên (ví dụ chọn `BCM`, `Door_Unit`,
     `Light` → `BodyCtrl`).
   - **Remove**: ECU không còn trên mạng mới (ví dụ gateway trung tâm cũ). Node của nó hiện ở dòng xám
     *(not on Ethernet)*.
   - Double-click một ô để sửa: tên, IP, port; ô **DBC nodes** mở danh sách node để tick (chuyển node giữa các ECU).
   - Chuột phải: *Add an ECU…*, *Generate every ECU*.
3. **Chọn ECU** trong bảng 2 → bảng 3 hiện message của ECU đó.
   - **Click ô ☑** để bật / tắt message (hoặc phím Space, chuột phải *Switch on / off* cho nhiều dòng).
   - **Double-click ô From / to ECU** để chọn ECU nhận (TX) hoặc ECU gửi (RX) bằng tay — xem
     [Chọn ECU gửi / nhận](#chọn-ecu-gửi--nhận-bằng-tay).
   - **Double-click ô Header id** để đổi header id (để trống = CAN id).
   - **Ô tìm kiếm** (trên bảng): gõ một phần tên **message hoặc signal** (không phân biệt hoa thường). Message chứa
     signal khớp hiện `Message ▸ Signal`; signal của dòng RX mà không node nào của ECU nhận thì cột Note ghi
     *not received by <ECU>: no Com signal*. Kết quả có trong DBC nhưng không phải message của ECU đang chọn hiện ở
     dòng chữ xanh: `Message.Signal (bus: node gửi [ECU] -> node nhận [ECU])`.
   - Lỗi (header id trùng, ECU thiếu IP / port) hiện chữ đỏ ngay trên bảng.
4. **Generate <ECU>**: sinh file của ECU đang chọn.

**Options…**: thư mục output, đường dẫn converter, tên cluster / channel, VLAN id, netmask, schema AUTOSAR (DaVinci 5.24
đọc tới `AUTOSAR_00049`), có ghi SYSTEM không.

Mỗi ECU dùng **một socket UDP** (port của nó) cho cả gửi và nhận; với mỗi ECU bên kia có một static socket connection.
Thứ tự file DBC = thứ tự import trong DaVinci; hai DBC có cùng tên bus (thuộc tính `DBName`) là lỗi.

### Gộp node: RX / TX tính thế nào

Với ECU đang xem (gọi là E), mỗi message của DBC thuộc một trong các loại:

| Người gửi | Người nhận | Kết quả |
|---|---|---|
| trong E | có node ở ECU khác | **TX** của E, gửi 1:N tới mọi ECU nhận |
| ECU khác | có node trong E | **RX** của E (một lần, dù nhiều node của E cùng nhận) |
| trong E | chỉ node trong E | **internal**: không lên Ethernet, chỉ liệt kê |
| trong E | trong E **và** ECU khác | TX lên Ethernet **và** liệt kê internal (SWC trong E nối trực tiếp) |
| ECU khác | không node nào trong E | không liên quan tới E |

Một message có trên nhiều bus (bản sao do gateway CAN cũ chuyển tiếp) được tính **một lần**, theo bus của người gửi
gốc (node có ECU). Tên PDU / signal lấy theo bus đó (ví dụ `BrakeInfo_oChassis`). SWC không bị ảnh hưởng: data
mapping trỏ tới SYSTEM-SIGNAL `/Signal/<signal>`, dùng chung cho mọi bus.

**Signal của message RX**: PDU được chép nguyên; chỉ signal mà ít nhất một node của ECU nhận (trên **bất kỳ** bus
nào, vì bản sao trên bus khác cũng tính) mới có port của ECU, nên chỉ những signal đó có Com signal, giống import DBC.
Vì vậy một PDU trên Ethernet có thể có nhiều Com signal hơn PDU cùng tên của import DBC: các signal ECU nhận ở bản sao
trên bus khác được gộp về một PDU.

**Message do gateway cũ gửi**: message mà người gửi là node không thuộc ECU Ethernet nào (ví dụ gateway trung tâm cũ
chuyển tiếp) là *not possible*. Nếu SWC đang dùng signal của chúng, gán node gửi đó cho ECU mới thay nó (ví dụ HPC)
(double-click ô *DBC nodes* của ECU đó), nếu không data mapping của SWC sẽ trỏ tới signal không còn. Hoặc chọn ECU gửi
bằng tay (double-click ô *From / to ECU*).

### Chọn ECU gửi / nhận bằng tay

Mặc định ECU gửi / nhận lấy từ DBC (sender / receiver của message, qua cột *DBC nodes*). Khi DBC không đủ, double-click
ô **From / to ECU** của message (hoặc chuột phải → *From / to ECU…*):

| Dòng | Hộp thoại | Dùng khi |
|---|---|---|
| **TX** | tick các ECU **nhận** (gửi 1:N tới tất cả) | DBC ghi receiver `Vector__XXX`; gửi thêm cho ECU không có trong DBC (HPC); bỏ bớt ECU nhận |
| **RX** | click ECU **gửi** | người gửi trong DBC không thuộc ECU Ethernet nào (gateway cũ); đổi ECU gửi |
| TX gửi bởi nhiều ECU | click ECU **gửi** | message có nhiều sender trong DBC |

- Danh sách chỉ có các ECU trong bảng 2 (IP / port lấy ở đó). ECU chưa có (ví dụ HPC): chuột phải bảng 2 → *Add an
  ECU…*, đặt IP / port. ECU không có node DBC nào vẫn generate được nếu có message được chọn cho nó.
- Cột *In the DBC* = ECU mà DBC cho; **As in the DBC** = bỏ chọn tay. Ô đã chọn tay có dấu `*`, cột Note ghi
  *chosen by hand (DBC: …)*.
- Lựa chọn là của **message** (cả mạng), lưu trong `routes` của file cài đặt: ECU gửi thấy dòng TX, mỗi ECU nhận thấy
  dòng RX, header id khớp nhau. Sinh lại **cả ECU gửi và các ECU nhận**.
- ECU tham gia message **chỉ vì chọn tay** (không node DBC nào của nó gửi / nhận message) gửi / nhận **mọi signal**
  của message (port copy từ ECU khác, giữ timeout; không có thì port mới `SP_<signal>_o<message>_Rx|Tx`).
- Không chọn được cho message NM, diagnostic, multiplexed, `GenMsgILSupport = No` (không phải PDU signal).

## 2. Bật / tắt và header id

- Tắt một **TX** = người gửi không gửi message đó cho ai.
- Tắt một **RX** = chỉ ECU này không nhận; người gửi không gửi tới ECU này nữa (các ECU nhận khác giữ nguyên).
- Các lựa chọn lưu trong file cài đặt dùng chung (`EthDb_network.json`), nên file của ECU gửi và ECU nhận luôn khớp nhau.
- Header id mặc định = CAN id (extended id giữ nguyên 29 bit). Header id phải khác nhau **trên mỗi chiều ECU gửi → ECU
  nhận**. Hai message từ hai bus khác nhau trùng CAN id mà cùng đi một chiều thì báo lỗi (chữ đỏ): tắt một cái hoặc
  đặt header id khác (dấu `*` = đặt bằng tay).
- Dòng chữ xám, cột On là `–`: message **không làm được** trên Ethernet, lý do ở cột ghi chú:

| Lý do | Vì sao |
|---|---|
| NM message | trên Ethernet là UdpNm, không phải Com |
| diagnostic message | trên Ethernet là DoIP |
| multiplexed message | cần IpduM |
| `GenMsgILSupport = No` | DBC import cũng không đưa lên Com |
| nhiều ECU gửi cùng message | không biết ai gửi — chọn ECU gửi bằng tay |
| người gửi không thuộc ECU Ethernet nào | không ai gửi trên Ethernet — gán node gửi cho một ECU, hoặc chọn ECU gửi bằng tay |
| *no receiver: the DBC names no node…* (TX) | DBC không ghi ai nhận (`Vector__XXX`) — chọn ECU nhận bằng tay, thêm DBC của các bus khác, hoặc sửa receiver trong DBC |
| *no receiver on Ethernet: X is in no Ethernet ECU* (TX) | node X nhận nhưng chưa nằm trong ECU Ethernet nào — thêm X vào một ECU, hoặc chọn ECU nhận bằng tay |

- Dòng **INT**: message người gửi và người nhận cùng trong ECU — không lên Ethernet, nối SWC trong composition của ECU
  (*also sent on Ethernet* = có ECU khác cũng nhận nên message vẫn lên Ethernet).

## 3. Generate

- **Generate <ECU>**: file của ECU đang chọn; chuột phải bảng ECU → *Generate every ECU*: file của mọi ECU.
- File ra: `<output>/<ECU>_EthDb.arxml`, kèm `<ECU>_EthDb_messages.csv` (danh sách message, header ID, ECU gửi /
  nhận, lý do tắt) và `<ECU>_EthDb_internal.csv` (danh sách internal). Lần đầu chưa lưu thì cài đặt được lưu vào
  `<output>/EthDb_network.json`.
- Có lỗi (header ID trùng, ECU thiếu IP / port) thì không sinh file của ECU đó.
- Khi đổi bật / tắt, header ID hoặc ECU gửi / nhận của một message, sinh lại **cả ECU gửi và các ECU nhận**.

### Tên phần tử (giống import DBC)

| Phần tử | Tên |
|---|---|
| PDU | `/PDU/<message>_o<bus>` |
| I-SIGNAL | `/ISignal/<signal>_o<message>_o<bus>` |
| SYSTEM-SIGNAL | `/Signal/<signal>` |
| Kiểu, đơn vị, compu method, constraint | như converter: `/DataType/...` |
| Port của ECU | `PP_<message>_Rx|Tx`, `SP_<signal>_o<message>_Rx|Tx` (timeout = `GenSigTimeoutTime`) |
| I-PDU group | `/IPDUGroup/<ECU>_o<bus>_Rx|Tx` |
| ECU | `/Topology/HardwareComponents/<ECU>` |
| SYSTEM | `/VehicleProject/System` |
| Ethernet | `/Cluster/<cluster>/<channel>`, `SA_<ECU>`, `SC_<ECU>_<peer>`, identifier `PT_<message>_Rx|Tx` |

## 4. Import vào DaVinci Configurator

Trên **bản copy** project của ECU:

1. *Input Files*: **bỏ** các file DBC cũ, **thêm** `<ECU>_EthDb.arxml`, category *communication system extract*,
   ECU instance = tên ECU. File khác (SOME/IP ARXML, CDD…) giữ nguyên.
2. *Merge* (System Description Merge): ECU-INSTANCE `/Topology/HardwareComponents/<ECU>`, SYSTEM
   `/VehicleProject/System` (nếu đã dùng đúng hai đường dẫn này cho DBC thì không phải đổi).
3. *Update Configuration*. Com nhận PDU / signal cùng tên như trước, SoAd có socket connection + PduRoute /
   SocketRoute theo header ID, PduR nối Com ↔ SoAd.
4. Nối SWC cho các message trong danh sách internal (composition của ECU).

Command line (bản copy): `DVCfgCmd -u <copy>.dpa --onlyEcuc`, rồi validate như thường lệ.

## 5. Command line

```
python -m ecucstudio gateway ethdb plan network.json [--ecu BodyCtrl]
python -m ecucstudio gateway ethdb generate network.json [--ecu BodyCtrl ...] [-o out.arxml] [-v]
python -m ecucstudio gateway ethdb gui [network.json]
```

`plan` in bảng message (giống bảng 3 của cửa sổ) và trả về 1 nếu có lỗi. `generate` không có `--ecu` thì sinh ECU đang chọn
trong file, không có ECU đang chọn thì sinh mọi ECU.

## 6. File cài đặt (`.json`)

```json
{
  "kind": "ecucstudio-ethdb",
  "nodes": [
    {"name": "BodyCtrl", "ip": "192.168.10.11", "mac": "02:00:C0:A8:0A:0B", "port": 50010},
    {"name": "ChassisCtrl", "ip": "192.168.10.12", "mac": "02:00:C0:A8:0A:0C", "port": 50020}
  ],
  "dbcs": ["body.dbc", "chassis.dbc"],
  "members": {"Door": "BodyCtrl", "Light": "BodyCtrl", "Brake": "ChassisCtrl"},
  "disabled": ["DoorDebug", "SteerAngle@BodyCtrl"],
  "header_ids": {"SteerAngle": "0x1190"},
  "routes": {"DoorDebug": {"to": ["Central"]}, "VehicleSpeed": {"from": "Central"}},
  "target": "BodyCtrl",
  "schema": "AUTOSAR_00049",
  "vlan": 10
}
```

- `dbcs`: đường dẫn tương đối theo thư mục file mạng.
- `members`: node DBC → ECU Ethernet.
- `disabled`: `"<message>"` = tắt hẳn; `"<message>@<ECU>"` = ECU đó không nhận.
- `header_ids`: header ID đặt tay (mặc định CAN id).
- `routes`: ECU gửi (`from`) / các ECU nhận (`to`) chọn bằng tay thay cho DBC; thiếu key nào thì key đó theo DBC.
- Khác: `cluster`, `channel`, `netmask`, `system` (true / false), `output_dir`, `output_name` (`{ecu}_EthDb.arxml`),
  `converter`.

## Giới hạn hiện tại

- File tạo **Ethernet cluster / controller riêng** (`/Cluster/<cluster>`). Gộp vào channel Ethernet đã có trong project
  (ví dụ từ file SOME/IP) chưa hỗ trợ: đặt cùng tên cluster / channel / VLAN thì DaVinci merge theo đường dẫn, nhưng
  chưa kiểm chứng.
- Message multiplexed, NM, diagnostic, `GenMsgILSupport = No` không đưa lên Ethernet (xem bảng lý do).
- Một ECU một socket UDP; chưa có TCP, multicast, PDU collection (nPdu).
