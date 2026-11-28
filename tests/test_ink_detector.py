"""Tests for core ink detection, natural paper fill, and PDF round-trip."""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

import cv2
import fitz
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.ink_detector import (  # noqa: E402
    detect_ink_mask,
    erase_mask_with_paper_fill,
    erase_region_patch,
    sample_ink_color,
)
from core.pdf_handler import export_pages_to_pdf, render_pdf_to_pages  # noqa: E402


def _make_synthetic_photographed_worksheet(width: int = 1600, height: int = 2200):
    """Build a realistic phone-photo worksheet with ground-truth masks."""
    # Uneven lighting: warm yellow-cream top-left to cool dim shadow bottom-right
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    nx = xx / width
    ny = yy / height

    bg_r = 242.0 - 26.0 * nx - 22.0 * ny
    bg_g = 236.0 - 22.0 * nx - 24.0 * ny
    bg_b = 220.0 - 8.0 * nx - 16.0 * ny
    paper = np.stack([bg_b, bg_g, bg_r], axis=-1)

    rng = np.random.default_rng(123)
    paper = np.clip(paper + rng.normal(0.0, 1.8, size=paper.shape), 0, 255).astype(np.uint8)

    img = paper.copy()
    black_gt = np.zeros((height, width), dtype=np.uint8)
    blue_gt = np.zeros((height, width), dtype=np.uint8)
    purple_gt = np.zeros((height, width), dtype=np.uint8)

    def draw_ink(mask_gt, func, color_bgr, *args, **kwargs):
        layer = np.zeros((height, width), dtype=np.uint8)
        func(layer, *args, color=255, **kwargs)
        sel = layer > 0
        # Alpha blend slightly to emulate realistic ink absorption + anti-aliasing
        alpha = (layer[sel].astype(np.float32) / 255.0)[:, None]
        col = np.array(color_bgr, dtype=np.float32)[None, :]
        img[sel] = np.clip(col * alpha + img[sel].astype(np.float32) * (1.0 - alpha), 0, 255).astype(
            np.uint8
        )
        mask_gt[layer > 128] = 255

    # Printed BLUE headings, box, and different blue shades (BGR!)
    draw_ink(
        blue_gt,
        cv2.putText,
        (205, 95, 22),  # Royal blue
        text="PHIEU BAI TAP TOAN - TUAN 12",
        org=(140, 160),
        fontFace=cv2.FONT_HERSHEY_DUPLEX,
        fontScale=1.6,
        thickness=3,
        lineType=cv2.LINE_AA,
    )
    draw_ink(
        blue_gt,
        cv2.rectangle,
        (225, 130, 35),  # Bright cyan-blue box
        pt1=(110, 210),
        pt2=(1480, 560),
        thickness=4,
    )
    draw_ink(
        blue_gt,
        cv2.putText,
        (135, 55, 25),  # Deep navy blue
        text="Bai 1: Tinh gia tri bieu thuc sau:",
        org=(140, 280),
        fontFace=cv2.FONT_HERSHEY_SIMPLEX,
        fontScale=1.2,
        thickness=3,
        lineType=cv2.LINE_AA,
    )

    # Printed BLACK text, table, and dotted fill-in lines
    draw_ink(
        black_gt,
        cv2.putText,
        (32, 34, 35),
        text="a) 245 + 18 x 5 = ..........................",
        org=(160, 360),
        fontFace=cv2.FONT_HERSHEY_SIMPLEX,
        fontScale=1.1,
        thickness=2,
        lineType=cv2.LINE_AA,
    )
    draw_ink(
        black_gt,
        cv2.putText,
        (38, 38, 40),
        text="b) 1020 - 450 : 9 = ........................",
        org=(160, 470),
        fontFace=cv2.FONT_HERSHEY_SIMPLEX,
        fontScale=1.1,
        thickness=2,
        lineType=cv2.LINE_AA,
    )
    draw_ink(
        black_gt,
        cv2.putText,
        (28, 30, 32),
        text="Bai 2: Dien so thich hop vao o trong:",
        org=(140, 680),
        fontFace=cv2.FONT_HERSHEY_SIMPLEX,
        fontScale=1.2,
        thickness=3,
        lineType=cv2.LINE_AA,
    )
    draw_ink(
        black_gt,
        cv2.rectangle,
        (35, 35, 38),
        pt1=(160, 740),
        pt2=(1420, 1250),
        thickness=3,
    )

    # Handwritten PURPLE answers in multiple shades (classic, dark violet, magenta-purple, blue-violet, pale)
    purple_shades = [
        (150, 48, 108),  # Classic Thien Long purple
        (125, 35, 92),   # Darker purple
        (162, 55, 145),  # Magenta-purple
        (165, 52, 78),   # Blue-violet pen
        (195, 130, 175), # Faded pale lavender stroke
    ]
    answers = [
        ("= 245 + 90 = 335", (560, 355), purple_shades[0], 3),
        ("= 1020 - 50 = 970", (585, 465), purple_shades[1], 3),
        ("x = 42 cm2", (260, 880), purple_shades[2], 3),
        ("Dap so: 185 hoc sinh.", (260, 1020), purple_shades[3], 3),
        ("Ghi chu nhat", (260, 1160), purple_shades[4], 2),
    ]
    for text, org, col, thick in answers:
        draw_ink(
            purple_gt,
            cv2.putText,
            col,
            text=text,
            org=org,
            fontFace=cv2.FONT_HERSHEY_SCRIPT_SIMPLEX,
            fontScale=1.3,
            thickness=thick,
            lineType=cv2.LINE_AA,
        )

    # Simulate realistic camera JPEG compression & minor lens softness
    img = cv2.GaussianBlur(img, (3, 3), 0.5)
    ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
    assert ok
    photo_img = cv2.imdecode(enc, cv2.IMREAD_COLOR)
    return photo_img, black_gt, blue_gt, purple_gt


