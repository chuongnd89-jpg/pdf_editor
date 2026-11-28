"""Computer-vision handwriting ink detection and natural paper reconstruction.

Designed specifically for photographed/scanned homework worksheets where:
- Printed questions, lines, tables, and diagrams use BLACK or BLUE ink.
- Student answers are handwritten in PURPLE / VIOLET ink (with optional presets
  for wider violet-blue, red pen marks, all colored pens, or eyedropper-sampled hue).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np


INK_PRESETS: Dict[str, str] = {
    "purple": "Mực tím (bảo vệ mực đen & xanh)",
    "purple_wide": "Mực tím + Tím xanh",
    "purple_red": "Mực tím + Bút đỏ",
    "all_color": "Mọi mực màu (chỉ giữ mực đen)",
    "pencil": "Bút chì / Nét viết tay (đề đen trắng)",
    "custom": "Màu tùy chọn (Chấm màu)",
}


@dataclass
class DetectionStats:
    """Summary of detected ink regions on a page."""

    ink_pixels: int
    total_pixels: int
    coverage_percent: float
    region_count: int
    bboxes: List[Tuple[int, int, int, int]]


def estimate_paper_background(img_bgr: np.ndarray) -> np.ndarray:
    """Estimate smooth local paper illumination/color, ignoring dark ink strokes.

    Works on downscaled image for speed (~3-8 ms) and smoothly interpolates back
    to full resolution so warm/cool lighting shifts and shadows are neutralized.
    """
    h, w = img_bgr.shape[:2]
    scale = 0.25 if max(h, w) > 800 else 0.5
    small_w = max(32, int(round(w * scale)))
    small_h = max(32, int(round(h * scale)))
    small = cv2.resize(img_bgr, (small_w, small_h), interpolation=cv2.INTER_AREA)

    # Large morphological closing bridges text & handwriting strokes up to ~70-90px
    k_size = max(13, int(round(min(small_h, small_w) / 28)))
    if k_size % 2 == 0:
        k_size += 1
    k_size = min(31, k_size)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_size, k_size))
    closed = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel)

    # Smooth out remaining texture while keeping lighting gradients accurate
    blur_k = max(9, k_size // 2 * 2 + 1)
    bg_small = cv2.GaussianBlur(closed, (blur_k, blur_k), 0)
    bg_full = cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_LINEAR)
    return np.maximum(bg_full, 24).astype(np.uint8)


def _compute_normalized_metrics(
    img_bgr: np.ndarray,
    bg_bgr: np.ndarray,
) -> Dict[str, np.ndarray]:
    """Compute lighting-invariant paper-relative reflectance and color features."""
    rel = np.clip(
        img_bgr.astype(np.float32) / np.maximum(bg_bgr.astype(np.float32), 24.0),
        0.0,
        1.0,
    )
    rel_b = rel[:, :, 0]
    rel_g = rel[:, :, 1]
    rel_r = rel[:, :, 2]

    mx = np.maximum(np.maximum(rel_r, rel_g), rel_b)
    mn = np.minimum(np.minimum(rel_r, rel_g), rel_b)
    chroma = mx - mn
    sat = chroma / np.maximum(mx, 1e-4)
    darkness = 1.0 - mn

    rel_u8 = np.clip(rel * 255.0, 0, 255).astype(np.uint8)
    hsv = cv2.cvtColor(rel_u8, cv2.COLOR_BGR2HSV)
    hue_cv = hsv[:, :, 0]  # 0..179 (2 degrees per unit)

    return {
        "rel": rel,
        "rel_b": rel_b,
        "rel_g": rel_g,
        "rel_r": rel_r,
        "mx": mx,
        "mn": mn,
        "chroma": chroma,
        "sat": sat,
        "darkness": darkness,
        "hue_cv": hue_cv,
    }


def sample_ink_color(img_bgr: np.ndarray, x: int, y: int, radius: int = 4) -> Dict[str, float]:
    """Sample ink hue/saturation around (x, y) relative to local paper background."""
    h, w = img_bgr.shape[:2]
    x0 = max(0, x - radius)
    x1 = min(w, x + radius + 1)
    y0 = max(0, y - radius)
    y1 = min(h, y + radius + 1)

    # Estimate paper color in a wider neighborhood around the click
    pad = 48
    px0 = max(0, x - pad)
    px1 = min(w, x + pad + 1)
    py0 = max(0, y - pad)
    py1 = min(h, y + pad + 1)
    patch_bg = estimate_paper_background(img_bgr[py0:py1, px0:px1])
    local_bg = patch_bg[(y0 - py0):(y1 - py0), (x0 - px0):(x1 - px0)]
    local_img = img_bgr[y0:y1, x0:x1]

    m = _compute_normalized_metrics(local_img, local_bg)
    # Pick pixels with highest chroma & sufficient darkness inside the sampled window
    score = m["chroma"] * 1.5 + m["darkness"] * 0.5
    best_flat = int(np.argmax(score))
    by, bx = np.unravel_index(best_flat, score.shape)

    # Weight top chromatic pixels near the peak
    thresh = max(0.05, float(m["chroma"][by, bx]) * 0.55)
    sel = m["chroma"] >= thresh
    if not np.any(sel):
        sel = np.ones_like(m["chroma"], dtype=bool)

    rel_b = float(np.median(m["rel_b"][sel]))
    rel_g = float(np.median(m["rel_g"][sel]))
    rel_r = float(np.median(m["rel_r"][sel]))

    sample_u8 = np.uint8([[[int(rel_b * 255), int(rel_g * 255), int(rel_r * 255)]]])
    hue_deg = float(cv2.cvtColor(sample_u8, cv2.COLOR_BGR2HSV)[0, 0, 0]) * 2.0

    rgb_px = img_bgr[max(0, min(h - 1, y0 + by)), max(0, min(w - 1, x0 + bx))]
    hex_color = "#{:02X}{:02X}{:02X}".format(int(rgb_px[2]), int(rgb_px[1]), int(rgb_px[0]))

    return {
        "hue_deg": round(hue_deg, 1),
        "chroma": round(float(np.median(m["chroma"][sel])), 3),
        "saturation": round(float(np.median(m["sat"][sel])), 3),
        "hex": hex_color,
    }


def detect_ink_mask(
    img_bgr: np.ndarray,
    preset: str = "purple",
    sensitivity: float = 0.55,
    halo_px: int = 2,
    custom_hue_deg: Optional[float] = None,
    hue_tolerance_deg: float = 24.0,
) -> Tuple[np.ndarray, DetectionStats]:
    """Detect handwritten ink strokes while protecting black & printed blue ink.

    Returns (mask_u8, stats) where mask_u8 is 0 or 255 with shape (H, W).
    """
    sens = float(np.clip(sensitivity, 0.0, 1.0))
    halo = int(np.clip(halo_px, 0, 6))
    bg_bgr = estimate_paper_background(img_bgr)
    m = _compute_normalized_metrics(img_bgr, bg_bgr)

    rel_r = m["rel_r"]
    rel_g = m["rel_g"]
    rel_b = m["rel_b"]
    chroma = m["chroma"]
    sat = m["sat"]
    darkness = m["darkness"]
    hue_cv = m["hue_cv"]
    mx = m["mx"]

    # Thresholds scaled smoothly by sensitivity (0.0 conservative .. 1.0 sensitive)
    core_chroma = 0.12 - 0.065 * sens          # ~0.084 at 0.55
    core_sat = 0.24 - 0.11 * sens              # ~0.180 at 0.55
    core_dark = 0.10 - 0.055 * sens            # ~0.070 at 0.55

    fringe_chroma = max(0.028, core_chroma * 0.45)
    fringe_sat = max(0.08, core_sat * 0.45)
    fringe_dark = max(0.03, core_dark * 0.45)

    # Protect black / dark-neutral printed ink and clear printed blue ink from blind halo
    # Also require meaningful absolute chroma on dark pixels so JPEG/lens fringe on B&W text never triggers
    black_protect = (
        ((mx < 0.32) & (sat < 0.24))
        | ((mx < 0.45) & (chroma < 0.085))
        | ((darkness > 0.68) & (chroma < 0.095))
    )
    blue_protect = (rel_b > rel_g + 0.04) & (rel_g > rel_r + 0.025) & (chroma > 0.08)

    rg_dip = rel_r - rel_g
    bg_dip = rel_b - rel_g

    if preset == "purple":
        # Classic purple/violet/magenta ink:
        # Green is strictly absorbed more than BOTH Red and Blue (rg_dip > 0 & bg_dip > 0),
        # cleanly separating purple from printed blue (where R <= G < B => rg_dip <= 0).
        min_rg = 0.038 - 0.022 * sens
        min_bg = 0.045 - 0.025 * sens
        hue_ok = (hue_cv >= 122) & (hue_cv <= 169)
        core = (
            hue_ok
            & (rg_dip > min_rg)
            & (bg_dip > min_bg)
            & (chroma > core_chroma)
            & (sat > core_sat)
            & (darkness > core_dark)
            & (~black_protect)
        )
        fringe = (
            (hue_cv >= 119)
            & (hue_cv <= 172)
            & (rg_dip > 0.004)
            & (bg_dip > 0.012)
            & (chroma > fringe_chroma)
            & (sat > fringe_sat)
            & (darkness > fringe_dark)
            & (~black_protect)
        )

    elif preset == "purple_wide":
        # Includes blue-leaning violet fountain pens while still rejecting cyan/sky-blue
        min_rg = 0.012 - 0.018 * sens
        min_bg = 0.050 - 0.025 * sens
        hue_ok = (hue_cv >= 117) & (hue_cv <= 170)
        core = (
            hue_ok
            & (rg_dip > min_rg)
            & (bg_dip > min_bg)
            & (chroma > core_chroma)
            & (sat > core_sat)
            & (darkness > core_dark)
            & (~black_protect)
        )
        fringe = (
            (hue_cv >= 115)
            & (hue_cv <= 172)
            & (rg_dip > -0.015)
            & (bg_dip > 0.015)
            & (chroma > fringe_chroma)
            & (sat > fringe_sat)
            & (darkness > fringe_dark)
            & (~black_protect)
        )

    elif preset == "purple_red":
        # Purple handwriting + teacher's red/pink pen corrections
        min_rg = 0.035 - 0.020 * sens
        purple_hue = (hue_cv >= 122) & (hue_cv <= 169)
        purple_core = purple_hue & (rg_dip > min_rg) & (bg_dip > min_rg)

        red_hue = (hue_cv >= 165) | (hue_cv <= 13)
        red_excess = rel_r - np.maximum(rel_g, rel_b)
        red_core = red_hue & (red_excess > (0.07 - 0.035 * sens))

        core = (
            (purple_core | red_core)
            & (chroma > core_chroma)
            & (sat > core_sat)
            & (darkness > core_dark)
            & (~black_protect)
        )
        fringe = (
            ((hue_cv >= 119) | (hue_cv <= 16))
            & ((rg_dip > 0.004) | (red_excess > 0.02))
            & (chroma > fringe_chroma)
            & (sat > fringe_sat)
            & (darkness > fringe_dark)
            & (~black_protect)
        )

    elif preset == "all_color":
        # For pure B&W printed worksheets: remove ALL colored pens, keep black/gray
        core = (
            (chroma > core_chroma)
            & (sat > core_sat)
            & (darkness > core_dark)
            & (~black_protect)
        )
        fringe = (
            (chroma > fringe_chroma)
            & (sat > fringe_sat)
            & (darkness > fringe_dark)
            & (~black_protect)
        )

    elif preset == "pencil":
        # Grayscale / pencil handwriting on B&W printed worksheets:
        # 1. Protect horizontal ruled lines & solid illustration boxes/badges.
        # 2. Measure uniform printed font height (font_h) and printed-text row bands on RAW strokes
        #    so uniform printed characters (e.g., 'C Write.', 'Is he listening?') are preserved.
        # 3. Bridge vertical 1-2px ruled-line cuts on remaining strokes to detect tall/irregular handwriting.
        h, w = img_bgr.shape[:2]
        gray_img = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        gray_bg = cv2.cvtColor(bg_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        rel_gray = np.clip(gray_img / np.maximum(gray_bg, 24.0), 0.0, 1.0)

        ink_thr = 0.76 + 0.08 * sens
        dark_all = (rel_gray < ink_thr).astype(np.uint8) * 255

        horiz_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(21, w // 30), 1))
        ruled_lines = cv2.morphologyEx(dark_all, cv2.MORPH_OPEN, horiz_k)
        ruled_protect = cv2.dilate(ruled_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))

        closed_blocks = cv2.morphologyEx(
            (rel_gray < 0.72).astype(np.uint8) * 255,
            cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)),
        )
        num_l, labels, stats, _ = cv2.connectedComponentsWithStats(closed_blocks, connectivity=8)
        dense_blocks = np.zeros((h, w), dtype=np.uint8)
        for cid in range(1, num_l):
            _, _, bw, bh, area = stats[cid]
            fill_ratio = area / max(1, bw * bh)
            comp = labels == cid
            med_rel = float(np.median(rel_gray[comp]))
            if (bw > 38 and bh > 38 and fill_ratio > 0.48) or (
                bw >= 16 and bh >= 16 and fill_ratio > 0.58 and med_rel < 0.45
            ):
                dense_blocks[comp] = 255
        dense_blocks = cv2.dilate(
            dense_blocks, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        )

        # Raw candidate strokes (prior to vertical bridging) for accurate printed font estimation
        cand = ((rel_gray < ink_thr) & (ruled_lines == 0) & (dense_blocks == 0)).astype(np.uint8) * 255
        num_raw, raw_lbl, raw_st, _ = cv2.connectedComponentsWithStats(cand, connectivity=8)

        min_font_h = max(9.0, h * 0.011)
        max_font_h = max(20.0, h * 0.025)
        glyph_hs = [
            raw_st[cid, cv2.CC_STAT_HEIGHT]
            for cid in range(1, num_raw)
            if min_font_h <= raw_st[cid, cv2.CC_STAT_HEIGHT] <= max_font_h
            and 2 <= raw_st[cid, cv2.CC_STAT_WIDTH] <= max_font_h * 1.4
            and raw_st[cid, cv2.CC_STAT_AREA] >= 10
        ]
        font_h = float(np.median(glyph_hs)) if glyph_hs else max(13.0, h * 0.015)

        row_counts = np.zeros(h, dtype=np.int32)
        printed_glyph_mask = np.zeros((h, w), dtype=np.uint8)
        raw_uniform_ids = []
        for cid in range(1, num_raw):
            _, by, bw, bh, area = raw_st[cid]
            if (0.45 * font_h <= bh <= 1.95 * font_h) and (bw <= 2.8 * font_h) and area >= 8:
                comp = raw_lbl == cid
                if float(np.percentile(rel_gray[comp], 25)) < 0.58:
                    raw_uniform_ids.append((cid, by, bh))
                    row_counts[by : by + bh] += 1

        printed_row_band = row_counts >= 4
        for cid, by, bh in raw_uniform_ids:
            if np.any(printed_row_band[by : by + bh]):
                printed_glyph_mask[raw_lbl == cid] = 255

        cand_non_printed = cv2.bitwise_and(cand, cv2.bitwise_not(printed_glyph_mask))
        bridged = cv2.dilate(cand_non_printed, np.ones((7, 1), dtype=np.uint8))
        num_c, c_lbl, c_st, _ = cv2.connectedComponentsWithStats(bridged, connectivity=8)

        handwriting = np.zeros((h, w), dtype=np.uint8)
        tall_thresh = (2.35 - 0.45 * sens) * font_h
        for cid in range(1, num_c):
            _, by, bw, bh, area = c_st[cid]
            if area < 12:
                continue
            on_printed_row = bool(np.any(printed_row_band[by : by + bh]))
            if bh >= tall_thresh or (not on_printed_row and (bw >= 2.4 * font_h or area >= font_h * font_h * 2.0)):
                handwriting[c_lbl == cid] = 255
            else:
                comp = c_lbl == cid
                if float(np.median(rel_gray[comp])) > 0.50 and not on_printed_row:
                    handwriting[comp] = 255

        handwriting = cv2.bitwise_and(cand_non_printed, handwriting)
        if halo > 0:
            k_h = halo * 2 + 1
            handwriting = cv2.dilate(
                handwriting, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_h, k_h))
            )
            handwriting = cv2.bitwise_and(handwriting, cv2.bitwise_not(ruled_protect))
            handwriting = cv2.bitwise_and(handwriting, cv2.bitwise_not(dense_blocks))
            handwriting = cv2.bitwise_and(handwriting, cv2.bitwise_not(printed_glyph_mask))

        return handwriting, _compute_region_stats(handwriting)

    elif preset == "custom" and custom_hue_deg is not None:
        target_cv = (float(custom_hue_deg) % 360.0) / 2.0
        tol_cv = max(6.0, float(hue_tolerance_deg) / 2.0)
        hue_f = hue_cv.astype(np.float32)
        diff = np.abs(hue_f - target_cv)
        circ_diff = np.minimum(diff, 180.0 - diff)

        core = (
            (circ_diff <= tol_cv)
            & (chroma > core_chroma)
            & (sat > core_sat)
            & (darkness > core_dark)
            & (~black_protect)
        )
        fringe = (
            (circ_diff <= (tol_cv + 6.0))
            & (chroma > fringe_chroma)
            & (sat > fringe_sat)
            & (darkness > fringe_dark)
            & (~black_protect)
        )
    else:
        # Fallback to default purple
        return detect_ink_mask(img_bgr, preset="purple", sensitivity=sensitivity, halo_px=halo_px)

    core_u8 = core.astype(np.uint8) * 255

    # Remove tiny isolated 1-2px sensor/JPEG speckles unless near real strokes
    core_u8 = _prune_isolated_speckles(core_u8, chroma, min_area=3, proximity_px=22)

    if not np.any(core_u8):
        empty = np.zeros(img_bgr.shape[:2], dtype=np.uint8)
        return empty, DetectionStats(0, img_bgr.shape[0] * img_bgr.shape[1], 0.0, 0, [])

    # Hysteresis growth: expand core into adjacent anti-aliased fringe pixels
    grow_radius = max(2, halo + 2)
    k_grow = grow_radius * 2 + 1
    kernel_grow = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_grow, k_grow))
    near_core = cv2.dilate(core_u8, kernel_grow) > 0
    combined = (core_u8 > 0) | (fringe & near_core)

    # Optional morphological halo polish (never touching protected black or blue printed text!)
    if halo > 0:
        k_halo = halo * 2 + 1
        kernel_halo = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_halo, k_halo))
        dilated = cv2.dilate(combined.astype(np.uint8) * 255, kernel_halo) > 0
        if preset in {"purple", "purple_wide", "purple_red"}:
            not_printed_ink = (~black_protect) & (~blue_protect) & (darkness < 0.45)
        else:
            not_printed_ink = (~black_protect) & (darkness < 0.45)
        combined = combined | (dilated & not_printed_ink)

    mask_u8 = (combined.astype(np.uint8)) * 255

    # Compute grouped handwriting region bounding boxes for UI summary
    stats = _compute_region_stats(mask_u8)
    return mask_u8, stats


def _prune_isolated_speckles(
    core_u8: np.ndarray,
    chroma: np.ndarray,
    min_area: int = 3,
    proximity_px: int = 22,
) -> np.ndarray:
    """Drop tiny low-chroma noise dots far from strokes in O(1) vectorized numpy."""
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(core_u8, connectivity=8)
    if num_labels <= 1:
        return core_u8

    areas = stats[:, cv2.CC_STAT_AREA]
    is_anchor = areas > min_area
    is_anchor[0] = False

    if np.all(is_anchor[1:]):
        return core_u8

    anchor_mask = np.where(is_anchor[labels], np.uint8(255), np.uint8(0))
    k = proximity_px * 2 + 1
    near_anchor = cv2.dilate(
        anchor_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    ) > 0

    valid_small_pixels = (labels > 0) & (near_anchor | (chroma > 0.28))
    hit_ids = np.unique(labels[valid_small_pixels])

    keep_id = is_anchor.copy()
    keep_id[hit_ids] = True
    keep_id[0] = False
    return np.where(keep_id[labels], np.uint8(255), np.uint8(0))


def _compute_region_stats(mask_u8: np.ndarray) -> DetectionStats:
    """Group nearby ink strokes into logical answer-cluster bounding boxes."""
    h, w = mask_u8.shape[:2]
    ink_pixels = int(np.count_nonzero(mask_u8))
    total_pixels = int(h * w)
    coverage = round((ink_pixels / max(1, total_pixels)) * 100.0, 2)

    if ink_pixels == 0:
        return DetectionStats(0, total_pixels, 0.0, 0, [])

    # Merge nearby pen strokes in the same word/answer line
    merge_w = max(15, int(round(w * 0.015)))
    merge_h = max(9, int(round(h * 0.008)))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (merge_w, merge_h))
    grouped = cv2.dilate(mask_u8, kernel)

    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(grouped, connectivity=8)
    bboxes: List[Tuple[int, int, int, int]] = []
    for cid in range(1, num_labels):
        x = int(stats[cid, cv2.CC_STAT_LEFT])
        y = int(stats[cid, cv2.CC_STAT_TOP])
        bw = int(stats[cid, cv2.CC_STAT_WIDTH])
        bh = int(stats[cid, cv2.CC_STAT_HEIGHT])
        if bw * bh >= 16:
            bboxes.append((x, y, bw, bh))

    return DetectionStats(
        ink_pixels=ink_pixels,
        total_pixels=total_pixels,
        coverage_percent=coverage,
        region_count=len(bboxes),
        bboxes=bboxes,
    )


def erase_mask_with_paper_fill(
    img_bgr: np.ndarray,
    mask_u8: np.ndarray,
    fill_mode: str = "paper",
    protect_other_ink: bool = True,
) -> np.ndarray:
    """Erase pixels inside mask_u8 using seamless local paper reconstruction or white.

    When protect_other_ink=True (default for auto-detect), non-masked dark/colored
    printed text is masked out of the background interpolation source so adjacent
    printed letters never smear into erased areas.
    """
    if not np.any(mask_u8):
        return img_bgr.copy()

    out = img_bgr.copy()
    mask_bool = mask_u8 > 0

    if fill_mode == "white":
        out[mask_bool] = (255, 255, 255)
        return out

    h, w = img_bgr.shape[:2]
    bg_bgr = estimate_paper_background(img_bgr)
    clean_source = img_bgr.copy()

    if protect_other_ink:
        m = _compute_normalized_metrics(img_bgr, bg_bgr)
        other_ink = (m["darkness"] > 0.16) | (m["chroma"] > 0.08)
        clean_source[other_ink] = bg_bgr[other_ink]

    clean_source[mask_bool] = bg_bgr[mask_bool]

    # Measure subtle local paper grain std from pure paper pixels (subsampled for speed)
    pure_paper = (~mask_bool)
    if protect_other_ink:
        pure_paper = pure_paper & (~other_ink)

    # Downscaled Telea inpainting on pure-paper source gives fast, smooth shadow continuity
    scale = 0.25 if max(h, w) > 800 else 0.5
    sw = max(16, int(round(w * scale)))
    sh = max(16, int(round(h * scale)))

    src_small = cv2.resize(clean_source, (sw, sh), interpolation=cv2.INTER_AREA)
    mask_small = cv2.resize(mask_u8, (sw, sh), interpolation=cv2.INTER_NEAREST)
    if np.any(mask_small):
        inpainted_small = cv2.inpaint(src_small, mask_small, 5, cv2.INPAINT_TELEA)
        inpainted_full = cv2.resize(inpainted_small, (w, h), interpolation=cv2.INTER_LINEAR)
    else:
        inpainted_full = bg_bgr

    # Restrict expensive blending and grain math strictly to bounding box of mask
    bx, by, bw, bh = cv2.boundingRect(mask_u8)
    px0 = max(0, bx - 2)
    py0 = max(0, by - 2)
    px1 = min(w, bx + bw + 2)
    py1 = min(h, by + bh + 2)

    sub_mask = mask_u8[py0:py1, px0:px1]
    sub_mask_bool = sub_mask > 0
    sub_orig = img_bgr[py0:py1, px0:px1]
    sub_fill = inpainted_full[py0:py1, px0:px1].astype(np.float32)

    pure_sample = pure_paper[::4, ::4]
    if np.count_nonzero(pure_sample) > 80:
        diff_sub = (
            img_bgr[::4, ::4].astype(np.float32) - bg_bgr[::4, ::4].astype(np.float32)
        )
        paper_std = float(np.clip(np.std(diff_sub[pure_sample]) * 0.45, 0.0, 2.5))
    else:
        paper_std = 1.0

    if paper_std > 0.25:
        rng = np.random.default_rng(seed=42)
        noise = rng.normal(0.0, paper_std, size=(py1 - py0, px1 - px0, 1)).astype(np.float32)
        sub_fill = np.clip(sub_fill + noise, 0, 255)

    if protect_other_ink:
        feather_target = (~sub_mask_bool) & (~other_ink[py0:py1, px0:px1])
    else:
        feather_target = ~sub_mask_bool

    blurred = cv2.GaussianBlur(sub_mask.astype(np.float32) / 255.0, (3, 3), 0.7)
    alpha = np.where(sub_mask_bool, 1.0, np.where(feather_target, blurred * 0.4, 0.0))[..., None]

    blended = sub_fill * alpha + sub_orig.astype(np.float32) * (1.0 - alpha)
    out[py0:py1, px0:px1] = np.clip(blended, 0, 255).astype(np.uint8)
    return out


def erase_region_patch(
    img_bgr: np.ndarray,
    region_mask_u8: np.ndarray,
    bbox: Tuple[int, int, int, int],
    fill_mode: str = "paper",
) -> Tuple[Tuple[int, int, int, int], np.ndarray]:
    """Erase a localized manual selection (lasso, rect, brush) and return cropped patch.

    Pads around bbox so paper tone & shadow gradients outside the selection are
    sampled accurately without smearing nearby black/blue printed characters.
    Returns ((px, py, pw, ph), patch_bgr).
    """
    h, w = img_bgr.shape[:2]
    x, y, bw, bh = bbox
    x = max(0, min(w - 1, x))
    y = max(0, min(h - 1, y))
    x2 = max(x + 1, min(w, x + bw))
    y2 = max(y + 1, min(h, y + bh))

    pad = 40
    px0 = max(0, x - pad)
    py0 = max(0, y - pad)
    px1 = min(w, x2 + pad)
    py1 = min(h, y2 + pad)

    crop_img = img_bgr[py0:py1, px0:px1]
    crop_mask = region_mask_u8[py0:py1, px0:px1]

    erased_crop = erase_mask_with_paper_fill(
        crop_img,
        crop_mask,
        fill_mode=fill_mode,
        protect_other_ink=True,
    )

    # Return only the exact changed region (plus 2px feather margin)
    fx0 = max(0, x - 2)
    fy0 = max(0, y - 2)
    fx1 = min(w, x2 + 2)
    fy1 = min(h, y2 + 2)

    patch = erased_crop[(fy0 - py0):(fy1 - py0), (fx0 - px0):(fx1 - px0)]
    return (fx0, fy0, fx1 - fx0, fy1 - fy0), patch
