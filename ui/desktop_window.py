"""Windows Desktop GUI for PDF Ink Eraser using CustomTkinter + TkinterDnD2."""

from __future__ import annotations

import queue
import re
import tempfile
import threading
import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Dict, List, Optional, Tuple

import customtkinter as ctk
import cv2
import numpy as np
from PIL import Image, ImageTk

from core.doc_cropper import detect_document_corners, four_point_transform
from core.ink_detector import (
    INK_PRESETS,
    DetectionStats,
    detect_ink_mask,
    erase_mask_with_paper_fill,
    erase_region_patch,
    sample_ink_color,
)
from core.pdf_handler import export_pages_to_pdf, update_thumbnail_from_file
from core.session_manager import EditSession, SessionManager

try:
    import tkinterdnd2 as tkdnd

    HAS_DND = True
except Exception:
    tkdnd = None
    HAS_DND = False


MAX_UNDO_STEPS = 30
SUPPORTED_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp"}

EXPORT_QUALITY_LABELS = {
    "Cao — Rõ nét & nhẹ (JPEG 92% — khuyên dùng)": "high",
    "Tối đa — Không nén (PNG, dung lượng lớn)": "lossless",
    "Gọn nhẹ — Dễ gửi (JPEG 78%)": "compact",
}


@dataclass
class UndoStep:
    """Bounded pixel-patch diff for fast Undo/Redo on a single page."""

    label: str
    bbox: Tuple[int, int, int, int]  # (x, y, w, h)
    before_bgr: np.ndarray
    after_bgr: np.ndarray


@dataclass
class PageMemory:
    """In-memory active image buffers and Undo/Redo stacks for a visited page."""

    orig_bgr: np.ndarray
    work_bgr: np.ndarray
    undo_stack: List[UndoStep] = field(default_factory=list)
    redo_stack: List[UndoStep] = field(default_factory=list)
    overlay_mask: Optional[np.ndarray] = None
    last_stats: Optional[DetectionStats] = None
    edited_from_batch: bool = False


class _BaseWindow(ctk.CTk, *((tkdnd.TkinterDnD.DnDWrapper,) if HAS_DND else ())):
    """Base CTk window enabling native Windows drag-and-drop when available."""

    def __init__(self) -> None:
        super().__init__()
        self.dnd_enabled = False
        if HAS_DND:
            try:
                self.TkdndVersion = tkdnd.TkinterDnD._require(self)
                self.dnd_enabled = True
            except Exception:
                self.dnd_enabled = False


class ManualCropDialog(ctk.CTkToplevel):
    """Interactive modal dialog allowing user to drag 4 corners to crop document from desk background."""

    def __init__(
        self,
        parent: "PdfInkEraserWindow",
        raw_bgr: np.ndarray,
        initial_corners: Optional[List[List[float]]] = None,
    ) -> None:
        super().__init__(parent)
        self.title("Tách trang giấy khỏi nền (Chỉnh 4 góc)")
        self.geometry("860x640")
        self.minsize(720, 520)
        self.transient(parent)
        self.grab_set()

        self._raw_bgr = raw_bgr
        self._raw_h, self._raw_w = raw_bgr.shape[:2]
        self.confirmed_corners: Optional[List[List[float]]] = None

        if initial_corners is not None and len(initial_corners) == 4:
            self._corners = [list(pt) for pt in initial_corners]
        else:
            det = detect_document_corners(raw_bgr)
            if det is not None:
                self._corners = det.tolist()
            else:
                mx, my = self._raw_w * 0.05, self._raw_h * 0.05
                self._corners = [
                    [mx, my],
                    [self._raw_w - mx, my],
                    [self._raw_w - mx, self._raw_h - my],
                    [mx, self._raw_h - my],
                ]

        self._active_idx: int = -1
        self._draw_mode: bool = False
        self._drawn_pts: List[List[float]] = []
        self._scale: float = 1.0
        self._offset_x: float = 0.0
        self._offset_y: float = 0.0
        self._photo_ref: Optional[ImageTk.PhotoImage] = None

        self._build_ui()
        self.after(50, self._render_canvas)

    def _build_ui(self) -> None:
        top_bar = ctk.CTkFrame(self, fg_color="transparent")
        top_bar.pack(fill="x", padx=16, pady=(12, 6))

        ctk.CTkLabel(
            top_bar,
            text="Kéo thả 4 điểm tròn màu xanh ở 4 góc để khớp với mép trang giấy bài tập",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(side="left")

        btn_auto = ctk.CTkButton(
            top_bar,
            text="🔍 Tự động tìm mép",
            width=135,
            height=28,
            fg_color="#252e3f",
            hover_color="#323d52",
            command=self._on_auto_detect,
        )
        btn_auto.pack(side="right", padx=(8, 0))

        btn_reset = ctk.CTkButton(
            top_bar,
            text="↺ 4 góc mặc định",
            width=120,
            height=28,
            fg_color="#252e3f",
            hover_color="#323d52",
            command=self._on_reset,
        )
        btn_reset.pack(side="right", padx=(8, 0))

        btn_draw = ctk.CTkButton(
            top_bar,
            text="✏️ Vẽ lại 4 góc",
            width=115,
            height=28,
            fg_color="#047857",
            hover_color="#065f46",
            command=self._on_start_draw_quad,
        )
        btn_draw.pack(side="right")

        self._canvas = tk.Canvas(self, bg="#0f131a", highlightthickness=0, bd=0)
        self._canvas.pack(fill="both", expand=True, padx=16, pady=6)

        self._canvas.bind("<Configure>", lambda _e: self._render_canvas())
        self._canvas.bind("<ButtonPress-1>", self._on_mouse_down)
        self._canvas.bind("<B1-Motion>", self._on_mouse_drag)
        self._canvas.bind("<ButtonRelease-1>", self._on_mouse_up)

        bottom_bar = ctk.CTkFrame(self, fg_color="transparent")
        bottom_bar.pack(fill="x", padx=16, pady=(6, 14))

        ctk.CTkButton(
            bottom_bar,
            text="Hủy",
            width=100,
            fg_color="gray30",
            hover_color="gray40",
            command=self.destroy,
        ).pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            bottom_bar,
            text="✓ Tách giấy & Nắn thẳng",
            width=175,
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            font=ctk.CTkFont(weight="bold"),
            command=self._on_confirm,
        ).pack(side="right")

    def _on_start_draw_quad(self) -> None:
        self._draw_mode = True
        self._drawn_pts = []
        self._canvas.configure(cursor="crosshair")
        self._render_canvas()

    def _on_auto_detect(self) -> None:
        self._draw_mode = False
        det = detect_document_corners(self._raw_bgr)
        if det is not None:
            self._corners = det.tolist()
            self._render_canvas()
        else:
            messagebox.showinfo("Thông báo", "Không nhận diện được mép giấy rõ ràng. Bạn có thể kéo 4 góc bằng tay.")

    def _on_reset(self) -> None:
        mx, my = self._raw_w * 0.05, self._raw_h * 0.05
        self._corners = [
            [mx, my],
            [self._raw_w - mx, my],
            [self._raw_w - mx, self._raw_h - my],
            [mx, self._raw_h - my],
        ]
        self._render_canvas()

    def _on_confirm(self) -> None:
        self.confirmed_corners = [list(pt) for pt in self._corners]
        self.destroy()

    def _render_canvas(self) -> None:
        cw = max(50, self._canvas.winfo_width())
        ch = max(50, self._canvas.winfo_height())

        scale = min((cw - 30) / self._raw_w, (ch - 30) / self._raw_h, 1.0)
        self._scale = scale
        self._offset_x = (cw - self._raw_w * scale) / 2.0
        self._offset_y = (ch - self._raw_h * scale) / 2.0

        dw = max(1, int(round(self._raw_w * scale)))
        dh = max(1, int(round(self._raw_h * scale)))

        small_bgr = cv2.resize(self._raw_bgr, (dw, dh), interpolation=cv2.INTER_AREA)
        small_rgb = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2RGB)
        pil_im = Image.fromarray(small_rgb)
        self._photo_ref = ImageTk.PhotoImage(pil_im)

        self._canvas.delete("all")
        self._canvas.create_image(
            self._offset_x,
            self._offset_y,
            anchor="nw",
            image=self._photo_ref,
            tags=("bg_img",),
        )

        if self._draw_mode:
            pts_s = [
                (self._offset_x + pt[0] * self._scale, self._offset_y + pt[1] * self._scale)
                for pt in self._drawn_pts
            ]
            if len(pts_s) >= 2:
                flat = [c for p in pts_s for c in p]
                self._canvas.create_line(
                    *flat, fill="#10b981", width=2.5, dash=(6, 4), tags=("poly",)
                )
            for sx, sy in pts_s:
                self._canvas.create_oval(
                    sx - 8, sy - 8, sx + 8, sy + 8, fill="#10b981", outline="#ffffff", width=2, tags=("handle",)
                )
            return

        flat_poly = []
        for pt in self._corners:
            sx = self._offset_x + pt[0] * self._scale
            sy = self._offset_y + pt[1] * self._scale
            flat_poly.extend([sx, sy])

        self._canvas.create_polygon(
            *flat_poly,
            outline="#3b82f6",
            fill="#3b82f6",
            stipple="gray25",
            width=2,
            dash=(6, 4),
            tags=("poly",),
        )

        r = 10
        for i, pt in enumerate(self._corners):
            sx = self._offset_x + pt[0] * self._scale
            sy = self._offset_y + pt[1] * self._scale
            col = "#60a5fa" if i == self._active_idx else "#3b82f6"
            self._canvas.create_oval(
                sx - r,
                sy - r,
                sx + r,
                sy + r,
                fill=col,
                outline="#ffffff",
                width=2,
                tags=("handle", f"handle_{i}"),
            )

    def _on_mouse_down(self, event) -> None:
        if self._draw_mode:
            raw_x = max(0.0, min(float(self._raw_w), (event.x - self._offset_x) / self._scale))
            raw_y = max(0.0, min(float(self._raw_h), (event.y - self._offset_y) / self._scale))
            self._drawn_pts.append([raw_x, raw_y])
            if len(self._drawn_pts) >= 4:
                self._corners = self._drawn_pts[:4]
                self._draw_mode = False
                self._drawn_pts = []
                self._canvas.configure(cursor="arrow")
            self._render_canvas()
            return

        mx, my = event.x, event.y
        best_dist = 28.0
        best_idx = -1
        for i, pt in enumerate(self._corners):
            sx = self._offset_x + pt[0] * self._scale
            sy = self._offset_y + pt[1] * self._scale
            dist = np.hypot(mx - sx, my - sy)
            if dist < best_dist:
                best_dist = dist
                best_idx = i
        self._active_idx = best_idx
        if best_idx >= 0:
            self._render_canvas()

    def _on_mouse_drag(self, event) -> None:
        if self._active_idx >= 0:
            raw_x = max(0.0, min(float(self._raw_w), (event.x - self._offset_x) / self._scale))
            raw_y = max(0.0, min(float(self._raw_h), (event.y - self._offset_y) / self._scale))
            self._corners[self._active_idx] = [raw_x, raw_y]
            self._render_canvas()

    def _on_mouse_up(self, _event) -> None:
        self._active_idx = -1
        self._render_canvas()


