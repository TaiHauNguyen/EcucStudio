# Hướng dẫn sử dụng: Zonal Migration — bước 1, đường đi message của mạng cũ

Tool chuyển một mạng **domain** (các bus CAN nối với nhau qua một gateway trung tâm) sang mạng **zonal**
(ECU zonal và một HPC nối với nhau bằng Ethernet, zonal vẫn giữ một phần bus CAN). Tool làm 3 bước:

1. **Phân tích mạng cũ** (có ở bản này): với mỗi message, tìm node gửi gốc ở bus nào, gateway route nó qua bus nào,
   và node nào nhận ở bus nào.
2. Mô tả mạng zonal: ECU nào gộp vào zonal hoặc HPC, bus CAN nào thuộc zonal nào, node nào còn trên bus (sẽ làm).
3. Từ đường đi cũ và vị trí mới của từng node, sinh DBC mới cho các bus CAN, file ETH network database và gateway
   cho từng zonal, routing table mới (sẽ làm).

Mở: `run.bat migrate [migration.json]`, menu *Advanced → Zonal Migration…* của cửa sổ CAN Gateway, hoặc command
line (mục 4).

## 1. Input

| Input | Ghi chú |
|---|---|
| **DBC của mạng cũ**, mỗi bus một file | Tên bus = attribute `DBName` của file (không có thì lấy tên file). Hai file cùng một bus: chỉ dùng file đầu, báo lỗi. |
| **Routing table của gateway cũ** (`.xlsx` / `.csv`) | Cùng format với routing table của tool gateway: mỗi dòng route một message (Routing Type 0) hoặc một signal (1) từ network đánh dấu `S` sang các network đánh dấu `D`. |
| **Tên node gateway** trong DBC | Để trống thì tool tự đoán: ở mỗi bus, node gửi nhiều message đích của routing table nhất; không có routing table thì lấy node có trong nhiều file DBC nhất. Nhập tay nếu đoán sai. Nhiều tên thì ngăn bằng dấu phẩy. |

**Cột network của routing table ↔ bus:** tool ghép theo tên (bỏ qua hoa/thường, `_`, `-`). Ví dụ bus `Chassis_CAN` tự
ghép với cột `ChassisCAN`. Tên khác hẳn (bus `PowerCAN`, cột `PwrCAN`) thì **double-click cột *Table column*** của
bus đó để chọn cột (`*` = chọn tay).

Network của routing table không có file DBC:
- **LIN / Ethernet:** chỉ báo `[INFO]`. Các dòng có nguồn là LIN vẫn hiện, với nguồn là "LIN <tên network>", vì chưa
  có file LDF.
- **CAN:** báo lỗi (thiếu DBC của bus đó).

## 2. Tool tìm đường đi thế nào

Một *message instance* là một message trên một bus.

| Instance | Kết quả |
|---|---|
| Node khác gateway gửi | **Bắt đầu một đường đi** (node gửi gốc @ bus). |
| Gateway gửi, có dòng **route message** trỏ tới | Bản copy: là một **bước route** (hop) của message nguồn, không phải message riêng. |
| Gateway gửi, có dòng **route signal** trỏ tới | Signal đó là một hop của message nguồn. Signal không dòng nào route tới là **signal riêng của gateway**: thành một đường đi bắt đầu từ gateway. |
| Gateway gửi, **không có dòng nào**, nhưng một node khác gửi **cùng CAN ID** trên bus khác | Coi như route từ bus đó (hop *same CAN id*) và **báo lỗi: routing table thiếu dòng**. |
| Gateway gửi, không có dòng nào, không có CAN ID trùng | **Message riêng của gateway** (Type `… (gateway)`). |
| Dòng routing table có nguồn là network không có DBC (LIN …) | Đường đi bắt đầu từ network đó. |

Thêm vài quy tắc:
- Một message route tiếp từ bus đích sang bus khác (route nối tiếp) sẽ thành hop thứ hai của cùng đường đi.
- Node nhận lấy từ **receiver của signal** trong DBC. Với route signal, chỉ tính receiver của các signal được route.
- Gateway nằm trong danh sách receiver chỉ được tính là nơi nhận khi nó không route message đó đi đâu (*uses it*:
  gateway tự dùng message). Điều này quan trọng khi gateway cũ được gộp vào HPC.
