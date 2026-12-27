window.WeiboHelp = {
  createController({ ui, api, previewController, appendClientLog, clamp, setSaveState }) {
    let dragState = null;
    let suppressAutoPopup = false;
    let preferenceSaveSeq = 0;
    let loaded = false;
    let loadingPromise = null;

    async function load() {
      if (loaded) {
        show();
        return;
      }
      if (loadingPromise) {
        await loadingPromise;
        if (loaded) show();
        return;
      }
      loadingPromise = loadContent();
      try {
        await loadingPromise;
        if (loaded) show();
      } finally {
        loadingPromise = null;
      }
    }

    async function loadContent() {
      try {
        const data = await api("/api/help-doc");
        ui.helpContent.innerHTML = previewController.renderMarkdown(data.markdown || "");
        previewController.bindImages(ui.helpContent);
        loaded = true;
      } catch (err) {
        appendClientLog(err.message);
      }
    }

    function show() {
      ui.helpOverlay.classList.add("visible");
      ui.helpOverlay.setAttribute("aria-hidden", "false");
      ui.helpClose.focus();
    }

    function close() {
      ui.helpOverlay.classList.remove("visible");
      ui.helpOverlay.setAttribute("aria-hidden", "true");
      if (dragState) stopDrag();
      if (ui.helpDialog) {
        ui.helpDialog.style.removeProperty("left");
        ui.helpDialog.style.removeProperty("top");
        ui.helpDialog.style.removeProperty("transform");
      }
    }

    function setSuppressAutoPopup(value) {
      suppressAutoPopup = value === true || value === "true" || value === "1";
      if (ui.helpSuppressAutoPopup) {
        ui.helpSuppressAutoPopup.checked = suppressAutoPopup;
      }
    }

    async function handleSuppressChange() {
      setSuppressAutoPopup(Boolean(ui.helpSuppressAutoPopup?.checked));
      await saveSuppressPreference();
    }

    async function saveSuppressPreference() {
      const saveSeq = ++preferenceSaveSeq;
      setSaveState?.("配置待保存", "pending");
      try {
        await api("/api/config", {
          method: "POST",
          body: JSON.stringify({ suppress_help_on_startup: suppressAutoPopup }),
        });
        if (saveSeq === preferenceSaveSeq) {
          setSaveState?.("配置已保存", "saved");
        }
      } catch (err) {
        if (saveSeq === preferenceSaveSeq) {
          setSaveState?.(`配置保存失败：${err.message}`, "error");
        }
        appendClientLog(err.message);
      }
    }

    function startDrag(event) {
      if (event.button !== 0 || event.target.closest("button, a, input, textarea, label")) return;
      const rect = ui.helpDialog.getBoundingClientRect();
      dragState = {
        offsetX: event.clientX - rect.left,
        offsetY: event.clientY - rect.top,
      };
      ui.helpDialog.classList.add("dragging");
      ui.helpDialog.style.left = `${rect.left}px`;
      ui.helpDialog.style.top = `${rect.top}px`;
      ui.helpDialog.style.transform = "none";
      window.addEventListener("pointermove", dragDialog);
      window.addEventListener("pointerup", stopDrag, { once: true });
      event.preventDefault();
    }

    function dragDialog(event) {
      if (!dragState) return;
      const rect = ui.helpDialog.getBoundingClientRect();
      const margin = 0;
      const maxLeft = Math.max(margin, window.innerWidth - rect.width - margin);
      const maxTop = Math.max(margin, window.innerHeight - rect.height - margin);
      const left = clamp(event.clientX - dragState.offsetX, margin, maxLeft);
      const top = clamp(event.clientY - dragState.offsetY, margin, maxTop);
      ui.helpDialog.style.left = `${left}px`;
      ui.helpDialog.style.top = `${top}px`;
    }

    function stopDrag() {
      dragState = null;
      ui.helpDialog.classList.remove("dragging");
      window.removeEventListener("pointermove", dragDialog);
    }

    function handleOverlayClick(event) {
      if (event.target === ui.helpOverlay) close();
    }

    function handleEscape(event) {
      if (event.key === "Escape" && ui.helpOverlay.classList.contains("visible")) {
        close();
      }
    }

    return {
      load,
      show,
      close,
      setSuppressAutoPopup,
      handleSuppressChange,
      isSuppressAutoPopup: () => suppressAutoPopup,
      startDrag,
      handleOverlayClick,
      handleEscape,
    };
  },
};