def test_purple_detection_and_preservation():
    img, black_gt, blue_gt, purple_gt = _make_synthetic_photographed_worksheet()

    t0 = time.perf_counter()
    mask, stats = detect_ink_mask(img, preset="purple", sensitivity=0.55, halo_px=2)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    # Measure recall on non-overlapping purple handwriting pixels
    pure_purple = (purple_gt > 0) & (black_gt == 0) & (blue_gt == 0)
    purple_recall = np.count_nonzero((mask > 0) & pure_purple) / max(1, np.count_nonzero(pure_purple))

    # Measure false positives on black & blue printed ink (excluding direct overlaps with purple)
    pure_black = (black_gt > 0) & (purple_gt == 0)
    pure_blue = (blue_gt > 0) & (purple_gt == 0)
    black_fp = np.count_nonzero((mask > 0) & pure_black) / max(1, np.count_nonzero(pure_black))
    blue_fp = np.count_nonzero((mask > 0) & pure_blue) / max(1, np.count_nonzero(pure_blue))

    # Measure false positives on plain paper (> 5px away from purple)
    k_dil = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
    far_from_purple = cv2.dilate(purple_gt, k_dil) == 0
    plain_paper = far_from_purple & (black_gt == 0) & (blue_gt == 0)
    paper_fp = np.count_nonzero((mask > 0) & plain_paper) / max(1, np.count_nonzero(plain_paper))

    print(
        f"[Detect] time={elapsed_ms:.1f}ms | regions={stats.region_count} | "
        f"purple_recall={purple_recall:.3f} | black_fp={black_fp:.4f} | "
        f"blue_fp={blue_fp:.4f} | paper_fp={paper_fp:.5f}"
    )

    assert purple_recall >= 0.90, f"Purple recall too low: {purple_recall:.3f}"
    assert black_fp <= 0.02, f"Black printed ink damaged: {black_fp:.4f}"
    assert blue_fp <= 0.02, f"Blue printed ink damaged: {blue_fp:.4f}"
    assert paper_fp <= 0.002, f"Paper false positives too high: {paper_fp:.5f}"
    assert stats.region_count >= 3

    # Test natural paper reconstruction
    t1 = time.perf_counter()
    cleaned = erase_mask_with_paper_fill(img, mask, fill_mode="paper", protect_other_ink=True)
    erase_ms = (time.perf_counter() - t1) * 1000.0
    print(f"[Erase] time={erase_ms:.1f}ms")

    # Verify erased purple spots now match surrounding paper color closely (no bright white sticker)
    erased_vals = cleaned[pure_purple].astype(np.float32)
    assert np.mean(erased_vals) > 190.0, "Erased purple should be restored to paper brightness"

    # Re-running detect on cleaned page should detect almost zero purple ink left!
    mask_after, stats_after = detect_ink_mask(cleaned, preset="purple", sensitivity=0.55, halo_px=2)
    remaining_ratio = stats_after.ink_pixels / max(1, stats.ink_pixels)
    print(f"[After Clean] remaining_purple_ratio={remaining_ratio:.4f}")
    assert remaining_ratio < 0.04, f"Too much purple leftover: {remaining_ratio:.4f}"


