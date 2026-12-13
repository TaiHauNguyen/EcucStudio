# Hướng dẫn sử dụng: Zonal Migration

Tool chuyển một mạng **domain** (các bus CAN nối với nhau qua một gateway trung tâm) sang mạng **zonal**
(ECU zonal và một HPC nối với nhau bằng Ethernet, zonal vẫn giữ một phần bus CAN). Cửa sổ có 4 tab, theo thứ tự công
việc:

1. **Old network:** với mỗi message của mạng cũ, tìm node gửi gốc ở bus nào, gateway route nó qua bus nào, và node
   nào nhận ở bus nào.
2. **Zonal network:** mô tả mạng mới: HPC và các zonal ECU, bus CAN nào thuộc ECU nào, mỗi node cũ đi đâu.
3. **New paths:** mỗi cặp *node gửi → node nhận* của mạng cũ trở thành gì trong mạng mới, và mỗi ECU Ethernet phải
   làm gì.
4. **Network diagram:** hình của mạng mới, để nhìn cả kiến trúc network trên xe một lượt, và đường đi của một
   message (mục 3.1).

Sau đó **Generate files…** sinh file của mạng mới cho các zonal ECU: một DBC cho mỗi bus CAN, routing table mới và
file network của cửa sổ CAN Gateway. Cửa sổ CAN Gateway (đã kiểm chứng với DaVinci) dùng các file đó để sinh file
gateway của từng zonal ECU (mục 4).

Mở: `run.bat migrate [migration.json]`, menu *Advanced → Zonal Migration…* của cửa sổ CAN Gateway, hoặc command
line (mục 7). Trên cùng cửa sổ: *New*, *Open…*, *Save*, **Excel report…**, **Generate files…** và dòng
**Next step** (việc cần làm tiếp, *Show* mở đúng tab). Cửa sổ mở lại file đã lưu lần trước; *New* bắt đầu lại từ
trống. Log ở dưới cùng.

Các bảng: cột tự rộng theo nội dung, bảng rộng hơn khung thì dùng thanh cuộn ngang. Chữ quá dài (khoảng 3% dòng dài
nhất, ví dụ một node có mặt trên mọi bus) bị cắt: **rê chuột lên ô** để xem đủ. Có thể kéo đường chia giữa các khung
và mép tiêu đề cột.

## 1. Tab 1 — Old network

### Input

| Input | Ghi chú |
|---|---|
| **DBC của mạng cũ**, mỗi bus một file | Tên bus = attribute `DBName` của file (không có thì lấy tên file). Hai file cùng một bus: chỉ dùng file đầu, báo lỗi. |
| **Routing table của gateway cũ** (`.xlsx` / `.csv`) | Cùng format với routing table của tool gateway: mỗi dòng route một message (Routing Type 0) hoặc một signal (1) từ network đánh dấu `S` sang các network đánh dấu `D`. |
| **BSW IO list của phần mềm HPC** (`.xlsx`, tùy chọn) | Message nào HPC thật sự dùng: xem mục *HPC chỉ nhận message phần mềm của nó dùng* bên dưới. Để trống thì HPC nhận mọi message gateway cũ nhận (như trước). |
| **Tên node gateway** trong DBC | Để trống thì tool tự đoán: ở mỗi bus, node gửi nhiều message đích của routing table nhất. Bus mà routing table không route gì tới (thường là bus chẩn đoán): node gửi trên bus đó nhiều bản copy nhất (cùng CAN ID) của message mà node khác gửi trên bus khác. Không có routing table thì lấy node có trong nhiều file DBC nhất. Gateway có thể mang tên khác nhau ở mỗi DBC: cột *Gateway* của danh sách DBC cho thấy tên ở từng bus. Nhập tay nếu đoán sai. Nhiều tên thì ngăn bằng dấu phẩy. |

**Cột network của routing table ↔ bus:** tool ghép theo tên (bỏ qua hoa/thường, `_`, `-`). Ví dụ bus `Chassis_CAN` tự
ghép với cột `ChassisCAN`. Tên khác hẳn (bus `PowerCAN`, cột `PwrCAN`) thì **double-click cột *Table column*** của
bus đó để chọn cột (`*` = chọn tay).

### HPC chỉ nhận message phần mềm của nó dùng (BSW IO list)

Gateway cũ nhận (DBC hoặc routing table) rất nhiều message; HPC thay gateway cũ nên mặc định nhận hết, kể cả message
chỉ đi từ zonal ECU này sang zonal ECU kia. Có **BSW IO list** của phần mềm HPC thì HPC chỉ nhận message mà phần mềm
của nó dùng:

