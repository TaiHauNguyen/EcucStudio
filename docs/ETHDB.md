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
| **Vector DBC converter** `LegacyDb2SystemDescrConverter.exe` | có sẵn trong SIP (`…/Misc/LegacyDb2SystemDescrConverter/Application/`). Tool tự tìm cạnh DVCfgCmd đã chọn trong EcucStudio; không thấy thì chọn đường dẫn ở tab 1 |
| Các file DBC của mạng cũ | thứ tự file = thứ tự import trong DaVinci (signal trùng tên: file đầu thắng) |

Tool chạy converter **của Vector** một lần cho tất cả DBC (giống DaVinci khi import DBC) rồi chép nguyên các phần tử
nó tạo ra (PDU, I-SIGNAL, SYSTEM-SIGNAL, COMPU-METHOD, DATA-CONSTR, UNIT, kiểu dữ liệu…). Vì vậy tên và giá trị khớp
100 % với import DBC. Kết quả converter được cache theo nội dung DBC (`%LOCALAPPDATA%\EcucStudio\vlc`), lần sau mở
nhanh.

## 1. Tab **Ethernet ECUs**

- **Network**: tên cluster, channel (để trống = `VLAN<id>`), VLAN id, netmask, schema AUTOSAR (DaVinci 5.24 đọc tới
  `AUTOSAR_00049`), có ghi SYSTEM không, thư mục output, đường dẫn converter.
- **Ethernet ECUs**: mỗi ECU mới một dòng: tên, IPv4, MAC, UDP port. Mỗi ECU dùng **một socket UDP** (port của nó) cho
  cả gửi và nhận; với mỗi ECU bên kia có một static socket connection.
- Nút **One ECU per DBC ECU**: thêm một ECU Ethernet cho mỗi ECU của DBC (thuộc tính node `ECU`, không có thì tên
  node), IP / port / MAC tự đánh số tiếp. Bỏ ra những node không còn trên mạng mới (ví dụ gateway trung tâm cũ).

## 2. Tab **DBC files**

Thêm các file DBC, sắp thứ tự (Up / Down). Tool đọc DBC rồi chạy converter ở nền; warning / error của converter hiện
ở khung log dưới cùng. Hai DBC có cùng tên bus (thuộc tính `DBName`) là lỗi.

## 3. Tab **DBC nodes → ECU**

Gán mỗi node DBC cho ECU Ethernet chứa nó: chọn nhiều node, chọn ECU, **Assign**. Nhiều node cùng một ECU = **gộp**.
Node để `(none)` thì không còn trên mạng mới: message nó gửi không có ai gửi trên Ethernet, message chỉ nó nhận không
có ai nhận.

**Assign the rest by ECU attribute**: node chưa gán được gán cho ECU Ethernet có tên bằng thuộc tính `ECU` của node
(ví dụ các node `XYZ_Info`, `XYZ_Body`, `XYZ_PT` có `ECU = XYZ` → ECU `XYZ`), hoặc bằng tên node.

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
ở tab 3, nếu không data mapping của SWC sẽ trỏ tới signal không còn.

## 4. Tab **Messages**

Chọn ECU, xem từng message: chiều (RX / TX), bus, CAN id, chu kỳ, số signal, ECU gửi / nhận, header ID, ghi chú.

- **Bật / tắt**: double-click, phím Space, hoặc nút *Switch on / Switch off*.
  - Tắt một **TX** = người gửi không gửi message đó cho ai.
  - Tắt một **RX** = chỉ ECU này không nhận; người gửi không gửi tới ECU này nữa (các ECU nhận khác giữ nguyên).
  - Các lựa chọn lưu trong file mạng dùng chung, nên file của ECU gửi và ECU nhận luôn khớp nhau.
- **Header id…**: mặc định header ID = CAN id (extended id giữ nguyên 29 bit). Header ID phải khác nhau **trên mỗi
  chiều ECU gửi → ECU nhận**. Hai message từ hai bus khác nhau trùng CAN id mà cùng đi một chiều thì báo lỗi (chữ đỏ):
  tắt một cái hoặc đặt header ID khác (dấu `*` = đặt bằng tay).
