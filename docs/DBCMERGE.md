# Hướng dẫn sử dụng: DBC Merge (gộp nhiều node thành một node)

Tool sửa file CAN DBC khi kiến trúc đổi: **nhiều node (ECU) gộp thành một node mới**. Tool ghi **file DBC mới**
(không sửa file gốc), trong đó:

- các node được gộp thành **một node** (tên mới) trong `BU_`, ở chỗ của node đầu tiên;
- người gửi / người nhận của message và signal đổi sang tên mới;
- message mà **người gửi và mọi người nhận đều nằm trong cùng node mới** thành message nội bộ:
  **không ghi** vào file mới (ví dụ `Node_A_TX` do A gửi cho B, gộp A + B thì `Node_A_TX` bị bỏ);
- mọi dòng không liên quan giữ **nguyên từng byte** (attribute definition, value table, comment, thứ tự, encoding,
  kiểu xuống dòng).

Mở: nút **DBC Merge…** của cửa sổ gateway, `run.bat dbcmerge [merge.json]`, hoặc command line (mục 4).

## 1. Cửa sổ (một trang)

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

**Write DBC files**: ghi `<tên>_merged.dbc` cạnh mỗi file gốc (Options…: thư mục khác, hậu tố tên) và
`<tên>_merged_changes.csv` (danh sách message bỏ / đổi). Sau khi ghi tool đọc lại file mới (cantools) để kiểm tra.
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
  "output_dir": "",
  "suffix": "_merged"
}
```

- `groups`: node mới → các node cũ (thứ tự = thứ tự ưu tiên cho NM).
- `keep`: message nội bộ / NM thừa vẫn ghi (không có người nhận); `remove`: message khác không ghi.
- `output_dir` trống = cạnh mỗi DBC; tên file mới không được trùng file gốc.

## 4. Command line

```
python -m ecucstudio gateway dbcmerge plan  merge.json
python -m ecucstudio gateway dbcmerge plan  a.dbc b.dbc --merge BodyCtrl=Door,Seat [--merge X=C,D] [--keep MSG] [--remove MSG]
python -m ecucstudio gateway dbcmerge write merge.json | a.dbc ... --merge ... [-o DIR] [--suffix _merged] [--save merge.json]
python -m ecucstudio gateway dbcmerge gui [merge.json]
```

`plan` in bảng message đổi / bỏ, trả về 1 nếu có lỗi; `write` ghi file DBC mới + danh sách `.csv`.

## Giới hạn

- Chỉ gộp node; không đổi layout, ID hay tên message / signal.
- Message của node mới nhận từ bus khác qua gateway (bản sao trên nhiều bus) được xử lý riêng từng file.
- Danh sách `BU_` viết trên một dòng (như CANdb++ ghi).
