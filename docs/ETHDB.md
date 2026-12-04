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

Bên trái: **1 DBC files** và **2 Ethernet ECUs**; bên phải: **3 Messages** của ECU đang chọn; trên cùng: *New*,
*Open…*, *Save*, *Options…* và **Generate <ECU>**. Cửa sổ mở lại file đã lưu lần trước; **New** = bắt đầu lại từ
trống (không DBC, không ECU, Options mặc định) và lần sau cửa sổ mở trống cho tới khi lưu file mới.

Làm theo thứ tự:

1. **DBC files → Add…**: chọn các file DBC của mạng cũ. Tool đọc và chạy converter ở nền (lỗi / warning hiện ở khung
   log dưới cùng, đủ mọi dòng). Lỗi kiểm tra nội dung DBC của converter (ví dụ `ECU X without CAN NM is receiving
   N NM messages`: node X không có `NmAsrNode = Yes` mà là người nhận của message NM; `ECU X is sending 2 NM
   messages`) chỉ được báo màu đỏ: converter vẫn ghi đủ output (như khi DaVinci import) và tool dùng nó. Converter
   không ghi được output (hoặc mất cả một bus) thì file **không được thêm** (danh sách giữ như trước). File cùng bus với một
   file đã có (cùng `DBName`, ví dụ bản mới `_merged.dbc` của DBC Merge) **thay** file cũ. Đọc xong, node DBC và cài
   đặt của message (bật / tắt, header id, From / To, ETH send) không còn trong các file DBC được bỏ ra (log ghi lại).