- Đọc sheet **`SWC_INF`**: dòng header có cột *Description* và *Status* (tìm trong 30 dòng đầu). Dùng các cột *Type*
  (`CAN` / `LIN` / …), *Description* (= **tên signal** trong DBC), *Status* (**`ADD`** = phần mềm HPC dùng, không phân
  biệt hoa thường), *TxEcu*, *RxEcu*. Cột khác không đọc.
- Từ tên signal tool tìm ra message: message node gửi trên bus của nó và các bản copy gateway cũ route nguyên message.
  Tên signal (không phân biệt hoa thường nếu không khớp đúng) nằm trong message của nhiều flow: giữ flow có bus mà
  node gateway của bus đó nằm trong *RxEcu*, rồi flow mà *TxEcu* gửi; còn nhiều thì lấy hết.
- Đường **gateway cũ → HPC** của message không có signal nào trong danh sách: trường hợp mới **not for the HPC**,
  không sinh gì (HPC không nhận). Message đi zonal ECU → zonal ECU thì chỉ gửi tới zonal ECU kia
  (`"also_to_default_peer": false` trong file network).
- Message phần mềm HPC dùng mà gateway cũ không nhận: tool thêm đường tới HPC (ghi chú *the old gateway did not receive
  it*).
- **Không đổi:** node đã merge vào HPC vẫn nhận message của nó; message của chính gateway cũ (HPC gửi); NM / Diag / XCP.
- Signal **LIN** chưa áp dụng (frame LIN vẫn lên HPC như trước, cảnh báo); signal không có trong DBC nào: cảnh báo.
- File không đọc được (không có sheet `SWC_INF`, không có header …): lỗi ở tab 3, không sinh file được.

Sheet *HPC software* của báo cáo Excel: mỗi signal `ADD` một dòng, với message tìm được.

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
- **Mọi message gateway cũ nhận** đều là một nơi nhận của gateway (*receives it*): message có gateway trong danh sách
  receiver của DBC, và mọi message App mà gateway route (nó nhận ở bus gốc để route đi), kể cả khi DBC không ghi
  gateway là receiver. Gateway cũ được gộp vào HPC trong mạng mới, nên mạng mới đưa tất cả các message đó tới HPC
  (vd. bus chuyển sang zonal ECU → zonal ECU: CAN->ETH tới HPC; node gửi merge vào zonal ECU → Com TX trên Ethernet
  tới HPC). Message NM / Diag / XCP mà gateway route thì không thêm nơi nhận này.
- **Type:** `NM` (attribute `NmAsrMessage`/`NmMessage` hoặc tên có `NM`), `Diag` (attribute `Diag…` hoặc tên có
  `Diag`/`UDS`/`OBD`), `XCP`, còn lại là `App`.

### Trong tab

