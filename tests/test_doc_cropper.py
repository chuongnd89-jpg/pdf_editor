"""Tests for document corner detection, perspective warping, and multi-image imports."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import cv2
import fitz
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.doc_cropper import (  # noqa: E402
    auto_crop_document,
    detect_document_corners,
    four_point_transform,
)
from core.pdf_handler import export_pages_to_pdf, render_image_files_to_pages  # noqa: E402
from core.session_manager import SessionManager  # noqa: E402
from tests.test_ink_detector import _make_synthetic_photographed_worksheet  # noqa: E402


def _make_angled_worksheet_on_desk(
    doc_w: int = 800,
    doc_h = 1100,
    canvas_w: int = 1200,
    canvas_h: int = 1500,
) -> Tuple[np.ndarray, np.ndarray]:
    """Create a simulated desk background with a rotated/skewed worksheet page on it."""
    # Dark brown wooden desk texture
    desk = np.zeros((canvas_h, canvas_w, 3), dtype=np.uint8)
    desk[:] = (35, 50, 75)  # Dark wood/brown BGR
    # Add subtle wood noise
    noise = np.random.normal(0, 4, desk.shape).astype(np.int16)
    desk = np.clip(desk.astype(np.int16) + noise, 0, 255).astype(np.uint8)

    # Clean synthetic worksheet
    sheet, _, _, _ = _make_synthetic_photographed_worksheet(doc_w, doc_h)

    # 4 points on sheet
    sheet_corners = np.array(
        [[0, 0], [doc_w - 1, 0], [doc_w - 1, doc_h - 1], [0, doc_h - 1]],
        dtype=np.float32,
    )

    # Place angled on desk: tl, tr, br, bl
    target_corners = np.array(
        [
            [160.0, 140.0],
            [1020.0, 200.0],
            [940.0, 1360.0],
            [120.0, 1300.0],
        ],
        dtype=np.float32,
    )

    # Warp sheet onto desk
    m = cv2.getPerspectiveTransform(sheet_corners, target_corners)
    warped_sheet = cv2.warpPerspective(sheet, m, (canvas_w, canvas_h))

    # Mask for warped sheet
    mask = np.zeros((canvas_h, canvas_w), dtype=np.uint8)
    cv2.fillPoly(mask, [target_corners.astype(np.int32)], 255)

    img = desk.copy()
    img[mask > 0] = warped_sheet[mask > 0]
    return img, target_corners


def test_document_corner_detection_and_dewarp():
    desk_img, gt_corners = _make_angled_worksheet_on_desk()
    corners = detect_document_corners(desk_img)
    assert corners is not None, "Document boundary should be detected on desk background"

    # Compare detected corners to ground truth
    diff = np.abs(corners - gt_corners)
    max_err = float(np.max(diff))
    print(f"[DocCropper] Max corner detection error: {max_err:.1f}px")
    assert max_err < 30.0, f"Corner detection error too large: {max_err}"

    # Test four point transform
    warped = four_point_transform(desk_img, corners)
    wh, ww = warped.shape[:2]
    print(f"[DocCropper] Rectified size: {ww}x{wh}")
    assert ww >= 700 and wh >= 1000

    # Test auto_crop_document
    auto_w, auto_c = auto_crop_document(desk_img)
    assert auto_c is not None
    assert auto_w.shape[0] >= 1000


def test_multi_image_import_and_export_pdf():
    img1, _ = _make_angled_worksheet_on_desk(700, 950, 1000, 1300)
    img2, _ = _make_angled_worksheet_on_desk(700, 950, 1000, 1300)

    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        p1 = td / "photo1.jpg"
        p2 = td / "photo2.png"
        cv2.imwrite(str(p1), img1)
        cv2.imwrite(str(p2), img2)

        # 1. Test multi-image import with auto-crop
        pages_dir = td / "pages"
        specs = render_image_files_to_pages([p1, p2], pages_dir, auto_crop=True)
        assert len(specs) == 2
        assert specs[0].has_raw is True
        assert specs[1].has_raw is True
        # Verify document was cropped from desk
        assert specs[0].pixel_width < 1000

        # 2. Test SessionManager multi-file session
        mgr = SessionManager(td / "sessions")
        sess = mgr.create_multi_file_session(
            [("page1.jpg", p1.read_bytes()), ("page2.png", p2.read_bytes())],
            auto_crop=True,
        )
        assert len(sess.pages) == 2
        summary = sess.to_summary()
        assert summary["page_count"] == 2

        # 3. Test applying manual crop
        raw = sess.load_raw_bgr(0)
        assert raw.shape[1] == 1000
        new_corners = [[180, 160], [980, 210], [920, 1320], [140, 1280]]
        updated_ps = sess.apply_document_crop(0, corners=new_corners)
        assert updated_ps.pixel_width > 600

        # 4. Test assembling all images into a final multi-page PDF
        out_pdf = td / "homework_from_photos.pdf"
        export_pages_to_pdf(sess.get_export_entries(), out_pdf, quality_mode="high")
        assert out_pdf.exists()

        doc = fitz.open(str(out_pdf))
        assert doc.page_count == 2
        assert doc[0].rect.width > 200
        doc.close()

    print("ALL DOCUMENT CROP & MULTI-IMAGE TESTS PASSED!")


if __name__ == "__main__":
    test_document_corner_detection_and_dewarp()
    test_multi_image_import_and_export_pdf()
