# CÁCH THỨC HOẠT ĐỘNG PDF INK ERASER (HOW IT WORKS)

Tài liệu này giải thích chi tiết nguyên lý toán học, thuật toán thị giác máy tính và các thao tác vận hành thực tế của ứng dụng **PDF Ink Eraser** (Tên repository: `pdf_editor`).

---

## 1. NGUYÊN LÝ HOẠT ĐỘNG CỦA THUẬT TOÁN BÓC TÁCH MỰC TÍM

### 1.1. Thách thức đối với ảnh chụp đề bài tập
Khi học sinh hoặc phụ huynh chụp phiếu bài tập bằng điện thoại thông minh:
1. **Ánh sáng không đều:** Nửa trên trang sáng, nửa dưới bị sấp bóng do bóng người chụp hoặc góc chụp chéo.
2. **Nhiễu màu giấy:** Giấy bị ngả vàng dưới ánh đèn sợi đốt/đèn học, hoặc ngả xanh/xám trong bóng râm.
3. **Màu mực phức tạp:** Đề bài thường in mực đen (chữ in, bảng biểu) và mực xanh dương (tiêu đề, khung, ô ly), trong khi bài làm của học sinh viết bằng bút máy/bút bi mực tím. Nếu dùng ngưỡng màu RGB cố định, việc tẩy mực tím sẽ vô tình xóa luôn khung kẻ ô và tiêu đề xanh.

---

### 1.2. Giải pháp 1: Chuẩn hóa quang phổ theo nền giấy cục bộ (Local Paper Normalization)

Ứng dụng không so sánh trực tiếp giá trị màu tuyệt đối $(R, G, B)$ mà tính toán tỷ lệ tương đối so với màu giấy xung quanh vị trí đó:

```
[Ảnh chụp bài tập gốc] ───► Thu nhỏ 25% ───► Morphological Close (25px) ───► Gaussian Blur
                                                                                    │
                                                                                    ▼
                                                                        [Bản đồ nền giấy bg_bgr]
                                                                                    │
[Ảnh BGR gốc] ──────────────────────────────────────────────────────────────────────┴──► rel = img / bg
```

$$rel\_r = \frac{R_{\text{pixel}}}{BG\_R_{\text{local}}}, \quad rel\_g = \frac{G_{\text{pixel}}}{BG\_G_{\text{local}}}, \quad rel\_b = \frac{B_{\text{pixel}}}{BG\_B_{\text{local}}}$$

* Trên nền giấy trắng/vàng: $rel\_r \approx 1.0, rel\_g \approx 1.0, rel\_b \approx 1.0$.
* Khi có nét mực: Nét mực sẽ hấp thụ bớt ánh sáng, làm giá trị $rel$ giảm xuống.

---

### 1.3. Giải pháp 2: Tách biệt quang phổ Mực Tím vs Mực Xanh & Đen

Mỗi loại mực có đặc tính phản xạ ánh sáng khác nhau:

```
Hấp thụ / Phản xạ ánh sáng:

 MỰC IN ĐEN:    Hấp thụ đều R, G, B  ──► rel_r ≈ rel_g ≈ rel_b < 0.35 (Độ bão hòa màu cực thấp)
 MỰC IN XANH:   Hấp thụ R nhiều nhất ──► rel_b > rel_g > rel_r (Kênh Red giảm sâu nhất)
 MỰC TÍM VIẾT:  Hấp thụ G mạnh nhất ──► rel_r > rel_g VÀ rel_b > rel_g (Kênh Green giảm sâu nhất)
```

Thuật toán đặt 2 chỉ số sai lệch quang phổ:
$$\Delta_{RG} = rel\_r - rel\_g$$
$$\Delta_{BG} = rel\_b - rel\_g$$

* **Điều kiện bắt mực tím:** $\Delta_{RG} > 0.038 \land \Delta_{BG} > 0.045 \land \text{Hue} \in [244^\circ, 338^\circ]$.
* **Cơ chế bảo vệ mực in xanh:** Nét in xanh có $\Delta_{RG} \le 0$ (vì Red bị hấp thụ nhiều hơn Green) $\rightarrow$ **Không bao giờ bị nhận diện nhầm là mực tím**.
* **Cơ chế bảo vệ mực in đen:** Thiết lập ngưỡng `black_protect` cho các pixel có độ bão hòa màu $sat < 0.22$. Dù nét bút tím viết đè lên chữ in đen, chữ đen bên dưới vẫn được giữ lại nguyên vẹn.

---

### 1.4. Giải pháp 3: Khôi phục nền giấy tự nhiên (Paper Reconstruction)

Sau khi tách được mặt nạ nét chữ viết tay, ứng dụng tiến hành phục hồi vùng bị tẩy:

1. **Khử các nét in xung quanh khỏi nguồn nội suy:** Tạm thời thay thế các chữ in kế bên bằng màu nền giấy để chúng không bị lem (smear) vào vùng đang xóa.
2. **Telea Inpainting:** Dùng giải pháp nội suy nhanh trên ảnh thu nhỏ để lan truyền màu sắc và độ dốc bóng râm từ bên ngoài vào trong vùng xóa.
3. **Tổng hợp hạt sớ giấy (Paper Grain Synthesis):**
   * Giấy photocopy luôn có độ nhám hạt mịn nhất định $(\sigma_{\text{paper}} \approx 0.8 - 2.5)$.
   * Nếu chỉ tô màu mịn, vùng xóa sẽ trông như "bôi sáp" hoặc "dán băng dính trắng".
   * Ứng dụng đo đạc $\sigma$ của giấy thật và sinh nhiễu Gauss ngẫu nhiên tiệp vào vùng xóa.
4. **Feather Blending:** Làm mềm đường biên 1px để không để lại vết viền bậc thang.