- **Trái:** danh sách DBC (*Add…*/*Remove*; dòng đỏ là bus chưa có cột routing table), routing table (`…` để chọn,
  `×` để bỏ), BSW IO list của HPC (`…` / `×`), tên node gateway, và bảng *Networks of the routing table* (dòng đỏ là network CAN chưa có DBC).
- **Phải, Message flow:** mỗi message một dòng: CAN ID, tên, Type, *From* (node @ bus), *Routed by the gateway*
  (`gateway: bus nguồn -> bus đích [as tên mới] [(signals …)]`), *To* (node @ bus), lỗi/ghi chú.
  - Mở dòng (▸) để xem từng nơi nhận: trực tiếp (*direct*) hay qua những hop nào.
  - Màu: xanh = gateway route; đỏ = có lỗi. **Click một dòng**: lỗi và ghi chú của message đó hiện đầy đủ ở dưới
    danh sách (cũng ở cột *Problem / note* bên phải và sheet *Problems* của báo cáo Excel).
  - Ô tìm kiếm (message, **signal**, node, bus, CAN ID; nhiều từ = phải có tất cả) và ô chọn hiển thị: tất cả / gateway route / chỉ trên bus của nó / message riêng của gateway / từ
    LIN/Ethernet / có lỗi.

## 2. Tab 2 — Zonal network

| Bảng | Nội dung | Cách sửa |
|---|---|---|
| **Ethernet nodes** | HPC và các zonal ECU. Lần đầu tool lấy sẵn từ bảng node Ethernet của cửa sổ CAN Gateway (nếu có). | *Add…*/*Remove*. Double-click *Name* để đổi tên (mọi chỗ dùng tên đó đổi theo), double-click *Role* để chọn HPC / Zonal ECU (chỉ một HPC). HPC **không được sinh file**: nó chỉ là đầu bên kia trên Ethernet. |
| **Ethernet cables to** (cột của *Ethernet nodes*) | Các node mà node này có cáp Ethernet (link vật lý) tới. Chưa đặt: tool coi là một **ring theo thứ tự các dòng** (dòng cuối nối lại dòng đầu; hai node: một cáp). Chỉ dùng cho hình của tab 4 (và để kiểm tra mọi cặp trao đổi message có đường cáp). | Double-click: tick / bỏ tick *Ethernet cable A – B* (cáp có hai đầu: sửa ở node nào cũng được), *Speed of every Ethernet cable* (100 Mbit/s … 10 Gbit/s, mặc định 1 Gbit/s, chung cho mọi cáp), *Default* để về lại ring theo thứ tự. Ví dụ ring HPC – ZoneA – ZoneC – ZoneB – HPC: ở ZoneA bỏ tick ZoneB, tick ZoneC; ở ZoneB tick HPC … |
| **CAN buses of the new network** | Mặc định mỗi bus cũ thành một bus mới **cùng tên**, chưa thuộc ECU nào (đỏ). | Double-click *Ethernet node* để chọn zonal ECU (hoặc HPC, ví dụ bus chẩn đoán). *Add…* một bus chưa có (ví dụ một bus cũ bị tách đôi), *Remove* một bus cũ bị giải tán: bus cũ đó còn một dòng **xám** (`- (no new bus)`) chỉ để giữ **channel id** của nó (header ID của message được gửi trên nó ở mạng cũ; channel id của bus đã xóa chuyển sang dòng xám, *Add…* một bus làm từ bus cũ đó thì bus mới nhận lại). Double-click *CAN bus* để đổi tên, *Made from old bus* để chọn bus cũ mà node của nó mặc định nằm trên bus này, *CAN FD* để chọn auto / CAN FD / classic (auto = như bus cũ mà bus được tạo ra; bus *Add…* không có bus cũ: CAN FD nếu có node chuyển từ một bus cũ CAN FD; cột hiện `auto (CAN FD)` / `auto (classic)`), *Channel id* để nhập channel id của bus (`0x01`..`0xFF` hoặc 1..255; trống = không có). **Ctrl+V** trên bảng: dán bảng hai cột *tên bus* / *channel id* (copy từ Excel, có hoặc không dòng tiêu đề): mọi bus cùng tên nhận channel id đó và bảng được nhớ cho các file sau. |
| **Channel id** (cột của *CAN buses of the new network*) | Giá trị trong file migration. Chưa có thì giá trị bạn đã nhập cho bus cùng tên trước đó (nhớ trong cài đặt người dùng của EcucStudio, như bảng node Ethernet; tên không phân biệt hoa thường, `_`, `-`) hiện kèm `(suggested)` và được ghi vào file migration khi *Generate files…*; không có thì `-`. | Channel id **luôn có** trong header ID: mọi PDU CAN trên Ethernet của bus có channel id có header ID = `<reserved 0x00 (1 byte)><channel id (1 byte)><CAN ID (2 byte)>`, ví dụ channel 0x03, CAN ID 0x49A → `0x0003049A`, kể cả CAN ID chỉ có một lần trong mạng và dòng **message routing** của routing table. Channel = bus mà frame nằm trên đó ở chỗ gặp Ethernet: zonal ECU gửi lên (CAN → ETH): bus nó đến từ; HPC gửi xuống: bus nó đi ra (HPC gửi một CAN ID ra nhiều bus: **mỗi bus một PDU**, không gộp 1:N, không so layout); zonal ECU gửi sang zonal ECU khác (zone → zone: route gateway, hoặc Com TX của node đã merge vào nó): **một** PDU với channel của bus nguồn / bus cũ bên gửi, bên nhận forward 1:N ra các bus của nó; cùng message từ hai bus CAN của một zonal ECU — bus dự phòng: hai PDU khác channel, HPC nhận cả hai và tự chọn bản còn tốt. **Bus mới không làm từ old bus nào** (*Add…*, *Made from old bus* = `-`): message mà node trên nó gửi lên Ethernet dùng channel của **old bus nơi message được gửi ở mạng cũ**, không phải channel của bus mới (ví dụ node từ bus cũ X, đã xóa, chuyển sang bus mới Y: `<channel X><CAN ID>`; file network: `channel` của message; bus mới vẫn cần channel id riêng cho phần ETH → CAN). Mọi bus của zonal ECU phải có channel id, old bus mà một header ID lấy channel (dòng xám, hoặc bus làm từ nó) cũng vậy: thiếu là **lỗi** khi *Generate files…* (không ghi file). LIN luôn có channel id: `<0x01><channel id LIN><frame id>` (cửa sổ CAN Gateway tính, hai đầu link cùng giá trị). Com PDU trên Ethernet của node đã merge dùng channel id của bus mới làm từ bus cũ định nghĩa message đó; Com TX dùng channel của bus mà **chính message đó** được gửi **ở mạng cũ**, **một** header ID cho mọi node nhận (HPC và zonal ECU khác): node merge gửi trên bus A, gateway cũ route bản copy sang bus B của zonal khác → cả HPC và zonal khác nhận `<channel A><CAN ID>`; message do gateway cũ tạo, gửi trên bus C → `<channel C><CAN ID>` (file network: `"channel"` của dòng Com; file cũ có `peer_channels` — mỗi node nhận một channel — thì tool lấy một channel và cảnh báo khi Generate files). Mỗi bus một channel id riêng trên **toàn mạng**, kể cả dòng xám (trùng: **lỗi** khi Generate files). Nhập (hoặc dán bằng Ctrl+V, cả cho dòng xám) một lần cho các bus của bạn: lần sau tool gợi ý theo tên bus (`(suggested)`), *Generate files…* ghi gợi ý vào file migration; dòng lệnh `migrate generate` chỉ dùng channel id trong file migration (cùng file cho cùng header ID trên mọi máy). Tên bus thật không có sẵn trong tool (tên nội bộ không đưa vào mã nguồn). Đổi xong thì *Generate files…* lại. |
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
- **not converted:** NM, Diag, XCP (mỗi zonal tự làm NM trên bus của nó; chẩn đoán chưa làm). Node đã merge
  vào zonal khác nhận NM ở bus cũ: không có Com RX trên Ethernet (NM không route).
- **later:** nguồn hoặc đích là LIN / network không có DBC. Riêng message **từ LIN tới một node trên bus CAN của zonal
  ECU** (gateway cũ chuyển từ LIN ra CAN) thì thành **Ethernet**: zonal ECU nhận nó từ HPC qua Ethernet (ETH->CAN)
  ngay từ bây giờ, vì HPC sẽ nhận các mạng LIN của gateway cũ. Khi HPC có LIN thì zonal ECU không phải sửa gì. Phần
  LIN ở HPC vẫn là "later".
- **ignored:** node gửi hoặc nhận đang *Ignore for now*.
- **not for the HPC:** gateway cũ nhận message nhưng phần mềm HPC không dùng (BSW IO list, tab 1): không gửi lên HPC.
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
  `ZoneA: CAN->ETH from Power -> ZoneB: ETH->CAN on Body`), *Old path*. Có ô tìm kiếm (cả theo tên signal của message) và ô chọn theo trường hợp.

