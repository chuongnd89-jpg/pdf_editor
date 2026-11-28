"""End-to-end API integration tests for PDF Ink Eraser."""

from __future__ import annotations

import base64
import sys
import tempfile
from pathlib import Path

import cv2
import fitz
import numpy as np
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import app  # noqa: E402
from tests.test_ink_detector import _make_synthetic_photographed_worksheet  # noqa: E402


def build_two_page_homework_pdf(out_path: Path) -> None:
    """Create a realistic 2-page photographed homework PDF with purple answers."""
    img1, _, _, _ = _make_synthetic_photographed_worksheet(1200, 1650)
    img2, _, _, _ = _make_synthetic_photographed_worksheet(1200, 1650)
    # Add an extra black/pencil scribble on page 2 to test manual lasso erase
    cv2.putText(
        img2,
        "nhap 123 + 456",
        (650, 1380),
        cv2.FONT_HERSHEY_SCRIPT_SIMPLEX,
        1.1,
        (65, 65, 70),
        3,
        cv2.LINE_AA,
    )

    doc = fitz.open()
    for img in (img1, img2):
        page = doc.new_page(width=595, height=842)
        ok, jpg = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        assert ok
        page.insert_image(page.rect, stream=jpg.tobytes())
    doc.save(str(out_path))
    doc.close()


