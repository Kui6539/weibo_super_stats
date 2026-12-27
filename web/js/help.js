window.WeiboHelp = {
  createController({ ui, api, previewController, appendClientLog }) {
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
      handleOverlayClick,
      handleEscape,
    };
  },
};