### 3.1 Tab 4 — Network diagram

Hình vẽ lại mỗi khi tab 2 / 3 đổi (vẽ khi mở tab):

- **Hộp ECU Ethernet** (HPC ở giữa, nền xanh dương; zonal ECU hai bên, nền xanh lá): node gateway cũ (*old gateway*), các
  node cũ đã merge vào (*merged*, dài quá thì `… +n more`), số message ECU đó route (*gateway: CAN→ETH · ETH→CAN ·
  CAN→CAN*) và số message Com của nó (*Com: TX ETH · RX ETH · TX CAN · RX CAN*), như bảng *What each Ethernet node does*
  của tab 3.
- **Cáp Ethernet** (link vật lý, cột *Ethernet cables to* của tab 2; chưa đặt thì ring theo thứ tự, có dòng cam nhắc)
  phía trên các hộp, xanh dương, tốc độ ghi trong chú thích. Số message giữa các Ethernet node (đầu-cuối, mỗi chiều,
  mỗi message một lần theo *New paths* trường hợp *Ethernet*) ghi ở dòng dưới chú thích, ví dụ `ZoneA → Central: 3 ·
  Central → ZoneA: 1`: trên ring, frame đi qua switch của các node nằm giữa, tool không mô hình switch (VLAN, FRER).
  Node không có cáp, hay hai node trao đổi message mà không có chuỗi cáp nối nhau: dòng đỏ *Ethernet: …* cuối hình.
- **Bus** dưới mỗi hộp: tên bus, loại (CAN cam / CAN FD tím / LIN xanh lá nét đứt), baud rate của bus cũ, channel id,
  bus cũ làm ra nó, số lỗi / cảnh báo của bus (đỏ / cam, chi tiết ở *bus checks* của tab 3). Các node treo trên đường
  bus; viền xanh đậm = node đến từ một bus cũ khác (hoặc bus không làm từ bus cũ nào). Một node trên hai bus (ví dụ bus
  dự phòng) có mặt ở cả hai.
