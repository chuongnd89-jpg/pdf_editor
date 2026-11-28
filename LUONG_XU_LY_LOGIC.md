# QUY TRÌNH LOGIC & LUỒNG XỬ LÝ ỨNG DỤNG PDF INK ERASER

Tài liệu này mô tả chi tiết toàn bộ kiến trúc hệ thống, các thuật toán thị giác máy tính (Computer Vision), cơ chế xử lý tương tác chuột và quy trình xuất file PDF của ứng dụng **PDF Ink Eraser**.

---

## 1. TỔNG QUAN KIẾN TRÚC HỆ THỐNG

Ứng dụng được thiết kế theo mô hình phân lớp rõ ràng, cho phép chạy song song 2 giao diện (Desktop Native GUI và Web Browser) dùng chung toàn bộ lõi xử lý thuật toán:

```
┌────────────────────────────────────────────────────────────────────────┐
│                          GIAO DIỆN NGƯỜI DÙNG                          │
│                                                                        │
│   [Desktop App: CustomTkinter]          [Web App: HTML5 Canvas + JS]   │
│   • Phóng to / Thu nhỏ Canvas           • Đồ họa Vector SVG đa tầng    │
│   • Kéo thả file PDF trực tiếp          • Đồng bộ API bất đồng bộ      │
│   • Phím tắt L, R, E, B, U, V, Ctrl+Z   • Xem trước vùng mực tức thì   │
└───────────────────┬──────────────────────────────────┬─────────────────┘
                    │                                  │
                    ▼                                  ▼
         [Desktop Event Controller]         [FastAPI REST API Endpoints]
                    │                                  │
┌───────────────────┴──────────────────────────────────┴─────────────────┐
│                           TẦNG ĐIỀU PHỐI (CORE)                        │
│                                                                        │
│   • SessionManager   : Quản lý session, file tạm, snapshot hoàn tác    │
│   • History Engine   : Stack Undo/Redo vi sai từng trang (patch diff)  │
│   • PDF Handler      : Nạp PDF, render độ nét cao, xuất PDF chuẩn gốc  │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │
┌───────────────────────────────────┴────────────────────────────────────┐
│                    LÕI XỬ LÝ ẢNH & THỊ GIÁC MÁY TÍNH                   │
│                                                                        │
│   1. Paper Background Estimation : Ước lượng độ sáng & màu nền giấy    │
│   2. Normalized Metrics          : Tính toán phổ màu kháng ánh sáng    │
│   3. Color Classification        : Bóc tách mực tím, bảo vệ đen/xanh   │
│   4. Speckle & Noise Filter      : Khử nhiễu cảm biến, lọc hạt mờ      │
│   5. Paper Fill Reconstruction   : Khôi phục nền giấy tự nhiên (Telea) │
│   6. Patch Region Eraser         : Cắt vá cục bộ cho công cụ chuột     │
└────────────────────────────────────────────────────────────────────────┘
```

---

## 2. QUY TRÌNH CHI TIẾT THEO LUỒNG DỮ LIỆU (END-TO-END PIPELINE)

### Bước 1: Nạp & Phân giải PDF (`core/pdf_handler.py`)
Khi người dùng mở một file PDF hoặc ảnh bài tập:
1. **Kiểm tra loại đầu vào:**
   - Nếu là file ảnh (`.png`, `.jpg`, `.jpeg`, `.webp`), đọc qua OpenCV và nội suy nếu vượt quá kích thước cạnh tối đa 2600px.
   - Nếu là file `.pdf`, nạp bằng thư viện `PyMuPDF (fitz)`.
2. **Ước tính DPI thích ứng (`_estimate_page_dpi`):**
   - Đọc luồng ảnh nhúng (embedded raster scan) bên trong trang PDF để xác định độ phân giải thực của ảnh chụp (thường dao động từ 150 đến 300 DPI).
   - Render trang PDF ra ảnh RGB với độ phóng đại `zoom = DPI / 72.0` để giữ lại từng nét chữ và sớ giấy sắc nét nhất, khống chế cạnh tối đa $\le 2600\text{px}$ để tối ưu bộ nhớ.
3. **Lưu trữ trang gốc và tạo Thumbnail:**
   - Lưu file `page_{idx}_orig.png` làm mốc gốc tham chiếu không đổi.
   - Sinh `page_{idx}_thumb.png` (cạnh tối đa 320px) phục vụ hiển thị thanh cuộn trang bên trái mà không làm chậm ứng dụng.

---

### Bước 2: Ước lượng độ sáng & màu sắc nền giấy (`estimate_paper_background`)
Phiếu bài tập chụp bằng điện thoại thường bị các vấn đề:
- Vùng góc bị tối do bóng người/điện thoại che khuất.
- Nền giấy ngả vàng do ánh đèn phòng học hoặc ngả xám do thiếu sáng.

