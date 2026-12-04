# Hướng dẫn sử dụng: DBC Merge (gộp nhiều node thành một node)

Tool sửa file CAN DBC khi kiến trúc đổi: **nhiều node (ECU) gộp thành một node mới**. Tool ghi **file DBC mới**
(không sửa file gốc), trong đó:

- các node được gộp thành **một node** (tên mới) trong `BU_`, ở chỗ của node đầu tiên;
- người gửi / người nhận của message và signal đổi sang tên mới;
- message mà **người gửi và mọi người nhận đều nằm trong cùng node mới** thành message nội bộ:
  **không ghi** vào file mới (ví dụ `Node_A_TX` do A gửi cho B, gộp A + B thì `Node_A_TX` bị bỏ);
- mọi dòng không liên quan giữ **nguyên từng byte** (attribute definition, value table, comment, thứ tự, encoding,
  kiểu xuống dòng).

Tool cũng **chuyển một node sang CAN channel khác** (file DBC khác): message node đó gửi / nhận đi theo node sang file
DBC của channel mới, message không liên quan giữ nguyên chỗ cũ — xem [mục 5](#5-chuyển-node-sang-can-channel-khác).

Mở: nút **DBC Merge…** của cửa sổ gateway, `run.bat dbcmerge [merge.json]`, hoặc command line (mục 4).

## 1. Cửa sổ (một trang)

Trên cùng: *New*, *Open…*, *Save*, *Options…*, **Write DBC files**. Cửa sổ mở lại file cài đặt đã lưu lần trước; **New** = bắt đầu lại từ trống (lần sau cửa sổ mở trống cho tới khi lưu file mới).

1. **DBC files**: *Add…* các file DBC (một hay nhiều bus; nhóm node áp dụng cho mọi file).
2. **Nodes**: mọi node của các file (TX / RX = số message gửi / nhận, cột DBC files = node có trong file nào).
   Chọn nhiều node (Ctrl+click) + **Merge** → đặt tên node mới. Node đã gộp hiện màu xanh, cột *New node*.
   Double-click *New node* (hoặc F2) để đổi tên; **Split** = trả lại các node cũ. Merge một node của nhóm với node
   khác = thêm node đó vào nhóm.
3. **Messages that change**: chỉ các message bị đổi.
   - ☐ (xám) = **không ghi**: message nội bộ, hoặc message NM thừa (mục 2). Cột *Note* ghi lý do.
   - ☑ = ghi, với *From (new)* / *To (new)* sau khi gộp; *Before* = trước khi gộp.
   - Click ô ☐ / ☑ để đổi tay (ghi message nội bộ, hoặc bỏ một message khác). `*` = đổi tay.
   - Ô tìm kiếm: tên message, DBC hoặc node.

**Write DBC files**: ghi `<tên>_merged.dbc` cạnh mỗi file gốc **có thay đổi** (Options…: thư mục khác, hậu tố tên;
file không đổi gì thì không ghi) và `<tên>_merged_changes.csv` (danh sách message bỏ / đổi / chuyển). Sau khi ghi tool đọc lại file mới (cantools) để kiểm tra.
**Save** lưu cài đặt (`.json`): file DBC, nhóm node, message đổi tay, output.

## 2. Quy tắc

| Trường hợp | Kết quả |
|---|---|
| Người gửi và mọi người nhận trong cùng một node mới | message **không ghi** cùng mọi dòng về nó (`CM_`, `BA_`, `VAL_`, `SIG_GROUP_`, `SIG_VALTYPE_`, `SG_MUL_VAL_`, `BO_TX_BU_`, `BA_REL_`) |
| Node mới gửi, còn người nhận bên ngoài | ghi; node mới không tự nhận message của mình: bỏ khỏi danh sách nhận của signal; signal chỉ còn node mới nhận → `Vector__XXX` (Note ghi tên signal) |
| Message trước đã không có người nhận (`Vector__XXX`) | không coi là nội bộ: ghi, chỉ đổi tên người gửi |
| Nhiều transmitter (`BO_TX_BU_`) | nội bộ khi mọi transmitter và người nhận cùng trong một node mới; transmitter nằm ở nhiều node khác nhau: giữ người nhận |
| Node mới có nhiều message NM (`NmAsrMessage` / `NmMessage` = Yes) | chỉ giữ NM của **thành viên đầu tiên** (thứ tự trong nhóm, cột *DBC nodes*), các NM khác không ghi: bộ convert DBC của Vector (DaVinci import) báo lỗi *"ECUs with CAN NM must send exactly one NM message"* |
| Attribute của node (`BA_ "..." BU_`) | giữ giá trị của thành viên đầu (theo thứ tự trong file); giá trị khác → cảnh báo trong log |
| Attribute `ECU` | thành viên thuộc các ECU khác nhau → `ECU` = tên node mới (bộ convert đặt tên ECU instance theo attribute này và **bỏ dấu `_`**: `HPC_Info` → `HPCInfo`); cùng một ECU → giữ |
| Comment của node | ghép: `A: ...` xuống dòng `B: ...` |
| `BA_REL_` (ví dụ timeout signal theo node nhận) | đổi tên node, bỏ trùng; bỏ dòng của signal mà node mới không còn nhận |

Kiểm chứng: file thật 305 message, gộp hai node cùng bus gửi nhận lẫn nhau → 46 message nội bộ (gồm 1 NM thừa)
không ghi; layout signal của các message còn lại giữ nguyên; bộ convert DBC của Vector (DaVinci 5.24) đọc file mới
không lỗi.

## 3. File cài đặt (`.json`)

```json
{
  "kind": "ecucstudio-dbcmerge",
  "dbcs": ["Body.dbc", "Chassis.dbc"],
  "groups": {"BodyCtrl": ["Door", "Seat"]},
  "keep": ["DoorExt"],
  "remove": ["DoorDebug"],
  "moves": {"BodyCtrl": "Chassis.dbc"},
  "gateway": "",
  "move_msgs": {"SeatDiag": false},
  "output_dir": "",
  "suffix": "_merged"
}
```

- `groups`: node mới → các node cũ (thứ tự = thứ tự ưu tiên cho NM).
- `keep`: message nội bộ / NM thừa vẫn ghi (không có người nhận); `remove`: message khác không ghi.
- `moves`: node (hoặc node mới) → file DBC của channel mới; `gateway`: trống = node có trong cả hai file, `*` = giữ
  tên các node khác, hoặc tên node; `move_msgs`: message chuyển (`true`) / không chuyển (`false`) bằng tay.
- `output_dir` trống = cạnh mỗi DBC; tên file mới không được trùng file gốc.

## 4. Command line

```
python -m ecucstudio gateway dbcmerge plan  merge.json
python -m ecucstudio gateway dbcmerge plan  a.dbc b.dbc --merge BodyCtrl=Door,Seat [--merge X=C,D] [--keep MSG] [--remove MSG]
python -m ecucstudio gateway dbcmerge write ch1.dbc ch2.dbc --move Door=ch2.dbc [--gateway Gw | --gateway "*"]
python -m ecucstudio gateway dbcmerge write merge.json | a.dbc ... --merge ... [-o DIR] [--suffix _merged] [--save merge.json]
python -m ecucstudio gateway dbcmerge gui [merge.json]
```

`plan` in bảng message đổi / bỏ, trả về 1 nếu có lỗi; `write` ghi file DBC mới + danh sách `.csv`.

## 5. Chuyển node sang CAN channel khác

Ví dụ: kiến trúc cũ node **Door** nằm trên channel 1 (`ch1.dbc`, cùng Lamp, Seat), nhận message do Lamp và Seat gửi.
Kiến trúc mới Door nối vào channel 2 (`ch2.dbc`). Thêm cả hai file, **chuột phải Door** trong bảng Nodes → *Move Door
to the CAN channel of* → `ch2.dbc` (hoặc double-click ô *Moves to*). Log ghi số message chuyển và gateway được dùng. Kết quả là **một file** `ch2_merged.dbc` = channel 2 + Door + các message của Door; `ch1.dbc` không đổi
(không ghi).

| Message ở channel 1 | Kết quả trên channel 2 |
|---|---|
| Door nhận (Lamp → Door) | chuyển sang; người gửi = **gateway** (node có trong cả hai file, ví dụ `Gw`); chỉ Door nhận, signal chỉ Seat nhận → `Vector__XXX` |
| Door gửi (Door → Lamp, Gw) | chuyển sang; người gửi Door, người nhận = gateway (chuyển tiếp về channel 1) |
| Không liên quan Door (Lamp → Seat) | **không chuyển** |
| Đã có trên channel 2, cùng tên + CAN id (gateway đã route sang) | không chép lại: Door thêm vào người nhận; message Door gửi mà channel 2 đang do gateway gửi → người gửi thành Door |
| NM của node khác (NM_Lamp) | **không chuyển** (NM theo từng bus); NM của Door thì chuyển, người nhận = các node NM của channel 2 |
| Cùng tên khác CAN id / độ dài, hoặc CAN id đã dùng trên channel 2 | **không chuyển** (chữ đỏ, Note ghi message trùng) |

Đi kèm message: `CM_`, `BA_` (thiếu `BA_DEF_` trên channel 2 thì chép định nghĩa; attribute ENUM đổi chỉ số theo danh
sách của channel 2), `VAL_`, `SIG_GROUP_`, `SIG_VALTYPE_`, `SG_MUL_VAL_`, `BA_REL_` của Door; comment và attribute của
node Door (`NmStationAddress`, `NmAsrNode` …). Door thêm vào cuối `BU_` của channel 2.

- **Gateway** (Options… → *Node moved to another channel*): trống = tự tìm, theo thứ tự: node có trong cả hai file
  (bỏ qua node dummy, ví dụ `DummyNode`); node cùng attribute `ECU` ở hai file; node cùng tên trước dấu `_` cuối
  (`Hub_L` trên channel cũ / `Hub_B` trên channel mới = một gateway đặt tên theo bus). Tìm được nhiều thì log báo,
  nhập tên (tên ở channel nào cũng được, tool tự ghép tên ở channel kia). Node gateway của channel mới đã gộp vào node
  mới (ví dụ `Hub_B` → `Zone`) thì message chuyển sang do node mới gửi / nhận.
- *keep the names of the other nodes*: Lamp, Seat giữ tên làm người gửi / nhận và được thêm vào `BU_` của channel 2.
- Bảng message: dòng xanh = chuyển sang (*Before* ghi người gửi → nhận ở file cũ); ☐ = không chuyển. Click ô để chuyển /
  không chuyển bằng tay (`*`). Message trùng (đỏ) không chuyển được: sửa CAN id trong DBC trước.
- Kết hợp với gộp node: chọn Door (channel 1) + Dash (channel 2) → Merge → `Zone`, *Moves to* `ch2.dbc`: message của
  Door chuyển sang, rồi luật gộp áp dụng trên channel 2 (Door → Dash thành nội bộ và bị bỏ, Zone giữ một NM). Trên
  channel 1 Door không bị đổi tên.

Kiểm chứng (file giả lập): bộ convert DBC của Vector (DaVinci 5.24) đọc file kết quả không lỗi ở cả ba cách (qua
gateway, giữ tên node, gộp node).

## Giới hạn

- Chỉ gộp node; không đổi layout, ID hay tên message / signal.
- Message của node mới nhận từ bus khác qua gateway (bản sao trên nhiều bus) được xử lý riêng từng file.
- Chuyển node chỉ ghi file của channel mới; file channel cũ không bỏ node / message (gateway route lại thì sửa bằng
  tool gateway).
- Danh sách `BU_` viết trên một dòng (như CANdb++ ghi).