- **Bus LIN:** lấy từ file `ZonalNetwork.json` của lần *Generate files…* trước (các bus LIN thêm trong cửa sổ CAN
  Gateway, tab 2 Buses): master, các slave, tốc độ, channel id, số frame lên / xuống HPC. Chưa có thì cuối hình ghi tên
  các mạng LIN của gateway cũ trong routing table.
- Cuối hình: node bị *Ignore*, node chưa có chỗ (đỏ).

**Path of** (ô trên hình): gõ tên message, CAN ID (ví dụ `0x210`) hoặc tên signal, chọn trong danh sách (▼), Enter.
Danh sách có cả message và signal (dòng signal ghi `Tên  (signal of Message1, Message2)`); gõ đúng tên một message hay
một signal thì không cần chọn. Hình tô đường đi của message / signal đó, phần còn lại mờ đi:

- **node gửi** nền xanh lá, **node nhận** nền đỏ nhạt, viền và bus đi qua theo màu của đường;
- đoạn trunk từ hộp ECU xuống bus mà ECU đó nhận / gửi message;
- trong hộp ECU, dòng `▶` ghi việc ECU làm với message: `CAN→ETH from …`, `ETH→CAN on …`, `CAN→CAN …`, `Com TX on ETH`,
  `Com RX from ETH (…)`, `signal gateway into …`, `TX (merged): node` / `RX (merged): node` cho node đã merge;
- **mũi tên Ethernet** phía trên cáp: từ ECU gửi tới ECU nhận, **đầu-cuối** (frame thật đi trên cáp, switch của node ở
  giữa chuyển tiếp: phần đó tool không vẽ);
- message có nhiều bản (cùng tên từ nhiều bus, ví dụ bus dự phòng): mỗi bản một màu;
- message gateway cũ ghép từ signal của message khác: tìm theo tên của nó, đường đi là của message nguồn tới các nơi
  nhận message ghép;
- **signal:** đường đi của mọi message gửi signal đó, nhưng **chỉ tới các node nhận signal đó** (receiver của signal
  trong DBC) và chỉ qua các bước signal routing có mang signal đó. Ví dụ hai signal được route chung vào một message
  ghép: mỗi signal chỉ tô node nhận của nó. Message gateway cũ tự ghép: chỉ tính các signal riêng của gateway.

Khung dưới hình (và cuối file SVG): mỗi nơi nhận một dòng, như cột *New path* của tab 3, kể cả nơi nhận không vẽ được
(NM không chuyển đổi, LIN *later*, *ignored*, lỗi). Escape hoặc xoá ô: về hình thường. *Save as SVG…* lưu hình đang
xem (có đường đi thì tên file có tên message / signal).

Ctrl + lăn chuột: phóng to / thu nhỏ; kéo chuột: di chuyển; lăn chuột: cuộn dọc (Shift: ngang). Rê chuột lên một đường
/ node: chi tiết hiện dưới hình (bus cũ của node, hai đầu và tốc độ của cáp Ethernet). **Save as SVG…** lưu hình
thành file `.svg` (mở bằng trình duyệt, chèn vào tài liệu); *Generate files…* cũng ghi `ZonalNetwork_diagram.svg`.

## 4. Sinh file (Generate files…)

Bấm **Generate files…** khi tab 3 không còn lỗi (còn lỗi thì tool hỏi; các message bị lỗi bị bỏ qua). Tool lưu file
migration trước, rồi ghi vào thư mục `<tên file migration>_zonal` cạnh nó:

| File | Nội dung |
|---|---|
| `<bus>.dbc` | Một file cho mỗi bus CAN của một zonal ECU (bus của HPC không sinh). |
| `RoutingTable_zonal.xlsx` | Routing table mới, đúng format của khách hàng, mỗi bus CAN mới là một cột network. |
| `ZonalNetwork.json` | File network của cửa sổ CAN Gateway: HPC, các zonal ECU, DBC của từng ECU, routing table. |
| `ZonalNetwork_report.xlsx` | Báo cáo: message trên từng bus, các dòng routing table, Com trên Ethernet, lỗi. |
| `ZonalNetwork_diagram.svg` | Hình mạng mới (như tab 4), mở bằng trình duyệt. |

Xong, tool hỏi có mở `ZonalNetwork.json` trong cửa sổ CAN Gateway không. Ở đó: nhập IP / port còn thiếu (hoặc lấy từ
bảng Ethernet node), chọn project DaVinci (base) của từng zonal ECU, rồi sinh file gateway như bình thường.

**DBC của một bus:** các node trên bus, và zonal ECU đứng vào chỗ của gateway cũ (đổi tên node gateway thành tên zonal
ECU, attribute `ECU` = tên zonal ECU để bộ convert DBC của Vector tạo đúng một ECU instance).

