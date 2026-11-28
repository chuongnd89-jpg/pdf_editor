/* PDF Ink Eraser - Interactive Canvas Editor */

const MAX_UNDO_STEPS = 30;

const state = {
  sessionId: null,
  filename: "",
  pages: [],
  currentPage: 0,
  hasBatchBackup: false,

  // Active page dimensions & view transform
  pageWidth: 0,
  pageHeight: 0,
  zoom: 1,
  panX: 0,
  panY: 0,

  // Tool & interaction state
  tool: "lasso", // lasso | rect | brush | restore_brush | restore_lasso | eyedropper | pan
  brushRadius: 18,
  spaceHeld: false,
  compareHeld: false,
  isDrawing: false,
  isPanning: false,
  panStart: null,
  dragPoints: [],
  rectStart: null,
  cursorImgPos: null,

  // Detection settings
  preset: "purple",
  sensitivity: 0.55,
  haloPx: 2,
  fillMode: "paper",
  customHueDeg: 290,
  customSwatchHex: "#8b329c",
  hueToleranceDeg: 24,
  showMaskPreview: true,

  // Per-page undo/redo stacks & serialized server sync queue
  pageHistory: {}, // { [idx]: { undo: [], redo: [] } }
  syncQueue: Promise.resolve(),
  detectAbort: null,
  detectTimer: null,
};

// DOM References
const el = {
  fileInput: document.getElementById("fileInput"),
  btnOpenFile: document.getElementById("btnOpenFile"),
  btnDropzoneOpen: document.getElementById("btnDropzoneOpen"),
  fileNameBadge: document.getElementById("fileNameBadge"),
  dropzone: document.getElementById("dropzone"),
  viewport: document.getElementById("viewport"),
  canvasStage: document.getElementById("canvasStage"),
  workCanvas: document.getElementById("workCanvas"),
  maskCanvas: document.getElementById("maskCanvas"),
  uiSvg: document.getElementById("uiSvg"),
  compareBanner: document.getElementById("compareBanner"),
  pageNavBar: document.getElementById("pageNavBar"),
  pageIndicator: document.getElementById("pageIndicator"),
  btnPrevPage: document.getElementById("btnPrevPage"),
  btnNextPage: document.getElementById("btnNextPage"),
  thumbnailsList: document.getElementById("thumbnailsList"),
  pageCountLabel: document.getElementById("pageCountLabel"),

  toolsBar: document.getElementById("toolsBar"),
  brushSizeGroup: document.getElementById("brushSizeGroup"),
  brushSizeSlider: document.getElementById("brushSizeSlider"),
  brushSizeVal: document.getElementById("brushSizeVal"),

  btnUndo: document.getElementById("btnUndo"),
  undoCount: document.getElementById("undoCount"),
  btnRedo: document.getElementById("btnRedo"),
  btnCompare: document.getElementById("btnCompare"),
  btnZoomOut: document.getElementById("btnZoomOut"),
  btnZoomFit: document.getElementById("btnZoomFit"),
  btnZoomIn: document.getElementById("btnZoomIn"),
  btnExport: document.getElementById("btnExport"),

  presetSelect: document.getElementById("presetSelect"),
  customHueBlock: document.getElementById("customHueBlock"),
  customColorSwatch: document.getElementById("customColorSwatch"),
  customHueLabel: document.getElementById("customHueLabel"),
  btnPickInkQuick: document.getElementById("btnPickInkQuick"),
  hueTolSlider: document.getElementById("hueTolSlider"),
  hueTolVal: document.getElementById("hueTolVal"),
  sensitivitySlider: document.getElementById("sensitivitySlider"),
  sensitivityVal: document.getElementById("sensitivityVal"),
  haloSlider: document.getElementById("haloSlider"),
  haloVal: document.getElementById("haloVal"),
  togglePreviewMask: document.getElementById("togglePreviewMask"),
  detectStatusBox: document.getElementById("detectStatusBox"),
  btnDetectNow: document.getElementById("btnDetectNow"),
  btnAutoCleanPage: document.getElementById("btnAutoCleanPage"),
  btnAutoCropCurrent: document.getElementById("btnAutoCropCurrent"),
  btnAutoCleanAll: document.getElementById("btnAutoCleanAll"),
  btnUndoBatch: document.getElementById("btnUndoBatch"),
  btnResetPage: document.getElementById("btnResetPage"),
  btnCropTool: document.getElementById("btnCropTool"),

  cropModal: document.getElementById("cropModal"),
  btnCloseCrop: document.getElementById("btnCloseCrop"),
  btnCancelCrop: document.getElementById("btnCancelCrop"),
  btnConfirmCrop: document.getElementById("btnConfirmCrop"),
  btnAutoDetectCrop: document.getElementById("btnAutoDetectCrop"),
  btnResetCropCorners: document.getElementById("btnResetCropCorners"),
  btnDrawNewQuad: document.getElementById("btnDrawNewQuad"),
  cropCanvas: document.getElementById("cropCanvas"),
  cropSvg: document.getElementById("cropSvg"),
  cropStage: document.getElementById("cropStage"),

  loadingOverlay: document.getElementById("loadingOverlay"),
  loadingText: document.getElementById("loadingText"),
  exportModal: document.getElementById("exportModal"),
  btnCloseExport: document.getElementById("btnCloseExport"),
  btnCancelExport: document.getElementById("btnCancelExport"),
  btnConfirmExport: document.getElementById("btnConfirmExport"),
  exportFilename: document.getElementById("exportFilename"),
  exportQuality: document.getElementById("exportQuality"),
  exportSummary: document.getElementById("exportSummary"),
  toastContainer: document.getElementById("toastContainer"),
};

// Offscreen original canvas for instant Restore Brush/Lasso & Compare Original
const origCanvas = document.createElement("canvas");
const origCtx = origCanvas.getContext("2d", { willReadFrequently: true });
const workCtx = el.workCanvas.getContext("2d", { willReadFrequently: true });
const maskCtx = el.maskCanvas.getContext("2d");

// ---------------------------------------------------------------------------
// Utility helpers
// ---------------------------------------------------------------------------

function showLoading(msg) {
  el.loadingText.textContent = msg || "Đang xử lý...";
  el.loadingOverlay.classList.remove("hidden");
}

function hideLoading() {
  el.loadingOverlay.classList.add("hidden");
}

function showToast(message, type = "info", durationMs = 3200) {
  const node = document.createElement("div");
  node.className = `toast ${type}`;
  node.textContent = message;
  el.toastContainer.appendChild(node);
  setTimeout(() => {
    node.remove();
  }, durationMs);
}

function getPageHist(idx) {
  if (!state.pageHistory[idx]) {
    state.pageHistory[idx] = { undo: [], redo: [] };
  }
  return state.pageHistory[idx];
}

function enqueueSync(fn) {
  state.syncQueue = state.syncQueue.then(fn).catch((err) => {
    console.error("Sync error:", err);
  });
  return state.syncQueue;
}

async function flushSync() {
  await state.syncQueue;
}

function loadImage(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("Không thể tải ảnh trang"));
    img.src = src;
  });
}

function b64ToImage(b64) {
  return loadImage("data:image/png;base64," + b64);
}

function canvasPatchToPngB64(canvas, rx, ry, rw, rh) {
  const tmp = document.createElement("canvas");
  tmp.width = rw;
  tmp.height = rh;
  const ctx = tmp.getContext("2d");
  ctx.drawImage(canvas, rx, ry, rw, rh, 0, 0, rw, rh);
  const dataUrl = tmp.toDataURL("image/png");
  return dataUrl.split(",")[1];
}

