"""Session management for uploaded PDFs/images, page edits, document cropping, and undo snapshots."""

from __future__ import annotations

import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from core.doc_cropper import detect_document_corners, four_point_transform
from core.pdf_handler import (
    PageSpec,
    render_image_files_to_pages,
    render_pdf_to_pages,
    update_thumbnail_from_file,
)


SESSION_TTL_SECONDS = 6 * 3600


@dataclass
class PageState:
    """State metadata for a single page inside an editing session."""

    index: int
    pdf_width_pt: float
    pdf_height_pt: float
    render_dpi: float
    pixel_width: int
    pixel_height: int
    edited: bool = False
    batch_modified: bool = False
    raw_width: int = 0
    raw_height: int = 0
    has_raw: bool = False


@dataclass
class EditSession:
    """Represents one open PDF editing session on disk."""

    session_id: str
    original_filename: str
    root_dir: Path
    pages: List[PageState]
    created_at: float = field(default_factory=time.time)
    last_accessed: float = field(default_factory=time.time)
    has_batch_backup: bool = False
    lock: threading.RLock = field(default_factory=threading.RLock)

    @property
    def pages_dir(self) -> Path:
        return self.root_dir / "pages"

    @property
    def batch_backup_dir(self) -> Path:
        return self.root_dir / "batch_backup"

    def raw_path(self, idx: int) -> Path:
        return self.pages_dir / f"page_{idx:04d}_raw.png"

    def orig_path(self, idx: int) -> Path:
        return self.pages_dir / f"page_{idx:04d}_orig.png"

    def edited_path(self, idx: int) -> Path:
        return self.pages_dir / f"page_{idx:04d}_edited.png"

    def thumb_path(self, idx: int) -> Path:
        return self.pages_dir / f"page_{idx:04d}_thumb.png"

    def active_image_path(self, idx: int) -> Path:
        ep = self.edited_path(idx)
        return ep if ep.exists() else self.orig_path(idx)

    def _validate_idx(self, idx: int) -> PageState:
        if idx < 0 or idx >= len(self.pages):
            raise IndexError(f"Số trang không hợp lệ: {idx}")
        self.last_accessed = time.time()
        return self.pages[idx]

    def load_active_bgr(self, idx: int) -> np.ndarray:
        with self.lock:
            self._validate_idx(idx)
            path = self.active_image_path(idx)
            img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                raise RuntimeError(f"Không thể đọc ảnh trang {idx + 1}")
            return img

    def load_original_bgr(self, idx: int) -> np.ndarray:
        with self.lock:
            self._validate_idx(idx)
            path = self.orig_path(idx)
            img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                raise RuntimeError(f"Không thể đọc ảnh gốc trang {idx + 1}")
            return img

    def load_raw_bgr(self, idx: int) -> np.ndarray:
        with self.lock:
            self._validate_idx(idx)
            rp = self.raw_path(idx)
            path = rp if rp.exists() else self.orig_path(idx)
            img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                raise RuntimeError(f"Không thể đọc ảnh raw trang {idx + 1}")
            return img

    def get_detected_crop_corners(self, idx: int) -> List[List[float]]:
        with self.lock:
            raw_img = self.load_raw_bgr(idx)
            corners = detect_document_corners(raw_img)
            h, w = raw_img.shape[:2]
            if corners is not None:
                return corners.tolist()
            # Default inset 5% rectangle
            margin_x = w * 0.05
            margin_y = h * 0.05
            return [
                [margin_x, margin_y],
                [w - margin_x, margin_y],
                [w - margin_x, h - margin_y],
                [margin_x, h - margin_y],
            ]

    def apply_document_crop(self, idx: int, corners: Optional[List[List[float]]] = None) -> PageState:
        with self.lock:
            ps = self._validate_idx(idx)
            raw_img = self.load_raw_bgr(idx)
            if corners is not None and len(corners) == 4:
                pts = np.array(corners, dtype=np.float32)
                cropped = four_point_transform(raw_img, pts)
            else:
                pts = detect_document_corners(raw_img)
                if pts is not None:
                    cropped = four_point_transform(raw_img, pts)
                else:
                    cropped = raw_img.copy()

            ch, cw = cropped.shape[:2]
            orig_p = self.orig_path(idx)
            cv2.imencode(".png", cropped)[1].tofile(str(orig_p))

            # Remove edited path so it resets to the new clean crop
            ep = self.edited_path(idx)
            if ep.exists():
                ep.unlink()

            update_thumbnail_from_file(orig_p, self.thumb_path(idx))

            pdf_w = cw * 72.0 / 150.0
            pdf_h = ch * 72.0 / 150.0
            ps.pixel_width = cw
            ps.pixel_height = ch
            ps.pdf_width_pt = round(pdf_w, 1)
            ps.pdf_height_pt = round(pdf_h, 1)
            ps.edited = False
            ps.batch_modified = False
            return ps

    def save_edited_bgr(self, idx: int, img_bgr: np.ndarray, *, from_batch: bool = False) -> None:
        with self.lock:
            ps = self._validate_idx(idx)
            ep = self.edited_path(idx)
            ok, buf = cv2.imencode(".png", img_bgr)
            if not ok:
                raise RuntimeError("Không thể mã hóa ảnh PNG")
            buf.tofile(str(ep))
            update_thumbnail_from_file(ep, self.thumb_path(idx))
            ps.edited = True
            ps.batch_modified = from_batch

    def save_edited_bytes(self, idx: int, png_bytes: bytes) -> None:
        """Persist a client-supplied edited image (decoded & validated first)."""
        arr = np.frombuffer(png_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("Dữ liệu ảnh gửi lên không hợp lệ.")
        with self.lock:
            ps = self._validate_idx(idx)
            if img.shape[1] != ps.pixel_width or img.shape[0] != ps.pixel_height:
                img = cv2.resize(
                    img,
                    (ps.pixel_width, ps.pixel_height),
                    interpolation=cv2.INTER_AREA,
                )
            self.save_edited_bgr(idx, img, from_batch=False)

    def reset_page(self, idx: int) -> None:
        with self.lock:
            ps = self._validate_idx(idx)
            ep = self.edited_path(idx)
            if ep.exists():
                ep.unlink()
            update_thumbnail_from_file(self.orig_path(idx), self.thumb_path(idx))
            ps.edited = False
            ps.batch_modified = False

    def create_batch_backup(self) -> None:
        """Snapshot current edited states before running batch auto-clean."""
        with self.lock:
            if self.batch_backup_dir.exists():
                shutil.rmtree(self.batch_backup_dir, ignore_errors=True)
            self.batch_backup_dir.mkdir(parents=True, exist_ok=True)
            for ps in self.pages:
                ep = self.edited_path(ps.index)
                if ep.exists():
                    shutil.copy2(ep, self.batch_backup_dir / ep.name)
            self.has_batch_backup = True

    def restore_batch_backup(self) -> int:
        """Restore all pages to their exact state before the last batch auto-clean."""
        with self.lock:
            if not self.has_batch_backup or not self.batch_backup_dir.exists():
                return 0
            restored = 0
            for ps in self.pages:
                ep = self.edited_path(ps.index)
                bp = self.batch_backup_dir / ep.name
                if bp.exists():
                    shutil.copy2(bp, ep)
                    update_thumbnail_from_file(ep, self.thumb_path(ps.index))
                    ps.edited = True
                    ps.batch_modified = False
                    restored += 1
                else:
                    if ep.exists():
                        ep.unlink()
                        update_thumbnail_from_file(self.orig_path(ps.index), self.thumb_path(ps.index))
                        restored += 1
                    ps.edited = False
                    ps.batch_modified = False
            shutil.rmtree(self.batch_backup_dir, ignore_errors=True)
            self.has_batch_backup = False
            return restored

    def get_export_entries(self) -> List[Tuple[Path, float, float]]:
        with self.lock:
            self.last_accessed = time.time()
            return [
                (self.active_image_path(ps.index), ps.pdf_width_pt, ps.pdf_height_pt)
                for ps in self.pages
            ]

    def to_summary(self) -> dict:
        with self.lock:
            return {
                "session_id": self.session_id,
                "filename": self.original_filename,
                "page_count": len(self.pages),
                "has_batch_backup": self.has_batch_backup,
                "pages": [
                    {
                        "index": p.index,
                        "width": p.pixel_width,
                        "height": p.pixel_height,
                        "raw_width": p.raw_width,
                        "raw_height": p.raw_height,
                        "has_raw": p.has_raw,
                        "pdf_width_pt": round(p.pdf_width_pt, 1),
                        "pdf_height_pt": round(p.pdf_height_pt, 1),
                        "dpi": p.render_dpi,
                        "edited": p.edited,
                    }
                    for p in self.pages
                ],
            }


class SessionManager:
    """In-memory registry + on-disk storage for active PDF/image editing sessions."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._sessions: Dict[str, EditSession] = {}
        self._lock = threading.RLock()

    def cleanup_expired(self) -> None:
        now = time.time()
        with self._lock:
            expired_ids = [
                sid
                for sid, sess in self._sessions.items()
                if (now - sess.last_accessed) > SESSION_TTL_SECONDS
            ]
            for sid in expired_ids:
                sess = self._sessions.pop(sid, None)
                if sess and sess.root_dir.exists():
                    shutil.rmtree(sess.root_dir, ignore_errors=True)

            # Remove stale orphan directories from prior runs
            for child in self.base_dir.iterdir():
                if child.is_dir() and child.name not in self._sessions:
                    try:
                        age = now - child.stat().st_mtime
                        if age > SESSION_TTL_SECONDS:
                            shutil.rmtree(child, ignore_errors=True)
                    except OSError:
                        pass

    def create_session(self, filename: str, file_bytes: bytes, auto_crop: bool = True) -> EditSession:
        return self.create_multi_file_session([(filename, file_bytes)], auto_crop=auto_crop)

    def create_multi_file_session(
        self,
        files: List[Tuple[str, bytes]],
        auto_crop: bool = True,
    ) -> EditSession:
        """Create a session supporting either 1 PDF or 1..N image files."""
        if not files:
            raise ValueError("Không có file nào được cung cấp.")

        self.cleanup_expired()
        sid = uuid.uuid4().hex[:12]
        root_dir = self.base_dir / sid
        root_dir.mkdir(parents=True, exist_ok=True)
        pages_dir = root_dir / "pages"
        pages_dir.mkdir(parents=True, exist_ok=True)

        is_pdf = len(files) == 1 and Path(files[0][0]).suffix.lower() == ".pdf"

        try:
            if is_pdf:
                fname, fbytes = files[0]
                safe_name = Path(fname).name
                input_path = root_dir / f"source_{safe_name}"
                input_path.write_bytes(fbytes)
                specs = render_pdf_to_pages(input_path, pages_dir, auto_crop_images=auto_crop)
                disp_name = safe_name
            else:
                saved_paths: List[Path] = []
                for idx, (fname, fbytes) in enumerate(files):
                    safe_name = Path(fname).name
                    ipath = root_dir / f"input_{idx:04d}_{safe_name}"
                    ipath.write_bytes(fbytes)
                    saved_paths.append(ipath)

                specs = render_image_files_to_pages(saved_paths, pages_dir, auto_crop=auto_crop)
                disp_name = (
                    f"{Path(files[0][0]).stem} + {len(files) - 1} ảnh khác"
                    if len(files) > 1
                    else Path(files[0][0]).name
                )
        except Exception:
            shutil.rmtree(root_dir, ignore_errors=True)
            raise

        pages = [
            PageState(
                index=s.index,
                pdf_width_pt=s.pdf_width_pt,
                pdf_height_pt=s.pdf_height_pt,
                render_dpi=s.render_dpi,
                pixel_width=s.pixel_width,
                pixel_height=s.pixel_height,
                raw_width=s.raw_width,
                raw_height=s.raw_height,
                has_raw=s.has_raw,
                edited=False,
            )
            for s in specs
        ]
        sess = EditSession(
            session_id=sid,
            original_filename=disp_name,
            root_dir=root_dir,
            pages=pages,
        )
        with self._lock:
            self._sessions[sid] = sess
        return sess

    def get_session(self, sid: str) -> EditSession:
        with self._lock:
            sess = self._sessions.get(sid)
            if sess is None:
                raise KeyError(f"Phiên làm việc không tồn tại hoặc đã hết hạn: {sid}")
            sess.last_accessed = time.time()
            return sess