- Message các node trên bus gửi: node trên bus vẫn nhận như cũ; zonal ECU nhận khi message phải đi ra khỏi bus (sang bus
  khác, ECU Ethernet khác, node đã merge, hoặc gateway cũ có dùng nó).
- Message zonal ECU gửi lên bus: route từ bus khác / ECU Ethernet khác, phần mềm của node đã merge vào zonal ECU gửi,
  message riêng của gateway cũ (giờ từ HPC), message gateway cũ ghép từ signal.
- Mỗi message giữ CAN ID, layout, attribute, comment, value table của file DBC cũ nó đến từ. Phần đầu file (định nghĩa
  attribute, attribute của network) lấy từ DBC của bus cũ mà bus mới được tạo ra (bus *Add…* không có bus cũ: bus cũ
  của phần lớn node trên nó); `DBName` = tên bus mới; bus CAN FD có `BusType` = `CAN FD` (protocol theo cột *CAN FD*
  của tab 2).
- Tên dài hơn 32 ký tự (CANdb++ không nhận): signal giữ tên ngắn + `SystemSignalLongSymbol` của file cũ (node nhận
  vẫn đúng); tên message dài ghi thẳng trong `BO_` được ghi ngắn lại (32 ký tự đầu) + `SystemMessageLongSymbol` = tên dài.
- Mỗi zonal ECU chỉ gửi **một** NM message trên một bus (luật của bộ convert DBC): giữ NM của bus cũ cùng tên, NM khác
  bỏ (cảnh báo), node nhận của nó nhận NM được giữ.
- Bus chưa có NM của zonal ECU (vd. bus mới thêm ở tab 2, hoặc NM của gateway cũ không ghi node nhận): zonal ECU gửi
  bản copy NM message của gateway cũ trên bus cũ cho header (không có thì bus cũ của các node), cùng CAN ID / layout;
  node nhận = các node NM trên bus + node đã nhận nó trong DBC cũ. Không có NM gateway cũ hoặc trùng CAN ID: báo INFO /
  WARNING, không thêm.

**Routing table mới:** route giữa các bus CAN của zonal ECU, trong một zonal ECU (CAN → CAN) hoặc từ zonal ECU này sang
zonal ECU kia (qua Ethernet): dòng message, hoặc dòng signal khi gateway cũ ghép message từ signal (signal chép sang
đúng message đó, cùng CAN ID và length: dòng message, phía nhận lấy PDU của phía gửi). Route từ / tới bus
của HPC không cần dòng nào (luật của cửa sổ CAN Gateway, bên dưới).

**File network:** luật của cửa sổ CAN Gateway: message zonal ECU gửi ra CAN lấy từ HPC, trừ khi routing table ghi nguồn
khác. Message zonal ECU **nhận** trên CAN: tool xem đường mới của nó (tab 3) để biết **có cần gateway lên Ethernet
không**:

| Message zonal ECU nhận trên CAN đi tới | Trong file network / cột *Handled by* (CAN Gateway trang 4) |
|---|---|
| Node trong HPC (kể cả gateway cũ), node / bus của zonal ECU khác | CAN → ETH tới các ECU đó (tới zonal ECU khác thì cũng gửi HPC; có BSW IO list của HPC thì chỉ khi phần mềm HPC dùng): `Gateway` |
| Chỉ phần mềm của node đã merge vào chính zonal ECU đó (Com RX trên CAN) | không lên Ethernet (`"ethernet": false`, `app`): `App` |
| Chỉ bus CAN khác của chính zonal ECU đó (CAN → CAN, signal) | không lên Ethernet: `Not needed`; route CAN → CAN là dòng riêng |
| Cả Ethernet lẫn phần mềm của node đã merge | CAN → ETH + Com RX: `Gateway + App` |

Message zonal ECU gửi ra CAN, theo từng message:

| Message zonal ECU gửi ra CAN | Trong file network |
|---|---|
| Phần mềm của node đã merge vào chính zonal ECU đó gửi | không route (Com của ECU: DaVinci tạo Tx PDU khi import DBC): `App` |
| Từ node đã merge vào zonal ECU khác | ETH → CAN từ zonal ECU đó |
| Từ mạng LIN (chưa có LDF) | ETH → CAN từ HPC như message của HPC (HPC lo phần LIN sau): `Gateway` |

Message zonal ECU nhận mà một node đã merge vào zonal ECU khác cần: CAN → ETH tới zonal ECU đó và HPC.

