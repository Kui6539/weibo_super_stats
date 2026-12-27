const $ = window.WeiboUtils?.$ || ((id) => document.getElementById(id));

const fields = {
  superTopic: $("superTopic"),
  issue: $("issue"),
  cookie: $("cookie"),
  reportMode: $("reportMode"),
  reportMonth: $("reportMonth"),
  windowStart: $("windowStart"),
  windowEnd: $("windowEnd"),
  maxPages: $("maxPages"),
  topicCommentFactor: $("topicCommentFactor"),
  pauseSeconds: $("pauseSeconds"),
  likesWeight: $("likesWeight"),
  commentWeight: $("commentWeight"),
  authorReplyWeight: $("authorReplyWeight"),
  repostWeight: $("repostWeight"),
  outputDir: $("outputDir"),
};

const controls = {
  themeToggle: $("themeToggleBtn"),
  help: $("helpBtn"),
  advancedMode: $("advancedModeToggle"),
  start: $("startBtn"),
  cancelJob: $("cancelJobBtn"),
  edgeDebug: $("edgeDebugBtn"),
  clearCdpCache: $("clearCdpCacheBtn"),
  autoCookie: $("autoCookieBtn"),
  cookieBrowserEdge: $("cookieBrowserEdgeBtn"),
  cookieBrowserChrome: $("cookieBrowserChromeBtn"),
  clipboard: $("clipboardBtn"),
  extractCookie: $("extractCookieBtn"),
  checkCookie: $("checkCookieBtn"),
  clearCookie: $("clearCookieBtn"),
  cookieExpand: $("cookieExpandBtn"),
  cookieCollapse: $("cookieCollapseBtn"),
  select: $("selectBtn"),
  cancelSelect: $("cancelSelectBtn"),
  candidateFilter: $("candidateFilter"),
  candidateSort: $("candidateSort"),
  preview: $("previewBtn"),
  refreshPreview: $("refreshPreviewBtn"),
  copyMarkdown: $("copyMarkdownBtn"),
  imagePreviewPrev: $("imagePreviewPrevBtn"),
  imagePreviewNext: $("imagePreviewNextBtn"),
  refreshImagePreview: $("refreshImagePreviewBtn"),
  openImagePreview: $("openImagePreviewBtn"),
  openResultDir: $("openResultDirBtn"),
  logSearch: $("logSearch"),
  logLevelFilter: $("logLevelFilter"),
  copyLog: $("copyLogBtn"),
  downloadLog: $("downloadLogBtn"),
  clearLogView: $("clearLogViewBtn"),
  logBottom: $("logBottomBtn"),
  logBubble: $("logBubble"),
  logPanelHide: $("logPanelHideBtn"),
  checkCache: $("checkCacheBtn"),
  reexport: $("reexportBtn"),
  preflightToggle: $("preflightToggleBtn"),
  preflightClose: $("preflightCloseBtn"),
  preflightCancel: $("preflightCancelBtn"),
  preflightProceed: $("preflightProceedBtn"),
  presetSelect: $("presetSelect"),
  presetNew: $("presetNewBtn"),
  presetSave: $("presetSaveBtn"),
  presetDuplicate: $("presetDuplicateBtn"),
  presetRename: $("presetRenameBtn"),
  presetDelete: $("presetDeleteBtn"),
  historyRefresh: $("historyRefreshBtn"),
  historyScan: $("historyScanBtn"),
  historySearch: $("historySearch"),
  historyFilter: $("historyFilter"),
  historyDetailClose: $("historyDetailCloseBtn"),
  historyDetailPreview: $("historyDetailPreviewBtn"),
  historyPreviewClose: $("historyPreviewCloseBtn"),
  cleanupToggle: $("cleanupToggleBtn"),
  cleanupSummary: $("cleanupSummaryBtn"),
  cleanupPreview: $("cleanupPreviewBtn"),
  cleanupRun: $("cleanupRunBtn"),
  cleanupKeepRecent: $("cleanupKeepRecent"),
  cleanupOlderThan: $("cleanupOlderThan"),
  cleanupIncompleteOnly: $("cleanupIncompleteOnly"),
  cleanupIncludeWarnings: $("cleanupIncludeWarnings"),
  cleanupIncludeFailed: $("cleanupIncludeFailed"),
};

