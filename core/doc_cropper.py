"""Document boundary detection, quadrilateral corner ordering, and perspective rectification.

Enables photographed paper worksheets (skewed, angled, on a desk/table background)
to be automatically detected, cropped from the background, and flattened (dewarped),
with support for user manual quad adjustments.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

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


def detect_document_corners(
    img_bgr: np.ndarray,
    min_area_ratio: float = 0.20,
) -> Optional[np.ndarray]:
    """Detect the 4 corners of a rectangular sheet of paper on a background.

    Returns ordered 4 corners as float32 array [[tl_x, tl_y], [tr_x, tr_y], [br_x, br_y], [bl_x, bl_y]]
    in original image coordinates, or None if no distinct document quad was found.
    """
    h, w = img_bgr.shape[:2]
    img_area = float(h * w)

    # Downscale for fast edge & contour processing
    scale = 640.0 / max(h, w) if max(h, w) > 640 else 1.0
    sw = max(32, int(round(w * scale)))
    sh = max(32, int(round(h * scale)))
    small = cv2.resize(img_bgr, (sw, sh), interpolation=cv2.INTER_AREA)

    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)

    # Strategy 1: Edge detection with dynamic Otsu thresholds
    high_thresh = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[0]
    low_thresh = max(10, high_thresh * 0.5)
    edges = cv2.Canny(blurred, low_thresh, high_thresh)

    # Bridge small gaps in paper borders
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    dilated_edges = cv2.dilate(edges, k, iterations=1)

    # Strategy 2: Adaptive/Otsu threshold on paper brightness (paper is usually significantly brighter than desk)
    _, thresh_bright = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)

    candidates = []

    for binary_map in (dilated_edges, thresh_bright):
        contours, _ = cv2.findContours(binary_map, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for c in contours:
            area = cv2.contourArea(c)
            if area < (img_area * (scale**2) * min_area_ratio):
                continue
            peri = cv2.arcLength(c, True)
            approx = cv2.approxPolyDP(c, 0.02 * peri, True)

            # Check if quad (4 corners) and convex
            if len(approx) == 4 and cv2.isContourConvex(approx):
                candidates.append((area, approx.reshape(4, 2)))
            elif len(approx) > 4:
                # If slightly curved, use minAreaRect convex hull approx
                hull = cv2.convexHull(c)
                hull_peri = cv2.arcLength(hull, True)
                hull_approx = cv2.approxPolyDP(hull, 0.025 * hull_peri, True)
                if len(hull_approx) == 4 and cv2.isContourConvex(hull_approx):
                    candidates.append((area, hull_approx.reshape(4, 2)))

    if not candidates:
        return None

    # Pick largest plausible quad candidate
    candidates.sort(key=lambda x: x[0], reverse=True)
    best_quad_small = candidates[0][1].astype(np.float32)

    # Map back to full-res original coordinates
    best_quad_full = best_quad_small / scale
    # Clamp within image bounds
    best_quad_full[:, 0] = np.clip(best_quad_full[:, 0], 0, w - 1)
    best_quad_full[:, 1] = np.clip(best_quad_full[:, 1], 0, h - 1)

    return order_corner_points(best_quad_full)


def four_point_transform(img_bgr: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Rectify a 4-point quadrilateral patch into a top-down orthogonal image."""
    rect = order_corner_points(pts)
    (tl, tr, br, bl) = rect

    # Width of new image is max of top and bottom edges
    w_a = np.linalg.norm(br - bl)
    w_b = np.linalg.norm(tr - tl)
    max_w = max(int(round(max(w_a, w_b))), 32)

    # Height of new image is max of left and right edges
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
    """Detect document on background and perspective-warp it into clean rectangular paper.

    Returns (cropped_bgr, detected_corners). If no distinct document boundary is detected,
    returns original image untouched with corners=None.
    """
    corners = detect_document_corners(img_bgr, min_area_ratio=min_area_ratio)
    if corners is None:
        return img_bgr.copy(), None

    warped = four_point_transform(img_bgr, corners)
    return warped, corners
