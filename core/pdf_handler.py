"""PDF loading, high-resolution page rendering, and PDF export using PyMuPDF."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

import cv2
import fitz
import numpy as np


MAX_RENDER_SIDE = 2600
DEFAULT_DPI = 210.0
MIN_DPI = 150.0
MAX_DPI = 300.0
THUMB_MAX_SIDE = 320


@dataclass(frozen=True)
class PageSpec:
    """Metadata for a single PDF or image page."""

    index: int
    pdf_width_pt: float
    pdf_height_pt: float
    render_dpi: float
    pixel_width: int
    pixel_height: int


def _estimate_page_dpi(doc: fitz.Document, page: fitz.Page) -> float:
    """Pick a crisp rendering DPI, matching embedded scan resolution when present."""
    rect = page.rect
    if rect.width <= 0 or rect.height <= 0:
        return DEFAULT_DPI

    best_dpi = DEFAULT_DPI
    page_area = rect.width * rect.height
    try:
        img_infos = page.get_image_info(xrefs=True)
    except Exception:
        img_infos = []

    for info in img_infos:
        bbox = info.get("bbox")
        img_w = info.get("width", 0)
        img_h = info.get("height", 0)
        if not bbox or img_w <= 0 or img_h <= 0:
            continue
        bw = max(1.0, float(bbox[2] - bbox[0]))
        bh = max(1.0, float(bbox[3] - bbox[1]))
        coverage = (bw * bh) / max(1.0, page_area)
        if coverage >= 0.45:
            dpi_x = img_w / (bw / 72.0)
            dpi_y = img_h / (bh / 72.0)
            est = max(dpi_x, dpi_y)
            best_dpi = max(best_dpi, min(MAX_DPI, max(MIN_DPI, est)))

    # Clamp so max pixel side never exceeds MAX_RENDER_SIDE
    w_in = rect.width / 72.0
    h_in = rect.height / 72.0
    max_in = max(w_in, h_in, 1.0)
    capped_dpi = min(best_dpi, MAX_RENDER_SIDE / max_in)
    return max(72.0, float(capped_dpi))


def render_pdf_to_pages(
    input_path: Path,
    pages_dir: Path,
) -> List[PageSpec]:
    """Render a PDF (or image file) into original PNGs and thumbnails inside pages_dir."""
    pages_dir.mkdir(parents=True, exist_ok=True)
    ext = input_path.suffix.lower()

    if ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
        img = cv2.imdecode(np.fromfile(str(input_path), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError(f"Không thể đọc file ảnh: {input_path.name}")
        h, w = img.shape[:2]
        if max(h, w) > MAX_RENDER_SIDE:
            scale = MAX_RENDER_SIDE / float(max(h, w))
            img = cv2.resize(
                img,
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                interpolation=cv2.INTER_AREA,
            )
            h, w = img.shape[:2]

        orig_path = pages_dir / "page_0000_orig.png"
        cv2.imencode(".png", img)[1].tofile(str(orig_path))
        _write_thumbnail(img, pages_dir / "page_0000_thumb.png")

        # Map pixels to standard ~150 DPI PDF points
        pdf_w = w * 72.0 / 150.0
        pdf_h = h * 72.0 / 150.0
        return [
            PageSpec(
                index=0,
                pdf_width_pt=pdf_w,
                pdf_height_pt=pdf_h,
                render_dpi=150.0,
                pixel_width=w,
                pixel_height=h,
            )
        ]

    doc = fitz.open(str(input_path))
    if doc.page_count == 0:
        doc.close()
        raise ValueError("File PDF không có trang nào.")

    specs: List[PageSpec] = []
    try:
        for idx in range(doc.page_count):
            page = doc[idx]
            dpi = _estimate_page_dpi(doc, page)
            zoom = dpi / 72.0
            mat = fitz.Matrix(zoom, zoom)
            pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)

            img_rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
            img_bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)

            orig_path = pages_dir / f"page_{idx:04d}_orig.png"
            cv2.imencode(".png", img_bgr)[1].tofile(str(orig_path))
            _write_thumbnail(img_bgr, pages_dir / f"page_{idx:04d}_thumb.png")

            specs.append(
                PageSpec(
                    index=idx,
                    pdf_width_pt=float(page.rect.width),
                    pdf_height_pt=float(page.rect.height),
                    render_dpi=round(dpi, 1),
                    pixel_width=int(pix.width),
                    pixel_height=int(pix.height),
                )
            )
    finally:
        doc.close()

    return specs


def _write_thumbnail(img_bgr: np.ndarray, out_path: Path) -> None:
    """Save a crisp thumbnail PNG for sidebar navigation."""
    h, w = img_bgr.shape[:2]
    scale = min(1.0, THUMB_MAX_SIDE / float(max(h, w, 1)))
    if scale < 1.0:
        thumb = cv2.resize(
            img_bgr,
            (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        thumb = img_bgr
    cv2.imencode(".png", thumb)[1].tofile(str(out_path))


def update_thumbnail_from_file(image_path: Path, thumb_path: Path) -> None:
    """Regenerate thumbnail PNG after a page has been edited."""
    img = cv2.imdecode(np.fromfile(str(image_path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is not None:
        _write_thumbnail(img, thumb_path)


def export_pages_to_pdf(
    page_entries: List[Tuple[Path, float, float]],
    output_path: Path,
    quality_mode: str = "high",
) -> Path:
    """Assemble edited page images into a PDF preserving original page dimensions.

    quality_mode:
      - 'high': JPEG quality 92 (default, crisp & compact)
      - 'lossless': PNG (zero compression artifacts)
      - 'compact': JPEG quality 78 (smaller file size)
    """
    out_doc = fitz.open()
    try:
        for img_path, width_pt, height_pt in page_entries:
            page = out_doc.new_page(width=width_pt, height=height_pt)
            img_bgr = cv2.imdecode(np.fromfile(str(img_path), dtype=np.uint8), cv2.IMREAD_COLOR)
            if img_bgr is None:
                raise ValueError(f"Không thể đọc ảnh trang khi xuất PDF: {img_path}")

            if quality_mode == "lossless":
                ok, buf = cv2.imencode(".png", img_bgr)
            elif quality_mode == "compact":
                ok, buf = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 78])
            else:
                ok, buf = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 92])

            if not ok:
                raise RuntimeError(f"Lỗi nén ảnh trang: {img_path}")
            page.insert_image(page.rect, stream=buf.tobytes())

        output_path.parent.mkdir(parents=True, exist_ok=True)
        out_doc.save(str(output_path), garbage=4, deflate=True)
    finally:
        out_doc.close()

    return output_path