const ui = {
  particleLayer: $("particleLayer"),
  layout: $("layout"),
  statusPill: $("statusPill"),
  saveState: $("saveState"),
  jobMeta: $("jobMeta"),
  monitorPanel: $("monitorPanel"),
  logBox: $("logBox"),
  progressToggle: $("progressToggleBtn"),
  logPanel: $("logPanel"),
  backendLogBox: $("backendLogBox"),
  logCount: $("logCount"),
  logBubbleCount: $("logBubbleCount"),
  logDragHandle: $("logDragHandle"),
  candidatePanel: $("candidatePanel"),
  candidateList: $("candidateList"),
  candidateFilterbar: $("candidateFilterbar"),
  commentTabs: $("commentTabs"),
  commentSearch: $("commentSearch"),
  pickCount: $("pickCount"),
  resultPanel: $("resultPanel"),
  resultList: $("resultList"),
  cacheStatusBox: $("cacheStatusBox"),
  reexportRunDir: $("reexportRunDir"),
  previewPanel: $("previewPanel"),
  previewContent: $("previewContent"),
  previewPath: $("previewPath"),
  previewModeBadge: $("previewModeBadge"),
  imagePreviewPanel: $("imagePreviewPanel"),
  imagePreviewPath: $("imagePreviewPath"),
  imagePreviewCounter: $("imagePreviewCounter"),
  imagePreviewViewport: $("imagePreviewViewport"),
  imagePreviewThumbs: $("imagePreviewThumbs"),
  cookieSummary: $("cookieSummary"),
  cookieStateBadge: $("cookieStateBadge"),
  cookieEditor: $("cookieEditor"),
  loginOptions: $("loginOptions"),
  advancedFields: $("advancedFields"),
  topicMeta: $("topicMeta"),
  topicNameText: $("topicNameText"),
  topicPreviewMessage: $("topicPreviewMessage"),
  reportMonthField: $("reportMonthField"),
  weeklyWindowFields: $("weeklyWindowFields"),
  periodHint: $("periodHint"),
  preflightPanel: $("preflightPanel"),
  preflightSummary: $("preflightSummary"),
  preflightList: $("preflightList"),
  preflightOverlay: $("preflightOverlay"),
  preflightModalSummary: $("preflightModalSummary"),
  preflightModalList: $("preflightModalList"),
  helpOverlay: $("helpOverlay"),
  helpDialog: $("helpDialog"),
  helpDragHandle: $("helpDragHandle"),
  helpContent: $("helpContent"),
  helpClose: $("helpCloseBtn"),
  helpSuppressAutoPopup: $("helpSuppressAutoPopup"),
  historyTopbar: $("historyTopbar"),
  historyDropdown: $("historyDropdown"),
  historyBackdrop: $("historyBackdrop"),
  historyTopbarCount: $("historyTopbarCount"),
  historySummary: $("historySummary"),
  historyList: $("historyList"),
  historyDetailOverlay: $("historyDetailOverlay"),
  historyDetailMeta: $("historyDetailMeta"),
  historyDetailContent: $("historyDetailContent"),
  historyPreviewOverlay: $("historyPreviewOverlay"),
  historyPreviewContent: $("historyPreviewContent"),
  historyPreviewPath: $("historyPreviewPath"),
  cleanupDropdown: $("cleanupDropdown"),
  cleanupSummary: $("cleanupSummary"),
  cleanupPreviewBox: $("cleanupPreviewBox"),
};

const setBusy = (...args) => window.WeiboUtils.setBusy(...args);
const escapeHtml = (value) => window.WeiboUtils.escapeHtml(value);
const escapeAttr = (value) => window.WeiboUtils.escapeAttr(value);
const clamp = (...args) => window.WeiboUtils.clamp(...args);

let configController = null;
let taskController = null;

function setSaveState(text, state = "") {
  ui.saveState.textContent = text;
  ui.saveState.dataset.state = state;
}

function api(path, options = {}) {
  if (window.WeiboApi?.request) {
    return window.WeiboApi.request(path, options);
  }
  const init = {
    headers: { "Content-Type": "application/json" },
    ...options,
  };
  return fetch(path, init).then(async (response) => {
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.ok === false) {
      throw new Error(formatApiError(data, response.status));
    }
    return data;
  });
}

function formatApiError(data, status) {
  if (window.WeiboApi?.formatError) {
    return window.WeiboApi.formatError(data, status);
  }
  if (data && typeof data.error === "object" && data.error) {
    const message = data.error.message || `请求失败：${status}`;
    const suggestion = data.error.suggestion ? `建议：${data.error.suggestion}` : "";
    return [message, suggestion].filter(Boolean).join("。");
  }
  return String(data?.error || `请求失败：${status}`);
}

const themeController = window.WeiboTheme.createController({
  controls,
  onChange: () => saveConfigNow(),
});

const publication = window.WeiboPublication.createController({ api, showToast, fields });

const formController = window.WeiboForm.createController({
  publication,
  fields,
  controls,
  ui,
  getTheme: themeController.current,
});

const topicPreviewController = window.WeiboTopicPreview.createController({
  fields,
  ui,
  api,
  readForm,
});

const candidatesController = window.WeiboCandidates.createController({
  ui,
  controls,
  escapeHtml,
  escapeAttr,
  getCurrentJob: () => taskController?.getCurrentJob(),
});

const progressController = window.WeiboProgress.createController({
  ui,
  fields,
  getSelectedCount: (job) => candidatesController.currentSelectedCount(job),
});

const logsController = window.WeiboLogs.createController({
  ui,
  controls,
  escapeHtml,
  showToast,
  getCurrentJob: () => taskController?.getCurrentJob(),
  stageLabel: progressController.stageName,
  clamp,
  onPositionChange: () => configController?.scheduleSave(),
});

const toastController = window.WeiboToast.createController({ sanitizeLogMessage });