function pushUndoAction(idx, action) {
  const hist = getPageHist(idx);
  hist.undo.push(action);
  if (hist.undo.length > MAX_UNDO_STEPS) {
    hist.undo.shift();
  }
  hist.redo = [];
  updateHistoryButtons();
}

function updateHistoryButtons() {
  if (!state.sessionId) {
    el.btnUndo.disabled = true;
    el.btnRedo.disabled = true;
    el.undoCount.classList.add("hidden");
    return;
  }
  const hist = getPageHist(state.currentPage);
  el.btnUndo.disabled = hist.undo.length === 0;
  el.btnRedo.disabled = hist.redo.length === 0;
  if (hist.undo.length > 0) {
    const top = hist.undo[hist.undo.length - 1];
    el.btnUndo.title = `Hoàn tác: ${top.label} (Ctrl+Z)`;
    el.undoCount.textContent = String(hist.undo.length);
    el.undoCount.classList.remove("hidden");
  } else {
    el.btnUndo.title = "Hoàn tác bước vừa làm (Ctrl+Z)";
    el.undoCount.classList.add("hidden");
  }
}

function markPageEditedUI(idx, edited) {
  if (state.pages[idx]) {
    state.pages[idx].edited = edited;
  }
  const thumb = document.querySelector(`.thumb-item[data-idx="${idx}"]`);
  if (thumb) {
    const tag = thumb.querySelector(".edited-tag");
    if (tag) tag.classList.toggle("hidden", !edited);
  }
}

function refreshThumbnail(idx) {
  const thumb = document.querySelector(`.thumb-item[data-idx="${idx}"] img`);
  if (thumb && state.sessionId) {
    thumb.src = `/api/sessions/${state.sessionId}/pages/${idx}/thumbnail?t=${Date.now()}`;
  }
}

// ---------------------------------------------------------------------------
// File Upload & Session Loading
// ---------------------------------------------------------------------------

async function handleFileUpload(files) {
  if (!files || files.length === 0) return;
  const fileArr = Array.from(files);
  const title = fileArr.length === 1 ? `"${fileArr[0].name}"` : `${fileArr.length} file ảnh`;
  showLoading(`Đang xử lý ${title} và tự động tách nền...`);
  try {
    const form = new FormData();
    for (const f of fileArr) {
      form.append("files", f);
    }
    const resp = await fetch("/api/sessions?auto_crop=true", { method: "POST", body: form });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.detail || "Không thể mở file");
    }

    state.sessionId = data.session_id;
    state.filename = data.filename;
    state.pages = data.pages;
    state.hasBatchBackup = Boolean(data.has_batch_backup);
    state.pageHistory = {};
    state.currentPage = 0;

    el.fileNameBadge.textContent = data.filename;
    el.fileNameBadge.classList.remove("hidden");
    el.dropzone.classList.add("hidden");
    el.canvasStage.classList.remove("hidden");
    el.pageNavBar.classList.remove("hidden");

    el.btnCompare.disabled = false;
    el.btnZoomOut.disabled = false;
    el.btnZoomFit.disabled = false;
    el.btnZoomIn.disabled = false;
    el.btnExport.disabled = false;
    el.btnDetectNow.disabled = false;
    el.btnAutoCleanPage.disabled = false;
    el.btnAutoCropCurrent.disabled = false;
    el.btnAutoCleanAll.disabled = false;
    el.btnResetPage.disabled = false;
    el.btnUndoBatch.classList.toggle("hidden", !state.hasBatchBackup);

    renderThumbnails();
    await loadPage(0);
    showToast(`Đã mở "${data.filename}" (${data.page_count} trang)`, "success");
  } catch (err) {
    showToast(err.message || "Lỗi mở file", "error", 4500);
  } finally {
    hideLoading();
  }
}

function renderThumbnails() {
  el.pageCountLabel.textContent = `${state.pages.length} trang`;
  el.thumbnailsList.innerHTML = "";
  for (const p of state.pages) {
    const item = document.createElement("div");
    item.className = `thumb-item${p.index === state.currentPage ? " active" : ""}`;
    item.dataset.idx = String(p.index);

    const img = document.createElement("img");
    img.alt = `Trang ${p.index + 1}`;
    img.loading = "lazy";
    img.src = `/api/sessions/${state.sessionId}/pages/${p.index}/thumbnail?t=${Date.now()}`;

    const meta = document.createElement("div");
    meta.className = "thumb-meta";
    meta.innerHTML = `<span>Trang ${p.index + 1}</span><span class="edited-tag${
      p.edited ? "" : " hidden"
    }">Đã sửa</span>`;

    item.appendChild(img);
    item.appendChild(meta);
    item.addEventListener("click", () => {
      if (p.index !== state.currentPage) {
        loadPage(p.index);
      }
    });
    el.thumbnailsList.appendChild(item);
  }
}

async function loadPage(idx) {
  await flushSync();
  if (!state.sessionId || idx < 0 || idx >= state.pages.length) return;

  showLoading(`Đang tải trang ${idx + 1}...`);
  try {
    state.currentPage = idx;
    const t = Date.now();
    const [origImg, editedImg] = await Promise.all([
      loadImage(`/api/sessions/${state.sessionId}/pages/${idx}/image?kind=original&t=${t}`),
      loadImage(`/api/sessions/${state.sessionId}/pages/${idx}/image?kind=edited&t=${t}`),
    ]);

    const w = origImg.naturalWidth;
    const h = origImg.naturalHeight;
    state.pageWidth = w;
    state.pageHeight = h;

    origCanvas.width = w;
    origCanvas.height = h;
    origCtx.drawImage(origImg, 0, 0);

    el.workCanvas.width = w;
    el.workCanvas.height = h;
    workCtx.drawImage(editedImg, 0, 0);

    el.maskCanvas.width = w;
    el.maskCanvas.height = h;
    maskCtx.clearRect(0, 0, w, h);

    el.uiSvg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    el.uiSvg.innerHTML = "";

    el.canvasStage.style.width = `${w}px`;
    el.canvasStage.style.height = `${h}px`;

    // Update active thumbnail & nav indicator
    document.querySelectorAll(".thumb-item").forEach((n) => {
      n.classList.toggle("active", Number(n.dataset.idx) === idx);
    });
    el.pageIndicator.textContent = `Trang ${idx + 1} / ${state.pages.length}`;
    el.btnPrevPage.disabled = idx === 0;
    el.btnNextPage.disabled = idx === state.pages.length - 1;

    fitToViewport();
    updateHistoryButtons();

    if (state.showMaskPreview) {
      scheduleDetectPreview(20);
    } else {
      el.detectStatusBox.textContent = "Đang tắt xem trước vùng phát hiện.";
    }
  } catch (err) {
    showToast(err.message || "Lỗi tải trang", "error");
  } finally {
    hideLoading();
  }
}

// ---------------------------------------------------------------------------
// Zoom & Pan Transform
// ---------------------------------------------------------------------------

function applyStageTransform() {
  el.canvasStage.style.transform = `translate(${state.panX}px, ${state.panY}px) scale(${state.zoom})`;
  el.btnZoomFit.textContent = `${Math.round(state.zoom * 100)}%`;
}

