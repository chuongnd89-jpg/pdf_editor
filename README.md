# PDF Ink Eraser (pdf_editor)

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.9+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/OpenCV-Headless-5C3EE8?style=for-the-badge&logo=opencv&logoColor=white" alt="OpenCV">
  <img src="https://img.shields.io/badge/FastAPI-0.115+-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/CustomTkinter-Dark%20UI-1f6aa5?style=for-the-badge" alt="CustomTkinter">
  <img src="https://img.shields.io/badge/PyMuPDF-fitz-D32F2F?style=for-the-badge" alt="PyMuPDF">
  <img src="https://img.shields.io/badge/License-MIT-green?style=for-the-badge" alt="MIT License">
</p>

Ứng dụng chỉnh sửa và làm sạch file PDF chuyên dụng (có cả **Ứng dụng Desktop Windows** và **Giao diện Web**) giúp tự động nhận diện và xóa sạch chữ viết tay bài làm (mực tím, mực đỏ) trên các phiếu bài tập chụp bằng điện thoại, trong khi **bảo vệ nguyên vẹn 100% đề bài đánh máy (chữ in đen, tiêu đề và khung kẻ xanh dương)**.

---

## 🌟 TÍNH NĂNG NỔI BẬT

* 📸 **Import nhiều ảnh & Tự động tách riêng tài liệu khỏi nền bàn:**
  * Cho phép chọn hoặc kéo thả **nhiều file ảnh cùng lúc** (`.jpg`, `.png`, `.webp`, `.bmp`).
  * **Tự động nhận diện mép giấy** và dùng phép biến đổi phối cảnh 4 điểm (`Four-Point Perspective Transform`) để nắn thẳng và cắt sạch nền bàn, nền giường phía sau.
  * Hỗ trợ **căn chỉnh 4 góc thủ công (`C`)** bằng cách kéo 4 điểm tròn trực quan.
* 🎯 **Tự động nhận diện & xóa mực tím thông minh:**
  * Thuật toán phân tích quang phổ tương đối so với nền giấy cục bộ ($rel$), tự động cân bằng ánh sáng và triệt tiêu bóng râm do người chụp.
  * Phân biệt quang phổ mực tím ($\Delta_{RG} > 0 \land \Delta_{BG} > 0$), bảo vệ tuyệt đối chữ in đen và tiêu đề/khung kẻ xanh dương của đề bài.
  * Lấp vùng xóa bằng màu giấy tự nhiên kèm tái tạo vân sớ giấy thật (Paper Grain Inpainting), không để lại vệt bệt trắng loang lổ.
* 🖱️ **Khoanh vùng xóa thủ công bằng chuột tức thì:**
  * **Khoanh xóa (`L` - Lasso):** Khoanh tự do bằng chuột xung quanh câu trả lời hoặc hình vẽ nháp để xóa.
  * **Khung xóa (`R` - Rect):** Kéo hình chữ nhật để xóa nhanh vùng lớn.
  * **Cọ xóa (`E` - Brush):** Tô tẩy các vết bẩn nhỏ với kích thước cọ tùy chỉnh (4px - 80px).
* ↺ **Hoàn tác & Khôi phục nét gốc xóa nhầm:**
  * Phím tắt **Hoàn tác (`Ctrl+Z`)** và **Làm lại (`Ctrl+Y`)** đa tầng lên đến 30 bước cho mỗi trang.
  * **Cọ khôi phục (`B`)** & **Khoanh khôi phục (`U`):** Tô hoặc khoanh lên bất kỳ vị trí nào để lấy lại chính xác pixel từ ảnh gốc ban đầu.
  * Hỗ trợ **Hoàn tác xóa hàng loạt** sau khi áp dụng tự động cho toàn bộ tài liệu.