def test_eyedropper_and_manual_patch_and_pdf_roundtrip():
    img, _, _, purple_gt = _make_synthetic_photographed_worksheet(1000, 1400)
    # Find a purple pixel to sample
    ys, xs = np.where(purple_gt > 0)
    assert len(xs) > 0
    sx, sy = int(xs[len(xs) // 2]), int(ys[len(ys) // 2])
    sample = sample_ink_color(img, sx, sy)
    print(f"[Eyedropper] sampled={sample}")
    assert 235.0 <= sample["hue_deg"] <= 345.0

    # Test custom hue preset with sampled hue
    mask_custom, stats_custom = detect_ink_mask(
        img,
        preset="custom",
        sensitivity=0.55,
        halo_px=2,
        custom_hue_deg=sample["hue_deg"],
        hue_tolerance_deg=28.0,
    )
    assert stats_custom.ink_pixels > 500

    # Test manual lasso/rect patch erasure
    region_mask = np.zeros(img.shape[:2], dtype=np.uint8)
    cv2.rectangle(region_mask, (240, 820), (620, 920), 255, -1)
    bbox, patch = erase_region_patch(img, region_mask, (240, 820, 380, 100), fill_mode="paper")
    assert patch.shape[0] > 100 and patch.shape[1] > 380

    # Test PDF render + export roundtrip
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        src_pdf = tmp_dir / "sample_homework.pdf"
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        ok, jpg_buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        assert ok
        page.insert_image(page.rect, stream=jpg_buf.tobytes())
        doc.save(str(src_pdf))
        doc.close()

        pages_dir = tmp_dir / "pages"
        specs = render_pdf_to_pages(src_pdf, pages_dir)
        assert len(specs) == 1
        assert abs(specs[0].pdf_width_pt - 595.0) < 1.0
        assert abs(specs[0].pdf_height_pt - 842.0) < 1.0

        orig_path = pages_dir / "page_0000_orig.png"
        loaded = cv2.imdecode(np.fromfile(str(orig_path), dtype=np.uint8), cv2.IMREAD_COLOR)
        m2, _ = detect_ink_mask(loaded, preset="purple", sensitivity=0.55, halo_px=2)
        cleaned2 = erase_mask_with_paper_fill(loaded, m2, fill_mode="paper")
        edited_path = pages_dir / "page_0000_edited.png"
        cv2.imencode(".png", cleaned2)[1].tofile(str(edited_path))

        out_pdf = tmp_dir / "cleaned_homework.pdf"
        export_pages_to_pdf([(edited_path, specs[0].pdf_width_pt, specs[0].pdf_height_pt)], out_pdf)
        assert out_pdf.exists() and out_pdf.stat().st_size > 10_000

        verify_doc = fitz.open(str(out_pdf))
        assert verify_doc.page_count == 1
        assert abs(verify_doc[0].rect.width - 595.0) < 1.0
        verify_doc.close()


if __name__ == "__main__":
    test_purple_detection_and_preservation()
    test_eyedropper_and_manual_patch_and_pdf_roundtrip()
    print("ALL CORE TESTS PASSED!")