**Giải thuật xử lý:**
1. Thu nhỏ ảnh xuống 25% để tăng tốc độ tính toán (chỉ mất ~3ms).
2. Áp dụng phép toán hình thái học đóng **Morphological Close** với phần tử hình elip bán kính lớn ($\approx 15-31\text{px}$). Phép toán này xóa bỏ hoàn toàn các nét chữ mảnh (cả nét in lẫn viết tay), chỉ giữ lại nền giấy phía sau.
3. Làm mượt nền bằng **Gaussian Blur** để tạo bản đồ ánh sáng phẳng liên tục.
4. Phóng to bản đồ nền về kích thước gốc bằng phép nội suy song tuyến (Bilinear Interpolation). Kết quả là một ma trận `bg_bgr` đại diện cho màu giấy tại từng tọa độ pixel.

---

### Bước 3: Thuật toán nhận diện & phân tách mực tím (`detect_ink_mask`)
Thay vì so sánh mã màu cố định (dễ bị sai khi ánh sáng thay đổi), thuật toán chuẩn hóa màu của từng pixel dựa trên nền giấy xung quanh nó:

$$rel\_r = \frac{R}{BG_R}, \quad rel\_g = \frac{G}{BG_G}, \quad rel\_b = \frac{B}{BG_B}$$

Từ hệ số phản xạ chuẩn hóa ($rel$), tính toán:
- $\text{chroma} = \max(rel) - \min(rel)$ (độ đậm màu tương đối so với giấy).
- $\text{sat} = \frac{\text{chroma}}{\max(rel)}$ (độ bão hòa màu).
- $\text{darkness} = 1.0 - \min(rel)$ (độ tối nét mực).
- Chuyển đổi $rel$ sang không gian màu HSV để lấy góc màu chuẩn $\text{Hue}$ ($0^\circ - 360^\circ$).

#### Cơ chế bảo vệ mực in chữ Đen & chữ Xanh:
- **Bảo vệ mực đen/xám:** Pixel có độ bão hòa màu cực thấp ($\text{sat} < 0.22$) hoặc tối đậm nhưng độ no màu nhỏ ($\text{darkness} > 0.68, \text{chroma} < 0.085$) được đánh dấu `black_protect`. Mực đen dù nằm đè lên chữ tím vẫn được ưu tiên giữ lại.
- **Bảo vệ mực in xanh dương:** Mực in xanh trên đề bài có tính chất $rel\_b > rel\_g > rel\_r$ (kênh đỏ bị hấp thụ nhiều nhất, kênh xanh dương phản xạ tốt nhất).
- **Nhận diện mực tím (Purple / Violet):**
  - Mực bút máy/bút bi tím của học sinh có đặc trưng quang phổ độc nhất: **Kênh Xanh lá (Green) bị hấp thụ mạnh hơn cả kênh Đỏ (Red) và kênh Xanh dương (Blue)**.
  - Điều kiện lọc:
    $$\Delta_{RG} = rel\_r - rel\_g > \text{threshold}$$
    $$\Delta_{BG} = rel\_b - rel\_g > \text{threshold}$$
    $$\text{Hue} \in [244^\circ, 338^\circ]$$
  - Cơ chế này giúp loại bỏ 100% mực xanh in của đề bài mà không bao giờ bị xóa nhầm.

#### Xử lý viền mờ & khử nhiễu (Speckle Filter & Hysteresis Growth):
1. **Lõi nét mực (Core Mask):** Phát hiện các pixel trung tâm nét chữ đậm và rõ ràng.
2. **Khử chấm nhiễu đơn lẻ (`_prune_isolated_speckles`):** Dùng `cv2.connectedComponentsWithStats` dạng vector hóa loại bỏ các chấm 1-2px do nhiễu hạt cảm biến máy ảnh.
3. **Phát triển viền (Hysteresis Growth):** Mở rộng từ lõi nét mực ra vùng biên chống răng cưa (Fringe pixels), gom trọn các pixel mờ ở rìa nét bút mà không lấn sang chữ in kế bên.

---

