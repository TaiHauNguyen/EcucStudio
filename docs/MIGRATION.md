# Hướng dẫn sử dụng: Zonal Migration

Tool chuyển một mạng **domain** (các bus CAN nối với nhau qua một gateway trung tâm) sang mạng **zonal**
(ECU zonal và một HPC nối với nhau bằng Ethernet, zonal vẫn giữ một phần bus CAN). Cửa sổ có 3 tab, theo thứ tự công
việc:

1. **Old network:** với mỗi message của mạng cũ, tìm node gửi gốc ở bus nào, gateway route nó qua bus nào, và node
   nào nhận ở bus nào.
2. **Zonal network:** mô tả mạng mới: HPC và các zonal ECU, bus CAN nào thuộc ECU nào, mỗi node cũ đi đâu.
3. **New paths:** mỗi cặp *node gửi → node nhận* của mạng cũ trở thành gì trong mạng mới, và mỗi ECU Ethernet phải
   làm gì.

Bản này chưa sinh file DaVinci (DBC mới, ETH network database, gateway). Việc đó là bước tiếp theo; sheet *New paths*
của báo cáo Excel là input của nó.

Mở: `run.bat migrate [migration.json]`, menu *Advanced → Zonal Migration…* của cửa sổ CAN Gateway, hoặc command
line (mục 6). Trên cùng cửa sổ: *New*, *Open…*, *Save*, **Excel report…** và dòng **Next step** (việc cần làm tiếp,
*Show* mở đúng tab). Cửa sổ mở lại file đã lưu lần trước; *New* bắt đầu lại từ trống. Log ở dưới cùng.

Các bảng: cột tự rộng theo nội dung, bảng rộng hơn khung thì dùng thanh cuộn ngang. Chữ quá dài (khoảng 3% dòng dài
nhất, ví dụ một node có mặt trên mọi bus) bị cắt: **rê chuột lên ô** để xem đủ. Có thể kéo đường chia giữa các khung
và mép tiêu đề cột.

## 1. Tab 1 — Old network

### Input

| Input | Ghi chú |
|---|---|
| **DBC của mạng cũ**, mỗi bus một file | Tên bus = attribute `DBName` của file (không có thì lấy tên file). Hai file cùng một bus: chỉ dùng file đầu, báo lỗi. |
| **Routing table của gateway cũ** (`.xlsx` / `.csv`) | Cùng format với routing table của tool gateway: mỗi dòng route một message (Routing Type 0) hoặc một signal (1) từ network đánh dấu `S` sang các network đánh dấu `D`. |
| **Tên node gateway** trong DBC | Để trống thì tool tự đoán: ở mỗi bus, node gửi nhiều message đích của routing table nhất. Bus mà routing table không route gì tới (thường là bus chẩn đoán): node gửi trên bus đó nhiều bản copy nhất (cùng CAN ID) của message mà node khác gửi trên bus khác. Không có routing table thì lấy node có trong nhiều file DBC nhất. Gateway có thể mang tên khác nhau ở mỗi DBC: cột *Gateway* của danh sách DBC cho thấy tên ở từng bus. Nhập tay nếu đoán sai. Nhiều tên thì ngăn bằng dấu phẩy. |

**Cột network của routing table ↔ bus:** tool ghép theo tên (bỏ qua hoa/thường, `_`, `-`). Ví dụ bus `Chassis_CAN` tự
ghép với cột `ChassisCAN`. Tên khác hẳn (bus `PowerCAN`, cột `PwrCAN`) thì **double-click cột *Table column*** của
bus đó để chọn cột (`*` = chọn tay).

Network của routing table không có file DBC:
- **LIN / Ethernet:** chỉ báo `[INFO]`. Các dòng có nguồn là LIN vẫn hiện, với nguồn là "LIN <tên network>", vì chưa
  có file LDF.
- **CAN:** báo lỗi (thiếu DBC của bus đó).

### Tool tìm đường đi thế nào

Một *message instance* là một message trên một bus.

