# KIẾN TRÚC HỆ THỐNG PDF INK ERASER (SYSTEM ARCHITECTURE)

Tài liệu này trình bày chi tiết về cấu trúc kiến trúc phần mềm, các tầng thành phần (layers), mô hình dữ liệu và cơ chế tương tác giữa các module trong ứng dụng **PDF Ink Eraser** (Tên repository: `pdf_editor`).

---

## 1. MÔ HÌNH KIẾN TRÚC TỔNG THỂ (HIGH-LEVEL ARCHITECTURE)

Ứng dụng được xây dựng theo kiến trúc **Layered & Modular Architecture** (Kiến trúc phân tầng và module hóa), tách biệt hoàn toàn giữa:
- **Tầng giao diện (Presentation Layer):** Hỗ trợ song song Desktop GUI (CustomTkinter) và Web Client (HTML5 Canvas + SVG).
- **Tầng giao tiếp & dịch vụ (Service Layer):** Desktop Controller & FastAPI RESTful Endpoints.
- **Tầng điều phối nghiệp vụ (Core / Domain Layer):** Quản lý phiên làm việc (Session), lịch sử hoàn tác (Undo/Redo Diff Engine), và đóng gói PDF (PyMuPDF Handler).
- **Tầng thị giác máy tính (CV Engine Layer):** Thuật toán xử lý ảnh, bóc tách quang phổ mực và tái tạo nền giấy.

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                           TẦNG GIAO DIỆN (PRESENTATION)                         │
│                                                                                 │
│   ┌─────────────────────────────────────┐ ┌─────────────────────────────────┐   │
│   │   Desktop Native UI (CustomTkinter) │ │   Web Client (HTML5/Canvas/SVG) │   │
│   │   • Viewport-Cropped Canvas Tk      │ │   • Multi-layer Canvas Work/Mask│   │
│   │   • TkinterDnD2 Drag & Drop         │ │   • Vector SVG Interactive Tool │   │
│   │   • Native File Dialogs (Save/Open) │ │   • Responsive CSS3 Flex Layout │   │
│   └──────────────────┬──────────────────┘ └────────────────┬────────────────┘   │
└──────────────────────┼─────────────────────────────────────┼────────────────────┘
                       │                                     │
                       ▼                                     ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│                      TẦNG DỊCH VỤ & ĐIỀU PHỐI (SERVICE LAYER)                   │
│                                                                                 │
│   ┌─────────────────────────────────────┐ ┌─────────────────────────────────┐   │
│   │ Desktop Event Loop & Queue          │ │ FastAPI Async Server & Router   │   │
│   │ • Background Worker Threads         │ │ • Pydantic Schema Validation    │   │
│   │ • Non-blocking UI Poll Queue        │ │ • Base64 / Binary Streaming     │   │
│   └──────────────────┬──────────────────┘ └────────────────┬────────────────┘   │
└──────────────────────┼─────────────────────────────────────┼────────────────────┘
                       │                                     │
                       └──────────────────┬──────────────────┘
                                          ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│                      TẦNG ĐIỀU PHỐI NGHIỆP VỤ (CORE DOMAIN)                     │
│                                                                                 │
│   ┌───────────────────┐ ┌───────────────────────┐ ┌─────────────────────────┐   │
│   │  SessionManager   │ │   History / Diff      │ │       PDF Handler       │   │
│   │  (session_mgr.py) │ │   (Undo/Redo Engine)  │ │     (pdf_handler.py)    │   │
│   │  • Multi-page dir │ │  • Bounded BBox Diff  │ │  • DPI Auto-Estimator   │   │
│   │  • Disk cache     │ │  • Memory Patch Store │ │  • Raster PyMuPDF Ext   │   │
│   │  • Batch snapshot │ │  • 30-level history   │ │  • Geometry PDF Builder │   │
│   └─────────────────┬─┘ └───────────┬───────────┘ └────────────┬────────────┘   │
└─────────────────────┼───────────────┼──────────────────────────┼────────────────┘
                      │               │                          │
                      └───────────────┼──────────────────────────┘
                                      ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│                    TẦNG THỊ GIÁC MÁY TÍNH (COMPUTER VISION)                     │