function fitToViewport() {
  if (!state.pageWidth || !state.pageHeight) return;
  const vr = el.viewport.getBoundingClientRect();
  const pad = 36;
  const availW = Math.max(100, vr.width - pad * 2);
  const availH = Math.max(100, vr.height - pad * 2);
  const scale = Math.min(availW / state.pageWidth, availH / state.pageHeight, 1.5);
  state.zoom = Math.max(0.1, scale);
  state.panX = (vr.width - state.pageWidth * state.zoom) / 2;
  state.panY = (vr.height - state.pageHeight * state.zoom) / 2;
  applyStageTransform();
}

function zoomAroundPoint(newZoom, clientX, clientY) {
  if (!state.pageWidth) return;
  const clamped = Math.max(0.12, Math.min(6.0, newZoom));
  const vr = el.viewport.getBoundingClientRect();
  const vx = clientX - vr.left;
  const vy = clientY - vr.top;
  const imgX = (vx - state.panX) / state.zoom;
  const imgY = (vy - state.panY) / state.zoom;

  state.zoom = clamped;
  state.panX = vx - imgX * state.zoom;
  state.panY = vy - imgY * state.zoom;
  applyStageTransform();
}

function clientToImageCoords(clientX, clientY) {
  const rect = el.canvasStage.getBoundingClientRect();
  const x = (clientX - rect.left) / state.zoom;
  const y = (clientY - rect.top) / state.zoom;
  return {
    x: Math.max(0, Math.min(state.pageWidth, x)),
    y: Math.max(0, Math.min(state.pageHeight, y)),
  };
}

// ---------------------------------------------------------------------------
// Auto-Detect & Auto-Clean
// ---------------------------------------------------------------------------

function getDetectPayload() {
  return {
    preset: state.preset,
    sensitivity: state.sensitivity,
    halo_px: state.haloPx,
    fill_mode: state.fillMode,
    custom_hue_deg: state.preset === "custom" ? state.customHueDeg : null,
    hue_tolerance_deg: state.hueToleranceDeg,
  };
}

function scheduleDetectPreview(delayMs = 240) {
  if (!state.sessionId) return;
  clearTimeout(state.detectTimer);
  state.detectTimer = setTimeout(runDetectPreview, delayMs);
}

async function runDetectPreview() {
  if (!state.sessionId) return;
  if (!state.showMaskPreview) {
    maskCtx.clearRect(0, 0, state.pageWidth, state.pageHeight);
    return;
  }

  await flushSync();
  if (state.detectAbort) {
    state.detectAbort.abort();
  }
  const controller = new AbortController();
  state.detectAbort = controller;

  const targetPage = state.currentPage;
  el.detectStatusBox.textContent = "Đang quét phát hiện chữ viết tay...";

  try {
    const resp = await fetch(
      `/api/sessions/${state.sessionId}/pages/${targetPage}/detect`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(getDetectPayload()),
        signal: controller.signal,
      }
    );
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Lỗi phát hiện mực");
    if (targetPage !== state.currentPage) return;

    maskCtx.clearRect(0, 0, state.pageWidth, state.pageHeight);
    if (data.ink_pixels > 0 && state.showMaskPreview) {
      const overlayImg = await b64ToImage(data.overlay_png_b64);
      if (targetPage === state.currentPage && state.showMaskPreview) {
        maskCtx.drawImage(overlayImg, 0, 0);
      }
    }

    if (data.ink_pixels === 0) {
      el.detectStatusBox.innerHTML =
        `<strong style="color:#34d399">Trang sạch:</strong> Không phát hiện mực viết tay nào.`;
    } else {
      el.detectStatusBox.innerHTML =
        `Phát hiện <strong>${data.region_count} vùng</strong> viết tay (~<strong>${data.coverage_percent}%</strong> diện tích trang).`;
    }
  } catch (err) {
    if (err.name === "AbortError") return;
    el.detectStatusBox.textContent = `Lỗi quét: ${err.message}`;
  }
}

async function autoCleanCurrentPage() {
  if (!state.sessionId) return;
  await flushSync();
  const idx = state.currentPage;
  showLoading("Đang xóa mực viết tay ở trang hiện tại...");
  try {
    const resp = await fetch(
      `/api/sessions/${state.sessionId}/pages/${idx}/auto-clean`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(getDetectPayload()),
      }
    );
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Lỗi tự động xóa");

    if (!data.changed) {
      showToast("Không phát hiện mực viết tay cần xóa trên trang này.", "info");
      maskCtx.clearRect(0, 0, state.pageWidth, state.pageHeight);
      el.detectStatusBox.innerHTML =
        `<strong style="color:#34d399">Trang sạch:</strong> Không phát hiện mực viết tay nào.`;
      return;
    }

    const [px, py, pw, ph] = data.patch_rect;
    const beforeData = workCtx.getImageData(px, py, pw, ph);
    const patchImg = await b64ToImage(data.patch_png_b64);
    workCtx.drawImage(patchImg, px, py);
    const afterData = workCtx.getImageData(px, py, pw, ph);

    pushUndoAction(idx, {
      label: "Tự động xóa mực viết tay",
      rect: [px, py, pw, ph],
      beforeData,
      afterData,
    });

    markPageEditedUI(idx, true);
    refreshThumbnail(idx);
    maskCtx.clearRect(0, 0, state.pageWidth, state.pageHeight);
    el.detectStatusBox.innerHTML =
      `<strong style="color:#34d399">Đã xóa xong ${data.region_count} vùng!</strong> (Ctrl+Z để hoàn tác nếu cần)`;
    showToast(`Đã xóa ${data.region_count} vùng chữ viết tay`, "success");
  } catch (err) {
    showToast(err.message || "Lỗi tự động xóa", "error");
  } finally {
    hideLoading();
  }
}

async function autoCleanAllPages() {
  if (!state.sessionId) return;
  await flushSync();
  showLoading(`Đang tự động quét và xóa tất cả ${state.pages.length} trang...`);
  try {
    // Capture current active page image before batch so single-page Ctrl+Z works too
    const activeIdx = state.currentPage;
    const w = state.pageWidth;
    const h = state.pageHeight;
    const beforeActive = workCtx.getImageData(0, 0, w, h);

    const resp = await fetch(
      `/api/sessions/${state.sessionId}/auto-clean-all`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(getDetectPayload()),
      }
    );
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Lỗi xử lý hàng loạt");

    state.pages = data.summary.pages;
    state.hasBatchBackup = Boolean(data.summary.has_batch_backup);
    el.btnUndoBatch.classList.toggle("hidden", !state.hasBatchBackup);

    // Reload active page image and push Undo entry if active page changed
    const editedImg = await loadImage(
      `/api/sessions/${state.sessionId}/pages/${activeIdx}/image?kind=edited&t=${Date.now()}`
    );
    workCtx.drawImage(editedImg, 0, 0);
    const activeResult = data.page_results.find((r) => r.index === activeIdx);
    if (activeResult && activeResult.cleaned) {
      const afterActive = workCtx.getImageData(0, 0, w, h);
      pushUndoAction(activeIdx, {
        label: "Tự động xóa hàng loạt",
        rect: [0, 0, w, h],
        beforeData: beforeActive,
        afterData: afterActive,
      });
    }

    // Clear stale history on other pages so thumbnails/images stay consistent
    for (const p of state.pages) {
      if (p.index !== activeIdx) {
        delete state.pageHistory[p.index];
      }
    }

    renderThumbnails();
    maskCtx.clearRect(0, 0, w, h);
    el.detectStatusBox.innerHTML = `<strong style="color:#34d399">Đã làm sạch ${data.cleaned_pages}/${state.pages.length} trang</strong> (${data.total_regions} vùng).`;
    showToast(
      `Đã làm sạch ${data.cleaned_pages} trang (${data.total_regions} vùng viết tay)`,
      "success",
      4000
    );
  } catch (err) {
    showToast(err.message || "Lỗi xóa tất cả trang", "error");
  } finally {
    hideLoading();
  }
}