---

## 2. QUY TRÌNH THAO TÁC CỦA NGƯỜI DÙNG (USER WORKFLOW)

```mermaid
flowchart TD
    A([Bắt đầu: Mở file PDF/Ảnh]) --> B[Hệ thống nạp & hiển thị trang 1]
    B --> C{Chọn chế độ xóa}
    
    C -->|Tự động| D[Xem trước vệt hồng phát hiện]
    D --> E[Nhấn 'Tự động xóa mực trang này' / 'Xóa tất cả các trang']
    E --> F[Kiểm tra kết quả]
    
    C -->|Thủ công| G[Chọn công cụ: Khoanh L / Khung R / Cọ E]
    G --> H[Dùng chuột khoanh hoặc tô lên vùng bài làm còn sót]
    H --> F
    
    F --> I{Có chi tiết bị xóa nhầm?}
    I -->|Có| J[Dùng Cọ khôi phục B / Khoanh khôi phục U / Ctrl+Z]
    J --> F
    I -->|Không| K[Chuyển trang tiếp theo hoặc Hoàn tất]
    
    K --> L[Nhấn 'Lưu PDF' - Chọn chất lượng nén]
    L --> M([Kết thúc: Tải file PDF đề bài sạch sẽ])
```

---

## 3. HƯỚNG DẪN CHI TIẾT CÁC CÔNG CỤ TRÊN GIAO DIỆN

### 3.1. Các công cụ xóa và khôi phục bằng chuột

| Công cụ | Phím tắt | Biểu tượng | Mục đích sử dụng |
| :--- | :---: | :---: | :--- |
| **Khoanh xóa** | `L` | 〰 | Dùng chuột vẽ một đường khép kín bao quanh một cụm chữ số, lời giải nháp, hình vẽ nguệch ngoạc để xóa sạch. |
| **Khung xóa** | `R` | ▭ | Kéo chuột tạo hình chữ nhật để xóa nhanh một đoạn văn bản hoặc một cột đáp án dài. |
| **Cọ xóa** | `E` | ✎ | Rê chuột tô xóa các chi tiết nhỏ, dấu chấm, dấu phẩy còn sót. Cho phép chỉnh cỡ cọ từ 4px đến 80px (hoặc dùng phím `[` và `]`). |
| **Cọ khôi phục** | `B` | ↺ | **Cực kỳ hữu ích:** Nếu thuật toán tự động xóa nhầm một dấu câu hoặc nét chữ của đề bài, chỉ cần dùng cọ này tô lên vị trí đó để lấy lại đúng ảnh gốc ban đầu. |
| **Khoanh khôi phục**| `U` | ⟲ | Khoanh một vùng để lấy lại toàn bộ ảnh gốc bên trong vùng đó. |
| **Chấm màu** | `I` | 💧 | Nhấp chuột vào một nét chữ viết tay trên trang để máy tự động đo góc màu (Hue) và chuyển sang chế độ quét màu tùy chọn. |
| **Kéo trang** | `H` / `Space` | ✋ | Giữ phím Space (hoặc chuột phải) rồi kéo chuột để di chuyển góc nhìn bản vẽ. |

---

### 3.2. Bảng điều khiển Tự động xóa (Cột bên phải)

1. **Loại mực cần xóa (Presets):**
   * *Mực tím (Mặc định):* Tối ưu cho mực bút máy/bút bi tím học sinh, bảo vệ hoàn toàn mực in đen và xanh.
   * *Mực tím + Tím xanh:* Dành cho các loại bút mực tím có sắc xanh lơ.
   * *Mực tím + Bút đỏ:* Xóa cả nét chữ tím của học sinh lẫn nét bút đỏ chấm bài của giáo viên.
   * *Mọi mực màu:* Dành cho các đề bài in đen trắng thuần túy, xóa toàn bộ các loại bút màu.
   * *Màu tùy chọn:* Dùng khi gặp loại mực đặc biệt (chấm chọn bằng công cụ `I`).
2. **Độ nhạy nhận diện (Sensitivity: 10% - 95%):**
   * Tăng lên (65% - 85%) khi chữ viết tay quá mờ, nét bút nhạt.
   * Giảm xuống (35% - 45%) khi đề bài in mực màu có sắc thái gần giống chữ viết.
3. **Mở rộng viền xóa (Halo: 0px - 5px):** Mở rộng vùng tẩy ra ngoài rìa nét bút vài pixel để đảm bảo không sót vệt mờ xung quanh.
4. **Kiểu lấp nền khi xóa:**
   * *Khớp màu giấy tự nhiên (Khuyên dùng):* Vùng xóa đồng màu với màu giấy xung quanh, có hạt sớ giấy tự nhiên.
   * *Nền trắng tinh (#FFFFFF):* Dành cho tài liệu muốn nền sạch trắng tuyệt đối trước khi đem in lại.
5. **Nút "Bản gốc" (`V`):** Nhấn giữ chuột vào nút này (hoặc giữ phím `V`) để chớp nhanh ảnh gốc, giúp so sánh trước/sau khi xóa xem có chi tiết nào bị mất hay không.

---

### 3.3. Xuất file PDF hoàn chỉnh
Khi nhấn **"Lưu PDF"** (`Ctrl+S`), hộp thoại xuất file cho phép chọn:
* **Cao — Rõ nét & nhẹ (JPEG 92% - Khuyên dùng):** Giữ độ nét từng con chữ nhưng dung lượng file giảm 60 - 80% so với file scan gốc, rất dễ đọc và in ấn.
* **Tối đa — Không nén (PNG):** Không làm suy hao chất lượng ảnh dù chỉ 1 pixel.
* **Gọn nhẹ (JPEG 78%):** Dung lượng siêu nhỏ để gửi qua Zalo, Messenger, Email.
