"""FastAPI server for PDF Ink Eraser — interactive homework worksheet cleaner."""

from __future__ import annotations

import base64
import io
import os
import re
import urllib.parse
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.ink_detector import (
    INK_PRESETS,
    detect_ink_mask,
    erase_mask_with_paper_fill,
    erase_region_patch,
    sample_ink_color,
)
from core.pdf_handler import export_pages_to_pdf
from core.session_manager import SessionManager


APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
SESSIONS_DIR = APP_DIR / ".runtime_sessions"

app = FastAPI(title="PDF Ink Eraser", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

session_manager = SessionManager(SESSIONS_DIR)


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------


class DetectRequest(BaseModel):
    preset: str = "purple"
    sensitivity: float = Field(default=0.55, ge=0.0, le=1.0)
    halo_px: int = Field(default=2, ge=0, le=6)
    custom_hue_deg: Optional[float] = None
    hue_tolerance_deg: float = Field(default=24.0, ge=5.0, le=60.0)


class AutoCleanRequest(DetectRequest):
    fill_mode: str = "paper"


class EraseRegionRequest(BaseModel):
    mode: str  # 'lasso' | 'rect' | 'brush'
    points: List[List[float]]
    brush_radius: float = Field(default=14.0, ge=1.0, le=200.0)
    fill_mode: str = "paper"
    only_detected: bool = False
    preset: str = "purple"
    sensitivity: float = Field(default=0.55, ge=0.0, le=1.0)
    halo_px: int = Field(default=2, ge=0, le=6)
    custom_hue_deg: Optional[float] = None
    hue_tolerance_deg: float = Field(default=24.0, ge=5.0, le=60.0)


class SampleColorRequest(BaseModel):
    x: int
    y: int


class ApplyPatchRequest(BaseModel):
    x: int
    y: int
    patch_png_b64: str


class ApplyCropRequest(BaseModel):
    corners: Optional[List[List[float]]] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _encode_png_b64(img: np.ndarray) -> str:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("Không thể mã hóa ảnh PNG")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def _mask_to_overlay_rgba(mask_u8: np.ndarray) -> np.ndarray:
    """Convert binary 0/255 mask into translucent magenta-pink RGBA overlay."""
    h, w = mask_u8.shape[:2]
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    sel = mask_u8 > 0
    # OpenCV BGRA order: vibrant pink-magenta highlight for clear visibility on paper
    rgba[sel] = (158, 56, 244, 175)
    return rgba


def _build_region_mask(
    width: int,
    height: int,
    req: EraseRegionRequest,
) -> Tuple[np.ndarray, Optional[Tuple[int, int, int, int]]]:
    """Rasterize lasso polygon, rectangle, or brush polyline into a uint8 mask."""
    mask = np.zeros((height, width), dtype=np.uint8)

    if req.mode == "rect":
        if len(req.points) < 2:
            return mask, None
        x0, y0 = req.points[0][0], req.points[0][1]
        x1, y1 = req.points[1][0], req.points[1][1]
        rx0 = max(0, min(width - 1, int(round(min(x0, x1)))))
        ry0 = max(0, min(height - 1, int(round(min(y0, y1)))))
        rx1 = max(0, min(width, int(round(max(x0, x1)))))
        ry1 = max(0, min(height, int(round(max(y0, y1)))))
        if rx1 <= rx0 or ry1 <= ry0:
            return mask, None
        cv2.rectangle(mask, (rx0, ry0), (rx1 - 1, ry1 - 1), 255, -1)
        return mask, (rx0, ry0, rx1 - rx0, ry1 - ry0)

    if req.mode == "lasso":
        if len(req.points) < 3:
            return mask, None
        pts = np.array(
            [
                [
                    max(0, min(width - 1, int(round(p[0])))),
                    max(0, min(height - 1, int(round(p[1])))),
                ]
                for p in req.points
            ],
            dtype=np.int32,
        )
        cv2.fillPoly(mask, [pts], 255)
        bx, by, bw, bh = cv2.boundingRect(pts)
        if bw <= 0 or bh <= 0:
            return mask, None
        return mask, (bx, by, bw, bh)

    if req.mode == "brush":
        if not req.points:
            return mask, None
        radius = max(1, int(round(req.brush_radius)))
        thickness = max(2, radius * 2)
        pts = [
            (
                max(0, min(width - 1, int(round(p[0])))),
                max(0, min(height - 1, int(round(p[1])))),
            )
            for p in req.points
        ]
        if len(pts) == 1:
            cv2.circle(mask, pts[0], radius, 255, -1, lineType=cv2.LINE_AA)
        else:
            for i in range(len(pts) - 1):
                cv2.line(mask, pts[i], pts[i + 1], 255, thickness=thickness, lineType=cv2.LINE_AA)
            cv2.circle(mask, pts[0], radius, 255, -1)
            cv2.circle(mask, pts[-1], radius, 255, -1)
        _, mask = cv2.threshold(mask, 64, 255, cv2.THRESH_BINARY)
        bx, by, bw, bh = cv2.boundingRect(mask)
        if bw <= 0 or bh <= 0:
            return mask, None
        return mask, (bx, by, bw, bh)

    raise HTTPException(status_code=400, detail=f"Chế độ khoanh vùng không hợp lệ: {req.mode}")


def _get_session_or_404(sid: str):
    try:
        return session_manager.get_session(sid)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/presets")
async def get_presets() -> dict:
    return {"presets": [{"id": k, "label": v} for k, v in INK_PRESETS.items()]}


@app.post("/api/sessions")
async def create_session(
    file: Optional[UploadFile] = File(None),
    files: Optional[List[UploadFile]] = File(None),
    auto_crop: bool = Query(default=True),
) -> dict:
    file_list = []
    if files:
        file_list.extend(files)
    if file and file not in file_list:
        file_list.append(file)

    if not file_list:
        raise HTTPException(status_code=400, detail="Vui lòng tải lên ít nhất một file PDF hoặc ảnh.")

    allowed = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp"}
    loaded_files = []
    for f in file_list:
        filename = f.filename or "document.pdf"
        ext = Path(filename).suffix.lower()
        if ext not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"Định dạng không hỗ trợ ({filename}). Vui lòng chọn .pdf, .png, .jpg, .webp.",
            )
        data = await f.read()
        if not data:
            raise HTTPException(status_code=400, detail=f"File {filename} bị rỗng.")
        loaded_files.append((filename, data))

    try:
        sess = session_manager.create_multi_file_session(loaded_files, auto_crop=auto_crop)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Không thể mở file: {exc}") from exc
    return sess.to_summary()