async function undoBatchClean() {
  if (!state.sessionId) return;
  await flushSync();
  showLoading("Đang khôi phục các trang trước khi xóa hàng loạt...");
  try {
    const resp = await fetch(`/api/sessions/${state.sessionId}/undo-batch-clean`, {
      method: "POST",
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Lỗi hoàn tác");

    state.pages = data.summary.pages;
    state.hasBatchBackup = false;
    state.pageHistory = {};
    el.btnUndoBatch.classList.add("hidden");

    renderThumbnails();
    await loadPage(state.currentPage);
    showToast("Đã hoàn tác thao tác xóa tất cả trang", "info");
  } catch (err) {
    showToast(err.message || "Lỗi hoàn tác", "error");
  } finally {
    hideLoading();
  }
}

async function resetCurrentPage() {
  if (!state.sessionId) return;
  await flushSync();
  const idx = state.currentPage;
  const w = state.pageWidth;
  const h = state.pageHeight;

  const beforeData = workCtx.getImageData(0, 0, w, h);
  workCtx.drawImage(origCanvas, 0, 0);
  const afterData = workCtx.getImageData(0, 0, w, h);

  pushUndoAction(idx, {
    label: "Khôi phục trang gốc",
    rect: [0, 0, w, h],
    beforeData,
    afterData,
  });

  enqueueSync(async () => {
    await fetch(`/api/sessions/${state.sessionId}/pages/${idx}/reset`, { method: "POST" });
    refreshThumbnail(idx);
  });
  markPageEditedUI(idx, false);
  scheduleDetectPreview(50);
  showToast("Đã khôi phục trang về bản gốc (có thể Ctrl+Z để hoàn tác)", "info");
}

// ---------------------------------------------------------------------------
// Manual Mouse Tools: Lasso / Rect / Brush Erase & Restore Brush / Restore Lasso
// ---------------------------------------------------------------------------

async function commitManualErase(mode, points, onlyDetected = false) {
  const idx = state.currentPage;
  await flushSync();
  try {
    const payload = {
      mode,
      points,
      brush_radius: state.brushRadius,
      fill_mode: state.fillMode,
      only_detected: onlyDetected,
      ...getDetectPayload(),
    };
    const resp = await fetch(
      `/api/sessions/${state.sessionId}/pages/${idx}/erase-region`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }
    );
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Lỗi xóa vùng chọn");
    if (!data.changed) {
      if (onlyDetected) {
        showToast("Không có nét phát hiện nào nằm trong vùng bạn vừa khoanh.", "info", 2400);
      }
      return;
    }

    const [px, py, pw, ph] = data.patch_rect;
    const beforeData = workCtx.getImageData(px, py, pw, ph);
    const patchImg = await b64ToImage(data.patch_png_b64);
    workCtx.drawImage(patchImg, px, py);
    const afterData = workCtx.getImageData(px, py, pw, ph);

    const labelMap = {
      lasso: onlyDetected ? "Khoanh xóa nét phát hiện" : "Khoanh vùng xóa",
      rect: "Khung chữ nhật xóa",
      brush: "Cọ tẩy xóa",
    };
    pushUndoAction(idx, {
      label: labelMap[mode] || "Xóa vùng",
      rect: [px, py, pw, ph],
      beforeData,
      afterData,
    });

    markPageEditedUI(idx, true);
    refreshThumbnail(idx);
    if (state.showMaskPreview) {
      scheduleDetectPreview(180);
    }
  } catch (err) {
    showToast(err.message || "Lỗi xóa vùng", "error");
  }
}

function commitRestoreRegion(mode, points) {
  const idx = state.currentPage;
  const w = state.pageWidth;
  const h = state.pageHeight;

  let minX = w, minY = h, maxX = 0, maxY = 0;
  const pad = mode === "restore_brush" ? Math.ceil(state.brushRadius) + 2 : 2;
  for (const [px, py] of points) {
    if (px < minX) minX = px;
    if (py < minY) minY = py;
    if (px > maxX) maxX = px;
    if (py > maxY) maxY = py;
  }
  const rx = Math.max(0, Math.floor(minX - pad));
  const ry = Math.max(0, Math.floor(minY - pad));
  const rx2 = Math.min(w, Math.ceil(maxX + pad));
  const ry2 = Math.min(h, Math.ceil(maxY + pad));
  const rw = rx2 - rx;
  const rh = ry2 - ry;
  if (rw <= 0 || rh <= 0) return;

  const beforeData = workCtx.getImageData(rx, ry, rw, rh);

  // Build masked restored patch from origCanvas
  const patchCanvas = document.createElement("canvas");
  patchCanvas.width = rw;
  patchCanvas.height = rh;
  const pCtx = patchCanvas.getContext("2d");

  pCtx.save();
  pCtx.beginPath();
  if (mode === "restore_lasso") {
    pCtx.moveTo(points[0][0] - rx, points[0][1] - ry);
    for (let i = 1; i < points.length; i++) {
      pCtx.lineTo(points[i][0] - rx, points[i][1] - ry);
    }
    pCtx.closePath();
    pCtx.fillStyle = "#000";
    pCtx.fill();
  } else {
    pCtx.lineCap = "round";
    pCtx.lineJoin = "round";
    pCtx.lineWidth = state.brushRadius * 2;
    pCtx.strokeStyle = "#000";
    if (points.length === 1) {
      pCtx.arc(points[0][0] - rx, points[0][1] - ry, state.brushRadius, 0, Math.PI * 2);
      pCtx.fillStyle = "#000";
      pCtx.fill();
    } else {
      pCtx.moveTo(points[0][0] - rx, points[0][1] - ry);
      for (let i = 1; i < points.length; i++) {
        pCtx.lineTo(points[i][0] - rx, points[i][1] - ry);
      }
      pCtx.stroke();
    }
  }
  pCtx.globalCompositeOperation = "source-in";
  pCtx.drawImage(origCanvas, rx, ry, rw, rh, 0, 0, rw, rh);
  pCtx.restore();

  workCtx.drawImage(patchCanvas, rx, ry);
  const afterData = workCtx.getImageData(rx, ry, rw, rh);

  pushUndoAction(idx, {
    label: mode === "restore_lasso" ? "Khoanh khôi phục gốc" : "Cọ khôi phục gốc",
    rect: [rx, ry, rw, rh],
    beforeData,
    afterData,
  });

  const pngB64 = canvasPatchToPngB64(el.workCanvas, rx, ry, rw, rh);
  enqueueSync(async () => {
    await fetch(`/api/sessions/${state.sessionId}/pages/${idx}/apply-patch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ x: rx, y: ry, patch_png_b64: pngB64 }),
    });
    refreshThumbnail(idx);
  });
  markPageEditedUI(idx, true);
  if (state.showMaskPreview) {
    scheduleDetectPreview(180);
  }
}

async function handleEyedropperClick(ix, iy) {
  const idx = state.currentPage;
  await flushSync();
  try {
    const resp = await fetch(
      `/api/sessions/${state.sessionId}/pages/${idx}/sample-color`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ x: Math.round(ix), y: Math.round(iy) }),
      }
    );
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Không lấy được màu");

    state.customHueDeg = data.hue_deg;
    state.customSwatchHex = data.hex;
    state.preset = "custom";
    el.presetSelect.value = "custom";
    el.customHueBlock.classList.remove("hidden");
    el.customColorSwatch.style.background = data.hex;
    el.customHueLabel.textContent = `${Math.round(data.hue_deg)}°`;
    state.showMaskPreview = true;
    el.togglePreviewMask.checked = true;

    showToast(`Đã chọn màu mực (${data.hex}, Hue ${Math.round(data.hue_deg)}°)`, "success");
    scheduleDetectPreview(20);
  } catch (err) {
    showToast(err.message || "Lỗi chấm màu", "error");
  }
}

// ---------------------------------------------------------------------------
// Undo / Redo Execution
// ---------------------------------------------------------------------------

function performUndo() {
  if (!state.sessionId) return;
  const idx = state.currentPage;
  const hist = getPageHist(idx);
  if (hist.undo.length === 0) return;

  const action = hist.undo.pop();
  const [rx, ry, rw, rh] = action.rect;
  workCtx.putImageData(action.beforeData, rx, ry);
  hist.redo.push(action);
  updateHistoryButtons();

  const pngB64 = canvasPatchToPngB64(el.workCanvas, rx, ry, rw, rh);
  enqueueSync(async () => {
    await fetch(`/api/sessions/${state.sessionId}/pages/${idx}/apply-patch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ x: rx, y: ry, patch_png_b64: pngB64 }),
    });
    refreshThumbnail(idx);
  });

  if (state.showMaskPreview) {
    scheduleDetectPreview(180);
  }
  showToast(`Đã hoàn tác: ${action.label}`, "info", 1800);
}