| Instance | Kết quả |
|---|---|
| Node khác gateway gửi | **Bắt đầu một đường đi** (node gửi gốc @ bus). |
| Gateway gửi, có dòng **route message** trỏ tới | Bản copy: là một **bước route** (hop) của message nguồn, không phải message riêng. |
| Gateway gửi, có dòng **route signal** trỏ tới | Signal đó là một hop của message nguồn. Signal không dòng nào route tới là **signal riêng của gateway**: thành một đường đi bắt đầu từ gateway. |
| Gateway gửi, **không có dòng nào**, nhưng nó là **bản copy** của message một node khác gửi trên bus khác: cùng CAN ID **và** cùng tên (hoặc đổi tên nhưng cùng các signal) | Coi như route từ bus đó (hop *same CAN id*) và **báo lỗi: routing table thiếu dòng**. Cùng CAN ID nhưng khác tên và khác signal thì không phải copy (CAN ID chỉ duy nhất trên một bus): đó là message riêng của gateway, không lỗi. Message chẩn đoán / XCP thì chỉ ghi chú, không báo lỗi: route chẩn đoán thường cấu hình riêng, không nằm trong routing table. Message NM không bao giờ được coi là route. |
| Gateway gửi, không có dòng nào, không có CAN ID trùng | **Message riêng của gateway** (Type `… (gateway)`). |
| Dòng routing table có nguồn là network không có DBC (LIN …) | Đường đi bắt đầu từ network đó. |

Thêm vài quy tắc:
- Một message route tiếp từ bus đích sang bus khác (route nối tiếp) sẽ thành hop thứ hai của cùng đường đi.
- Node nhận lấy từ **receiver của signal** trong DBC. Với route signal, chỉ tính receiver của các signal được route.
- Gateway nằm trong danh sách receiver chỉ được tính là nơi nhận khi nó không route message đó đi đâu (*uses it*:
  gateway tự dùng message).
- **Type:** `NM` (attribute `NmAsrMessage`/`NmMessage` hoặc tên có `NM`), `Diag` (attribute `Diag…` hoặc tên có
  `Diag`/`UDS`/`OBD`), `XCP`, còn lại là `App`.

### Trong tab