* 👁️ **Đối chiếu tức thì:** Nhấn giữ nút **Bản gốc (`V`)** để kiểm tra nhanh sự khác biệt trước và sau khi xóa.
* 💾 **Xuất file PDF giữ chuẩn kích thước:** Tái tạo lại cấu trúc trang PDF gốc với 3 mức tùy chọn chất lượng: Cao (JPEG 92%), Không nén (PNG), và Gọn nhẹ (JPEG 78%).

---

## 🖥️ GIAO DIỆN & CÔNG CỤ

### 1. Ứng dụng Desktop Windows (Khuyên dùng)
Giao diện Dark Mode xây dựng bằng `CustomTkinter`, hỗ trợ kéo thả file PDF trực tiếp, thao tác mượt mà, phản hồi thời gian thực:

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ [📂 Mở PDF] [〰 Khoanh] [▭ Khung] [✎ Cọ] [↺ Cọ khôi phục] [👁 Bản gốc] [💾 Lưu PDF]   │
├─────────────┬───────────────────────────────────────────────────────────┬──────────────┤
│ Trang 1 [x] │                                                           │ Tự động xóa: │
│ ┌─────────┐ │               ĐỀ BÀI TẬP CUỐI TUẦN                       │ • Mực tím    │
│ │         │ │  Bài 1: Tính giá trị biểu thức:                           │ • Độ nhạy 55%│
│ └─────────┘ │  a) 245 + 18 x 5 = ...................................   │ • Viền xóa 2 │
│ Trang 2     │                                                           │              │
│ ┌─────────┐ │  [Nét chữ tím viết tay đã được xóa sạch tự nhiên]         │ [✨ Xóa trang]│
│ │         │ │                                                           │ [📚 Xóa hết] │
│ └─────────┘ │                                                           │ [↺ Hoàn tác] │
└─────────────┴───────────────────────────────────────────────────────────┴──────────────┘
```

### 2. Giao diện Web nội bộ
Xây dựng trên nền HTML5 Canvas đa tầng + Vector SVG layer và FastAPI backend, có thể mở từ trình duyệt trên máy tính hoặc chia sẻ trong mạng LAN gia đình/văn phòng.

---

## 🚀 HƯỚNG DẪN CÀI ĐẶT & SỬ DỤNG

### 1. Cài đặt môi trường
Yêu cầu Python 3.9 trở lên. Cài đặt các thư viện phụ thuộc:
```bash
pip install -r requirements.txt
```

### 2. Khởi chạy Ứng dụng Desktop Windows (Cách nhanh nhất)
* **Nhấp đúp vào file `run.bat`** (hoặc chạy lệnh `python desktop_app.py`).
* Bạn có thể kéo thả trực tiếp file PDF hoặc ảnh chụp bài tập vào cửa sổ ứng dụng.
* Để tạo biểu tượng mở nhanh ngoài màn hình Desktop: Nhấp đúp vào file **`Tao_Shortcut_Desktop.bat`**.

### 3. Khởi chạy Giao diện Web (Tùy chọn)
* **Nhấp đúp vào file `run_web.bat`** (hoặc chạy lệnh `python run.py`).
* Mở trình duyệt web truy cập vào địa chỉ: `http://127.0.0.1:8765`.

---

## ⌨️ BẢNG PHÍM TẮT THAO TÁC NHANH