- Dòng chữ xám, cột On là `–`: message **không làm được** trên Ethernet, lý do ở cột ghi chú:

| Lý do | Vì sao |
|---|---|
| NM message | trên Ethernet là UdpNm, không phải Com |
| diagnostic message | trên Ethernet là DoIP |
| multiplexed message | cần IpduM |
| `GenMsgILSupport = No` | DBC import cũng không đưa lên Com |
| nhiều ECU gửi cùng message | không biết ai gửi |
| người gửi không thuộc ECU Ethernet nào | không ai gửi trên Ethernet |
| không ECU Ethernet nào nhận (TX) | không cần gửi |

- Khung **Internal** phía dưới: message người gửi và người nhận cùng trong ECU (cột *Also on ETH* = có ECU khác cũng
  nhận nên message vẫn lên Ethernet).

## 5. Generate

- **Generate**: file của ECU đang chọn. **Generate every ECU**: file của mọi ECU có node DBC.
- File ra: `<output>/<ECU>_EthDb.arxml`, kèm `<ECU>_EthDb_messages.csv` (danh sách message, header ID, ECU gửi /
  nhận, lý do tắt) và `<ECU>_EthDb_internal.csv` (danh sách internal).
- Có lỗi (header ID trùng, ECU thiếu IP / port) thì không sinh file của ECU đó.
- Khi đổi bật / tắt hoặc header ID của một message, sinh lại **cả ECU gửi và các ECU nhận**.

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

## 6. Import vào DaVinci Configurator

Trên **bản copy** project của ECU:

1. *Input Files*: **bỏ** các file DBC cũ, **thêm** `<ECU>_EthDb.arxml`, category *communication system extract*,
   ECU instance = tên ECU. File khác (SOME/IP ARXML, CDD…) giữ nguyên.
2. *Merge* (System Description Merge): ECU-INSTANCE `/Topology/HardwareComponents/<ECU>`, SYSTEM
   `/VehicleProject/System` (nếu đã dùng đúng hai đường dẫn này cho DBC thì không phải đổi).
3. *Update Configuration*. Com nhận PDU / signal cùng tên như trước, SoAd có socket connection + PduRoute /
   SocketRoute theo header ID, PduR nối Com ↔ SoAd.
4. Nối SWC cho các message trong danh sách internal (composition của ECU).

Command line (bản copy): `DVCfgCmd -u <copy>.dpa --onlyEcuc`, rồi validate như thường lệ.

## 7. Command line

```
python -m ecucstudio gateway ethdb plan network.json [--ecu BodyCtrl]
python -m ecucstudio gateway ethdb generate network.json [--ecu BodyCtrl ...] [-o out.arxml] [-v]
python -m ecucstudio gateway ethdb gui [network.json]
```

`plan` in bảng message (giống tab 4) và trả về 1 nếu có lỗi. `generate` không có `--ecu` thì sinh ECU đang chọn
trong file, không có ECU đang chọn thì sinh mọi ECU.

## 8. File mạng (`.json`)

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
  "target": "BodyCtrl",
  "schema": "AUTOSAR_00049",
  "vlan": 10
}
```

- `dbcs`: đường dẫn tương đối theo thư mục file mạng.
- `members`: node DBC → ECU Ethernet.
- `disabled`: `"<message>"` = tắt hẳn; `"<message>@<ECU>"` = ECU đó không nhận.
- `header_ids`: header ID đặt tay (mặc định CAN id).
- Khác: `cluster`, `channel`, `netmask`, `system` (true / false), `output_dir`, `output_name` (`{ecu}_EthDb.arxml`),
  `converter`.

## Giới hạn hiện tại

- File tạo **Ethernet cluster / controller riêng** (`/Cluster/<cluster>`). Gộp vào channel Ethernet đã có trong project
  (ví dụ từ file SOME/IP) chưa hỗ trợ: đặt cùng tên cluster / channel / VLAN thì DaVinci merge theo đường dẫn, nhưng
  chưa kiểm chứng.
- Message multiplexed, NM, diagnostic, `GenMsgILSupport = No` không đưa lên Ethernet (xem bảng lý do).
- Một ECU một socket UDP; chưa có TCP, multicast, PDU collection (nPdu).