@app.get("/api/sessions/{sid}")
async def get_session(sid: str) -> dict:
    sess = _get_session_or_404(sid)
    return sess.to_summary()


@app.get("/api/sessions/{sid}/pages/{idx}/thumbnail")
async def get_thumbnail(sid: str, idx: int) -> Response:
    sess = _get_session_or_404(sid)
    try:
        with sess.lock:
            sess._validate_idx(idx)
            thumb_bytes = sess.thumb_path(idx).read_bytes()
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=thumb_bytes,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/sessions/{sid}/pages/{idx}/image")
async def get_page_image(
    sid: str,
    idx: int,
    kind: str = Query(default="edited", pattern="^(edited|original|raw)$"),
) -> Response:
    sess = _get_session_or_404(sid)
    try:
        with sess.lock:
            sess._validate_idx(idx)
            if kind == "raw":
                path = sess.raw_path(idx) if sess.raw_path(idx).exists() else sess.orig_path(idx)
            elif kind == "original":
                path = sess.orig_path(idx)
            else:
                path = sess.active_image_path(idx)
            data = path.read_bytes()
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=data,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/sessions/{sid}/pages/{idx}/crop-corners")
async def get_crop_corners(sid: str, idx: int) -> dict:
    sess = _get_session_or_404(sid)
    try:
        corners = sess.get_detected_crop_corners(idx)
        raw_bgr = sess.load_raw_bgr(idx)
        h, w = raw_bgr.shape[:2]
        return {
            "corners": corners,
            "raw_width": w,
            "raw_height": h,
        }
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/sessions/{sid}/pages/{idx}/crop")
async def apply_crop(sid: str, idx: int, req: ApplyCropRequest) -> dict:
    sess = _get_session_or_404(sid)
    try:
        ps = sess.apply_document_crop(idx, corners=req.corners)
        return {
            "ok": True,
            "index": ps.index,
            "width": ps.pixel_width,
            "height": ps.pixel_height,
            "summary": sess.to_summary(),
        }
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Lỗi cắt tài liệu: {exc}") from exc