| Phím tắt | Thao tác | Mô tả |
| :---: | :--- | :--- |
| **`L`** | Khoanh xóa (Lasso) | Khoanh tự do bằng chuột quanh vùng bài làm để xóa |
| **`R`** | Khung xóa (Rect) | Kéo hình chữ nhật để xóa nhanh |
| **`E`** | Cọ xóa (Brush) | Tô cọ thủ công tẩy các vết bẩn nhỏ |
| **`B`** | Cọ khôi phục | Tô lên chi tiết bị xóa nhầm để lấy lại nét gốc |
| **`U`** | Khoanh khôi phục | Khoanh vùng để phục hồi lại nguyên bản |
| **`I`** | Chấm màu (Eyedropper) | Lấy mẫu màu nét bút trên trang |
| **`C`** | Tách giấy (Crop) | Căn chỉnh 4 góc mép giấy thủ công để tách nền bàn |
| **`Space`** / **Chuột phải** | Kéo trang (Pan) | Giữ phím Space hoặc chuột phải để di chuyển khung nhìn |
| **`Cuộn chuột`** | Thu phóng (Zoom) | Phóng to / Thu nhỏ tại vị trí con trỏ chuột |
| **`V`** | Xem bản gốc | Nhấn giữ để xem ảnh gốc trước khi sửa |
| **`Ctrl + Z`** | Hoàn tác (Undo) | Lùi lại bước vừa xóa |
| **`Ctrl + Y`** | Làm lại (Redo) | Tiến tới bước vừa hoàn tác |
| **`[` / `]`** | Cỡ cọ tẩy | Giảm / Tăng đường kính đầu cọ |
| **`Ctrl + O`** | Mở file | Mở nhanh file PDF hoặc ảnh mới |
| **`Ctrl + S`** | Lưu file PDF | Mở hộp thoại xuất và đóng gói file PDF hoàn chỉnh |

---

## 📁 CẤU TRÚC THƯ MỤC DỰ ÁN

```
pdf-ink-eraser/
├── core/                           # Lõi thuật toán và xử lý file
│   ├── ink_detector.py             # Nhận diện quang phổ mực, inpainting và lọc hạt giấy
│   ├── pdf_handler.py              # Render PDF độ nét cao và đóng gói PDF chuẩn gốc
│   └── session_manager.py          # Quản lý phiên làm việc, disk cache và snapshot
├── ui/                             # Giao diện Desktop Native
│   ├── desktop_window.py           # Cửa sổ ứng dụng CustomTkinter & Viewport Canvas
│   └── __init__.py
├── static/                         # Giao diện Web Client
│   ├── index.html                  # Giao diện Web 3 pane
│   ├── styles.css                  # Giao diện Dark theme hiện đại
│   └── app.js                      # Canvas đa tầng và xử lý tương tác chuột
├── tests/                          # Bộ kiểm thử tự động toàn diện
│   ├── test_ink_detector.py        # Kiểm thử thuật toán CV trên ảnh chụp mô phỏng
│   ├── test_api_e2e.py             # Kiểm thử End-to-End API FastAPI
│   └── test_desktop_ui.py          # Kiểm thử tích hợp giao diện Desktop GUI
├── desktop_app.py                  # Điểm khởi chạy Ứng dụng Desktop
├── app.py                          # Điểm khởi chạy Web Server FastAPI
├── run.py                          # Khởi chạy server có tìm port và tự mở trình duyệt
├── run.bat                         # Phím tắt khởi chạy ứng dụng Desktop
├── run_web.bat                     # Phím tắt khởi chạy giao diện Web
├── Tao_Shortcut_Desktop.bat        # Tạo shortcut trên màn hình chính
├── KIEN_TRUC_HE_THONG.md           # Tài liệu chi tiết kiến trúc hệ thống
├── CACH_THUC_HOAT_DONG.md          # Tài liệu chi tiết nguyên lý hoạt động & toán học
├── requirements.txt                # Danh sách thư viện Python
└── README.md                       # Tài liệu hướng dẫn sử dụng
```

---

## 📚 TÀI LIỆU KỸ THUẬT NÂNG CAO

* [Kiến trúc hệ thống chi tiết (KIEN_TRUC_HE_THONG.md)](file:///f:/CodingProject/pdf-ink-eraser/KIEN_TRUC_HE_THONG.md)
* [Nguyên lý thuật toán & Cách thức hoạt động (CACH_THUC_HOAT_DONG.md)](file:///f:/CodingProject/pdf-ink-eraser/CACH_THUC_HOAT_DONG.md)

---

## 📄 LICENSE

Dự án được phân phối dưới giấy phép [MIT License](LICENSE).
Mọi đóng góp (Pull Request, Báo lỗi Issue) đều được hoan nghênh!