function performRedo() {
  if (!state.sessionId) return;
  const idx = state.currentPage;
  const hist = getPageHist(idx);
  if (hist.redo.length === 0) return;

  const action = hist.redo.pop();
  const [rx, ry, rw, rh] = action.rect;
  workCtx.putImageData(action.afterData, rx, ry);
  hist.undo.push(action);
  updateHistoryButtons();

  const pngB64 = canvasPatchToPngB64(el.workCanvas, rx, ry, rw, rh);
  enqueueSync(async () => {
    await fetch(`/api/sessions/${state.sessionId}/pages/${idx}/apply-patch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ x: rx, y: ry, patch_png_b64: pngB64 }),
    });
    refreshThumbnail(idx);
  });

  if (state.showMaskPreview) {
    scheduleDetectPreview(180);
  }
  showToast(`Đã làm lại: ${action.label}`, "info", 1800);
}

// ---------------------------------------------------------------------------
// Vector SVG Interaction Overlay (Crisp at any zoom level!)
// ---------------------------------------------------------------------------

function renderSvgOverlay() {
  const svg = el.uiSvg;
  svg.innerHTML = "";
  if (!state.sessionId) return;

  const strokeScale = 1 / Math.max(0.25, state.zoom);
  const sw = (2.2 * strokeScale).toFixed(2);
  const dash = `${(6 * strokeScale).toFixed(1)} ${(4 * strokeScale).toFixed(1)}`;
  const activeTool = state.spaceHeld ? "pan" : state.tool;

  // Draw brush circle cursor preview
  if (
    (activeTool === "brush" || activeTool === "restore_brush") &&
    state.cursorImgPos &&
    !state.isPanning
  ) {
    const c = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    c.setAttribute("cx", state.cursorImgPos.x.toFixed(1));
    c.setAttribute("cy", state.cursorImgPos.y.toFixed(1));
    c.setAttribute("r", state.brushRadius);
    c.setAttribute("fill", activeTool === "restore_brush" ? "rgba(16,185,129,0.16)" : "rgba(59,130,246,0.16)");
    c.setAttribute("stroke", activeTool === "restore_brush" ? "#10b981" : "#3b82f6");
    c.setAttribute("stroke-width", (1.6 * strokeScale).toFixed(2));
    svg.appendChild(c);
  }

  if (!state.isDrawing) return;

  if ((activeTool === "lasso" || activeTool === "smart_lasso" || activeTool === "restore_lasso") && state.dragPoints.length > 1) {
    const isRestore = activeTool === "restore_lasso";
    const isSmart = activeTool === "smart_lasso";
    const strokeCol = isRestore ? "#10b981" : isSmart ? "#ec4899" : "#3b82f6";
    const fillCol = isRestore ? "rgba(16,185,129,0.18)" : isSmart ? "rgba(236,72,153,0.18)" : "rgba(59,130,246,0.18)";
    const poly = document.createElementNS("http://www.w3.org/2000/svg", "polygon");
    poly.setAttribute(
      "points",
      state.dragPoints.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ")
    );
    poly.setAttribute("fill", fillCol);
    poly.setAttribute("stroke", strokeCol);
    poly.setAttribute("stroke-width", sw);
    poly.setAttribute("stroke-dasharray", dash);
    svg.appendChild(poly);
  } else if (activeTool === "rect" && state.rectStart && state.dragPoints.length > 0) {
    const cur = state.dragPoints[state.dragPoints.length - 1];
    const x = Math.min(state.rectStart.x, cur[0]);
    const y = Math.min(state.rectStart.y, cur[1]);
    const w = Math.abs(cur[0] - state.rectStart.x);
    const h = Math.abs(cur[1] - state.rectStart.y);
    const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    rect.setAttribute("x", x.toFixed(1));
    rect.setAttribute("y", y.toFixed(1));
    rect.setAttribute("width", w.toFixed(1));
    rect.setAttribute("height", h.toFixed(1));
    rect.setAttribute("fill", "rgba(59,130,246,0.18)");
    rect.setAttribute("stroke", "#3b82f6");
    rect.setAttribute("stroke-width", sw);
    rect.setAttribute("stroke-dasharray", dash);
    svg.appendChild(rect);
  } else if (
    (activeTool === "brush" || activeTool === "restore_brush") &&
    state.dragPoints.length > 0
  ) {
    const isRestore = activeTool === "restore_brush";
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    const d = state.dragPoints
      .map((p, i) => `${i === 0 ? "M" : "L"}${p[0].toFixed(1)},${p[1].toFixed(1)}`)
      .join(" ");
    path.setAttribute("d", d);
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", isRestore ? "rgba(16,185,129,0.52)" : "rgba(59,130,246,0.48)");
    path.setAttribute("stroke-width", String(state.brushRadius * 2));
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    svg.appendChild(path);
  }
}

// ---------------------------------------------------------------------------
// Compare Original Hold Toggle
// ---------------------------------------------------------------------------

function setCompareOriginal(active) {
  if (!state.sessionId || state.compareHeld === active) return;
  state.compareHeld = active;
  el.compareBanner.classList.toggle("hidden", !active);

  if (active) {
    state._savedCompareImage = workCtx.getImageData(0, 0, state.pageWidth, state.pageHeight);
    workCtx.drawImage(origCanvas, 0, 0);
    el.maskCanvas.classList.add("hidden");
  } else {
    if (state._savedCompareImage) {
      workCtx.putImageData(state._savedCompareImage, 0, 0);
      state._savedCompareImage = null;
    }
    el.maskCanvas.classList.remove("hidden");
  }
}

// ---------------------------------------------------------------------------
// Document Corner Cropping (Auto / Manual 4-Point Perspective Transform)
// ---------------------------------------------------------------------------

const cropState = {
  rawImg: null,
  rawWidth: 0,
  rawHeight: 0,
  corners: [], // [[x,y], [x,y], [x,y], [x,y]] in raw coords
  activeCornerIdx: -1,
  drawMode: false,
  drawnPoints: [],
  scale: 1,
  offsetX: 0,
  offsetY: 0,
};

async function openCropModal() {
  if (!state.sessionId) return;
  await flushSync();
  const idx = state.currentPage;
  showLoading("Đang nạp ảnh gốc để căn chỉnh 4 góc...");
  try {
    const [cornersResp, rawImg] = await Promise.all([
      fetch(`/api/sessions/${state.sessionId}/pages/${idx}/crop-corners`).then((r) => r.json()),
      loadImage(`/api/sessions/${state.sessionId}/pages/${idx}/image?kind=raw&t=${Date.now()}`),
    ]);

    cropState.rawImg = rawImg;
    cropState.rawWidth = cornersResp.raw_width || rawImg.naturalWidth;
    cropState.rawHeight = cornersResp.raw_height || rawImg.naturalHeight;
    cropState.corners = cornersResp.corners.map((p) => [p[0], p[1]]);

    el.cropModal.classList.remove("hidden");
    renderCropStage();
  } catch (err) {
    showToast(err.message || "Lỗi nạp ảnh căn chỉnh", "error");
  } finally {
    hideLoading();
  }
}

function closeCropModal() {
  el.cropModal.classList.add("hidden");
  cropState.activeCornerIdx = -1;
}

function renderCropStage() {
  if (!cropState.rawImg) return;
  const container = el.cropStage;
  const cw = container.clientWidth || 780;
  const ch = container.clientHeight || 460;

  el.cropCanvas.width = cw;
  el.cropCanvas.height = ch;
  el.cropSvg.setAttribute("viewBox", `0 0 ${cw} ${ch}`);

  const ctx = el.cropCanvas.getContext("2d");
  ctx.clearRect(0, 0, cw, ch);

  const scale = Math.min((cw - 40) / cropState.rawWidth, (ch - 40) / cropState.rawHeight, 1.0);
  cropState.scale = scale;
  cropState.offsetX = (cw - cropState.rawWidth * scale) / 2;
  cropState.offsetY = (ch - cropState.rawHeight * scale) / 2;

  ctx.drawImage(
    cropState.rawImg,
    cropState.offsetX,
    cropState.offsetY,
    cropState.rawWidth * scale,
    cropState.rawHeight * scale
  );

  renderCropSvgOverlay();
}

function renderCropSvgOverlay() {
  const svg = el.cropSvg;
  svg.innerHTML = "";
  if (cropState.drawMode) {
    const pts = cropState.drawnPoints.map((p) => [
      cropState.offsetX + p[0] * cropState.scale,
      cropState.offsetY + p[1] * cropState.scale,
    ]);
    if (pts.length >= 2) {
      const line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
      line.setAttribute("points", pts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" "));
      line.setAttribute("fill", "none");
      line.setAttribute("stroke", "#10b981");
      line.setAttribute("stroke-width", "2.5");
      line.setAttribute("stroke-dasharray", "6 4");
      svg.appendChild(line);
    }
    pts.forEach((pt) => {
      const c = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      c.setAttribute("cx", pt[0].toFixed(1));
      c.setAttribute("cy", pt[1].toFixed(1));
      c.setAttribute("r", "9");
      c.setAttribute("fill", "#10b981");
      c.setAttribute("stroke", "#fff");
      c.setAttribute("stroke-width", "2");
      svg.appendChild(c);
    });
    return;
  }
  if (!cropState.corners || cropState.corners.length !== 4) return;

  const pts = cropState.corners.map((p) => [
    cropState.offsetX + p[0] * cropState.scale,
    cropState.offsetY + p[1] * cropState.scale,
  ]);

  const poly = document.createElementNS("http://www.w3.org/2000/svg", "polygon");
  poly.setAttribute("points", pts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" "));
  poly.setAttribute("class", "crop-polygon");
  svg.appendChild(poly);

  pts.forEach((pt, i) => {
    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    circle.setAttribute("cx", pt[0].toFixed(1));
    circle.setAttribute("cy", pt[1].toFixed(1));
    circle.setAttribute("r", "10");
    circle.setAttribute("class", `crop-handle${i === cropState.activeCornerIdx ? " active" : ""}`);
    circle.dataset.idx = String(i);
    svg.appendChild(circle);
  });
}

async function autoDetectCropCurrentPage() {
  if (!state.sessionId) return;
  await flushSync();
  const idx = state.currentPage;
  showLoading("Đang nhận diện mép giấy và tự động tách nền...");
  try {
    const resp = await fetch(`/api/sessions/${state.sessionId}/pages/${idx}/crop`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ corners: null }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Không thể tự động tách giấy");

    state.pages = data.summary.pages;
    delete state.pageHistory[idx];
    renderThumbnails();
    await loadPage(idx);
    showToast("Đã tự động tách giấy và nắn thẳng tài liệu!", "success");
  } catch (err) {
    showToast(err.message || "Lỗi tự động tách giấy", "error");
  } finally {
    hideLoading();
  }
}

async function confirmManualCrop() {
  if (!state.sessionId) return;
  const idx = state.currentPage;
  closeCropModal();
  showLoading("Đang nắn thẳng và tách giấy khỏi nền...");
  try {
    const resp = await fetch(`/api/sessions/${state.sessionId}/pages/${idx}/crop`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ corners: cropState.corners }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Không thể tách giấy");

    state.pages = data.summary.pages;
    delete state.pageHistory[idx];
    renderThumbnails();
    await loadPage(idx);
    showToast("Đã căn chỉnh 4 góc và tách giấy thành công!", "success");
  } catch (err) {
    showToast(err.message || "Lỗi tách giấy", "error");
  } finally {
    hideLoading();
  }
}

async function autoDetectCropModalCorners() {
  if (!state.sessionId) return;
  const idx = state.currentPage;
  try {
    const cornersResp = await fetch(`/api/sessions/${state.sessionId}/pages/${idx}/crop-corners`).then((r) =>
      r.json()
    );
    if (cornersResp.corners) {
      cropState.corners = cornersResp.corners.map((p) => [p[0], p[1]]);
      renderCropSvgOverlay();
      showToast("Đã tự động dò thấy 4 góc mép giấy", "info");
    }
  } catch (err) {
    showToast("Không tìm thấy mép giấy rõ ràng", "warning");
  }
}

function resetCropModalCorners() {
  const w = cropState.rawWidth;
  const h = cropState.rawHeight;
  const mx = w * 0.04;
  const my = h * 0.04;
  cropState.corners = [
    [mx, my],
    [w - mx, my],
    [w - mx, h - my],
    [mx, h - my],
  ];
  renderCropSvgOverlay();
}

// ---------------------------------------------------------------------------
// Export PDF Modal
// ---------------------------------------------------------------------------

function openExportModal() {
  if (!state.sessionId) return;
  const stem = state.filename.replace(/\.[^.]+$/, "") || "bai_tap";
  el.exportFilename.value = `${stem}_sach.pdf`;
  const editedCount = state.pages.filter((p) => p.edited).length;
  el.exportSummary.textContent = `Tổng số ${state.pages.length} trang (${editedCount} trang đã chỉnh sửa).`;
  el.exportModal.classList.remove("hidden");
}

function closeExportModal() {
  el.exportModal.classList.add("hidden");
}

async function confirmExportPdf() {
  if (!state.sessionId) return;
  await flushSync();
  const quality = el.exportQuality.value || "high";
  const filename = (el.exportFilename.value || "bai_tap_sach.pdf").trim();
  closeExportModal();
  showLoading("Đang đóng gói file PDF...");
  try {
    const url = `/api/sessions/${state.sessionId}/export?quality=${encodeURIComponent(
      quality
    )}&filename=${encodeURIComponent(filename)}`;
    const resp = await fetch(url);
    if (!resp.ok) {
      throw new Error("Không thể tạo file PDF");
    }
    const blob = await resp.blob();
    const dlUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = dlUrl;
    a.download = filename.toLowerCase().endsWith(".pdf") ? filename : `${filename}.pdf`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(dlUrl), 4000);
    showToast(`Đã lưu file "${a.download}"`, "success", 3800);
  } catch (err) {
    showToast(err.message || "Lỗi xuất PDF", "error");
  } finally {
    hideLoading();
  }
}

// ---------------------------------------------------------------------------
// Tool Selection & Event Binding
// ---------------------------------------------------------------------------

function setTool(toolName) {
  state.tool = toolName;
  document.querySelectorAll(".tool-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tool === toolName);
  });
  const showBrush = toolName === "brush" || toolName === "restore_brush";
  el.brushSizeGroup.classList.toggle("hidden", !showBrush);
  updateViewportCursor();
  renderSvgOverlay();
}

function updateViewportCursor() {
  if (!state.sessionId) {
    el.viewport.style.cursor = "default";
    return;
  }
  const effective = state.spaceHeld ? "pan" : state.tool;
  if (effective === "pan") {
    el.viewport.style.cursor = state.isPanning ? "grabbing" : "grab";
  } else if (effective === "eyedropper") {
    el.viewport.style.cursor = "copy";
  } else {
    el.viewport.style.cursor = "crosshair";
  }
}

function bindEvents() {
  // File opening & drag-and-drop
  el.btnOpenFile.addEventListener("click", () => el.fileInput.click());
  el.btnDropzoneOpen.addEventListener("click", () => el.fileInput.click());
  el.fileInput.addEventListener("change", (e) => {
    const fs = e.target.files;
    if (fs && fs.length > 0) handleFileUpload(fs);
    el.fileInput.value = "";
  });

  ["dragenter", "dragover"].forEach((ev) => {
    el.viewport.addEventListener(ev, (e) => {
      e.preventDefault();
      el.viewport.classList.add("drag-over");
    });
  });
  ["dragleave", "drop"].forEach((ev) => {
    el.viewport.addEventListener(ev, (e) => {
      e.preventDefault();
      el.viewport.classList.remove("drag-over");
    });
  });
  el.viewport.addEventListener("drop", (e) => {
    const fs = e.dataTransfer?.files;
    if (fs && fs.length > 0) handleFileUpload(fs);
  });

  // Tool buttons
  document.querySelectorAll(".tool-btn").forEach((btn) => {
    btn.addEventListener("click", () => setTool(btn.dataset.tool));
  });

  el.brushSizeSlider.addEventListener("input", () => {
    state.brushRadius = Number(el.brushSizeSlider.value);
    el.brushSizeVal.textContent = `${state.brushRadius}px`;
    renderSvgOverlay();
  });

  // Undo / Redo / Compare / Zoom / Page nav
  el.btnUndo.addEventListener("click", performUndo);
  el.btnRedo.addEventListener("click", performRedo);
  el.btnCompare.addEventListener("mousedown", () => setCompareOriginal(true));
  window.addEventListener("mouseup", () => {
    if (state.compareHeld) setCompareOriginal(false);
  });
  el.btnCompare.addEventListener("mouseleave", () => {
    if (state.compareHeld) setCompareOriginal(false);
  });

  el.btnZoomOut.addEventListener("click", () => {
    const vr = el.viewport.getBoundingClientRect();
    zoomAroundPoint(state.zoom * 0.82, vr.left + vr.width / 2, vr.top + vr.height / 2);
  });
  el.btnZoomIn.addEventListener("click", () => {
    const vr = el.viewport.getBoundingClientRect();
    zoomAroundPoint(state.zoom * 1.22, vr.left + vr.width / 2, vr.top + vr.height / 2);
  });
  el.btnZoomFit.addEventListener("click", fitToViewport);

  el.btnPrevPage.addEventListener("click", () => {
    if (state.currentPage > 0) loadPage(state.currentPage - 1);
  });
  el.btnNextPage.addEventListener("click", () => {
    if (state.currentPage < state.pages.length - 1) loadPage(state.currentPage + 1);
  });

  // Canvas mouse interaction
  el.viewport.addEventListener("contextmenu", (e) => e.preventDefault());

  el.viewport.addEventListener("wheel", (e) => {
    if (!state.sessionId) return;
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.12 : 0.89;
    zoomAroundPoint(state.zoom * factor, e.clientX, e.clientY);
  }, { passive: false });

  el.viewport.addEventListener("mousedown", (e) => {
    if (!state.sessionId) return;

    const effective = state.spaceHeld || e.button === 1 || e.button === 2 ? "pan" : state.tool;
    if (effective === "pan") {
      state.isPanning = true;
      state.panStart = { x: e.clientX - state.panX, y: e.clientY - state.panY };
      updateViewportCursor();
      return;
    }

    if (e.button !== 0) return;
    const pt = clientToImageCoords(e.clientX, e.clientY);

    if (effective === "eyedropper") {
      handleEyedropperClick(pt.x, pt.y);
      return;
    }

    state.isDrawing = true;
    state.dragPoints = [[pt.x, pt.y]];
    state.rectStart = pt;
    renderSvgOverlay();
  });

  window.addEventListener("mousemove", (e) => {
    if (!state.sessionId) return;

    if (state.isPanning && state.panStart) {
      state.panX = e.clientX - state.panStart.x;
      state.panY = e.clientY - state.panStart.y;
      applyStageTransform();
      return;
    }

    const pt = clientToImageCoords(e.clientX, e.clientY);
    state.cursorImgPos = pt;

    if (state.isDrawing) {
      const effective = state.tool;
      if (effective === "rect") {
        state.dragPoints = [[pt.x, pt.y]];
      } else {
        const last = state.dragPoints[state.dragPoints.length - 1];
        const dist = Math.hypot(pt.x - last[0], pt.y - last[1]);
        if (dist >= 2.0) {
          state.dragPoints.push([pt.x, pt.y]);
        }
      }
    }
    renderSvgOverlay();
  });

  window.addEventListener("mouseup", async () => {
    if (state.isPanning) {
      state.isPanning = false;
      state.panStart = null;
      updateViewportCursor();
      return;
    }
    if (!state.isDrawing) return;

    state.isDrawing = false;
    const mode = state.tool;
    const pts = state.dragPoints.slice();
    const rStart = state.rectStart;
    state.dragPoints = [];
    state.rectStart = null;
    renderSvgOverlay();

    if (mode === "lasso") {
      if (pts.length >= 3) {
        await commitManualErase("lasso", pts, false);
      }
    } else if (mode === "smart_lasso") {
      if (pts.length >= 3) {
        await commitManualErase("lasso", pts, true);
      }
    } else if (mode === "rect" && rStart && pts.length >= 1) {
      const end = pts[pts.length - 1];
      if (Math.abs(end[0] - rStart.x) >= 3 && Math.abs(end[1] - rStart.y) >= 3) {
        await commitManualErase("rect", [[rStart.x, rStart.y], [end[0], end[1]]]);
      }
    } else if (mode === "brush") {
      if (pts.length >= 1) {
        await commitManualErase("brush", pts);
      }
    } else if (mode === "restore_brush") {
      if (pts.length >= 1) {
        commitRestoreRegion("restore_brush", pts);
      }
    } else if (mode === "restore_lasso") {
      if (pts.length >= 3) {
        commitRestoreRegion("restore_lasso", pts);
      }
    }
  });

  // Detection settings controls
  el.presetSelect.addEventListener("change", () => {
    state.preset = el.presetSelect.value;
    el.customHueBlock.classList.toggle("hidden", state.preset !== "custom");
    scheduleDetectPreview(40);
  });

  el.btnPickInkQuick.addEventListener("click", () => setTool("eyedropper"));

  el.hueTolSlider.addEventListener("input", () => {
    state.hueToleranceDeg = Number(el.hueTolSlider.value);
    el.hueTolVal.textContent = `${state.hueToleranceDeg}°`;
    scheduleDetectPreview(180);
  });

  el.sensitivitySlider.addEventListener("input", () => {
    const val = Number(el.sensitivitySlider.value);
    state.sensitivity = val / 100.0;
    el.sensitivityVal.textContent = `${val}%`;
    scheduleDetectPreview(220);
  });

  el.haloSlider.addEventListener("input", () => {
    state.haloPx = Number(el.haloSlider.value);
    el.haloVal.textContent = `${state.haloPx} px`;
    scheduleDetectPreview(220);
  });

  document.querySelectorAll('input[name="fillMode"]').forEach((r) => {
    r.addEventListener("change", () => {
      if (r.checked) state.fillMode = r.value;
    });
  });

  el.togglePreviewMask.addEventListener("change", () => {
    state.showMaskPreview = el.togglePreviewMask.checked;
    if (state.showMaskPreview) {
      scheduleDetectPreview(20);
    } else {
      maskCtx.clearRect(0, 0, state.pageWidth, state.pageHeight);
    }
  });

  el.btnDetectNow.addEventListener("click", () => {
    state.showMaskPreview = true;
    el.togglePreviewMask.checked = true;
    runDetectPreview();
  });

  el.btnAutoCleanPage.addEventListener("click", autoCleanCurrentPage);
  el.btnAutoCropCurrent.addEventListener("click", autoDetectCropCurrentPage);
  el.btnAutoCleanAll.addEventListener("click", autoCleanAllPages);
  el.btnUndoBatch.addEventListener("click", undoBatchClean);
  el.btnResetPage.addEventListener("click", resetCurrentPage);

  // Manual Crop Modal & SVG Handles
  el.btnCropTool.addEventListener("click", openCropModal);
  el.btnCloseCrop.addEventListener("click", closeCropModal);
  el.btnCancelCrop.addEventListener("click", closeCropModal);
  el.btnConfirmCrop.addEventListener("click", confirmManualCrop);
  el.btnAutoDetectCrop.addEventListener("click", autoDetectCropModalCorners);
  el.btnResetCropCorners.addEventListener("click", resetCropModalCorners);
  el.btnDrawNewQuad.addEventListener("click", () => {
    cropState.drawMode = true;
    cropState.drawnPoints = [];
    renderCropSvgOverlay();
    showToast("Nhấp chuột lần lượt 4 góc của tờ giấy để tạo khung tứ giác", "info", 3500);
  });

  el.cropSvg.addEventListener("mousedown", (e) => {
    if (cropState.drawMode) {
      const rect = el.cropStage.getBoundingClientRect();
      const sx = e.clientX - rect.left;
      const sy = e.clientY - rect.top;
      const rawX = Math.max(0, Math.min(cropState.rawWidth, (sx - cropState.offsetX) / cropState.scale));
      const rawY = Math.max(0, Math.min(cropState.rawHeight, (sy - cropState.offsetY) / cropState.scale));
      cropState.drawnPoints.push([rawX, rawY]);
      if (cropState.drawnPoints.length >= 4) {
        cropState.corners = cropState.drawnPoints.slice(0, 4);
        cropState.drawMode = false;
        cropState.drawnPoints = [];
      }
      renderCropSvgOverlay();
      return;
    }
    const handle = e.target.closest(".crop-handle");
    if (handle) {
      cropState.activeCornerIdx = Number(handle.dataset.idx);
      renderCropSvgOverlay();
    }
  });

  window.addEventListener("mousemove", (e) => {
    if (cropState.activeCornerIdx >= 0) {
      const rect = el.cropStage.getBoundingClientRect();
      const sx = e.clientX - rect.left;
      const sy = e.clientY - rect.top;
      const rawX = Math.max(0, Math.min(cropState.rawWidth, (sx - cropState.offsetX) / cropState.scale));
      const rawY = Math.max(0, Math.min(cropState.rawHeight, (sy - cropState.offsetY) / cropState.scale));
      cropState.corners[cropState.activeCornerIdx] = [rawX, rawY];
      renderCropSvgOverlay();
    }
  });

  window.addEventListener("mouseup", () => {
    if (cropState.activeCornerIdx >= 0) {
      cropState.activeCornerIdx = -1;
      renderCropSvgOverlay();
    }
  });

  // Export Modal
  el.btnExport.addEventListener("click", openExportModal);
  el.btnCloseExport.addEventListener("click", closeExportModal);
  el.btnCancelExport.addEventListener("click", closeExportModal);
  el.btnConfirmExport.addEventListener("click", confirmExportPdf);

  // Keyboard shortcuts
  window.addEventListener("keydown", (e) => {
    const tag = (e.target?.tagName || "").toLowerCase();
    if (tag === "input" || tag === "select" || tag === "textarea") return;

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      if (e.shiftKey) performRedo();
      else performUndo();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") {
      e.preventDefault();
      performRedo();
      return;
    }

    if (e.code === "Space") {
      e.preventDefault();
      state.spaceHeld = true;
      updateViewportCursor();
      return;
    }

    const k = e.key.toLowerCase();
    if (k === "c") openCropModal();
    else if (k === "l") setTool("lasso");
    else if (k === "m") setTool("smart_lasso");
    else if (k === "r") setTool("rect");
    else if (k === "e") setTool("brush");
    else if (k === "b") setTool("restore_brush");
    else if (k === "u") setTool("restore_lasso");
    else if (k === "i") setTool("eyedropper");
    else if (k === "h") setTool("pan");
    else if (k === "v") setCompareOriginal(true);
    else if (k === "[") {
      state.brushRadius = Math.max(4, state.brushRadius - 3);
      el.brushSizeSlider.value = String(state.brushRadius);
      el.brushSizeVal.textContent = `${state.brushRadius}px`;
      renderSvgOverlay();
    } else if (k === "]") {
      state.brushRadius = Math.min(80, state.brushRadius + 3);
      el.brushSizeSlider.value = String(state.brushRadius);
      el.brushSizeVal.textContent = `${state.brushRadius}px`;
      renderSvgOverlay();
    }
  });

  window.addEventListener("keyup", (e) => {
    if (e.code === "Space") {
      state.spaceHeld = false;
      updateViewportCursor();
    }
    if (e.key.toLowerCase() === "v") {
      setCompareOriginal(false);
    }
  });
}

bindEvents();