const clipboardController = window.WeiboUtils.createClipboard({
  showToast,
  appendClientLog,
});

const previewController = window.WeiboPreview.createController({
  ui,
  controls,
  api,
  setBusy,
  escapeHtml,
  escapeAttr,
  appendClientLog,
  showToast,
  copyText,
});

const imagePreviewController = window.WeiboImagePreview.createController({
  ui,
  controls,
  api,
  setBusy,
  escapeHtml,
  escapeAttr,
  appendClientLog,
  showToast,
});

previewController.setOnBeforeShow(() => imagePreviewController.hide());
imagePreviewController.setOnBeforeShow(() => previewController.hide());

const cacheController = window.WeiboCache.createController({
  publication,
  ui,
  controls,
  api,
  setBusy,
  escapeHtml,
  escapeAttr,
  copyText,
  showToast,
  appendClientLog,
  previewController,
  imagePreviewController,
});

const presetController = window.WeiboPresets.createController({
  fields,
  controls,
  api,
  setBusy,
  showToast,
  formController,
  scheduleConfigSave,
  onPresetApplied: () => {
    preflightController.resetInline();
    topicPreviewController.resetIssueAutoState();
    topicPreviewController.scheduleRefresh(0);
  },
});

const historyController = window.WeiboHistory.createController({
  ui,
  controls,
  api,
  setBusy,
  escapeHtml,
  escapeAttr,
  copyText,
  showToast,
  appendClientLog,
  progressController,
  previewController,
  renderJob: (job) => taskController?.renderJob(job),
  getCurrentJob: () => taskController?.getCurrentJob(),
  startRecovery: async (runId, repair) => {
    const response = await api("/api/history/resume", {
      method: "POST", body: JSON.stringify({ run_id: runId, repair, cookie: fields.cookie.value.trim() }),
    });
    candidatesController.reset();
    cacheController.resetPreviewCache();
    previewController.reset();
    taskController.renderJob(response.data?.job ?? response.job);
    taskController.startPolling();
  },
});

const outputCleanupController = window.WeiboOutputCleanup.createController({
  ui,
  controls,
  api,
  setBusy,
  escapeHtml,
  showToast,
  appendClientLog,
});

const helpController = window.WeiboHelp.createController({
  ui,
  api,
  previewController,
  appendClientLog,
  clamp,
  setSaveState,
});

const particlesController = window.WeiboParticles.createController({
  ui,
  clamp,
});

const cookieController = window.WeiboCookie.createController({
  fields,
  controls,
  ui,
  api,
  setBusy,
  showToast,
  appendClientLog,
  saveConfigNow,
  scheduleConfigSave,
  resetPreflightInline,
});

configController = window.WeiboConfig.createController({
  api,
  formController,
  themeController,
  cookieController,
  logsController,
  setSaveState,
});

const preflightController = window.WeiboPreflight.createController({
  ui,
  controls,
  readForm,
  escapeHtml,
  escapeAttr,
});

taskController = window.WeiboTask.createController({
  publication,
  controls,
  api,
  setBusy,
  readForm,
  saveConfigNow,
  renderPreflightInline,
  showPreflightModal,
  showToast,
  appendClientLog,
  progressController,
  logsController,
  candidatesController,
  cacheController,
  historyController,
  outputCleanupController,
  previewController,
});

function readForm() {
  return formController.readForm();
}

function scheduleConfigSave() {
  configController?.scheduleSave();
}

async function saveConfigNow() {
  return configController?.saveNow();
}

function sanitizeLogMessage(message) {
  return logsController.sanitize(message);
}

function appendClientLog(message) {
  toastController.appendClientLog(message);
}

function showToast(message, state = "success") {
  toastController.show(message, state);
}

function renderPreflightInline(preflight, options = {}) {
  return preflightController.renderInline(preflight, options);
}

function resetPreflightInline() {
  preflightController.resetInline();
}

function showPreflightModal(preflight, canProceed, payload) {
  preflightController.showModal(preflight, canProceed, payload);
}

async function copyText(text, successMessage) {
  return clipboardController.copy(text, successMessage);
}

window.WeiboEvents.bind({
  fields,
  controls,
  ui,
  taskController,
  formController,
  cookieController,
  candidatesController,
  cacheController,
  presetController,
  topicPreviewController,
  historyController,
  outputCleanupController,
  previewController,
  imagePreviewController,
  logsController,
  preflightController,
  helpController,
  configController,
});

themeController.init();
particlesController.init();

configController
  .initDefaults()
  .then(async (defaults = {}) => {
    preflightController.restoreCache();
    // Live status must not wait for scanning the output tree.
    taskController.refreshStatus();
    historyController.bootstrap();
    await presetController.load();
    topicPreviewController.resetIssueAutoState();
    topicPreviewController.scheduleRefresh(0);
    helpController.setSuppressAutoPopup(defaults.suppress_help_on_startup ?? true);
    if (!helpController.isSuppressAutoPopup()) helpController.load();
  })
  .catch((err) => {
    appendClientLog(err.message);
  });