class ExportDialog(ctk.CTkToplevel):
    """Modal dialog for choosing PDF export quality before native Save As."""

    def __init__(self, parent: "PdfInkEraserWindow", total_pages: int, edited_pages: int) -> None:
        super().__init__(parent)
        self.title("Lưu thành file PDF")
        self.geometry("430x250")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.selected_quality: Optional[str] = None

        frame = ctk.CTkFrame(self, fg_color="transparent")
        frame.pack(fill="both", expand=True, padx=20, pady=18)

        ctk.CTkLabel(
            frame,
            text="Chọn chất lượng trang trong file PDF xuất ra",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).pack(anchor="w", pady=(0, 8))

        ctk.CTkLabel(
            frame,
            text=f"Tổng cộng {total_pages} trang ({edited_pages} trang đã chỉnh sửa).",
            text_color="gray70",
            font=ctk.CTkFont(size=12),
        ).pack(anchor="w", pady=(0, 12))

        self._quality_var = ctk.StringVar(value=list(EXPORT_QUALITY_LABELS.keys())[0])
        ctk.CTkOptionMenu(
            frame,
            values=list(EXPORT_QUALITY_LABELS.keys()),
            variable=self._quality_var,
            width=390,
        ).pack(fill="x", pady=(0, 22))

        btn_row = ctk.CTkFrame(frame, fg_color="transparent")
        btn_row.pack(fill="x")
        ctk.CTkButton(
            btn_row,
            text="Hủy",
            fg_color="gray30",
            hover_color="gray40",
            width=100,
            command=self.destroy,
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            btn_row,
            text="💾 Chọn nơi lưu PDF...",
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            width=170,
            command=self._on_confirm,
        ).pack(side="right")

    def _on_confirm(self) -> None:
        self.selected_quality = EXPORT_QUALITY_LABELS.get(self._quality_var.get(), "high")
        self.destroy()