2. **Ethernet ECUs**: lần đầu tool **tự tạo** một ECU Ethernet cho mỗi ECU của DBC (thuộc tính node `ECU`, không có thì
   tên node). Cột: **ECU** (tên trong mạng), **ECU instance** (tên ECU instance trong project DaVinci của ECU đó, để
   trống = như tên ECU), **IPv4**, **Port** (port base), **DBC nodes**. IP / MAC / port xem
   [Port và địa chỉ](#port-và-địa-chỉ-như-tool-gateway).
   - **Gộp**: chọn các ECU sẽ thành một ECU mới (Ctrl+click) → **Merge** → đặt tên (ví dụ chọn `BCM`, `Door_Unit`,
     `Light` → `BodyCtrl`).
   - **Remove**: ECU không còn trên mạng mới (ví dụ gateway trung tâm cũ). Node của nó hiện ở dòng xám
     *(not on Ethernet)*.
   - **Đổi tên ECU**: double-click ô ECU, phím **F2**, hoặc chuột phải → *Rename…*. Đổi tên đi kèm mọi lựa chọn của
     ECU (node, bật / tắt, ECU gửi / nhận). Tên có trong bảng *Ethernet nodes* của tool gateway thì IP / MAC / port lấy
     theo bảng đó (log ghi lại).
   - **ECU instance**: double-click để đặt tên ECU instance như trong project DaVinci (ví dụ ECU trong mạng là `ZoneA`,
     project đặt `ZoneA_Mcu`). File sinh ra dùng tên này cho `/Topology/HardwareComponents/<ECU instance>` và I-PDU
     group `<ECU instance>_o<bus>_Rx|Tx`; socket vẫn theo tên ECU (`SA_<ECU>`).
   - Double-click IP / Port để sửa; ô **DBC nodes** mở danh sách node để tick (chuyển node giữa các ECU).
   - Chuột phải: *Rename…*, *Merge selected*, *Remove selected*, *Add an ECU…*, *Generate every ECU*.
3. **Chọn ECU** trong bảng 2 → bảng 3 hiện message của ECU đó.
   - **Click ô ☑** để bật / tắt message (hoặc phím Space, chuột phải *Switch on / off* cho nhiều dòng).
   - Cột **From ECU** = ECU gửi, **To ECU** = các ECU nhận (cả mạng, gửi 1:N). Người gửi không thuộc ECU Ethernet
     nào thì ghi `<node> (not on Ethernet)`. Dòng INT: `ECU (node gửi)` → `ECU (node nhận)`.
   - **Double-click ô From ECU** để chọn ECU gửi, **ô To ECU** để chọn các ECU nhận, bằng tay — xem
     [Chọn ECU gửi / nhận](#chọn-ecu-gửi--nhận-bằng-tay).
   - **Double-click ô Header id** để đổi header id (để trống = CAN id).
   - Cột **ETH send** (khi bật gom PDU): dòng TX `collect` / `immediate`; double-click đổi qua lại, chuột phải
     *ETH send: collect / at once / automatic*. Dòng RX ghi `by sender`: ECU gửi gom, ECU này chỉ tách theo header id.
     Dòng xanh dưới ô tìm kiếm tóm tắt việc gom của ECU đang chọn — xem
     [Gom PDU](#gom-nhiều-pdu-trong-một-gói-udp-pdu-collection).
   - **Ô tìm kiếm** (trên bảng): gõ một phần tên **message hoặc signal** (không phân biệt hoa thường). Message chứa
     signal khớp hiện `Message ▸ Signal`; signal của dòng RX mà không node nào của ECU nhận thì cột Note ghi
     *not received by <ECU>: no Com signal*. Kết quả có trong DBC nhưng không phải message của ECU đang chọn hiện ở
     dòng chữ xanh: `Message.Signal (bus: node gửi [ECU] -> node nhận [ECU])`.
   - Lỗi (header id trùng, ECU thiếu IP / port) hiện chữ đỏ ngay trên bảng.
4. **Generate <ECU>**: sinh file của ECU đang chọn.

**Options…**: thư mục output, đường dẫn converter, tên cluster / channel, VLAN id, netmask, schema AUTOSAR (DaVinci 5.24
đọc tới `AUTOSAR_00049`), có ghi SYSTEM không, **PDU collection**.

Thứ tự file DBC = thứ tự import trong DaVinci; hai DBC có cùng tên bus (thuộc tính `DBName`) là lỗi (converter báo
`CAN cluster … already exists`; tool báo trước khi chạy converter): một file DBC cho mỗi bus.

### Port và địa chỉ (như tool gateway)

Giống cửa sổ chính của tool gateway (mục *Ports: every node sends from and receives on its port base*):

- Mỗi ECU **một socket UDP** `SA_<ECU>` ở **port base** của nó, dùng cho cả gửi và nhận; với mỗi ECU bên kia một static
  socket connection chở cả hai chiều. A → B = `IP A : port A` → `IP B : port B` (ví dụ HPC 50100 → zone 50200).
- IP / MAC / port của ECU có tên trong bảng **Ethernet nodes** của tool gateway (*Save as my default nodes*, lưu trong
  cài đặt người dùng) lấy theo bảng đó: lúc tạo ECU từ DBC, khi đổi tên / gộp thành tên đó, *Add an ECU…*.
- ECU không có trong bảng: IP kế tiếp trong cùng subnet, port base kế tiếp **bước 100** (50100, 50200, …), MAC
  `02:00:<IP>`.
- Kiểm tra: ECU thiếu IP / port, hai ECU trùng IP là lỗi (chữ đỏ).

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
bằng tay (double-click ô *From ECU*).

### Chọn ECU gửi / nhận bằng tay

Mặc định ECU gửi / nhận lấy từ DBC (sender / receiver của message, qua cột *DBC nodes*). Khi DBC không đủ, double-click
ô của message (hoặc chuột phải → *From ECU (sender)…* / *To ECU (receivers)…*), dòng TX hay RX đều được:

| Ô | Hộp thoại | Dùng khi |
|---|---|---|
| **From ECU** | click ECU **gửi** | người gửi trong DBC không thuộc ECU Ethernet nào (gateway cũ); nhiều ECU cùng gửi; đổi ECU gửi |
| **To ECU** | tick các ECU **nhận** (gửi 1:N tới tất cả) | DBC ghi receiver `Vector__XXX`; gửi thêm cho ECU không có trong DBC (HPC); bỏ bớt ECU nhận |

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

## Gom nhiều PDU trong một gói UDP (PDU collection)

Giống mục 16 của tool gateway (SoAd nPdu): PDU mà ECU **gửi** được chép vào buffer của socket connection tới từng ECU
nhận và gửi chung một datagram khi hết timeout. Mỗi PDU vẫn có header id riêng; phía nhận SoAd tự tách, không cần
cấu hình.

```
UDP payload: [header ID 1][len 1][data 1][header ID 2][len 2][data 2] ...
```

**Options… → PDU collection** (cả mạng, mặc định tắt):

| Ô | Ý nghĩa | Mặc định |
|---|---|---|
| Collect … | bật gom | tắt |
| timeout ms | PDU chờ tối đa bao lâu; dùng chu kỳ `SoAdMainFunctionPeriod` hoặc bội của nó | 5 |
| buffer bytes | kích thước tối đa một datagram (8 byte header mỗi PDU); ≤ 1472 để không phân mảnh IP | 1400 |
| collect every PDU / send at once … cycle ≤ ms | gom tất cả, hoặc gửi ngay message event và message có chu kỳ ≤ X ms | gom tất cả |

Từng message: cột **ETH send** (double-click) hoặc chuột phải → *ETH send: collect / at once / automatic* (dấu `*` =
chọn tay, lưu trong `eth_send`). Gõ `collect` / `immediate` vào ô tìm kiếm để lọc theo cột này.

Trên bảng message luôn có một dòng (xanh khi bật, xám khi tắt), ví dụ:

```
SoAd PDU collection of BodyCtrl (timeout 5 ms, buffer 1024 bytes): to SeatCtrl 5 collected + 0 at once,
~40 -> ~40 datagrams/s; to ChassisCtrl ... RX: packed by the sending ECU, unpacked here by header id.
```

= với từng ECU nhận: số PDU gom / gửi ngay, ước lượng datagram / giây khi gửi 1:1 và khi gom (message có chu kỳ).
Dòng tóm tắt bên cạnh ô tìm kiếm thêm `N TX collected`. Generate cũng ghi các dòng này vào log. Việc gom chỉ cấu hình
ở **ECU gửi**: message RX được gom hay không là do file / project của ECU gửi.

File được ghi thêm (như tool gateway, DaVinci tự sinh SoAd):

| Thuộc tính | Ở đâu | DaVinci sinh |
|---|---|---|
| `PDU-COLLECTION-MAX-BUFFER-SIZE` | socket `SA_<ECU>` | `SoAdSocketnPduUdpTxBufferMin` |
| `PDU-COLLECTION-TIMEOUT` | socket `SA_<ECU>` | `SoAdSocketUdpTriggerTimeout` |
| `PDU-COLLECTION-TRIGGER` = `NEVER` / `ALWAYS` | `SO-CON-I-PDU-IDENTIFIER` của PDU gửi | `SoAdTxUdpTriggerMode` = `TRIGGER_NEVER` / `TRIGGER_ALWAYS` |
| `PDU-COLLECTION-PDU-TIMEOUT` | identifier của PDU được gom | `SoAdTxUdpTriggerTimeout` |
| `PDU-COLLECTION-SEMANTICS` = `QUEUED` | identifier của PDU gửi | `SoAdTxIfTriggerTransmit = false` |

Lỗi: timeout ≤ 0, buffer nhỏ hơn PDU lớn nhất + 8. Warning: buffer > 1472, dữ liệu trong một cửa sổ timeout cần hơn một
datagram.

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
| I-PDU group | `/IPDUGroup/<ECU instance>_o<bus>_Rx|Tx` |
| ECU | `/Topology/HardwareComponents/<ECU instance>` (cột ECU instance, trống = tên ECU) |
| SYSTEM | `/VehicleProject/System` |
| Ethernet | `/Cluster/<cluster>/<channel>`, `SA_<ECU>`, `SC_<ECU>_<peer>`, identifier `PT_<message>_Rx|Tx` |

## 4. Import vào DaVinci Configurator

Trên **bản copy** project của ECU:

1. *Input Files*: **bỏ** các file DBC cũ, **thêm** `<ECU>_EthDb.arxml`, category *communication system extract*,
   ECU instance = cột *ECU instance* (trống = tên ECU; log Generate ghi tên dùng trong file). File khác (SOME/IP ARXML, CDD…) giữ nguyên.
2. *Merge* (System Description Merge): ECU-INSTANCE `/Topology/HardwareComponents/<ECU>`, SYSTEM
   `/VehicleProject/System` (nếu đã dùng đúng hai đường dẫn này cho DBC thì không phải đổi).
3. *Update Configuration*. Com nhận PDU / signal cùng tên như trước, SoAd có socket connection + PduRoute /
   SocketRoute theo header ID, PduR nối Com ↔ SoAd.
4. Nối SWC cho các message trong danh sách internal (composition của ECU).

Command line (bản copy): `DVCfgCmd -u <copy>.dpa --onlyEcuc`, rồi validate như thường lệ.

### Project đã có Ethernet controller: **Use project Ethernet…**

Từ file, DaVinci luôn sinh một Ethernet stack riêng cho ECU: `EthCtrlConfig` (`CT_<channel>_<hash>`), `EthIfController`,
`EthSMNetwork`, `ComMChannel` + `ComMUser` (`CN_<channel>_<hash>`), `TcpIpCtrl` (`CN_<channel>_<hash>`), `TcpIpLocalAddr`
(`NEP_<ECU>_<hash>`), và socket group `SA_<ECU>_<hash>`. Project đã có Ethernet controller (cấu hình tay) thì chỉ cần
phần SoAd. Sau bước Update ở trên, **đóng project trong DaVinci**, rồi bấm **Use project Ethernet…** (cạnh Generate):

1. Chọn file `.dpa` của project (lần sau tool nhớ theo ECU).
2. Tool liệt kê các container DaVinci vừa sinh từ file (tên + 8 số hex) và chọn **TcpIp address** của project cho socket
   (mặc định: địa chỉ IPv4 unicast có cùng IP với ECU trong file, không có thì địa chỉ unicast đầu tiên; đổi được ở
   combobox).
3. **Apply**: xoá các container đó đúng như khi xoá trong DaVinci (container cha ghi chú
   `DV:RemovedDerivedContainer` với tên đã xoá, nên các lần Update sau DaVinci **không sinh lại**), và
   `SoAdSocketLocalAddressRef` của `SA_<ECU>_<hash>` trỏ tới địa chỉ đã chọn (đánh dấu `DV:UserDefined`, Update giữ
   nguyên). File ECUC cũ được giữ là `.bak`.
4. Mở project lại trong DaVinci, validate.

Cảnh báo cần xem: IP của địa chỉ trong project khác IP của ECU trong file (các ECU khác gửi tới IP trong file), VLAN của
controller trong project khác VLAN trong Options. Sửa trong network file rồi Generate lại cho khớp project.

Chỉ cần làm một lần: generate + Update lại sau này thì socket / route mới vẫn vào `SA_<ECU>_<hash>` (cùng tên), stack
riêng không quay lại. Đổi tên channel / VLAN / ECU trong network file thì tên container đổi, chạy lại bước này.

## 5. Command line

```
python -m ecucstudio gateway ethdb plan network.json [--ecu BodyCtrl]
python -m ecucstudio gateway ethdb generate network.json [--ecu BodyCtrl ...] [-o out.arxml] [-v]
python -m ecucstudio gateway ethdb use-project-eth network.json --project <copy>.dpa [--ecu BodyCtrl]
       [--local-addr TcpIpLocalAddr_Unicast] [-n]
python -m ecucstudio gateway ethdb gui [network.json]
```

`use-project-eth` = nút **Use project Ethernet…** (sau Update của DaVinci, project đóng); `-n` chỉ in ra sẽ đổi gì.

`plan` in bảng message (giống bảng 3 của cửa sổ) và trả về 1 nếu có lỗi. `generate` không có `--ecu` thì sinh ECU đang chọn
trong file, không có ECU đang chọn thì sinh mọi ECU.

## 6. File cài đặt (`.json`)

```json
{
  "kind": "ecucstudio-ethdb",
  "nodes": [
    {"name": "BodyCtrl", "ip": "192.168.10.11", "mac": "02:00:C0:A8:0A:0B", "port": 50100, "instance": "Body_Mcu"},
    {"name": "ChassisCtrl", "ip": "192.168.10.12", "mac": "02:00:C0:A8:0A:0C", "port": 50200}
  ],
  "dbcs": ["body.dbc", "chassis.dbc"],
  "members": {"Door": "BodyCtrl", "Light": "BodyCtrl", "Brake": "ChassisCtrl"},
  "disabled": ["DoorDebug", "SteerAngle@BodyCtrl"],
  "header_ids": {"SteerAngle": "0x1190"},
  "routes": {"DoorDebug": {"to": ["Central"]}, "VehicleSpeed": {"from": "Central"}},
  "collection": {"enabled": true, "timeout_ms": 10, "buffer": 1400, "mode": "cycle", "immediate_cycle_ms": 20},
  "eth_send": {"DoorStatus": "immediate"},
  "target": "BodyCtrl",
  "schema": "AUTOSAR_00049",
  "vlan": 10
}
```

- `dbcs`: đường dẫn tương đối theo thư mục file mạng.
- `members`: node DBC → ECU Ethernet.
- `disabled`: `"<message>"` = tắt hẳn; `"<message>@<ECU>"` = ECU đó không nhận.
- `header_ids`: header ID đặt tay (mặc định CAN id).
- `nodes[].port`: port base (socket gửi + nhận); `nodes[].instance`: tên ECU instance trong project DaVinci (trống = `name`).
- `routes`: ECU gửi (`from`) / các ECU nhận (`to`) chọn bằng tay thay cho DBC; thiếu key nào thì key đó theo DBC.
- `collection`: gom PDU (mode `all` = gom tất cả, `cycle` = gửi ngay event / chu kỳ ≤ `immediate_cycle_ms`);
  `eth_send`: `collect` / `immediate` chọn tay cho từng message.
- Khác: `cluster`, `channel`, `netmask`, `system` (true / false), `output_dir`, `output_name` (`{ecu}_EthDb.arxml`),
  `converter`.

## Giới hạn hiện tại

- File tạo **Ethernet cluster / controller riêng** (`/Cluster/<cluster>`); project đã có Ethernet controller cấu hình
  tay: dùng **Use project Ethernet…** sau khi import (mục 4). Gộp vào channel Ethernet đã có trong một system
  description khác (ví dụ file SOME/IP) chưa hỗ trợ: đặt cùng tên cluster / channel / VLAN thì DaVinci merge theo đường
  dẫn, nhưng chưa kiểm chứng.
- Message multiplexed, NM, diagnostic, `GenMsgILSupport = No` không đưa lên Ethernet (xem bảng lý do).
- Một ECU một socket UDP; chưa có TCP, multicast.