def test_full_api_workflow():
    client = TestClient(app)

    # 1. Index page loads
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "PDF Ink Eraser" in r_home.text

    with tempfile.TemporaryDirectory() as tmp:
        pdf_path = Path(tmp) / "phieu_bai_tap_lop_4.pdf"
        build_two_page_homework_pdf(pdf_path)

        # 2. Upload PDF session
        with pdf_path.open("rb") as f:
            r_sess = client.post(
                "/api/sessions",
                files={"file": ("phieu_bai_tap_lop_4.pdf", f, "application/pdf")},
            )
        assert r_sess.status_code == 200, r_sess.text
        sess = r_sess.json()
        sid = sess["session_id"]
        assert sess["page_count"] == 2

        # 3. Thumbnails & original/edited images work
        assert client.get(f"/api/sessions/{sid}/pages/0/thumbnail").status_code == 200
        r_orig = client.get(f"/api/sessions/{sid}/pages/0/image?kind=original")
        assert r_orig.status_code == 200
        orig_arr = cv2.imdecode(np.frombuffer(r_orig.content, np.uint8), cv2.IMREAD_COLOR)
        assert orig_arr is not None

        # 4. Auto-detect on page 0
        r_det = client.post(
            f"/api/sessions/{sid}/pages/0/detect",
            json={"preset": "purple", "sensitivity": 0.55, "halo_px": 2},
        )
        assert r_det.status_code == 200
        det = r_det.json()
        assert det["ink_pixels"] > 1000
        assert det["region_count"] >= 3
        overlay_bytes = base64.b64decode(det["overlay_png_b64"])
        overlay_rgba = cv2.imdecode(np.frombuffer(overlay_bytes, np.uint8), cv2.IMREAD_UNCHANGED)
        assert overlay_rgba.shape[2] == 4

        # 5. Auto-clean page 0
        r_clean = client.post(
            f"/api/sessions/{sid}/pages/0/auto-clean",
            json={"preset": "purple", "sensitivity": 0.55, "halo_px": 2, "fill_mode": "paper"},
        )
        assert r_clean.status_code == 200
        clean_res = r_clean.json()
        assert clean_res["changed"] is True
        px, py, pw, ph = clean_res["patch_rect"]
        assert pw > 100 and ph > 100

        # Re-detect page 0 -> should now be clean
        r_det2 = client.post(
            f"/api/sessions/{sid}/pages/0/detect",
            json={"preset": "purple", "sensitivity": 0.55, "halo_px": 2},
        )
        assert r_det2.json()["ink_pixels"] < det["ink_pixels"] * 0.05

        # 6. Manual lasso, rect, brush erase on page 1
        r_lasso = client.post(
            f"/api/sessions/{sid}/pages/1/erase-region",
            json={
                "mode": "lasso",
                "points": [[620, 1310], [1060, 1310], [1060, 1420], [620, 1420]],
                "fill_mode": "paper",
            },
        )
        assert r_lasso.status_code == 200 and r_lasso.json()["changed"] is True

        r_rect = client.post(
            f"/api/sessions/{sid}/pages/1/erase-region",
            json={
                "mode": "rect",
                "points": [[240, 820], [420, 910]],
                "fill_mode": "paper",
            },
        )
        assert r_rect.status_code == 200 and r_rect.json()["changed"] is True

        r_brush = client.post(
            f"/api/sessions/{sid}/pages/1/erase-region",
            json={
                "mode": "brush",
                "points": [[270, 1000], [400, 1000], [520, 1000]],
                "brush_radius": 18,
                "fill_mode": "paper",
            },
        )
        assert r_brush.status_code == 200 and r_brush.json()["changed"] is True

        # 6b. Smart Lasso (only_detected=True) on page 1 around first detected purple answer
        r_det_p1 = client.post(
            f"/api/sessions/{sid}/pages/1/detect",
            json={"preset": "purple", "sensitivity": 0.55, "halo_px": 2},
        )
        bx, by, bw, bh = r_det_p1.json()["bboxes"][0]
        r_smart = client.post(
            f"/api/sessions/{sid}/pages/1/erase-region",
            json={
                "mode": "lasso",
                "points": [
                    [bx - 5, by - 5],
                    [bx + bw + 5, by - 5],
                    [bx + bw + 5, by + bh + 5],
                    [bx - 5, by + bh + 5],
                ],
                "fill_mode": "paper",
                "only_detected": True,
                "preset": "purple",
                "sensitivity": 0.55,
            },
        )
        assert r_smart.status_code == 200 and r_smart.json()["changed"] is True

        # 7. Simulate Undo via apply-patch (restore original patch on page 0)
        sub_orig = orig_arr[py : py + ph, px : px + pw]
        ok, buf = cv2.imencode(".png", sub_orig)
        assert ok
        r_patch = client.post(
            f"/api/sessions/{sid}/pages/0/apply-patch",
            json={
                "x": px,
                "y": py,
                "patch_png_b64": base64.b64encode(buf.tobytes()).decode("ascii"),
            },
        )
        assert r_patch.status_code == 200
        # After undo patch, purple should be back on page 0
        r_det_undo = client.post(
            f"/api/sessions/{sid}/pages/0/detect",
            json={"preset": "purple", "sensitivity": 0.55, "halo_px": 2},
        )
        assert r_det_undo.json()["ink_pixels"] >= det["ink_pixels"] * 0.95

        # 8. Batch auto-clean all & undo batch clean
        r_batch = client.post(
            f"/api/sessions/{sid}/auto-clean-all",
            json={"preset": "purple", "sensitivity": 0.55, "halo_px": 2, "fill_mode": "paper"},
        )
        assert r_batch.status_code == 200
        assert r_batch.json()["cleaned_pages"] == 2

        r_undo_batch = client.post(f"/api/sessions/{sid}/undo-batch-clean")
        assert r_undo_batch.status_code == 200
        assert r_undo_batch.json()["restored_pages"] >= 1

        # Re-run batch clean cleanly before export
        client.post(
            f"/api/sessions/{sid}/auto-clean-all",
            json={"preset": "purple", "sensitivity": 0.55, "halo_px": 2, "fill_mode": "paper"},
        )

        # 9. Export PDF and verify output PDF integrity
        r_exp = client.get(f"/api/sessions/{sid}/export?quality=high&filename=phieu_sach.pdf")
        assert r_exp.status_code == 200
        assert r_exp.headers["content-type"] == "application/pdf"
        out_pdf = Path(tmp) / "exported.pdf"
        out_pdf.write_bytes(r_exp.content)

        doc = fitz.open(str(out_pdf))
        assert doc.page_count == 2
        assert abs(doc[0].rect.width - 595.0) < 1.0
        assert abs(doc[0].rect.height - 842.0) < 1.0
        doc.close()

    print("ALL API E2E TESTS PASSED!")


if __name__ == "__main__":
    test_full_api_workflow()
