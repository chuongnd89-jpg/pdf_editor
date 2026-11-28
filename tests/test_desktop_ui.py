"""Automated integration test for the CustomTkinter Desktop GUI."""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

import fitz
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.pdf_handler import export_pages_to_pdf  # noqa: E402
from tests.test_api_e2e import build_two_page_homework_pdf  # noqa: E402
from ui.desktop_window import PdfInkEraserWindow  # noqa: E402


def _pump_until(win: PdfInkEraserWindow, cond, timeout_s: float = 10.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        win.update()
        if cond():
            return
        time.sleep(0.03)
    raise AssertionError("Timed out waiting for Desktop UI condition")


def test_desktop_gui_end_to_end():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        src_pdf = tmp_dir / "de_bai_tap.pdf"
        build_two_page_homework_pdf(src_pdf)

        win = PdfInkEraserWindow()
        win.withdraw()  # Keep hidden during automated verification
        try:
            win.update()

            # 1. Open PDF
            win.open_file(str(src_pdf))
            _pump_until(win, lambda: win._session is not None and not win._busy, timeout_s=15.0)
            assert len(win._session.pages) == 2

            # Wait for auto-detect preview on Page 1
            _pump_until(
                win,
                lambda: win._get_page_memory(0).last_stats is not None,
                timeout_s=10.0,
            )
            pm0 = win._get_page_memory(0)
            assert pm0.last_stats.ink_pixels > 1000

            # 2. Auto-clean Page 1
            win._auto_clean_current_page()
            _pump_until(win, lambda: not win._busy and len(pm0.undo_stack) == 1, timeout_s=10.0)
            cleaned_snapshot = pm0.work_bgr.copy()
            assert not np.array_equal(cleaned_snapshot, pm0.orig_bgr)
            assert win._session.pages[0].edited is True

            # 3. Undo & Redo on Page 1
            win._perform_undo()
            win.update()
            assert np.array_equal(pm0.work_bgr, pm0.orig_bgr)
            assert win._session.pages[0].edited is False

            win._perform_redo()
            win.update()
            assert np.array_equal(pm0.work_bgr, cleaned_snapshot)
            assert win._session.pages[0].edited is True

            # 4. Restore Lasso on Page 1 (bring back a small spot)
            win._commit_manual_restore(
                "restore_lasso",
                [(550.0, 310.0), (750.0, 310.0), (750.0, 380.0), (550.0, 380.0)],
            )
            win.update()
            assert len(pm0.undo_stack) == 2

            # 5. Switch to Page 2, test manual lasso erase + undo
            win._select_page(1)
            win.update()
            pm1 = win._get_page_memory(1)
            win._commit_manual_erase(
                "lasso",
                [(620.0, 1310.0), (1060.0, 1310.0), (1060.0, 1420.0), (620.0, 1420.0)],
            )
            win.update()
            assert len(pm1.undo_stack) == 1
            assert not np.array_equal(pm1.work_bgr, pm1.orig_bgr)

            win._perform_undo()
            win.update()
            assert np.array_equal(pm1.work_bgr, pm1.orig_bgr)

            # 5b. Smart Lasso (only_detected=True) on Page 2 around a detected region
            _pump_until(win, lambda: pm1.last_stats is not None, timeout_s=10.0)
            bx, by, bw, bh = pm1.last_stats.bboxes[0]
            win._commit_manual_erase(
                "lasso",
                [
                    (float(bx - 5), float(by - 5)),
                    (float(bx + bw + 5), float(by - 5)),
                    (float(bx + bw + 5), float(by + bh + 5)),
                    (float(bx - 5), float(by + bh + 5)),
                ],
                only_detected=True,
            )
            win.update()
            assert len(pm1.undo_stack) == 1
            assert not np.array_equal(pm1.work_bgr, pm1.orig_bgr)
            win._perform_undo()
            win.update()
            assert np.array_equal(pm1.work_bgr, pm1.orig_bgr)

            # 6. Compare original toggle
            win._toggle_compare_original()
            assert win._compare_held is True
            win._toggle_compare_original()
            assert win._compare_held is False

            # 7. Batch auto-clean all + undo batch
            win._auto_clean_all_pages()
            _pump_until(win, lambda: not win._busy and win._session.has_batch_backup, timeout_s=15.0)
            assert all(p.edited for p in win._session.pages)

            win._undo_batch_clean()
            win.update()
            assert win._session.has_batch_backup is False

            # 8. Run clean again and export PDF
            win._auto_clean_all_pages()
            _pump_until(win, lambda: not win._busy and win._session.has_batch_backup, timeout_s=15.0)

            out_pdf = tmp_dir / "de_bai_tap_sach.pdf"
            export_pages_to_pdf(win._session.get_export_entries(), out_pdf, quality_mode="high")
            assert out_pdf.exists()
            doc = fitz.open(str(out_pdf))
            assert doc.page_count == 2
            doc.close()

            print("ALL DESKTOP GUI E2E TESTS PASSED!")
        finally:
            win._on_close()


if __name__ == "__main__":
    test_desktop_gui_end_to_end()