- **Trái:** danh sách DBC (*Add…*/*Remove*; dòng đỏ là bus chưa có cột routing table), routing table (`…` để chọn,
  `×` để bỏ), tên node gateway, và bảng *Networks of the routing table* (dòng đỏ là network CAN chưa có DBC).
- **Phải, Message flow:** mỗi message một dòng: CAN ID, tên, Type, *From* (node @ bus), *Routed by the gateway*
  (`gateway: bus nguồn -> bus đích [as tên mới] [(signals …)]`), *To* (node @ bus), lỗi/ghi chú.
  - Mở dòng (▸) để xem từng nơi nhận: trực tiếp (*direct*) hay qua những hop nào.
  - Màu: xanh = gateway route; đỏ = có lỗi. **Click một dòng**: lỗi và ghi chú của message đó hiện đầy đủ ở dưới
    danh sách (cũng ở cột *Problem / note* bên phải và sheet *Problems* của báo cáo Excel).
  - Ô tìm kiếm và ô chọn hiển thị: tất cả / gateway route / chỉ trên bus của nó / message riêng của gateway / từ
    LIN/Ethernet / có lỗi.

## 2. Tab 2 — Zonal network

| Bảng | Nội dung | Cách sửa |
|---|---|---|
| **Ethernet nodes** | HPC và các zonal ECU. Lần đầu tool lấy sẵn từ bảng node Ethernet của cửa sổ CAN Gateway (nếu có). | *Add…*/*Remove*. Double-click *Name* để đổi tên (mọi chỗ dùng tên đó đổi theo), double-click *Role* để chọn HPC / Zonal ECU (chỉ một HPC). HPC **không được sinh file**: nó chỉ là đầu bên kia trên Ethernet. |
| **CAN buses of the new network** | Mặc định mỗi bus cũ thành một bus mới **cùng tên**, chưa thuộc ECU nào (đỏ). | Double-click *Ethernet node* để chọn zonal ECU (hoặc HPC, ví dụ bus chẩn đoán). *Add…* một bus chưa có (ví dụ một bus cũ bị tách đôi), *Remove* một bus cũ bị giải tán. Double-click *CAN bus* để đổi tên, *Made from old bus* để chọn bus cũ mà node của nó mặc định nằm trên bus này, *CAN FD* để chọn auto / CAN FD / classic. |
| **Nodes of the old network** | Mọi node của các DBC cũ: bus cũ, số message gửi/nhận, **nơi mới**, Ethernet node. | Chọn một hay nhiều node (Ctrl/Shift+click), **right-click** (hoặc double-click): *Merged into* (phần mềm của node chạy trên Ethernet node đó), *On the CAN bus* (chuyển sang bus mới khác), *Ignore for now* (chưa chuyển đổi, chỉ liệt kê), *default*. |

**Mặc định** (không đặt gì): node nằm trên bus mới được làm từ bus cũ của nó; node gateway cũ được gộp vào HPC.
Màu trong bảng node: xanh = bạn đặt, xám = ignored, đỏ = chưa có chỗ.

Ví dụ: bus cũ `Body` gán cho zonal `ZoneB`; node `DoorCtl` → *Merged into ZoneB*; bus cũ `Info` bị giải tán:
*Remove* bus `Info`, `Radio` → *Merged into Central* (HPC), `Telematics` → *On the CAN bus* `ZoneB_Extra` (bus mới
*Add…*, Ethernet node `ZoneB`).

## 3. Tab 3 — New paths

Mỗi nơi nhận của mỗi message mạng cũ là một cặp *node gửi → node nhận*. Theo nơi mới của hai node, tool xếp cặp đó
vào một trường hợp:

| Node gửi (mới) | Node nhận (mới) | Trường hợp | Ethernet node làm gì |
|---|---|---|---|
| trên bus CAN B | cùng bus B, cùng frame | **direct** | không gì |
| trên bus CAN của Z | bus CAN khác của Z (hoặc cùng bus nhưng gateway cũ đổi message) | **CAN->CAN** | Z: CAN->CAN |
| trên CAN của Z | gộp vào Z | **Com (same ECU)** | Z: Com RX (CAN) |
| gộp vào Z | trên CAN của Z | **Com (same ECU)** | Z: Com TX (CAN), giữ CAN ID và layout |
| trên CAN của Z1 / gộp vào Z1 | trên CAN của Z2 / gộp vào Z2 | **Ethernet** | Z1: CAN->ETH hoặc Com TX (ETH); Z2: ETH->CAN hoặc Com RX (ETH) |
| gộp vào E | gộp vào E | **internal** | không qua mạng (RTE) |

Ngoài ra:
- **Signal gateway:** gateway cũ đã ghép message M2 từ các signal được route. Nếu ECU mới phải gửi M2 lên bus CAN
  bằng route (CAN->CAN, ETH->CAN), ECU đó có thêm bước *signal gateway* để ghép M2 từ message nguồn. Ghép tại zonal
  của bus đích, sau khi message nguồn được gửi nguyên qua Ethernet. Nếu chính phần mềm của ECU gửi M2 (Com TX) thì
  không cần bước này.
- **not converted:** NM, Diag, XCP (mỗi zonal tự làm NM trên bus của nó; chẩn đoán chưa làm).
- **later:** nguồn hoặc đích là LIN / network không có DBC.
- **ignored:** node gửi hoặc nhận đang *Ignore for now*.
- **no place** (lỗi): node chưa có chỗ, bus chưa thuộc Ethernet node nào, message nguồn không có trong DBC …

Trong tab:
- **What each Ethernet node does:** mỗi Ethernet node có những bus nào, node cũ nào gộp vào, và số message của từng
  việc (CAN->CAN, CAN->ETH, ETH->CAN, Com RX/TX trên CAN/ETH, signal gateway, internal). CAN->ETH và Com TX (ETH)
  đếm một PDU cho mỗi message, dù gửi tới nhiều nơi.
- **CAN buses of the new network: checks** — mỗi bus mới:
  - **lỗi:** hai message khác nhau cùng CAN ID trên bus (thường gặp khi node từ nhiều bus cũ dồn về một bus); frame
    CAN FD (hoặc dài hơn 8 byte) trên bus classic;
  - **cảnh báo:** node từ bus classic lên bus CAN FD (phải chịu được frame FD); node từ bus có baud rate khác; bus
    rỗng.
- **New paths:** mỗi message một dòng, mở ra là từng nơi nhận: *From (new)*, *To (new)*, *Case*, *New path* (ví dụ
  `ZoneA: CAN->ETH from Power -> ZoneB: ETH->CAN on Body`), *Old path*. Có ô tìm kiếm và ô chọn theo trường hợp.

## 4. Báo cáo Excel

**Excel report…** ghi file `.xlsx`. Có thể lọc bằng autofilter; dòng có lỗi màu đỏ.

| Sheet | Nội dung |
|---|---|
| Summary | Số liệu tổng và input |
| Message flow | Mạng cũ: mỗi message một dòng |
| Paths | Mạng cũ: mỗi nơi nhận một dòng (From, Via, To, tên message ở bus đó, signals, cách route) |
| Problems | Mọi lỗi và cảnh báo (cả mạng mới) |
| Buses | Bus cũ, file DBC, cột routing table, node gateway |
| Table networks | Các cột network của routing table |
| New paths | Mạng mới: mỗi cặp gửi → nhận một dòng: nơi cũ, nơi mới, trường hợp, đường đi mới, đường đi cũ. Đây là input của bước sinh file. |
| Ethernet nodes | Mỗi Ethernet node làm gì (như bảng trong tab 3) |
| New CAN buses | Bus mới, Ethernet node, node trên bus, số message, lỗi, cảnh báo |
| Node places | Nơi mới của mỗi node cũ, bạn đặt hay mặc định |

4 sheet cuối chỉ có khi đã có Ethernet node (tab 2).

## 5. File cài đặt (`.json`)

*Save* lưu: các DBC, routing table, tên gateway, cột chọn tay (`columns`), `ethernet` (tên, role `hpc`/`zonal`),
`can_buses` (tên, `ecu`, `old`, `fd`), `dropped` (bus cũ đã bỏ), `places` (node → `merge:<ECU>` / `bus:<bus>` /
`ignore`).

## 6. Command line

```
python -m ecucstudio gateway migrate flow power.dbc chassis.dbc body.dbc -t routing.xlsx ^
       --column PowerCAN=PwrCAN -o flow.xlsx --save migration.json -v
python -m ecucstudio gateway migrate flow migration.json          (report: migration_flow.xlsx)
python -m ecucstudio gateway migrate gui [migration.json]
```

`-g NODE` để nhập tên gateway (lặp lại hoặc liệt kê bằng dấu phẩy). `-v` in từng message và nơi nhận. Khi file có
Ethernet node, lệnh in thêm phần mạng mới (mỗi Ethernet node làm gì, lỗi) và báo cáo có thêm các sheet mạng mới.

## 7. Lỗi thường gặp

| Thông báo | Cách xử lý |
|---|---|
| `bus X: no network column of the routing table found` | Double-click *Table column* của bus X để chọn cột (hoặc `--column X=COL`). |
| `network X: no DBC file (n row(s) use it)` | Thêm DBC của bus X, hoặc ghép cột X cho bus có tên khác. |
| `routing table row N: message M is not in the DBC file of bus B` | Tên message hoặc CAN ID trong routing table không khớp DBC. Tool tìm theo tên, rồi theo CAN ID nếu ID đó chỉ có một message. |
| `the gateway sends M (0x…) on B but the routing table has no row for it` | Routing table thiếu dòng. Tool coi như route từ bus có cùng CAN ID; kiểm tra lại routing table. Nếu B là bus của một node gateway chưa được nhận ra (ví dụ gateway mang tên khác ở bus đó), nhập tên đó vào ô gateway. |
| Một node của gateway hiện như ECU thường (trong *To* hoặc *From*) | Gateway mang tên khác ở bus đó và tool không đoán ra: nhập đủ mọi tên của gateway vào ô gateway, ngăn bằng dấu phẩy. |
| `No gateway node` / `… is in none of the DBC files` | Nhập đúng tên node gateway trong DBC. |
| `CAN bus X: choose the Ethernet node it belongs to` | Tab 2: double-click *Ethernet node* của bus X (hoặc *Remove* bus nếu bus cũ bị giải tán). |
| `… has no place` | Node chưa có chỗ (bus cũ của nó đã bị bỏ, hoặc chưa có HPC cho gateway cũ): right-click node trong tab 2. Node nằm trên nhiều bus cũ (ví dụ node giữ chỗ có trong mọi DBC) chỉ cần một bus cũ bị bỏ là không có chỗ ở bus đó: *Ignore for now* nếu nó không phải ECU thật. |
| `CAN id 0x… twice on X` | Hai message cùng CAN ID trên bus mới X: chuyển một node sang bus khác, hoặc đổi CAN ID trong DBC. |
| `… comes from the classic CAN bus …: on the CAN FD bus … it must tolerate CAN FD frames` | Kiểm tra phần cứng của node đó (CAN FD tolerant), hoặc để node trên bus classic. |