### Bước 4: Khôi phục nền giấy tự nhiên (`erase_mask_with_paper_fill`)
Để sau khi xóa không để lại vệt màu trắng tinh (như dán băng dính xóa):
1. **Bảo vệ các nét chữ lân cận (`protect_other_ink`):** Tạm thời thay thế các nét in chữ đen/xanh xung quanh bằng màu nền giấy ước lượng, ngăn không cho mực in bị lem/nhoè vào vùng đang vá.
2. **Inpainting Telea:** Dùng thuật toán Telea trên ảnh thu nhỏ để nội suy màu nền giấy từ các mép ngoài tràn vào vùng lõi bị xóa.
3. **Tái tạo hạt sớ giấy tự nhiên (Paper Grain Synthesis):**
   - Đo độ lệch chuẩn $(\sigma)$ của các hạt sớ giấy thật trên trang phiếu bài tập.
   - Bổ sung một lượng nhiễu Gauss cực nhỏ tương ứng vào vùng vừa xóa. Nhờ đó mắt thường khi in ra hoặc xem trên màn hình không thể phát hiện vết tẩy.
4. **Làm mềm biên (Feather Blending):** Áp dụng mặt nạ mờ 1px ở đường biên để vùng xóa tiệp vào nền giấy gốc một cách mượt mà.

---

### Bước 5: Cơ chế khoanh vùng bằng chuột (`erase_region_patch`)
Người dùng có 3 công cụ xóa thủ công và 2 công cụ khôi phục:
- **Khoanh xóa (`L` - Lasso):** Người dùng kéo chuột tự do quanh một phép tính hay bài làm nháp. Hệ thống tạo đa giác `fillPoly`.
- **Khung xóa (`R` - Rect):** Kéo thả chuột tạo hình chữ nhật nhanh.
- **Cọ xóa (`E` - Brush):** Tô cọ thủ công (cho phép chỉnh cỡ cọ từ 4px đến 80px).
- **Cọ khôi phục (`B`) & Khoanh khôi phục (`U`):** Lấy lại pixel từ ảnh gốc `orig_bgr` đắp đè lên vùng bị xóa nhầm.

**Tối ưu hóa hiệu năng thời gian thực:**
Khi người dùng thả chuột, hệ thống không xử lý toàn bộ bức ảnh $2000 \times 3000\text{px}$ mà chỉ cắt đúng vùng chữ nhật bao bọc (Bounding Box $+ 40\text{px}$ lề). Thời gian xử lý chỉ mất **15 - 30ms**, tạo cảm giác mượt mà tức thì.

---

### Bước 6: Cơ chế Hoàn tác (Undo / Redo & Batch Backup)
1. **Nguyên lý lưu vi sai cục bộ (Diff Patch):**
   - Mỗi thao tác xóa hay khôi phục chỉ ghi nhận một đối tượng `UndoStep`: tọa độ `bbox(x, y, w, h)`, mảng pixel `before_bgr` và `after_bgr`.
   - Giúp tiết kiệm 95% bộ nhớ RAM so với việc lưu lại toàn bộ bức ảnh cho mỗi bước hoàn tác.
   - Hỗ trợ tối đa 30 bước hoàn tác cho từng trang.
2. **Hoàn tác hàng loạt (Batch Undo):**
   - Trước khi chạy tính năng **"Tự động xóa tất cả các trang"**, hệ thống tạo một thư mục snapshot `batch_backup/`.
   - Nếu kết quả xóa tự động không ưng ý, người dùng chỉ cần nhấn **"Hoàn tác xóa tất cả trang"** để khôi phục toàn bộ tài liệu về đúng trạng thái trước khi bấm nút.

---

### Bước 7: Xuất file PDF hoàn chỉnh (`core/pdf_handler.py`)
1. **Tái tạo cấu trúc PDF:** Mở một tài liệu PDF mới qua `fitz.open()`.
2. **Khớp kích thước hình học:** Mỗi trang được gán đúng số đo chiều rộng và chiều cao nguyên bản của trang PDF gốc (đơn vị `points`, ví dụ chuẩn A4 là $595.3 \times 841.9\text{ pt}$).
3. **Mã hóa ảnh tối ưu:**
   - **Chất lượng Cao (Mặc định):** Nén JPEG mức 92%, dung lượng nhẹ chỉ bằng 1/5 file scan gốc nhưng chữ in và đường kẻ nét căng.
   - **Tối đa (Lossless):** Nén định dạng PNG không suy hao nét.
   - **Gọn nhẹ (Compact):** Nén JPEG mức 78% phục vụ gửi nhanh qua Zalo/Email.

---

## 3. SƠ ĐỒ TUẦN TỰ HOẠT ĐỘNG (SEQUENCE DIAGRAM)