**Com PDU trên Ethernet của node đã merge** (sheet *Ethernet Com* của báo cáo): phần mềm của node đã merge vào zonal
ECU giờ gửi / nhận message qua Ethernet (tới / từ zonal ECU khác hoặc HPC), không qua gateway. Tool ghi các dòng này vào
`ZonalNetwork.json` (theo từng zonal ECU) cùng với các DBC cũ. Trong cửa sổ CAN Gateway, tab **4 Generate** liệt kê
mọi zonal ECU, cả zonal ECU không có bus CAN:

| Zonal ECU | File sinh ra |
|---|---|
| Có bus CAN | `<ECU>_Gateway.arxml`: gateway như trước + Com PDU trên Ethernet, trên cùng socket gateway (một socket / node) |
| Không có bus CAN | `<ECU>_EthCom.arxml`: chỉ Com PDU trên Ethernet (như ETH Database), import vào DaVinci như system extract |

- PDU, I-SIGNAL, SYSTEM-SIGNAL, kiểu dữ liệu chép từ output của bộ convert DBC của Vector trên DBC cũ, nên **tên giống
  hệt khi import DBC cũ** (`<msg>_o<bus>`, `<sig>_o<msg>_o<bus>`): mapping SWC của node cũ giữ nguyên. Cần DaVinci
  (bộ convert) trên máy, như ETH Database.
- Phần tử mà DaVinci đã có từ DBC của chính ECU thì tham chiếu, không chép lại. Tool chạy bộ convert như DaVinci
  (DBC của ECU + file `.vsde`, ECU extract): signal của message gateway route ETH → CAN mà Com không gửi thì DaVinci
  không có, nên được chép.
- Header id: lấy theo route gateway của ECU bên kia (ví dụ zonal ECU A route CAN → ETH message X tới zonal ECU này với
  id 0x123 thì Com RX X dùng 0x123), nếu không có thì CAN id. Một header id chỉ được dùng một lần trên một link (một
  chiều): trùng thì báo lỗi, tắt một dòng Com.
- Com RX một CAN id mà chính gateway của ECU cũng route ETH → CAN từ cùng node bên kia (ví dụ HPC gửi, zonal ECU vừa
  forward ra CAN vừa cho phần mềm của node đã merge dùng): **một** PDU trên Ethernet (PDU gateway, 1:N ETH → CAN +
  Com RX) khi header id hai bên **trùng nhau**: bus cũ của bản Com **cùng channel id** với bus mà gateway đưa CAN id ra
  (không so layout; layout khác thì WARNING `… share the gateway's Ethernet PDU of the same CAN bus …`, sửa DBC cho khớp),
  hoặc cả hai không có channel id. Khác channel id thì Com RX có PDU **riêng** `<channel id của bus cũ><CAN id>`, HPC
  gửi thêm PDU đó (contract: dòng `Com RX (<bus cũ>)/<message>`). Ví dụ bản Com của bus cũ channel 0x01, gateway của
  ECU đưa CAN id đó ra bus channel 0x02: hai PDU `0x0002…` (gateway) và `0x0001…` (Com). Không có channel id: quy tắc
  layout của *CAN Gateway* mục 3.5:
  so bản copy của DBC cũ (Com) với bản copy của mọi bus mà gateway forward ra, cả frame rồi chỉ các signal được đọc
  (signal node đã merge nhận / node trên bus nhận); **không so tên message, độ dài**. Bản Com dài hơn thì PDU Ethernet
  lấy độ dài đó, bus CAN nhận các byte đầu (CanIf cắt; Remark `Ethernet PDU of 12 bytes (Com of … receives a longer
  copy on it): … gets the first 8`, một WARNING). Xung đột thì Com RX có PDU riêng (Remark `a PDU of its own, not the
  one of …: signal layout clash: …`). Message mà **zonal ECU khác** gửi sang
  (route CAN → ETH, hoặc Com TX của node đã merge vào nó): PDU mà ECU gửi quyết định — route ETH → CAN và Com RX nhận
  đúng PDU đó (header ID của nó, không phải channel id của bus nhận), cùng một PDU thì dùng chung; ECU gửi có PDU khác
  cùng CAN ID khớp channel id của bản Com (rồi cùng tên message) thì Com RX nhận PDU đó (Remark `a PDU of its own, not the one of …: … sends
  it on another Ethernet PDU (…)`).
- Message gateway cũ ghép từ signal (cột *Note*): phần mềm của node đã merge phải tự ghi signal của nó.
- Các dòng Com hiện trong kết quả của tab 4 (hướng `Com TX (ETH)` / `Com RX (ETH)`), tắt được như route; dòng đã tắt
  được giữ khi sinh lại.