class PdfInkEraserWindow(_BaseWindow):
    """Main Desktop GUI for automatic & manual handwriting removal on PDFs."""

    def __init__(self, initial_path: Optional[str] = None) -> None:
        ctk.set_appearance_mode("Dark")
        ctk.set_default_color_theme("blue")
        super().__init__()

        self.title("PDF Ink Eraser — Xóa chữ viết tay trên phiếu bài tập PDF")
        self.geometry("1340x840")
        self.minsize(1040, 680)

        self._temp_dir = Path(tempfile.mkdtemp(prefix="pdf_ink_eraser_"))
        self._session_mgr = SessionManager(self._temp_dir)
        self._session: Optional[EditSession] = None
        self._page_cache: Dict[int, PageMemory] = {}
        self._current_page: int = 0

        # Canvas view & interaction state
        self._zoom: float = 1.0
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._photo_ref: Optional[ImageTk.PhotoImage] = None
        self._img_item_id: Optional[int] = None
        self._thumb_refs: Dict[int, ctk.CTkImage] = {}
        self._thumb_cards: Dict[int, ctk.CTkFrame] = {}
        self._thumb_img_lbls: Dict[int, ctk.CTkLabel] = {}
        self._thumb_badges: Dict[int, ctk.CTkLabel] = {}

        self._tool: str = "lasso"
        self._brush_radius: int = 18
        self._space_held: bool = False
        self._compare_held: bool = False
        self._is_drawing: bool = False
        self._is_panning: bool = False
        self._pan_anchor: Tuple[int, int] = (0, 0)
        self._drag_points: List[Tuple[float, float]] = []
        self._rect_start: Optional[Tuple[float, float]] = None
        self._cursor_img_pos: Optional[Tuple[float, float]] = None

        # Detection settings
        self._preset_label_to_id = {v: k for k, v in INK_PRESETS.items()}
        self._preset_id_to_label = dict(INK_PRESETS)
        self._custom_hue_deg: float = 290.0
        self._custom_hex: str = "#8B329C"
        self._detect_after_id: Optional[str] = None
        self._detect_generation: int = 0
        self._busy: bool = False

        self._ui_queue: queue.Queue = queue.Queue()

        self._build_ui()
        self._bind_events()

        if self.dnd_enabled:
            self.drop_target_register(tkdnd.DND_FILES)
            self.dnd_bind("<<Drop>>", self._on_drop_files)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(60, self._poll_ui_queue)

        if initial_path:
            self.after(150, lambda: self.open_file(initial_path))

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # ---- Top Toolbar ----
        topbar = ctk.CTkFrame(self, height=54, corner_radius=0, fg_color="#161b25")
        topbar.grid(row=0, column=0, columnspan=3, sticky="ew")
        topbar.grid_propagate(False)

        left_grp = ctk.CTkFrame(topbar, fg_color="transparent")
        left_grp.pack(side="left", padx=10, pady=8)

        ctk.CTkLabel(
            left_grp,
            text="✦ PDF Ink Eraser",
            font=ctk.CTkFont(size=15, weight="bold"),
        ).pack(side="left", padx=(2, 10))

        self._btn_open = ctk.CTkButton(
            left_grp,
            text="📂 Mở PDF",
            width=95,
            fg_color="#252e3f",
            hover_color="#323d52",
            command=self._choose_open_file,
        )
        self._btn_open.pack(side="left", padx=(0, 6))

        self._file_lbl = ctk.CTkLabel(
            left_grp,
            text="Chưa mở file",
            text_color="gray65",
            font=ctk.CTkFont(size=12),
        )
        self._file_lbl.pack(side="left", padx=4)

        # Tool Buttons
        tools_grp = ctk.CTkFrame(topbar, fg_color="#0f131a", corner_radius=8)
        tools_grp.pack(side="left", padx=10, pady=7)

        self._tool_btns: Dict[str, ctk.CTkButton] = {}
        tool_defs = [
            ("lasso", "〰 Khoanh xóa (L)"),
            ("smart_lasso", "🎯 Khoanh xóa nét (M)"),
            ("rect", "▭ Khung xóa (R)"),
            ("brush", "✎ Cọ xóa (E)"),
            ("restore_brush", "↺ Cọ khôi phục (B)"),
            ("restore_lasso", "⟲ Khoanh khôi phục (U)"),
            ("eyedropper", "💧 Chấm màu (I)"),
            ("pan", "✋ Kéo (H)"),
            ("crop", "📐 Tách giấy (C)"),
        ]
        for tid, label in tool_defs:
            btn = ctk.CTkButton(
                tools_grp,
                text=label,
                height=30,
                width=20,
                corner_radius=6,
                font=ctk.CTkFont(size=12),
                fg_color="transparent",
                hover_color="#283144",
                command=lambda t=tid: self._set_tool(t),
            )
            btn.pack(side="left", padx=2, pady=3)
            self._tool_btns[tid] = btn

        self._brush_box = ctk.CTkFrame(tools_grp, fg_color="transparent")
        ctk.CTkLabel(self._brush_box, text="Cỡ cọ:", font=ctk.CTkFont(size=12)).pack(
            side="left", padx=(6, 4)
        )
        self._brush_slider = ctk.CTkSlider(
            self._brush_box,
            from_=4,
            to=80,
            number_of_steps=76,
            width=82,
            command=self._on_brush_size_change,
        )
        self._brush_slider.set(18)
        self._brush_slider.pack(side="left")
        self._brush_val_lbl = ctk.CTkLabel(
            self._brush_box, text="18px", width=38, font=ctk.CTkFont(size=12)
        )
        self._brush_val_lbl.pack(side="left", padx=(3, 4))

        # Right Toolbar: Undo / Redo / Compare / Zoom / Save PDF
        right_grp = ctk.CTkFrame(topbar, fg_color="transparent")
        right_grp.pack(side="right", padx=10, pady=8)

        self._btn_save = ctk.CTkButton(
            right_grp,
            text="💾 Lưu PDF",
            width=102,
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            state="disabled",
            command=self._on_export_click,
        )
        self._btn_save.pack(side="right", padx=(6, 0))

        self._btn_zoom_in = ctk.CTkButton(
            right_grp,
            text="+",
            width=30,
            fg_color="#252e3f",
            state="disabled",
            command=lambda: self._zoom_step(1.22),
        )
        self._btn_zoom_in.pack(side="right", padx=2)

        self._btn_zoom_fit = ctk.CTkButton(
            right_grp,
            text="100%",
            width=54,
            fg_color="#252e3f",
            state="disabled",
            command=self._fit_to_canvas,
        )
        self._btn_zoom_fit.pack(side="right", padx=2)

        self._btn_zoom_out = ctk.CTkButton(
            right_grp,
            text="−",
            width=30,
            fg_color="#252e3f",
            state="disabled",
            command=lambda: self._zoom_step(0.82),
        )
        self._btn_zoom_out.pack(side="right", padx=(6, 2))

        self._btn_compare = ctk.CTkButton(
            right_grp,
            text="👁 Bản gốc",
            width=92,
            fg_color="#252e3f",
            hover_color="#323d52",
            state="disabled",
            command=self._toggle_compare_original,
        )
        self._btn_compare.pack(side="right", padx=4)

        self._btn_redo = ctk.CTkButton(
            right_grp,
            text="↪",
            width=34,
            fg_color="#252e3f",
            state="disabled",
            command=self._perform_redo,
        )
        self._btn_redo.pack(side="right", padx=2)

        self._btn_undo = ctk.CTkButton(
            right_grp,
            text="↩ Hoàn tác",
            width=105,
            fg_color="#252e3f",
            hover_color="#323d52",
            state="disabled",
            command=self._perform_undo,
        )
        self._btn_undo.pack(side="right", padx=2)

        # ---- Left Sidebar: Page Thumbnails ----
        left_panel = ctk.CTkFrame(self, width=196, corner_radius=0, fg_color="#161b25")
        left_panel.grid(row=1, column=0, sticky="nsew")
        left_panel.grid_propagate(False)
        left_panel.grid_rowconfigure(1, weight=1)
        left_panel.grid_columnconfigure(0, weight=1)

        left_hdr = ctk.CTkFrame(left_panel, fg_color="transparent")
        left_hdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))
        ctk.CTkLabel(
            left_hdr, text="Danh sách trang", font=ctk.CTkFont(size=13, weight="bold")
        ).pack(side="left")
        self._page_count_lbl = ctk.CTkLabel(
            left_hdr, text="0 trang", text_color="gray65", font=ctk.CTkFont(size=12)
        )
        self._page_count_lbl.pack(side="right")

        self._thumb_scroll = ctk.CTkScrollableFrame(left_panel, fg_color="#11151d")
        self._thumb_scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 6))

        nav_bar = ctk.CTkFrame(left_panel, fg_color="transparent")
        nav_bar.grid(row=2, column=0, sticky="ew", padx=8, pady=(0, 10))
        self._btn_prev = ctk.CTkButton(
            nav_bar, text="◀", width=36, fg_color="#252e3f", state="disabled", command=self._prev_page
        )
        self._btn_prev.pack(side="left")
        self._page_ind_lbl = ctk.CTkLabel(nav_bar, text="0 / 0", font=ctk.CTkFont(size=12))
        self._page_ind_lbl.pack(side="left", expand=True)
        self._btn_next = ctk.CTkButton(
            nav_bar, text="▶", width=36, fg_color="#252e3f", state="disabled", command=self._next_page
        )
        self._btn_next.pack(side="right")

        # ---- Center Canvas Viewport ----
        center_frame = ctk.CTkFrame(self, corner_radius=0, fg_color="#0f131a")
        center_frame.grid(row=1, column=1, sticky="nsew")
        center_frame.grid_rowconfigure(0, weight=1)
        center_frame.grid_columnconfigure(0, weight=1)

        self._canvas = tk.Canvas(
            center_frame,
            bg="#12161f",
            highlightthickness=0,
            bd=0,
        )
        self._canvas.grid(row=0, column=0, sticky="nsew")

        # Welcome overlay card when no PDF is open
        self._welcome_card = ctk.CTkFrame(
            center_frame,
            corner_radius=14,
            fg_color="#161b25",
            border_width=1,
            border_color="#2a3346",
        )
        self._welcome_card.place(relx=0.5, rely=0.5, anchor="center")

        ctk.CTkLabel(
            self._welcome_card,
            text="📄 Xóa chữ viết tay trên phiếu bài tập PDF",
            font=ctk.CTkFont(size=19, weight="bold"),
        ).pack(padx=34, pady=(28, 8))
        ctk.CTkLabel(
            self._welcome_card,
            text=(
                "Mở ảnh chụp hoặc file PDF phiếu bài tập đã làm bằng mực tím.\n"
                "Ứng dụng tự động phát hiện và xóa chữ viết tay, giữ nguyên đề đen & xanh đánh máy."
            ),
            text_color="gray75",
            font=ctk.CTkFont(size=13),
            justify="center",
        ).pack(padx=34, pady=(0, 18))

        ctk.CTkButton(
            self._welcome_card,
            text="📂 Chọn file PDF hoặc Ảnh chụp",
            height=40,
            width=240,
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            command=self._choose_open_file,
        ).pack(pady=(0, 8))
        ctk.CTkLabel(
            self._welcome_card,
            text="Hoặc kéo thả trực tiếp file PDF vào cửa sổ này",
            text_color="gray60",
            font=ctk.CTkFont(size=12),
        ).pack(pady=(0, 24))

        # Status bar at bottom of center viewport
        self._status_bar = ctk.CTkLabel(
            center_frame,
            text="Sẵn sàng • Nhấn Ctrl+O hoặc kéo thả file PDF để bắt đầu",
            anchor="w",
            height=26,
            fg_color="#141923",
            text_color="gray75",
            font=ctk.CTkFont(size=12),
            padx=12,
        )
        self._status_bar.grid(row=1, column=0, sticky="ew")

        # ---- Right Sidebar: Auto-Detect Controls ----
        right_panel = ctk.CTkFrame(self, width=308, corner_radius=0, fg_color="#161b25")
        right_panel.grid(row=1, column=2, sticky="nsew")
        right_panel.grid_propagate(False)
        right_panel.grid_rowconfigure(1, weight=1)
        right_panel.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            right_panel,
            text="Tự động xóa chữ viết tay",
            font=ctk.CTkFont(size=13, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))

        rscroll = ctk.CTkScrollableFrame(right_panel, fg_color="transparent")
        rscroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))

        ctk.CTkLabel(
            rscroll, text="Loại mực cần tự động xóa", font=ctk.CTkFont(size=13, weight="bold")
        ).pack(anchor="w", padx=6, pady=(2, 4))

        self._preset_var = ctk.StringVar(value=INK_PRESETS["purple"])
        self._preset_menu = ctk.CTkOptionMenu(
            rscroll,
            values=list(INK_PRESETS.values()),
            variable=self._preset_var,
            command=self._on_preset_changed,
        )
        self._preset_menu.pack(fill="x", padx=6, pady=(0, 10))

        # Custom hue controls (visible when custom preset is active)
        self._custom_hue_frame = ctk.CTkFrame(rscroll, fg_color="#1e2533", corner_radius=8)
        hue_row = ctk.CTkFrame(self._custom_hue_frame, fg_color="transparent")
        hue_row.pack(fill="x", padx=10, pady=(8, 4))
        self._swatch_box = ctk.CTkLabel(
            hue_row, text="", width=18, height=18, corner_radius=4, fg_color=self._custom_hex
        )
        self._swatch_box.pack(side="left", padx=(0, 8))
        self._hue_info_lbl = ctk.CTkLabel(
            hue_row, text=f"Hue {round(self._custom_hue_deg)}°", font=ctk.CTkFont(size=12)
        )
        self._hue_info_lbl.pack(side="left")
        ctk.CTkButton(
            hue_row,
            text="💧 Chấm lại",
            width=82,
            height=26,
            fg_color="#2a3346",
            command=lambda: self._set_tool("eyedropper"),
        ).pack(side="right")

        self._tol_lbl = ctk.CTkLabel(
            self._custom_hue_frame, text="Biên độ màu: ±24°", font=ctk.CTkFont(size=12)
        )
        self._tol_lbl.pack(anchor="w", padx=10)
        self._tol_slider = ctk.CTkSlider(
            self._custom_hue_frame,
            from_=8,
            to=55,
            number_of_steps=47,
            command=self._on_tol_changed,
        )
        self._tol_slider.set(24)
        self._tol_slider.pack(fill="x", padx=10, pady=(2, 8))

        # Sensitivity slider
        sens_hdr = ctk.CTkFrame(rscroll, fg_color="transparent")
        sens_hdr.pack(fill="x", padx=6, pady=(4, 2))
        ctk.CTkLabel(sens_hdr, text="Độ nhạy nhận diện", font=ctk.CTkFont(size=13, weight="bold")).pack(
            side="left"
        )
        self._sens_lbl = ctk.CTkLabel(
            sens_hdr, text="55%", text_color="#93c5fd", font=ctk.CTkFont(size=12, weight="bold")
        )
        self._sens_lbl.pack(side="right")

        self._sens_slider = ctk.CTkSlider(
            rscroll,
            from_=10,
            to=95,
            number_of_steps=85,
            command=self._on_sens_changed,
        )
        self._sens_slider.set(55)
        self._sens_slider.pack(fill="x", padx=6, pady=(0, 8))

        # Halo slider
        halo_hdr = ctk.CTkFrame(rscroll, fg_color="transparent")
        halo_hdr.pack(fill="x", padx=6, pady=(2, 2))
        ctk.CTkLabel(halo_hdr, text="Mở rộng viền xóa", font=ctk.CTkFont(size=13, weight="bold")).pack(
            side="left"
        )
        self._halo_lbl = ctk.CTkLabel(
            halo_hdr, text="2 px", text_color="#93c5fd", font=ctk.CTkFont(size=12, weight="bold")
        )
        self._halo_lbl.pack(side="right")

        self._halo_slider = ctk.CTkSlider(
            rscroll,
            from_=0,
            to=5,
            number_of_steps=5,
            command=self._on_halo_changed,
        )
        self._halo_slider.set(2)
        self._halo_slider.pack(fill="x", padx=6, pady=(0, 10))

        # Fill mode
        ctk.CTkLabel(
            rscroll, text="Kiểu lấp nền khi xóa", font=ctk.CTkFont(size=13, weight="bold")
        ).pack(anchor="w", padx=6, pady=(2, 4))
        self._fill_var = ctk.StringVar(value="paper")
        ctk.CTkRadioButton(
            rscroll,
            text="Khớp màu giấy tự nhiên (khuyên dùng)",
            variable=self._fill_var,
            value="paper",
            font=ctk.CTkFont(size=12),
        ).pack(anchor="w", padx=8, pady=2)
        ctk.CTkRadioButton(
            rscroll,
            text="Nền trắng tinh (#FFFFFF)",
            variable=self._fill_var,
            value="white",
            font=ctk.CTkFont(size=12),
        ).pack(anchor="w", padx=8, pady=(2, 10))

        # Preview Toggle & Detection Box
        self._preview_var = ctk.BooleanVar(value=True)
        self._chk_preview = ctk.CTkCheckBox(
            rscroll,
            text="Hiện vùng mực tím phát hiện (hồng)",
            variable=self._preview_var,
            font=ctk.CTkFont(size=12),
            command=self._on_toggle_preview,
        )
        self._chk_preview.pack(anchor="w", padx=6, pady=(4, 8))

        self._detect_box = ctk.CTkLabel(
            rscroll,
            text="Mở file PDF để bắt đầu quét chữ viết tay.",
            fg_color="#0f131a",
            corner_radius=8,
            justify="left",
            wraplength=260,
            padx=10,
            pady=10,
            font=ctk.CTkFont(size=12),
            text_color="gray80",
        )
        self._detect_box.pack(fill="x", padx=6, pady=(0, 8))

        self._btn_detect = ctk.CTkButton(
            rscroll,
            text="🔍 Quét lại trang này",
            fg_color="#252e3f",
            hover_color="#323d52",
            state="disabled",
            command=self._run_detect_now,
        )
        self._btn_detect.pack(fill="x", padx=6, pady=(0, 8))

        self._btn_auto_page = ctk.CTkButton(
            rscroll,
            text="✨ Tự động xóa mực trang này",
            height=36,
            fg_color="#7c3aed",
            hover_color="#6d28d9",
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=self._auto_clean_current_page,
        )
        self._btn_auto_page.pack(fill="x", padx=6, pady=(0, 6))

        self._btn_auto_crop = ctk.CTkButton(
            rscroll,
            text="📐 Tự động tách trang này khỏi nền",
            fg_color="#252e3f",
            hover_color="#323d52",
            state="disabled",
            command=self._auto_crop_current_page,
        )
        self._btn_auto_crop.pack(fill="x", padx=6, pady=(0, 8))

        self._btn_auto_all = ctk.CTkButton(
            rscroll,
            text="📚 Tự động xóa tất cả các trang",
            fg_color="#252e3f",
            hover_color="#323d52",
            state="disabled",
            command=self._auto_clean_all_pages,
        )
        self._btn_auto_all.pack(fill="x", padx=6, pady=(0, 6))

        self._batch_progress = ctk.CTkProgressBar(rscroll, height=8)
        self._batch_progress.set(0)

        self._btn_undo_batch = ctk.CTkButton(
            rscroll,
            text="↩ Hoàn tác xóa tất cả trang",
            fg_color="#92400e",
            hover_color="#b45309",
            command=self._undo_batch_clean,
        )

        self._btn_reset_page = ctk.CTkButton(
            rscroll,
            text="↺ Khôi phục trang này về bản gốc",
            fg_color="transparent",
            border_width=1,
            border_color="#2a3346",
            hover_color="#252e3f",
            state="disabled",
            command=self._reset_current_page,
        )
        self._btn_reset_page.pack(fill="x", padx=6, pady=(4, 12))

        help_card = ctk.CTkFrame(rscroll, fg_color="#141e30", corner_radius=8)
        help_card.pack(fill="x", padx=6, pady=(0, 8))
        ctk.CTkLabel(
            help_card,
            text="Mẹo sử dụng nhanh",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#93c5fd",
        ).pack(anchor="w", padx=10, pady=(8, 4))
        ctk.CTkLabel(
            help_card,
            text=(
                "• Khoanh xóa (L) / Khung (R): Khoanh chuột quanh bài làm còn sót để xóa.\n"
                "• Cọ khôi phục (B) / Khoanh khôi phục (U): Lấy lại nét gốc nếu tự động xóa nhầm.\n"
                "• Ctrl+Z: Hoàn tác từng bước.\n"
                "• Cuộn chuột: Phóng to / thu nhỏ tại con trỏ.\n"
                "• Giữ Space hoặc chuột phải: Kéo di chuyển trang."
            ),
            justify="left",
            wraplength=255,
            text_color="gray78",
            font=ctk.CTkFont(size=12),
        ).pack(anchor="w", padx=10, pady=(0, 10))

        self._set_tool("lasso")

    def _bind_events(self) -> None:
        self._canvas.bind("<Configure>", lambda _e: self._on_canvas_resize())
        self._canvas.bind("<MouseWheel>", self._on_mouse_wheel)
        self._canvas.bind("<ButtonPress-1>", self._on_left_down)
        self._canvas.bind("<B1-Motion>", self._on_left_drag)
        self._canvas.bind("<ButtonRelease-1>", self._on_left_up)
        self._canvas.bind("<Motion>", self._on_mouse_move)

        # Pan via Middle or Right mouse button
        self._canvas.bind("<ButtonPress-2>", self._on_pan_start)
        self._canvas.bind("<B2-Motion>", self._on_pan_drag)
        self._canvas.bind("<ButtonRelease-2>", self._on_pan_end)
        self._canvas.bind("<ButtonPress-3>", self._on_pan_start)
        self._canvas.bind("<B3-Motion>", self._on_pan_drag)
        self._canvas.bind("<ButtonRelease-3>", self._on_pan_end)

        self.bind("<Control-o>", lambda _e: self._choose_open_file())
        self.bind("<Control-s>", lambda _e: self._on_export_click())
        self.bind("<Control-z>", lambda _e: self._perform_undo())
        self.bind("<Control-y>", lambda _e: self._perform_redo())
        self.bind("<Control-Z>", lambda _e: self._perform_redo())

        self.bind("<KeyPress-space>", self._on_space_down)
        self.bind("<KeyRelease-space>", self._on_space_up)
        self.bind("<KeyPress-v>", self._on_v_down)
        self.bind("<KeyRelease-v>", self._on_v_up)
        self.bind("<KeyPress>", self._on_key_press)

    # ------------------------------------------------------------------
    # File Loading & Page Switching
    # ------------------------------------------------------------------

    def _choose_open_file(self) -> None:
        if self._busy:
            return
        paths = filedialog.askopenfilenames(
            title="Chọn 1 hoặc nhiều file PDF / ảnh bài tập",
            filetypes=[
                ("PDF và Ảnh", "*.pdf;*.png;*.jpg;*.jpeg;*.webp;*.bmp"),
                ("PDF files", "*.pdf"),
                ("Image files", "*.png;*.jpg;*.jpeg;*.webp;*.bmp"),
            ],
        )
        if paths:
            self.open_files(list(paths))

    def _on_drop_files(self, event) -> None:
        raw = event.data or ""
        matches = re.findall(r"\{([^}]+)\}|(\S+)", raw)
        valid_paths = []
        for m1, m2 in matches:
            cand = (m1 or m2).strip()
            if Path(cand).suffix.lower() in SUPPORTED_EXTS:
                valid_paths.append(cand)
        if valid_paths:
            self.open_files(valid_paths)
            return
        messagebox.showwarning("Định dạng không hỗ trợ", "Vui lòng kéo thả file PDF hoặc ảnh.")

    def open_file(self, file_path: str) -> None:
        self.open_files([file_path])

    def open_files(self, file_paths: List[str]) -> None:
        valid_p = [Path(p) for p in file_paths if Path(p).exists() and Path(p).suffix.lower() in SUPPORTED_EXTS]
        if not valid_p:
            messagebox.showerror("Lỗi mở file", "Không có file hợp lệ nào.")
            return

        title = f"'{valid_p[0].name}'" if len(valid_p) == 1 else f"{len(valid_p)} file ảnh"
        self._set_busy(True, f"Đang nạp {title} và tự động tách nền tài liệu...")

        def _worker() -> None:
            try:
                pairs = [(p.name, p.read_bytes()) for p in valid_p]
                sess = self._session_mgr.create_multi_file_session(pairs, auto_crop=True)
                self._ui_queue.put(("session_loaded", (sess, str(valid_p[0].parent))))
            except Exception as exc:
                self._ui_queue.put(("error", f"Không thể mở file: {exc}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_session_loaded(self, sess: EditSession, source_dir: str) -> None:
        self._session = sess
        self._source_dir = source_dir
        self._page_cache.clear()
        self._current_page = 0

        self._welcome_card.place_forget()
        self._file_lbl.configure(text=sess.original_filename)
        self._page_count_lbl.configure(text=f"{len(sess.pages)} trang")

        for btn in (
            self._btn_save,
            self._btn_zoom_in,
            self._btn_zoom_fit,
            self._btn_zoom_out,
            self._btn_compare,
            self._btn_detect,
            self._btn_auto_page,
            self._btn_auto_crop,
            self._btn_auto_all,
            self._btn_reset_page,
        ):
            btn.configure(state="normal")

        self._btn_undo_batch.pack_forget()
        self._rebuild_thumbnails()
        self._select_page(0)
        self._set_busy(False, f"Đã mở '{sess.original_filename}' ({len(sess.pages)} trang)")

    def _rebuild_thumbnails(self) -> None:
        for child in self._thumb_scroll.winfo_children():
            child.destroy()
        self._thumb_refs.clear()
        self._thumb_cards.clear()
        self._thumb_img_lbls.clear()
        self._thumb_badges.clear()

        if not self._session:
            return

        for ps in self._session.pages:
            idx = ps.index
            card = ctk.CTkFrame(
                self._thumb_scroll,
                fg_color="#1a2130",
                border_width=2,
                border_color="#1a2130",
                corner_radius=8,
                cursor="hand2",
            )
            card.pack(fill="x", padx=4, pady=4)

            thumb_img = self._load_ctk_thumb(idx)
            self._thumb_refs[idx] = thumb_img

            img_lbl = ctk.CTkLabel(card, text="", image=thumb_img)
            img_lbl.pack(padx=6, pady=(6, 2))

            meta = ctk.CTkFrame(card, fg_color="transparent")
            meta.pack(fill="x", padx=8, pady=(0, 6))
            num_lbl = ctk.CTkLabel(
                meta, text=f"Trang {idx + 1}", font=ctk.CTkFont(size=12), text_color="gray80"
            )
            num_lbl.pack(side="left")

            badge = ctk.CTkLabel(
                meta,
                text="Đã sửa" if ps.edited else "",
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color="#34d399",
            )
            badge.pack(side="right")

            for w in (card, img_lbl, meta, num_lbl, badge):
                w.bind("<Button-1>", lambda _e, i=idx: self._select_page(i))

            self._thumb_cards[idx] = card
            self._thumb_img_lbls[idx] = img_lbl
            self._thumb_badges[idx] = badge

    def _load_ctk_thumb(self, idx: int) -> ctk.CTkImage:
        assert self._session is not None
        path = self._session.thumb_path(idx)
        with Image.open(path) as pil_im:
            rgb = pil_im.convert("RGB")
        w, h = rgb.size
        scale = min(145 / max(1, w), 175 / max(1, h), 1.0)
        disp = (max(1, int(w * scale)), max(1, int(h * scale)))
        return ctk.CTkImage(light_image=rgb, dark_image=rgb, size=disp)

    def _refresh_thumbnail(self, idx: int) -> None:
        if not self._session or idx not in self._thumb_cards:
            return
        pm = self._page_cache.get(idx)
        if pm is not None:
            if len(pm.undo_stack) == 0 and not pm.edited_from_batch and np.array_equal(pm.work_bgr, pm.orig_bgr):
                self._session.reset_page(idx)
            else:
                self._session.save_edited_bgr(idx, pm.work_bgr, from_batch=pm.edited_from_batch)
        new_thumb = self._load_ctk_thumb(idx)
        self._thumb_refs[idx] = new_thumb
        if idx in self._thumb_img_lbls:
            self._thumb_img_lbls[idx].configure(image=new_thumb)
        if idx in self._thumb_badges:
            edited = self._session.pages[idx].edited
            self._thumb_badges[idx].configure(text="Đã sửa" if edited else "")

    def _get_page_memory(self, idx: int) -> PageMemory:
        assert self._session is not None
        if idx not in self._page_cache:
            orig = self._session.load_original_bgr(idx)
            work = self._session.load_active_bgr(idx)
            self._page_cache[idx] = PageMemory(orig_bgr=orig, work_bgr=work)
        return self._page_cache[idx]

    def _select_page(self, idx: int) -> None:
        if not self._session or idx < 0 or idx >= len(self._session.pages):
            return

        # Persist current page edits if cached before switching
        if self._current_page in self._page_cache:
            cur_pm = self._page_cache[self._current_page]
            if cur_pm.undo_stack:
                self._session.save_edited_bgr(
                    self._current_page, cur_pm.work_bgr, from_batch=cur_pm.edited_from_batch
                )

        self._current_page = idx
        pm = self._get_page_memory(idx)

        for cid, card in self._thumb_cards.items():
            card.configure(border_color="#3b82f6" if cid == idx else "#1a2130")

        total = len(self._session.pages)
        self._page_ind_lbl.configure(text=f"{idx + 1} / {total}")
        self._btn_prev.configure(state="normal" if idx > 0 else "disabled")
        self._btn_next.configure(state="normal" if idx < total - 1 else "disabled")

        self._update_history_buttons()
        self._fit_to_canvas()

        if self._preview_var.get():
            self._schedule_detect(20)
        else:
            pm.overlay_mask = None
            self._detect_box.configure(text="Đang tắt xem trước vùng phát hiện.")
            self._redraw_image()

    def _prev_page(self) -> None:
        if self._current_page > 0:
            self._select_page(self._current_page - 1)

    def _next_page(self) -> None:
        if self._session and self._current_page < len(self._session.pages) - 1:
            self._select_page(self._current_page + 1)

    # ------------------------------------------------------------------
    # Viewport Rendering (Viewport-cropped fast Pillow/OpenCV pipeline)
    # ------------------------------------------------------------------

    def _on_canvas_resize(self) -> None:
        if self._session:
            self._redraw_image()

    def _fit_to_canvas(self) -> None:
        if not self._session:
            return
        pm = self._get_page_memory(self._current_page)
        h, w = pm.work_bgr.shape[:2]
        cw = max(100, self._canvas.winfo_width())
        ch = max(100, self._canvas.winfo_height())
        pad = 24
        scale = min((cw - pad * 2) / w, (ch - pad * 2) / h, 1.4)
        self._zoom = max(0.1, scale)
        self._pan_x = (cw - w * self._zoom) / 2.0
        self._pan_y = (ch - h * self._zoom) / 2.0
        self._redraw_image()

    def _zoom_step(self, factor: float, anchor_xy: Optional[Tuple[float, float]] = None) -> None:
        if not self._session:
            return
        cw = max(100, self._canvas.winfo_width())
        ch = max(100, self._canvas.winfo_height())
        ax, ay = anchor_xy if anchor_xy else (cw / 2.0, ch / 2.0)

        new_zoom = max(0.12, min(6.0, self._zoom * factor))
        ix = (ax - self._pan_x) / self._zoom
        iy = (ay - self._pan_y) / self._zoom
        self._zoom = new_zoom
        self._pan_x = ax - ix * self._zoom
        self._pan_y = ay - iy * self._zoom
        self._redraw_image()

    def _redraw_image(self) -> None:
        if not self._session:
            return
        pm = self._get_page_memory(self._current_page)
        src_bgr = pm.orig_bgr if self._compare_held else pm.work_bgr
        img_h, img_w = src_bgr.shape[:2]

        cw = max(1, self._canvas.winfo_width())
        ch = max(1, self._canvas.winfo_height())

        # Compute visible crop in image coordinates so even 600% zoom renders fast
        ix0 = max(0, int(np.floor((0 - self._pan_x) / self._zoom)) - 1)
        iy0 = max(0, int(np.floor((0 - self._pan_y) / self._zoom)) - 1)
        ix1 = min(img_w, int(np.ceil((cw - self._pan_x) / self._zoom)) + 1)
        iy1 = min(img_h, int(np.ceil((ch - self._pan_y) / self._zoom)) + 1)

        self._btn_zoom_fit.configure(text=f"{round(self._zoom * 100)}%")

        if ix1 <= ix0 or iy1 <= iy0:
            self._canvas.delete("page_img")
            return

        crop_bgr = src_bgr[iy0:iy1, ix0:ix1]
        disp_w = max(1, int(round((ix1 - ix0) * self._zoom)))
        disp_h = max(1, int(round((iy1 - iy0) * self._zoom)))
        interp = cv2.INTER_AREA if self._zoom < 1.0 else cv2.INTER_LINEAR
        resized = cv2.resize(crop_bgr, (disp_w, disp_h), interpolation=interp)

        if (
            not self._compare_held
            and self._preview_var.get()
            and pm.overlay_mask is not None
        ):
            mask_crop = pm.overlay_mask[iy0:iy1, ix0:ix1]
            if np.any(mask_crop):
                mask_res = cv2.resize(mask_crop, (disp_w, disp_h), interpolation=cv2.INTER_NEAREST) > 0
                pink = np.array([158, 56, 244], dtype=np.float32)
                resized = resized.copy()
                resized[mask_res] = np.clip(
                    resized[mask_res].astype(np.float32) * 0.38 + pink * 0.62, 0, 255
                ).astype(np.uint8)

        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
        pil_im = Image.fromarray(rgb)
        self._photo_ref = ImageTk.PhotoImage(pil_im)

        sx = self._pan_x + ix0 * self._zoom
        sy = self._pan_y + iy0 * self._zoom
        self._canvas.delete("page_img")
        self._img_item_id = self._canvas.create_image(
            sx, sy, anchor="nw", image=self._photo_ref, tags=("page_img",)
        )
        self._canvas.tag_lower("page_img")

    def _canvas_to_img(self, sx: float, sy: float) -> Tuple[float, float]:
        pm = self._get_page_memory(self._current_page)
        h, w = pm.work_bgr.shape[:2]
        ix = max(0.0, min(float(w), (sx - self._pan_x) / self._zoom))
        iy = max(0.0, min(float(h), (sy - self._pan_y) / self._zoom))
        return ix, iy

    def _img_to_canvas(self, ix: float, iy: float) -> Tuple[float, float]:
        return self._pan_x + ix * self._zoom, self._pan_y + iy * self._zoom

    # ------------------------------------------------------------------
    # Detection & Auto-Clean
    # ------------------------------------------------------------------

    def _current_preset_id(self) -> str:
        return self._preset_label_to_id.get(self._preset_var.get(), "purple")

    def _on_preset_changed(self, _val: str) -> None:
        pid = self._current_preset_id()
        if pid == "custom":
            self._custom_hue_frame.pack(fill="x", padx=6, pady=(0, 10), after=self._preset_menu)
        else:
            self._custom_hue_frame.pack_forget()
        self._schedule_detect(30)

    def _on_tol_changed(self, val: float) -> None:
        self._tol_lbl.configure(text=f"Biên độ màu: ±{round(val)}°")
        self._schedule_detect(200)

    def _on_sens_changed(self, val: float) -> None:
        self._sens_lbl.configure(text=f"{round(val)}%")
        self._schedule_detect(220)

    def _on_halo_changed(self, val: float) -> None:
        self._halo_lbl.configure(text=f"{round(val)} px")
        self._schedule_detect(220)

    def _on_toggle_preview(self) -> None:
        if not self._session:
            return
        if self._preview_var.get():
            self._schedule_detect(20)
        else:
            pm = self._get_page_memory(self._current_page)
            pm.overlay_mask = None
            self._redraw_image()

    def _schedule_detect(self, delay_ms: int = 220) -> None:
        if not self._session:
            return
        if self._detect_after_id is not None:
            self.after_cancel(self._detect_after_id)
        self._detect_after_id = self.after(delay_ms, self._run_detect_now)

    def _run_detect_now(self) -> None:
        if not self._session:
            return
        self._detect_after_id = None
        self._detect_generation += 1
        gen = self._detect_generation
        target_page = self._current_page
        pm = self._get_page_memory(target_page)
        img_copy = pm.work_bgr.copy()

        preset = self._current_preset_id()
        sens = float(self._sens_slider.get()) / 100.0
        halo = int(round(self._halo_slider.get()))
        hue_deg = self._custom_hue_deg if preset == "custom" else None
        tol_deg = float(self._tol_slider.get())

        self._detect_box.configure(text="Đang quét phát hiện chữ viết tay...")

        def _worker() -> None:
            mask_u8, stats = detect_ink_mask(
                img_copy,
                preset=preset,
                sensitivity=sens,
                halo_px=halo,
                custom_hue_deg=hue_deg,
                hue_tolerance_deg=tol_deg,
            )
            self._ui_queue.put(("detect_done", (gen, target_page, mask_u8, stats)))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_detect_done(
        self, gen: int, page_idx: int, mask_u8: np.ndarray, stats: DetectionStats
    ) -> None:
        if gen != self._detect_generation or page_idx != self._current_page:
            return
        pm = self._get_page_memory(page_idx)
        pm.overlay_mask = mask_u8
        pm.last_stats = stats
        if stats.ink_pixels == 0:
            self._detect_box.configure(
                text="Trang sạch: Không phát hiện mực viết tay nào.",
                text_color="#34d399",
            )
        else:
            self._detect_box.configure(
                text=(
                    f"Phát hiện {stats.region_count} vùng viết tay "
                    f"(~{stats.coverage_percent}% diện tích trang)."
                ),
                text_color="#f9a8d4",
            )
        self._redraw_image()

    def _auto_crop_current_page(self) -> None:
        if not self._session or self._busy:
            return
        idx = self._current_page
        self._set_busy(True, f"Đang nhận diện mép giấy và tách nền trang {idx + 1}...")

        def _worker() -> None:
            try:
                ps = self._session.apply_document_crop(idx, corners=None)
                self._ui_queue.put(("crop_done", idx))
            except Exception as exc:
                self._ui_queue.put(("error", f"Lỗi tách giấy: {exc}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _open_manual_crop_dialog(self) -> None:
        if not self._session or self._busy:
            return
        idx = self._current_page
        raw_bgr = self._session.load_raw_bgr(idx)
        corners = self._session.get_detected_crop_corners(idx)

        dlg = ManualCropDialog(self, raw_bgr=raw_bgr, initial_corners=corners)
        self.wait_window(dlg)
        if dlg.confirmed_corners is not None:
            self._set_busy(True, f"Đang căn chỉnh 4 góc và tách giấy trang {idx + 1}...")

            def _worker() -> None:
                try:
                    self._session.apply_document_crop(idx, corners=dlg.confirmed_corners)
                    self._ui_queue.put(("crop_done", idx))
                except Exception as exc:
                    self._ui_queue.put(("error", f"Lỗi tách giấy: {exc}"))

            threading.Thread(target=_worker, daemon=True).start()

    def _on_crop_done(self, idx: int) -> None:
        self._set_busy(False)
        if idx in self._page_cache:
            del self._page_cache[idx]
        self._refresh_thumbnail(idx)
        self._select_page(idx)
        self._update_status(f"Đã tách giấy và nắn thẳng tài liệu trang {idx + 1}")
        messagebox.showinfo("Thành công", f"Đã tách giấy và nắn thẳng tài liệu trang {idx + 1}!")

    def _auto_clean_current_page(self) -> None:
        if not self._session or self._busy:
            return
        idx = self._current_page
        pm = self._get_page_memory(idx)
        img_copy = pm.work_bgr.copy()
        preset = self._current_preset_id()
        sens = float(self._sens_slider.get()) / 100.0
        halo = int(round(self._halo_slider.get()))
        fill_mode = self._fill_var.get()
        hue_deg = self._custom_hue_deg if preset == "custom" else None
        tol_deg = float(self._tol_slider.get())

        self._set_busy(True, f"Đang tự động xóa mực viết tay ở trang {idx + 1}...")

        def _worker() -> None:
            try:
                mask_u8, stats = detect_ink_mask(
                    img_copy,
                    preset=preset,
                    sensitivity=sens,
                    halo_px=halo,
                    custom_hue_deg=hue_deg,
                    hue_tolerance_deg=tol_deg,
                )
                if stats.ink_pixels == 0:
                    self._ui_queue.put(("auto_clean_empty", idx))
                    return
                cleaned = erase_mask_with_paper_fill(
                    img_copy, mask_u8, fill_mode=fill_mode, protect_other_ink=True
                )
                bx, by, bw, bh = cv2.boundingRect(mask_u8)
                h, w = cleaned.shape[:2]
                px0, py0 = max(0, bx - 2), max(0, by - 2)
                px1, py1 = min(w, bx + bw + 2), min(h, by + bh + 2)
                bbox = (px0, py0, px1 - px0, py1 - py0)
                self._ui_queue.put(("auto_clean_done", (idx, bbox, cleaned, stats)))
            except Exception as exc:
                self._ui_queue.put(("error", f"Lỗi tự động xóa: {exc}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_auto_clean_done(
        self,
        idx: int,
        bbox: Tuple[int, int, int, int],
        cleaned_full: np.ndarray,
        stats: DetectionStats,
    ) -> None:
        self._set_busy(False)
        pm = self._get_page_memory(idx)
        px, py, pw, ph = bbox
        before = pm.work_bgr[py : py + ph, px : px + pw].copy()
        after = cleaned_full[py : py + ph, px : px + pw].copy()
        pm.work_bgr = cleaned_full
        pm.overlay_mask = None

        self._push_undo(idx, UndoStep("Tự động xóa mực viết tay", bbox, before, after))
        self._refresh_thumbnail(idx)
        self._redraw_image()
        self._detect_box.configure(
            text=f"Đã xóa xong {stats.region_count} vùng! (Ctrl+Z để hoàn tác nếu cần)",
            text_color="#34d399",
        )
        self._update_status(f"Đã xóa {stats.region_count} vùng mực viết tay ở trang {idx + 1}")

    def _auto_clean_all_pages(self) -> None:
        if not self._session or self._busy:
            return
        sess = self._session
        # Flush active page edits into session first
        for cid, pm in self._page_cache.items():
            if pm.undo_stack:
                sess.save_edited_bgr(cid, pm.work_bgr, from_batch=pm.edited_from_batch)

        preset = self._current_preset_id()
        sens = float(self._sens_slider.get()) / 100.0
        halo = int(round(self._halo_slider.get()))
        fill_mode = self._fill_var.get()
        hue_deg = self._custom_hue_deg if preset == "custom" else None
        tol_deg = float(self._tol_slider.get())

        total = len(sess.pages)
        self._set_busy(True, f"Đang tự động xóa mực trên tất cả {total} trang...")
        self._batch_progress.pack(fill="x", padx=6, pady=(0, 6), after=self._btn_auto_all)
        self._batch_progress.set(0)

        def _worker() -> None:
            try:
                sess.create_batch_backup()
                cleaned_pages = 0
                total_regions = 0
                for i, ps in enumerate(sess.pages):
                    img = sess.load_active_bgr(ps.index)
                    mask_u8, stats = detect_ink_mask(
                        img,
                        preset=preset,
                        sensitivity=sens,
                        halo_px=halo,
                        custom_hue_deg=hue_deg,
                        hue_tolerance_deg=tol_deg,
                    )
                    if stats.ink_pixels > 0:
                        cleaned = erase_mask_with_paper_fill(
                            img, mask_u8, fill_mode=fill_mode, protect_other_ink=True
                        )
                        sess.save_edited_bgr(ps.index, cleaned, from_batch=True)
                        cleaned_pages += 1
                        total_regions += stats.region_count
                    self._ui_queue.put(("batch_progress", (i + 1) / max(1, total)))

                self._ui_queue.put(("batch_done", (cleaned_pages, total_regions)))
            except Exception as exc:
                self._ui_queue.put(("error", f"Lỗi xử lý hàng loạt: {exc}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_batch_done(self, cleaned_pages: int, total_regions: int) -> None:
        self._batch_progress.pack_forget()
        self._set_busy(False)
        if not self._session:
            return

        # Reload cache cleanly while keeping one undo step on current page if it changed
        cur_idx = self._current_page
        old_pm = self._page_cache.get(cur_idx)
        old_work = old_pm.work_bgr.copy() if old_pm else None

        self._page_cache.clear()
        new_pm = self._get_page_memory(cur_idx)
        if old_work is not None and not np.array_equal(old_work, new_pm.work_bgr):
            h, w = new_pm.work_bgr.shape[:2]
            self._push_undo(
                cur_idx,
                UndoStep(
                    "Tự động xóa hàng loạt",
                    (0, 0, w, h),
                    old_work,
                    new_pm.work_bgr.copy(),
                ),
            )

        self._btn_undo_batch.pack(fill="x", padx=6, pady=(0, 6), before=self._btn_reset_page)
        self._rebuild_thumbnails()
        for cid, card in self._thumb_cards.items():
            card.configure(border_color="#3b82f6" if cid == cur_idx else "#1a2130")
        self._redraw_image()
        self._detect_box.configure(
            text=f"Đã làm sạch {cleaned_pages}/{len(self._session.pages)} trang ({total_regions} vùng).",
            text_color="#34d399",
        )
        self._update_status(f"Hoàn tất xóa hàng loạt: {cleaned_pages} trang ({total_regions} vùng)")

    def _undo_batch_clean(self) -> None:
        if not self._session or self._busy:
            return
        self._session.restore_batch_backup()
        self._page_cache.clear()
        self._btn_undo_batch.pack_forget()
        self._rebuild_thumbnails()
        self._select_page(self._current_page)
        self._update_status("Đã hoàn tác thao tác xóa tất cả trang")

    def _reset_current_page(self) -> None:
        if not self._session or self._busy:
            return
        idx = self._current_page
        pm = self._get_page_memory(idx)
        h, w = pm.work_bgr.shape[:2]
        if np.array_equal(pm.work_bgr, pm.orig_bgr):
            self._update_status("Trang hiện tại đã ở trạng thái gốc")
            return

        before = pm.work_bgr.copy()
        after = pm.orig_bgr.copy()
        pm.work_bgr = after.copy()
        self._session.reset_page(idx)
        self._push_undo(idx, UndoStep("Khôi phục trang gốc", (0, 0, w, h), before, after))
        self._refresh_thumbnail(idx)
        self._redraw_image()
        if self._preview_var.get():
            self._schedule_detect(30)
        self._update_status(f"Đã khôi phục trang {idx + 1} về ảnh gốc")

    # ------------------------------------------------------------------
    # Manual Mouse Selection Tools (Lasso / Rect / Brush / Restore)
    # ------------------------------------------------------------------

    def _set_tool(self, tool_id: str) -> None:
        if tool_id == "crop":
            self._open_manual_crop_dialog()
            return
        self._tool = tool_id
        for tid, btn in self._tool_btns.items():
            if tid == tool_id:
                if tid.startswith("restore"):
                    fg = "#10b981"
                elif tid == "smart_lasso":
                    fg = "#ec4899"
                else:
                    fg = "#2563eb"
                btn.configure(fg_color=fg)
            else:
                btn.configure(fg_color="transparent")

        if tool_id in {"brush", "restore_brush"}:
            self._brush_box.pack(side="left", padx=(4, 2))
        else:
            self._brush_box.pack_forget()
        self._update_canvas_cursor()

    def _on_brush_size_change(self, val: float) -> None:
        self._brush_radius = int(round(val))
        self._brush_val_lbl.configure(text=f"{self._brush_radius}px")
        self._draw_drag_overlay()

    def _update_canvas_cursor(self) -> None:
        if not self._session:
            self._canvas.configure(cursor="arrow")
            return
        eff = "pan" if self._space_held else self._tool
        if eff == "pan":
            self._canvas.configure(cursor="fleur")
        elif eff == "eyedropper":
            self._canvas.configure(cursor="tcross")
        else:
            self._canvas.configure(cursor="crosshair")

    def _on_mouse_wheel(self, event) -> None:
        if not self._session:
            return
        factor = 1.14 if event.delta > 0 else 0.88
        self._zoom_step(factor, anchor_xy=(float(event.x), float(event.y)))

    def _on_pan_start(self, event) -> None:
        if not self._session:
            return
        self._is_panning = True
        self._pan_anchor = (event.x, event.y)
        self._canvas.configure(cursor="fleur")

    def _on_pan_drag(self, event) -> None:
        if not self._is_panning:
            return
        dx = event.x - self._pan_anchor[0]
        dy = event.y - self._pan_anchor[1]
        self._pan_anchor = (event.x, event.y)
        self._pan_x += dx
        self._pan_y += dy
        self._redraw_image()

    def _on_pan_end(self, _event) -> None:
        self._is_panning = False
        self._update_canvas_cursor()

    def _on_mouse_move(self, event) -> None:
        if not self._session:
            return
        self._cursor_img_pos = self._canvas_to_img(event.x, event.y)
        if self._tool in {"brush", "restore_brush"} and not self._is_drawing:
            self._draw_drag_overlay()
        else:
            self._canvas.delete("brush_cursor")

    def _on_left_down(self, event) -> None:
        if not self._session or self._busy:
            return
        if self._space_held or self._tool == "pan":
            self._on_pan_start(event)
            return

        ix, iy = self._canvas_to_img(event.x, event.y)
        if self._tool == "eyedropper":
            self._sample_color_at(int(round(ix)), int(round(iy)))
            return

        self._is_drawing = True
        self._drag_points = [(ix, iy)]
        self._rect_start = (ix, iy)
        self._draw_drag_overlay()

    def _on_left_drag(self, event) -> None:
        if self._is_panning:
            self._on_pan_drag(event)
            return
        if not self._is_drawing:
            return

        ix, iy = self._canvas_to_img(event.x, event.y)
        self._cursor_img_pos = (ix, iy)
        if self._tool == "rect":
            self._drag_points = [(ix, iy)]
        else:
            lx, ly = self._drag_points[-1]
            if (ix - lx) ** 2 + (iy - ly) ** 2 >= 4.0:
                self._drag_points.append((ix, iy))
        self._draw_drag_overlay()

    def _on_left_up(self, _event) -> None:
        if self._is_panning:
            self._on_pan_end(_event)
            return
        if not self._is_drawing:
            return

        self._is_drawing = False
        self._canvas.delete("drag_shape")
        pts = list(self._drag_points)
        rstart = self._rect_start
        self._drag_points.clear()
        self._rect_start = None

        if self._tool == "lasso" and len(pts) >= 3:
            self._commit_manual_erase("lasso", pts, only_detected=False)
        elif self._tool == "smart_lasso" and len(pts) >= 3:
            self._commit_manual_erase("lasso", pts, only_detected=True)
        elif self._tool == "rect" and rstart and pts:
            ex, ey = pts[-1]
            if abs(ex - rstart[0]) >= 3 and abs(ey - rstart[1]) >= 3:
                self._commit_manual_erase("rect", [rstart, (ex, ey)])
        elif self._tool == "brush" and pts:
            self._commit_manual_erase("brush", pts)
        elif self._tool == "restore_brush" and pts:
            self._commit_manual_restore("restore_brush", pts)
        elif self._tool == "restore_lasso" and len(pts) >= 3:
            self._commit_manual_restore("restore_lasso", pts)

    def _draw_drag_overlay(self) -> None:
        self._canvas.delete("drag_shape")
        self._canvas.delete("brush_cursor")
        if not self._session:
            return

        if (
            self._tool in {"brush", "restore_brush"}
            and self._cursor_img_pos is not None
            and not self._space_held
        ):
            cx, cy = self._img_to_canvas(*self._cursor_img_pos)
            r_disp = self._brush_radius * self._zoom
            col = "#10b981" if self._tool == "restore_brush" else "#3b82f6"
            self._canvas.create_oval(
                cx - r_disp,
                cy - r_disp,
                cx + r_disp,
                cy + r_disp,
                outline=col,
                width=1.6,
                tags=("brush_cursor",),
            )

        if not self._is_drawing or not self._drag_points:
            return

        is_restore = self._tool.startswith("restore")
        is_smart = self._tool == "smart_lasso"
        col = "#10b981" if is_restore else ("#ec4899" if is_smart else "#3b82f6")

        if self._tool in {"lasso", "smart_lasso", "restore_lasso"} and len(self._drag_points) >= 2:
            flat: List[float] = []
            for px, py in self._drag_points:
                sx, sy = self._img_to_canvas(px, py)
                flat.extend([sx, sy])
            self._canvas.create_polygon(
                *flat,
                outline=col,
                fill="",
                width=2,
                dash=(6, 4),
                tags=("drag_shape",),
            )
        elif self._tool == "rect" and self._rect_start is not None:
            sx0, sy0 = self._img_to_canvas(*self._rect_start)
            sx1, sy1 = self._img_to_canvas(*self._drag_points[-1])
            self._canvas.create_rectangle(
                sx0, sy0, sx1, sy1, outline=col, width=2, dash=(6, 4), tags=("drag_shape",)
            )
        elif self._tool in {"brush", "restore_brush"}:
            width_disp = max(2, int(round(self._brush_radius * 2 * self._zoom)))
            if len(self._drag_points) == 1:
                cx, cy = self._img_to_canvas(*self._drag_points[0])
                r = width_disp / 2.0
                self._canvas.create_oval(
                    cx - r, cy - r, cx + r, cy + r, fill=col, outline="", tags=("drag_shape",)
                )
            else:
                flat = []
                for px, py in self._drag_points:
                    sx, sy = self._img_to_canvas(px, py)
                    flat.extend([sx, sy])
                self._canvas.create_line(
                    *flat,
                    fill=col,
                    width=width_disp,
                    capstyle=tk.ROUND,
                    joinstyle=tk.ROUND,
                    tags=("drag_shape",),
                )

    def _commit_manual_erase(
        self,
        mode: str,
        points: List[Tuple[float, float]],
        only_detected: bool = False,
    ) -> None:
        idx = self._current_page
        pm = self._get_page_memory(idx)
        h, w = pm.work_bgr.shape[:2]

        # Build localized mask only around selection bbox for fast execution
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        pad = self._brush_radius + 4 if mode == "brush" else 4
        x0 = max(0, int(np.floor(min(xs) - pad)))
        y0 = max(0, int(np.floor(min(ys) - pad)))
        x1 = min(w, int(np.ceil(max(xs) + pad)))
        y1 = min(h, int(np.ceil(max(ys) + pad)))
        if x1 <= x0 or y1 <= y0:
            return

        mask = np.zeros((h, w), dtype=np.uint8)
        if mode == "rect":
            rx0 = max(0, min(w - 1, int(round(min(xs)))))
            ry0 = max(0, min(h - 1, int(round(min(ys)))))
            rx1 = max(0, min(w, int(round(max(xs)))))
            ry1 = max(0, min(h, int(round(max(ys)))))
            if rx1 <= rx0 or ry1 <= ry0:
                return
            cv2.rectangle(mask, (rx0, ry0), (rx1 - 1, ry1 - 1), 255, -1)
            bbox = (rx0, ry0, rx1 - rx0, ry1 - ry0)
        elif mode == "lasso":
            pts = np.array(
                [[max(0, min(w - 1, int(round(p[0])))), max(0, min(h - 1, int(round(p[1]))))] for p in points],
                dtype=np.int32,
            )
            cv2.fillPoly(mask, [pts], 255)
            bbox = cv2.boundingRect(pts)
        else:
            pts_i = [(max(0, min(w - 1, int(round(p[0])))), max(0, min(h - 1, int(round(p[1]))))) for p in points]
            thick = max(2, self._brush_radius * 2)
            if len(pts_i) == 1:
                cv2.circle(mask, pts_i[0], self._brush_radius, 255, -1, lineType=cv2.LINE_AA)
            else:
                for i in range(len(pts_i) - 1):
                    cv2.line(mask, pts_i[i], pts_i[i + 1], 255, thickness=thick, lineType=cv2.LINE_AA)
                cv2.circle(mask, pts_i[0], self._brush_radius, 255, -1)
                cv2.circle(mask, pts_i[-1], self._brush_radius, 255, -1)
            _, mask = cv2.threshold(mask, 64, 255, cv2.THRESH_BINARY)
            bbox = cv2.boundingRect(mask)

        if bbox[2] <= 0 or bbox[3] <= 0 or not np.any(mask):
            return

        if only_detected:
            det_mask = pm.overlay_mask
            if det_mask is None:
                preset = self._current_preset_id()
                sens = float(self._sens_slider.get()) / 100.0
                halo = int(round(self._halo_slider.get()))
                hue_deg = self._custom_hue_deg if preset == "custom" else None
                tol_deg = float(self._tol_slider.get())
                det_mask, _ = detect_ink_mask(
                    pm.work_bgr,
                    preset=preset,
                    sensitivity=sens,
                    halo_px=halo,
                    custom_hue_deg=hue_deg,
                    hue_tolerance_deg=tol_deg,
                )
                pm.overlay_mask = det_mask

            mask = cv2.bitwise_and(mask, det_mask)
            if not np.any(mask):
                self._update_status("Không có nét phát hiện nào nằm trong vùng vừa khoanh")
                return
            bbox = cv2.boundingRect(mask)

        patch_rect, patch_bgr = erase_region_patch(
            pm.work_bgr, mask, bbox, fill_mode=self._fill_var.get()
        )
        px, py, pw, ph = patch_rect
        before = pm.work_bgr[py : py + ph, px : px + pw].copy()
        pm.work_bgr[py : py + ph, px : px + pw] = patch_bgr
        after = patch_bgr.copy()

        if only_detected and pm.overlay_mask is not None:
            pm.overlay_mask[mask > 0] = 0

        labels = {
            "lasso": "Khoanh xóa nét phát hiện" if only_detected else "Khoanh vùng xóa",
            "rect": "Khung xóa",
            "brush": "Cọ tẩy xóa",
        }
        self._push_undo(idx, UndoStep(labels.get(mode, "Xóa vùng"), patch_rect, before, after))
        self._refresh_thumbnail(idx)
        self._redraw_image()
        if self._preview_var.get():
            self._schedule_detect(160)
        self._update_status(f"Đã xóa vùng chọn ({pw}×{ph} px) — Nhấn Ctrl+Z để hoàn tác nếu xóa nhầm")

    def _commit_manual_restore(self, mode: str, points: List[Tuple[float, float]]) -> None:
        idx = self._current_page
        pm = self._get_page_memory(idx)
        h, w = pm.work_bgr.shape[:2]

        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        pad = self._brush_radius + 2 if mode == "restore_brush" else 2
        rx0 = max(0, int(np.floor(min(xs) - pad)))
        ry0 = max(0, int(np.floor(min(ys) - pad)))
        rx1 = min(w, int(np.ceil(max(xs) + pad)))
        ry1 = min(h, int(np.ceil(max(ys) + pad)))
        rw, rh = rx1 - rx0, ry1 - ry0
        if rw <= 0 or rh <= 0:
            return

        local_mask = np.zeros((rh, rw), dtype=np.uint8)
        if mode == "restore_lasso":
            pts = np.array(
                [[int(round(p[0] - rx0)), int(round(p[1] - ry0))] for p in points],
                dtype=np.int32,
            )
            cv2.fillPoly(local_mask, [pts], 255)
        else:
            pts_i = [(int(round(p[0] - rx0)), int(round(p[1] - ry0))) for p in points]
            thick = max(2, self._brush_radius * 2)
            if len(pts_i) == 1:
                cv2.circle(local_mask, pts_i[0], self._brush_radius, 255, -1)
            else:
                for i in range(len(pts_i) - 1):
                    cv2.line(local_mask, pts_i[i], pts_i[i + 1], 255, thickness=thick)
                cv2.circle(local_mask, pts_i[0], self._brush_radius, 255, -1)
                cv2.circle(local_mask, pts_i[-1], self._brush_radius, 255, -1)

        sel = local_mask > 0
        if not np.any(sel):
            return

        before = pm.work_bgr[ry0:ry1, rx0:rx1].copy()
        after = before.copy()
        after[sel] = pm.orig_bgr[ry0:ry1, rx0:rx1][sel]
        pm.work_bgr[ry0:ry1, rx0:rx1] = after

        label = "Khoanh khôi phục gốc" if mode == "restore_lasso" else "Cọ khôi phục gốc"
        self._push_undo(idx, UndoStep(label, (rx0, ry0, rw, rh), before, after))
        self._refresh_thumbnail(idx)
        self._redraw_image()
        if self._preview_var.get():
            self._schedule_detect(160)
        self._update_status(f"Đã khôi phục lại nét gốc cho vùng ({rw}×{rh} px)")

    def _sample_color_at(self, ix: int, iy: int) -> None:
        pm = self._get_page_memory(self._current_page)
        res = sample_ink_color(pm.work_bgr, ix, iy)
        self._custom_hue_deg = float(res["hue_deg"])
        self._custom_hex = str(res["hex"])
        self._swatch_box.configure(fg_color=self._custom_hex)
        self._hue_info_lbl.configure(text=f"Hue {round(self._custom_hue_deg)}° ({self._custom_hex})")
        self._preset_var.set(INK_PRESETS["custom"])
        self._on_preset_changed(INK_PRESETS["custom"])
        self._preview_var.set(True)
        self._update_status(
            f"Đã chấm màu mực {self._custom_hex} (Hue {round(self._custom_hue_deg)}°)"
        )

    # ------------------------------------------------------------------
    # Undo / Redo & Compare
    # ------------------------------------------------------------------

    def _push_undo(self, idx: int, step: UndoStep) -> None:
        pm = self._get_page_memory(idx)
        pm.undo_stack.append(step)
        if len(pm.undo_stack) > MAX_UNDO_STEPS:
            pm.undo_stack.pop(0)
        pm.redo_stack.clear()
        self._update_history_buttons()

    def _update_history_buttons(self) -> None:
        if not self._session:
            self._btn_undo.configure(state="disabled", text="↩ Hoàn tác")
            self._btn_redo.configure(state="disabled")
            return
        pm = self._get_page_memory(self._current_page)
        u_len = len(pm.undo_stack)
        r_len = len(pm.redo_stack)
        if u_len > 0:
            self._btn_undo.configure(state="normal", text=f"↩ Hoàn tác ({u_len})")
        else:
            self._btn_undo.configure(state="disabled", text="↩ Hoàn tác")
        self._btn_redo.configure(state="normal" if r_len > 0 else "disabled")

    def _perform_undo(self) -> None:
        if not self._session or self._busy:
            return
        idx = self._current_page
        pm = self._get_page_memory(idx)
        if not pm.undo_stack:
            return
        step = pm.undo_stack.pop()
        px, py, pw, ph = step.bbox
        pm.work_bgr[py : py + ph, px : px + pw] = step.before_bgr
        pm.redo_stack.append(step)
        self._update_history_buttons()
        self._refresh_thumbnail(idx)
        self._redraw_image()
        if self._preview_var.get():
            self._schedule_detect(160)
        self._update_status(f"Đã hoàn tác: {step.label}")

    def _perform_redo(self) -> None:
        if not self._session or self._busy:
            return
        idx = self._current_page
        pm = self._get_page_memory(idx)
        if not pm.redo_stack:
            return
        step = pm.redo_stack.pop()
        px, py, pw, ph = step.bbox
        pm.work_bgr[py : py + ph, px : px + pw] = step.after_bgr
        pm.undo_stack.append(step)
        self._update_history_buttons()
        self._refresh_thumbnail(idx)
        self._redraw_image()
        if self._preview_var.get():
            self._schedule_detect(160)
        self._update_status(f"Đã làm lại: {step.label}")

    def _toggle_compare_original(self) -> None:
        self._set_compare_original(not self._compare_held)

    def _set_compare_original(self, active: bool) -> None:
        if not self._session or self._compare_held == active:
            return
        self._compare_held = active
        self._btn_compare.configure(
            fg_color="#d97706" if active else "#252e3f",
            text="👁 Đang xem gốc" if active else "👁 Bản gốc",
        )
        self._redraw_image()
        if active:
            self._update_status("Đang xem ảnh GỐC (nhấn lại nút Bản gốc hoặc thả phím V để quay lại)")
        else:
            self._update_status(f"Trang {self._current_page + 1}/{len(self._session.pages)}")

    # ------------------------------------------------------------------
    # Export PDF
    # ------------------------------------------------------------------

    def _on_export_click(self) -> None:
        if not self._session or self._busy:
            return
        for cid, pm in self._page_cache.items():
            if pm.undo_stack:
                self._session.save_edited_bgr(cid, pm.work_bgr, from_batch=pm.edited_from_batch)

        edited_count = sum(1 for p in self._session.pages if p.edited)
        dlg = ExportDialog(self, len(self._session.pages), edited_count)
        self.wait_window(dlg)
        if not dlg.selected_quality:
            return

        stem = Path(self._session.original_filename).stem or "bai_tap"
        default_name = f"{stem}_sach.pdf"
        initial_dir = getattr(self, "_source_dir", str(Path.home()))
        out_path = filedialog.asksaveasfilename(
            title="Lưu file PDF đã chỉnh sửa",
            initialdir=initial_dir,
            initialfile=default_name,
            defaultextension=".pdf",
            filetypes=[("PDF files", "*.pdf")],
        )
        if not out_path:
            return

        quality = dlg.selected_quality
        self._set_busy(True, "Đang xuất và đóng gói file PDF...")

        def _worker() -> None:
            try:
                assert self._session is not None
                entries = self._session.get_export_entries()
                export_pages_to_pdf(entries, Path(out_path), quality_mode=quality)
                self._ui_queue.put(("export_done", out_path))
            except Exception as exc:
                self._ui_queue.put(("error", f"Lỗi xuất PDF: {exc}"))

        threading.Thread(target=_worker, daemon=True).start()

    # ------------------------------------------------------------------
    # Keyboard & Background Queue
    # ------------------------------------------------------------------

    def _on_space_down(self, _e) -> None:
        if not self._space_held:
            self._space_held = True
            self._update_canvas_cursor()

    def _on_space_up(self, _e) -> None:
        if self._space_held:
            self._space_held = False
            self._update_canvas_cursor()

    def _on_v_down(self, e) -> None:
        if isinstance(self.focus_get(), (tk.Entry, ctk.CTkEntry)):
            return
        self._set_compare_original(True)

    def _on_v_up(self, _e) -> None:
        self._set_compare_original(False)

    def _on_key_press(self, event) -> None:
        if isinstance(self.focus_get(), (tk.Entry, ctk.CTkEntry)):
            return
        if event.state & 0x4:  # Control held
            return
        k = (event.keysym or "").lower()
        mapping = {
            "l": "lasso",
            "m": "smart_lasso",
            "r": "rect",
            "e": "brush",
            "b": "restore_brush",
            "u": "restore_lasso",
            "i": "eyedropper",
            "h": "pan",
            "c": "crop",
        }
        if k in mapping:
            self._set_tool(mapping[k])
        elif k == "bracketleft":
            val = max(4, self._brush_radius - 3)
            self._brush_slider.set(val)
            self._on_brush_size_change(val)
        elif k == "bracketright":
            val = min(80, self._brush_radius + 3)
            self._brush_slider.set(val)
            self._on_brush_size_change(val)
        elif k in {"left", "prior"}:
            self._prev_page()
        elif k in {"right", "next"}:
            self._next_page()

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        if message:
            self._update_status(message)
        self.configure(cursor="watch" if busy else "")

    def _update_status(self, msg: str) -> None:
        self._status_bar.configure(text=msg)

    def _poll_ui_queue(self) -> None:
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "session_loaded":
                sess, sdir = payload
                self._on_session_loaded(sess, sdir)
            elif kind == "detect_done":
                self._on_detect_done(*payload)
            elif kind == "crop_done":
                self._on_crop_done(payload)
            elif kind == "auto_clean_empty":
                self._set_busy(False, f"Trang {payload + 1} không phát hiện mực viết tay.")
                messagebox.showinfo("Thông báo", "Không phát hiện chữ viết tay cần xóa trên trang này.")
            elif kind == "auto_clean_done":
                self._on_auto_clean_done(*payload)
            elif kind == "batch_progress":
                self._batch_progress.set(float(payload))
            elif kind == "batch_done":
                self._on_batch_done(*payload)
            elif kind == "export_done":
                self._set_busy(False, f"Đã lưu file PDF thành công: {payload}")
                messagebox.showinfo("Lưu PDF thành công", f"Đã lưu file PDF tại:\n{payload}")
            elif kind == "error":
                self._batch_progress.pack_forget()
                self._set_busy(False, str(payload))
                messagebox.showerror("Có lỗi xảy ra", str(payload))

        self.after(50, self._poll_ui_queue)

    def _on_close(self) -> None:
        try:
            import shutil

            shutil.rmtree(self._temp_dir, ignore_errors=True)
        except Exception:
            pass
        self.destroy()


def run_desktop_gui(initial_path: Optional[str] = None) -> None:
    """Launch the native Windows Desktop GUI."""
    app = PdfInkEraserWindow(initial_path=initial_path)
    app.mainloop()