@app.put("/api/sessions/{sid}/pages/{idx}")
async def upload_edited_page(sid: str, idx: int, request: Request) -> dict:
    sess = _get_session_or_404(sid)
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Thiếu dữ liệu ảnh.")
    try:
        sess.save_edited_bytes(idx, body)
    except (IndexError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "edited": True}


@app.post("/api/sessions/{sid}/pages/{idx}/apply-patch")
async def apply_patch(sid: str, idx: int, req: ApplyPatchRequest) -> dict:
    """Apply a small PNG patch (used when syncing Undo/Redo/Restore back to server)."""
    sess = _get_session_or_404(sid)
    try:
        raw = base64.b64decode(req.patch_png_b64)
        arr = np.frombuffer(raw, dtype=np.uint8)
        patch = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if patch is None:
            raise ValueError("Patch PNG không hợp lệ")
        with sess.lock:
            img = sess.load_active_bgr(idx)
            h, w = img.shape[:2]
            ph, pw = patch.shape[:2]
            x0 = max(0, req.x)
            y0 = max(0, req.y)
            x1 = min(w, x0 + pw)
            y1 = min(h, y0 + ph)
            if x1 > x0 and y1 > y0:
                img[y0:y1, x0:x1] = patch[: (y1 - y0), : (x1 - x0)]
                sess.save_edited_bgr(idx, img)
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


@app.post("/api/sessions/{sid}/pages/{idx}/reset")
async def reset_page(sid: str, idx: int) -> dict:
    sess = _get_session_or_404(sid)
    try:
        sess.reset_page(idx)
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "edited": False}


@app.post("/api/sessions/{sid}/pages/{idx}/sample-color")
async def sample_color(sid: str, idx: int, req: SampleColorRequest) -> dict:
    sess = _get_session_or_404(sid)
    try:
        img = sess.load_active_bgr(idx)
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return sample_ink_color(img, req.x, req.y)


@app.post("/api/sessions/{sid}/pages/{idx}/detect")
async def detect_page_ink(sid: str, idx: int, req: DetectRequest) -> dict:
    sess = _get_session_or_404(sid)
    try:
        img = sess.load_active_bgr(idx)
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    mask_u8, stats = detect_ink_mask(
        img,
        preset=req.preset,
        sensitivity=req.sensitivity,
        halo_px=req.halo_px,
        custom_hue_deg=req.custom_hue_deg,
        hue_tolerance_deg=req.hue_tolerance_deg,
    )
    overlay_rgba = _mask_to_overlay_rgba(mask_u8)
    return {
        "ink_pixels": stats.ink_pixels,
        "coverage_percent": stats.coverage_percent,
        "region_count": stats.region_count,
        "bboxes": [list(b) for b in stats.bboxes],
        "overlay_png_b64": _encode_png_b64(overlay_rgba),
    }