│                                                                                 │
│   ┌───────────────────────┐ ┌────────────────────────┐ ┌────────────────────┐   │
│   │  Paper BG Estimator   │ │ Color Separator / Mask │ │ Paper Fill Inpaint │   │
│   │  • Morph Close (25%)  │ │ • Normalized Rel Space │ │ • Telea Inpainting │   │
│   │  • Gaussian Illum     │ │ • Spectral ΔRG & ΔBG   │ │ • Grain Synthesis  │   │
│   │  • Shadow Invariance  │ │ • Black/Blue Protect   │ │ • Feather Blending │   │
│   └───────────────────────┘ └────────────────────────┘ └────────────────────┘   │
└─────────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. CHI TIẾT CÁC MODULE VÀ THÀNH PHẦN

### 2.1. Module Xử lý PDF (`core/pdf_handler.py`)
Chịu trách nhiệm toàn bộ các thao tác I/O với định dạng PDF:
* **`_estimate_page_dpi(doc, page)`:** Phân tích siêu dữ liệu raster image nhúng trong trang PDF để xác định độ phân giải thực tế (150 - 300 DPI). Giúp trang render đạt độ nét tối đa mà không bị thừa dung lượng.
* **`render_pdf_to_pages(input_path, pages_dir)`:**
  * Hỗ trợ nạp cả file PDF lẫn các định dạng ảnh đơn lẻ (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`).
  * Khống chế kích thước tối đa cạnh $\le 2600\text{px}$ để ngăn chặn tràn RAM.
  * Tự động xuất `page_{idx}_orig.png` (ảnh gốc tham chiếu) và `page_{idx}_thumb.png` (ảnh thu nhỏ xem nhanh).
* **`export_pages_to_pdf(page_entries, output_path, quality_mode)`:**
  * Giữ nguyên toạ độ hình học (Points) của từng trang PDF gốc.
  * Hỗ trợ 3 chế độ nén: `high` (JPEG 92%), `lossless` (PNG), `compact` (JPEG 78%).

### 2.2. Module Thị giác máy tính (`core/ink_detector.py`)
Trái tim thuật toán của hệ thống, xử lý thuần túy bằng NumPy và OpenCV:
* **`estimate_paper_background(img_bgr)`:** Khử bóng đổ và sai lệch ánh sáng bằng hình thái học trên ảnh thu nhỏ $25\%$.
* **`_compute_normalized_metrics(img_bgr, bg_bgr)`:** Chuyển đổi không gian màu RGB sang hệ số phản xạ tương đối so với giấy ($rel\_r, rel\_g, rel\_b$), độ bão hòa ($sat$), độ tối ($darkness$), độ no màu ($chroma$), và góc sắc thái HSV ($hue$).
* **`detect_ink_mask(...)`:**
  * Bóc tách mực tím bằng logic quang phổ: Green bị hấp thụ mạnh hơn cả Red và Blue ($\Delta_{RG} > 0 \land \Delta_{BG} > 0$).
  * Thiết lập hàng rào bảo vệ mực đen (`black_protect`) và mực in xanh dương (`blue_protect`).
  * Khử nhiễu đốm hạt (`_prune_isolated_speckles`) bằng thuật toán thành phần liên thông vector hóa $O(1)$.
  * Mở rộng viền mờ chống răng cưa (Hysteresis growth & Halo).
* **`erase_mask_with_paper_fill(...)`:**
  * Bảo vệ mực in xung quanh vùng xóa (`protect_other_ink`).
  * Tái tạo cấu trúc nền bằng thuật toán Telea trên ảnh thu nhỏ.
  * Tổng hợp hạt sớ giấy ngẫu nhiên theo độ lệch chuẩn $\sigma$ thực tế.
* **`erase_region_patch(...)`:** Cắt vá cục bộ cho các thao tác khoanh chuột, đảm bảo độ trễ $< 30\text{ms}$.
* **`sample_ink_color(...)`:** Hỗ trợ công cụ chấm màu (Eyedropper) để bắt chính xác góc màu mực tùy biến.

### 2.3. Module Quản lý phiên (`core/session_manager.py`)
* Quản lý vòng đời dữ liệu trên đĩa (`.runtime_sessions/<session_id>/`).
* Tự động dọn dẹp các session hết hạn sau thời gian TTL ($6\text{ giờ}$).
* Cung cấp cơ chế Snapshot `create_batch_backup()` và `restore_batch_backup()` bảo vệ dữ liệu khi chạy xử lý hàng loạt.

### 2.4. Giao diện Desktop (`ui/desktop_window.py` & `desktop_app.py`)
* Xây dựng trên nền **CustomTkinter** hiện đại với chủ đề Dark Mode cao cấp.
* Tích hợp **TkinterDnD2** cho phép kéo thả file PDF trực tiếp vào cửa sổ.
* **Viewport-Cropped Rendering:** Chỉ resize và hiển thị phần ảnh nằm trong tầm nhìn canvas, cho phép thu phóng $10\% - 600\%$ với độ mượt tuyệt đối.
* Cơ chế xử lý đa luồng (Worker Threads) kết hợp hàng đợi sự kiện (`queue.Queue`) giúp giao diện không bao giờ bị đơ (Not Responding) trong khi đang xử lý thuật toán.

### 2.5. Giao diện Web & REST API (`app.py` & `static/`)
* **FastAPI Backend:** Xử lý upload multipart, stream binary/base64 và đồng bộ trạng thái session.
* **Canvas Frontend đa tầng:**
  * Layer 1 (`workCanvas`): Vẽ ảnh đã chỉnh sửa.
  * Layer 2 (`maskCanvas`): Hiển thị lớp phủ màu hồng phát hiện mực tím.
  * Layer 3 (`uiSvg`): Lớp Vector SVG hiển thị đường nét khoanh chuột, cọ vẽ chống răng cưa ở mọi mức zoom.
* **Hàng đợi đồng bộ tuần tự (`enqueueSync`):** Ngăn chặn xung đột dữ liệu giữa client và server khi thao tác chuột nhanh.

---

## 3. MÔ HÌNH DỮ LIỆU & QUẢN LÝ BỘ NHỚ (DATA MODELS)

```mermaid
classDiagram
    class EditSession {
        +str session_id
        +str original_filename
        +Path root_dir
        +List~PageState~ pages
        +bool has_batch_backup
        +load_active_bgr(idx)
        +load_original_bgr(idx)
        +save_edited_bgr(idx, img)
        +create_batch_backup()
        +restore_batch_backup()
    }

    class PageState {
        +int index
        +float pdf_width_pt
        +float pdf_height_pt
        +float render_dpi
        +int pixel_width
        +int pixel_height
        +bool edited
        +bool batch_modified
    }

    class PageMemory {
        +ndarray orig_bgr
        +ndarray work_bgr
        +List~UndoStep~ undo_stack
        +List~UndoStep~ redo_stack
        +ndarray overlay_mask
        +DetectionStats last_stats
    }

    class UndoStep {
        +str label
        +Tuple~int,int,int,int~ bbox
        +ndarray before_bgr
        +ndarray after_bgr
    }

    EditSession "1" *-- "many" PageState
    PageMemory "1" *-- "many" UndoStep
```

### Chiến lược tối ưu bộ nhớ RAM:
1. **Lưu trữ vi sai (Bounded BBox Diffs):** Thay vì lưu cả bức ảnh $15\text{ MB}$ cho mỗi bước Undo, `UndoStep` chỉ lưu đúng vùng chữ nhật bị thay đổi (thường chỉ vài chục đến vài trăm KB).
2. **Cơ chế Cache LRU từng trang:** Khi chuyển trang, trang hiện tại được tự động đồng bộ xuống đĩa cứng và chỉ giữ lại các trang gần nhất trong RAM.
3. **Giải phóng tài nguyên tự động:** Khi người dùng đóng ứng dụng Desktop hoặc API kết thúc session, toàn bộ thư mục file tạm được xóa sạch sẽ.

---

## 4. AN TOÀN DỮ LIỆU & BẢO MẬT

* **Bảo vệ tài liệu gốc:** Trang PDF gốc và ảnh render ban đầu (`orig.png`) luôn ở chế độ chỉ đọc (Read-only reference). Mọi chỉnh sửa chỉ tác động lên bản sao (`edited.png`), đảm bảo không bao giờ làm hỏng dữ liệu gốc.
* **Xác thực dữ liệu đầu vào:** Kiểm tra phần mở rộng file, kích thước file và cấu trúc header PDF trước khi tiến hành giải mã để ngăn chặn mã độc nhúng trong file.
* **Cơ chế khôi phục sự cố:** Mọi thao tác tẩy xóa quy mô lớn (Batch Clean) đều bắt buộc đi qua bước tạo checkpoint snapshot.
