"""Document boundary detection, quadrilateral corner ordering, and perspective rectification.

Enables photographed paper worksheets (skewed, angled, on a desk or patterned tablecloth
background) to be automatically detected, cropped from the background, and flattened
(dewarped), with support for user manual 4-corner quad drawing and adjustments.
"""

from __future__ import annotations

from typing import Optional, Tuple

import cv2
import numpy as np


def order_corner_points(pts: np.ndarray) -> np.ndarray:
    """Order 4 points in consistent top-left, top-right, bottom-right, bottom-left order."""
    pts = pts.reshape(4, 2).astype(np.float32)
    rect = np.zeros((4, 2), dtype=np.float32)

    # Top-left has smallest sum (x + y), bottom-right has largest sum
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]
    rect[2] = pts[np.argmax(s)]

    # Top-right has smallest diff (y - x), bottom-left has largest diff
    diff = np.diff(pts, axis=1)
    rect[1] = pts[np.argmin(diff)]
    rect[3] = pts[np.argmax(diff)]

    return rect


def _find_best_quad_from_mask(
    mask_u8: np.ndarray,
    min_area: float,
) -> Optional[np.ndarray]:
    """Extract the largest 4-corner convex polygon from a binary foreground mask."""
    cnts, _ = cv2.findContours(mask_u8, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    cnts = sorted(cnts, key=cv2.contourArea, reverse=True)
    for c in cnts[:3]:
        area = cv2.contourArea(c)
        if area < min_area:
            continue
        hull = cv2.convexHull(c)
        peri = cv2.arcLength(hull, True)
        for eps in (0.015, 0.02, 0.03, 0.04, 0.05):
            approx = cv2.approxPolyDP(hull, eps * peri, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                return approx.reshape(4, 2).astype(np.float32)
    return None


def detect_document_corners(
    img_bgr: np.ndarray,
    min_area_ratio: float = 0.20,
) -> Optional[np.ndarray]:
    """Detect the 4 corners of a rectangular sheet of paper on a background.

    Combines paper-likelihood scoring (bright & low saturation after morphological closing)
    with structural edge-bridge cutting so patterned/checkered tablecloths are separated cleanly.
    Returns ordered 4 corners [[tl_x, tl_y], [tr_x, tr_y], [br_x, br_y], [bl_x, bl_y]],
    or None if no distinct document quad was found.
    """
    h, w = img_bgr.shape[:2]
    scale = 640.0 / max(h, w) if max(h, w) > 640 else 1.0
    sw = max(32, int(round(w * scale)))
    sh = max(32, int(round(h * scale)))
    small = cv2.resize(img_bgr, (sw, sh), interpolation=cv2.INTER_AREA)
    min_area_small = float(sw * sh) * min_area_ratio

    # 1. Close internal text & handwriting so the sheet becomes a uniform smooth region
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17))
    closed = cv2.morphologyEx(small, cv2.MORPH_CLOSE, k_close)

    # 2. Paper-likelihood score: bright AND neutral/low saturation
    hsv = cv2.cvtColor(closed, cv2.COLOR_BGR2HSV).astype(np.float32)
    paper_score = np.clip(hsv[:, :, 2] - 1.5 * hsv[:, :, 1], 0, 255).astype(np.uint8)
    _, paper_mask = cv2.threshold(paper_score, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)

    # 3. Cut thin bridges to adjacent bright background patches using edges on the closed image
    gray_c = cv2.GaussianBlur(cv2.cvtColor(closed, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    edges = cv2.Canny(gray_c, 25, 80)
    edges_dil = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
    mask_cut = cv2.bitwise_and(paper_mask, cv2.bitwise_not(edges_dil))
    mask_cut = cv2.morphologyEx(
        mask_cut, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    )

    quad_small = _find_best_quad_from_mask(mask_cut, min_area_small)
    if quad_small is None:
        # Fallback to uncut paper mask
        paper_clean = cv2.morphologyEx(
            paper_mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
        )
        quad_small = _find_best_quad_from_mask(paper_clean, min_area_small)

    if quad_small is None:
        return None

    quad_full = quad_small / scale
    quad_full[:, 0] = np.clip(quad_full[:, 0], 0, w - 1)
    quad_full[:, 1] = np.clip(quad_full[:, 1], 0, h - 1)
    return order_corner_points(quad_full)


def four_point_transform(img_bgr: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Rectify a 4-point quadrilateral patch into a top-down orthogonal image."""
    rect = order_corner_points(pts)
    (tl, tr, br, bl) = rect

    w_a = np.linalg.norm(br - bl)
    w_b = np.linalg.norm(tr - tl)
    max_w = max(int(round(max(w_a, w_b))), 32)

    h_a = np.linalg.norm(tr - br)
    h_b = np.linalg.norm(tl - bl)
    max_h = max(int(round(max(h_a, h_b))), 32)

    dst = np.array(
        [
            [0, 0],
            [max_w - 1, 0],
            [max_w - 1, max_h - 1],
            [0, max_h - 1],
        ],
        dtype=np.float32,
    )

    m = cv2.getPerspectiveTransform(rect, dst)
    warped = cv2.warpPerspective(
        img_bgr,
        m,
        (max_w, max_h),
        flags=cv2.INTER_LANCZOS4,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return warped


def auto_crop_document(
    img_bgr: np.ndarray,
    min_area_ratio: float = 0.20,
) -> Tuple[np.ndarray, Optional[np.ndarray]]:
    """Detect document on background and perspective-warp it into clean rectangular paper."""
    corners = detect_document_corners(img_bgr, min_area_ratio=min_area_ratio)
    if corners is None:
        return img_bgr.copy(), None

    warped = four_point_transform(img_bgr, corners)
    return warped, corners