@app.post("/api/sessions/{sid}/pages/{idx}/auto-clean")
async def auto_clean_page(sid: str, idx: int, req: AutoCleanRequest) -> dict:
    sess = _get_session_or_404(sid)
    try:
        with sess.lock:
            img = sess.load_active_bgr(idx)
            mask_u8, stats = detect_ink_mask(
                img,
                preset=req.preset,
                sensitivity=req.sensitivity,
                halo_px=req.halo_px,
                custom_hue_deg=req.custom_hue_deg,
                hue_tolerance_deg=req.hue_tolerance_deg,
            )
            if stats.ink_pixels == 0:
                return {
                    "changed": False,
                    "ink_pixels": 0,
                    "region_count": 0,
                    "coverage_percent": 0.0,
                }

            cleaned = erase_mask_with_paper_fill(
                img,
                mask_u8,
                fill_mode=req.fill_mode,
                protect_other_ink=True,
            )
            sess.save_edited_bgr(idx, cleaned)

            bx, by, bw, bh = cv2.boundingRect(mask_u8)
            h, w = cleaned.shape[:2]
            px0 = max(0, bx - 2)
            py0 = max(0, by - 2)
            px1 = min(w, bx + bw + 2)
            py1 = min(h, by + bh + 2)
            patch = cleaned[py0:py1, px0:px1]

            return {
                "changed": True,
                "ink_pixels": stats.ink_pixels,
                "region_count": stats.region_count,
                "coverage_percent": stats.coverage_percent,
                "patch_rect": [px0, py0, px1 - px0, py1 - py0],
                "patch_png_b64": _encode_png_b64(patch),
            }
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/sessions/{sid}/pages/{idx}/erase-region")
async def erase_manual_region(sid: str, idx: int, req: EraseRegionRequest) -> dict:
    sess = _get_session_or_404(sid)
    try:
        with sess.lock:
            img = sess.load_active_bgr(idx)
            h, w = img.shape[:2]
            mask, bbox = _build_region_mask(w, h, req)
            if bbox is None or not np.any(mask):
                return {"changed": False}

            if req.only_detected:
                det_mask, _ = detect_ink_mask(
                    img,
                    preset=req.preset,
                    sensitivity=req.sensitivity,
                    halo_px=req.halo_px,
                    custom_hue_deg=req.custom_hue_deg,
                    hue_tolerance_deg=req.hue_tolerance_deg,
                )
                mask = cv2.bitwise_and(mask, det_mask)
                if not np.any(mask):
                    return {"changed": False}
                bx, by, bw, bh = cv2.boundingRect(mask)
                bbox = (bx, by, bw, bh)

            patch_rect, patch_bgr = erase_region_patch(
                img,
                mask,
                bbox,
                fill_mode=req.fill_mode,
            )
            px, py, pw, ph = patch_rect
            img[py : py + ph, px : px + pw] = patch_bgr
            sess.save_edited_bgr(idx, img)

            return {
                "changed": True,
                "patch_rect": [px, py, pw, ph],
                "patch_png_b64": _encode_png_b64(patch_bgr),
            }
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/sessions/{sid}/auto-clean-all")
async def auto_clean_all_pages(sid: str, req: AutoCleanRequest) -> dict:
    sess = _get_session_or_404(sid)
    with sess.lock:
        sess.create_batch_backup()
        cleaned_pages = 0
        total_regions = 0
        results = []
        for ps in sess.pages:
            img = sess.load_active_bgr(ps.index)
            mask_u8, stats = detect_ink_mask(
                img,
                preset=req.preset,
                sensitivity=req.sensitivity,
                halo_px=req.halo_px,
                custom_hue_deg=req.custom_hue_deg,
                hue_tolerance_deg=req.hue_tolerance_deg,
            )
            if stats.ink_pixels > 0:
                cleaned = erase_mask_with_paper_fill(
                    img,
                    mask_u8,
                    fill_mode=req.fill_mode,
                    protect_other_ink=True,
                )
                sess.save_edited_bgr(ps.index, cleaned, from_batch=True)
                cleaned_pages += 1
                total_regions += stats.region_count
            results.append(
                {
                    "index": ps.index,
                    "ink_pixels": stats.ink_pixels,
                    "region_count": stats.region_count,
                    "cleaned": stats.ink_pixels > 0,
                }
            )
        return {
            "cleaned_pages": cleaned_pages,
            "total_regions": total_regions,
            "page_results": results,
            "summary": sess.to_summary(),
        }


@app.post("/api/sessions/{sid}/undo-batch-clean")
async def undo_batch_clean(sid: str) -> dict:
    sess = _get_session_or_404(sid)
    restored = sess.restore_batch_backup()
    return {
        "restored_pages": restored,
        "summary": sess.to_summary(),
    }


@app.get("/api/sessions/{sid}/export")
async def export_pdf(
    sid: str,
    quality: str = Query(default="high", pattern="^(high|lossless|compact)$"),
    filename: Optional[str] = Query(default=None),
) -> Response:
    sess = _get_session_or_404(sid)
    with sess.lock:
        entries = sess.get_export_entries()
        out_path = sess.root_dir / "exported_output.pdf"
        export_pages_to_pdf(entries, out_path, quality_mode=quality)
        pdf_bytes = out_path.read_bytes()

    stem = Path(sess.original_filename).stem or "homework"
    raw_name = (filename or f"{stem}_sach").strip()
    if not raw_name.lower().endswith(".pdf"):
        raw_name += ".pdf"

    ascii_fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name) or "cleaned.pdf"
    utf8_encoded = urllib.parse.quote(raw_name, safe="")
    headers = {
        "Content-Disposition": (
            f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{utf8_encoded}'
        ),
        "Cache-Control": "no-store",
    }
    return Response(content=pdf_bytes, media_type="application/pdf", headers=headers)