```mermaid
sequenceDiagram
    autonumber
    actor User as Người dùng
    participant UI as Giao diện (Desktop/Web)
    participant Core as Session & State Manager
    participant CV as Thuật toán Computer Vision
    participant PDF as Bộ xử lý PyMuPDF

    User->>UI: Mở file PDF phiếu bài tập
    UI->>Core: Khởi tạo Session
    Core->>PDF: Render từng trang theo DPI thích ứng
    PDF-->>Core: Lưu orig.png & thumb.png
    Core-->>UI: Hiển thị danh sách trang & Canvas Trang 1

    opt Xem trước tự động
        UI->>CV: Quét mực tím (detect_ink_mask)
        CV-->>UI: Trả về mặt nạ hồng (Preview Mask)
    end

    alt Tự động xóa mực
        User->>UI: Bấm "Tự động xóa mực trang này"
        UI->>CV: detect_ink_mask + erase_mask_with_paper_fill
        CV-->>Core: Cập nhật work_bgr & lưu Patch vào Undo Stack
        Core-->>UI: Cập nhật Canvas & Đổi Thumbnail
    else Khoanh vùng bằng chuột
        User->>UI: Khoanh vùng bài làm (Lasso/Rect/Brush)
        UI->>CV: erase_region_patch (xử lý cục bộ)
        CV-->>Core: Cập nhật pixel & đẩy bước vào Undo Stack
        Core-->>UI: Cập nhật Canvas
    else Khôi phục phần xóa nhầm
        User->>UI: Dùng Cọ/Khoanh khôi phục (B/U) hoặc Ctrl+Z
        UI->>Core: Lấy lại pixel từ orig_bgr
        Core-->>UI: Khôi phục nét chữ gốc tức thì
    end

    User->>UI: Bấm "Lưu PDF"
    UI->>PDF: export_pages_to_pdf (gói toàn bộ trang)
    PDF-->>User: Tải về file PDF đề bài sạch sẽ
```

---

## 4. BẢNG PHÍM TẮT & THAM SỐ THIẾT KẾ

| Phím tắt | Công cụ / Chức năng | Mô tả hoạt động |
| :--- | :--- | :--- |
| **`L`** | Khoanh xóa (Lasso) | Khoanh tự do bằng chuột xung quanh câu trả lời để xóa |
| **`R`** | Khung xóa (Rect) | Kéo hình chữ nhật để xóa nhanh các đoạn chữ lớn |
| **`E`** | Cọ xóa (Brush) | Tô cọ thủ công tẩy các vết bẩn hoặc chữ số nhỏ |
| **`B`** | Cọ khôi phục (Restore Brush) | Tô lên vùng bị xóa nhầm để lấy lại chi tiết đề bài gốc |
| **`U`** | Khoanh khôi phục (Restore Lasso) | Khoanh vùng để lấy lại toàn bộ nét gốc bên trong |
| **`I`** | Chấm màu (Eyedropper) | Nhấp vào nét bút trên trang để bắt góc màu mực thực tế |
| **`H`** / **`Space`** | Kéo trang (Pan) | Giữ phím Space hoặc chuột phải để di chuyển bản vẽ |
| **`V`** | Bản gốc (Compare) | Nhấn giữ để xem tức thì ảnh gốc trước khi xóa |
| **`Ctrl + Z`** | Hoàn tác (Undo) | Quay lại bước trước đó (hỗ trợ tối đa 30 bước) |
| **`Ctrl + Y`** | Làm lại (Redo) | Khôi phục lại bước vừa hoàn tác |
| **`[` / `]`** | Cỡ cọ tẩy | Giảm / Tăng đường kính cọ vẽ nhanh |
| **`Ctrl + O`** | Mở file | Mở nhanh file PDF hoặc ảnh chụp |
| **`Ctrl + S`** | Lưu file PDF | Mở hộp thoại xuất và tải file PDF hoàn chỉnh |

---

## 5. TỔNG KẾT CÁC ĐIỂM NỔI BẬT VỀ MẶT THUẬT TOÁN

1. **Không bị ảnh hưởng bởi bóng chụp điện thoại:** Nhờ bước chuẩn hóa theo nền giấy cục bộ ($rel$), vùng sáng hay vùng tối đều có độ nhạy nhận diện tương đương nhau.
2. **Tách biệt tuyệt đối chữ tím và chữ xanh in:** Dựa trên đặc trưng hấp thụ quang phổ của kênh Green ($\Delta_{RG} > 0$ và $\Delta_{BG} > 0$), bảo vệ nguyên vẹn các đường kẻ khung bảng, tiêu đề màu xanh dương của sách bài tập.
3. **Bảo vệ mực in đen kể cả khi bị viết đè:** Nét chữ đen có độ bão hòa cực thấp sẽ được khóa mặt nạ bảo vệ, mực tím viết đè lên sẽ bị bóc tách mà không làm đứt gãy nét chữ in bên dưới.
4. **Vết xóa tự nhiên:** Ứng dụng kỹ thuật nội suy Telea kết hợp tái tạo độ lệch chuẩn hạt giấy thật ($\sigma$), loại bỏ hiện tượng "vết loang trắng bệt".