- **Type:** `NM` (attribute `NmAsrMessage`/`NmMessage` hoặc tên có `NM`), `Diag` (attribute `Diag…` hoặc tên có
  `Diag`/`UDS`/`OBD`), `XCP`, còn lại là `App`.

## 3. Cửa sổ (một trang)

Trên cùng: *New*, *Open…*, *Save*, **Excel report…**. Cửa sổ mở lại file đã lưu lần trước; *New* bắt đầu lại từ trống.

- **Trái, 1 Old network:**
  - danh sách DBC (*Add…*/*Remove*; cột Bus, Table column, Gateway, số message; dòng đỏ là bus chưa có cột);
  - routing table (`…` để chọn, `×` để bỏ);
  - tên node gateway;
  - bảng *Networks of the routing table*: mỗi cột network thuộc bus nào, bao nhiêu dòng dùng nó làm S/D. Dòng đỏ là
    network CAN chưa có DBC.
- **Phải, Message flow:** mỗi dòng là một message: CAN ID, tên, Type, *From* (node @ bus), *Routed by the gateway*
  (các hop: `gateway: bus nguồn -> bus đích [as tên mới] [(signals …)]`), *To* (node @ bus), lỗi/ghi chú.
  - Mở dòng (▸) để xem từng nơi nhận: trực tiếp (*direct*) hay qua những hop nào, và tên message ở bus đó.
  - Màu: xanh = gateway route; đỏ = có lỗi.
  - Ô tìm kiếm (tên message, node, bus, CAN ID; nhiều từ = phải có tất cả) và ô chọn hiển thị: tất cả / gateway
    route / chỉ trên bus của nó / message riêng của gateway / từ LIN/Ethernet / có lỗi.
- **Log:** tóm tắt và mọi lỗi. Tool phân tích lại sau mỗi thay đổi; DBC đã đọc được giữ lại nên lần sau nhanh.

**Excel report…** ghi file `.xlsx` gồm các sheet:

| Sheet | Nội dung |
|---|---|
| Summary | Số liệu tổng và input |
| Message flow | Mỗi message một dòng, như bảng trong cửa sổ |
| Paths | Mỗi nơi nhận một dòng: From node/bus, Via, To node/bus, tên message ở bus đó, signals, cách route (`direct`, `message`, `signal`, `same CAN id`, `the gateway uses it`). Sheet này là input cho bước 3. |
| Problems | Mọi lỗi |
| Buses | Bus, file DBC, cột routing table, node gateway, số node/message |
| Table networks | Các cột network của routing table |

Có thể lọc bằng autofilter. Dòng có lỗi màu đỏ.

## 4. Command line

```
python -m ecucstudio gateway migrate flow power.dbc chassis.dbc body.dbc -t routing.xlsx ^
       --column PowerCAN=PwrCAN -o flow.xlsx --save migration.json -v
python -m ecucstudio gateway migrate flow migration.json          (report: migration_flow.xlsx)
python -m ecucstudio gateway migrate gui [migration.json]
```

`-g NODE` để nhập tên gateway (lặp lại hoặc liệt kê bằng dấu phẩy). `-v` in từng message và nơi nhận.

## 5. Lỗi thường gặp

| Thông báo | Cách xử lý |
|---|---|
| `bus X: no network column of the routing table found` | Double-click *Table column* của bus X để chọn cột (hoặc `--column X=COL`). |
| `network X: no DBC file (n row(s) use it)` | Thêm DBC của bus X, hoặc ghép cột X cho bus có tên khác. |
| `routing table row N: message M is not in the DBC file of bus B` | Tên message hoặc CAN ID trong routing table không khớp DBC. Tool tìm theo tên, rồi theo CAN ID nếu ID đó chỉ có một message. |
| `the gateway sends M (0x…) on B but the routing table has no row for it` | Routing table thiếu dòng. Tool coi như route từ bus có cùng CAN ID; kiểm tra lại routing table. |
| `No gateway node` / `… is in none of the DBC files` | Nhập đúng tên node gateway trong DBC. |
| `no transmitter in the DBC file` | Message không có node gửi (`Vector__XXX`). |