**Sinh lại:** nếu `ZonalNetwork.json` đã có, những gì bạn chỉnh trong cửa sổ CAN Gateway được giữ: IP, port, MAC,
socket, project / output / tên của từng ECU, kênh và tuỳ chọn của từng DBC, cài đặt message bạn tự đặt, routes, links,
ECU đang chọn. Cài đặt message do tool sinh (đánh dấu `"migration": true`) được tính lại.

**Chưa sinh ở bước này** (có trong báo cáo):

- Bus LIN, HPC (HPC chỉ là peer).
- Một bus mới không tạo từ bus cũ nào: header lấy từ DBC cũ có nhiều message nhất; kiểm tra attribute baud rate
  (nhất là CAN FD) trước khi import.
- Gateway cũ ghép message B từ A mà giờ A và B ở cùng một bus: routing table không có dòng nguồn = đích trên cùng
  network (cảnh báo), cấu hình tay.

## 5. Báo cáo Excel

**Excel report…** ghi file `.xlsx`. Có thể lọc bằng autofilter; dòng có lỗi màu đỏ.

| Sheet | Nội dung |
|---|---|
| Summary | Số liệu tổng và input |
| Message flow | Mạng cũ: mỗi message một dòng |
| Paths | Mạng cũ: mỗi nơi nhận một dòng (From, Via, To, tên message ở bus đó, signals, cách route) |
| Problems | Mọi lỗi và cảnh báo (cả mạng mới) |
| Buses | Bus cũ, file DBC, cột routing table, node gateway |
| Table networks | Các cột network của routing table |
| HPC software | Chỉ khi có BSW IO list: mỗi signal `ADD` một dòng (Type, TxEcu, RxEcu, message tìm được, ghi chú) |
| New paths | Mạng mới: mỗi cặp gửi → nhận một dòng: nơi cũ, nơi mới, trường hợp, đường đi mới, đường đi cũ. Đây là input của bước sinh file. |
| Ethernet nodes | Mỗi Ethernet node làm gì (như bảng trong tab 3) |
| New CAN buses | Bus mới, Ethernet node, node trên bus, số message, lỗi, cảnh báo |
| Node places | Nơi mới của mỗi node cũ, bạn đặt hay mặc định |

4 sheet cuối chỉ có khi đã có Ethernet node (tab 2).

## 6. File cài đặt (`.json`)

*Save* lưu: các DBC, routing table, `hpc_io` (BSW IO list của HPC), tên gateway, cột chọn tay (`columns`), `ethernet` (tên, role `hpc`/`zonal`),
`can_buses` (tên, `ecu`, `old`, `fd`), `dropped` (bus cũ đã bỏ), `places` (node → `merge:<ECU>` / `bus:<bus>` /
`ignore`), `cables` (cáp Ethernet `[[A, B], …]`; không có = ring theo thứ tự `ethernet`), `eth_speed` (Mbit/s).

## 7. Command line

```
python -m ecucstudio gateway migrate flow power.dbc chassis.dbc body.dbc -t routing.xlsx ^
       --column PowerCAN=PwrCAN -o flow.xlsx --save migration.json -v
python -m ecucstudio gateway migrate flow migration.json          (report: migration_flow.xlsx)
python -m ecucstudio gateway migrate generate migration.json [-o folder] [--force]
python -m ecucstudio gateway migrate gui [migration.json]
```

`generate` ghi các file của mục 4 (mặc định vào `migration_zonal`); còn lỗi ở tab 3 thì không ghi gì, trừ khi có
`--force`.

`-g NODE` để nhập tên gateway (lặp lại hoặc liệt kê bằng dấu phẩy). `-v` in từng message và nơi nhận. Khi file có
Ethernet node, lệnh in thêm phần mạng mới (mỗi Ethernet node làm gì, lỗi) và báo cáo có thêm các sheet mạng mới.

## 8. Lỗi thường gặp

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
| `CAN bus X: M is sent by A and should also be sent by B: A kept` | Hai nơi cùng gửi một message lên bus mới X (ví dụ node trên bus và zonal ECU). Kiểm tra mạng cũ; giữ bên gửi đầu tiên. |
| `CAN bus X: Z sends one NM message: … not written` | Bus X ghép từ nhiều bus cũ, mỗi bus có NM riêng của gateway cũ. Chỉ giữ một NM (mục 4). |
| `… a routing table row cannot have one network as source and destination` | Gateway cũ ghép message từ signal của message khác, giờ cả hai ở cùng bus: cấu hình signal gateway tay trong DaVinci. |
| `IPv4 address / port not known yet for …` | Nhập trong cửa sổ CAN Gateway (*1 Network*) hoặc bảng Ethernet node. |
