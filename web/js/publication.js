window.WeiboPublication = {
  createController({ api, showToast, fields }) {
    const el = id => document.getElementById(id);
    const step = el("birthdayAction");
    const packages = el("birthdayPackage");
    const review = el("birthdayReviewBtn");
    const selection = el("birthdaySelection");
    const dialog = el("periodDialog");
    const post = async (path, params = {}) => {
      const response = await api(path, { method: "POST", body: JSON.stringify(params) });
      return response.data || response;
    };
    let ticket = 0;
    let preferredPackage = "";

    function showInfo(lines) {
      el("periodTitle").textContent = fields.reportMode.selectedOptions[0].textContent + "说明";
      el("periodHint").replaceChildren(...lines.map(text => {
        const p = document.createElement("p");
        p.textContent = text;
        return p;
      }));
      dialog.showModal();
    }
    el("periodCloseBtn").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", event => {
      const rect = dialog.getBoundingClientRect();
      if (event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right ||
          event.clientY < rect.top || event.clientY > rect.bottom)) dialog.close();
    });

    function isExport() {
      return fields.reportMode.value === "birthday" && step.value === "export";
    }

    async function refreshPackages() {
      const request = ++ticket;
      const previous = packages.value;
      const preferred = preferredPackage || previous;
      review.disabled = packages.disabled = true;
      try {
        const data = await post("/api/birthday/packages");
        if (request !== ticket) return;
        const items = data.packages || [];
        const options = items.map(item => {
          const option = new Option(item.label, item.path);
          option.title = item.path;
          return option;
        });
        packages.replaceChildren(...(options.length ? options : [new Option("暂无审核包，请先采集候选", "")]));
        const chosen = items.find(item => item.path === preferred) ||
          items.find(item => item.year === el("birthdayYear").value);
        if (chosen) packages.value = chosen.path;
        preferredPackage = "";
        if (previous && previous !== packages.value) selection.value = "";
        packages.title = packages.value;
        review.disabled = packages.disabled = !packages.value;
      } catch (err) {
        if (request !== ticket) return;
        packages.replaceChildren(new Option("读取失败，请刷新", ""));
        showToast(err.message, "warning");
      }
    }

    function sync() {
      const offline = isExport();
      el("birthdayCollect").classList.toggle("hidden", offline);
      el("birthdayPublish").classList.toggle("hidden", !offline);
      for (const id of ["topicField", "cookiePanel", "outputField", "advancedFields", "preflightPanel"]) {
        el(id).classList.toggle("offline-hidden", offline);
      }
      el("advancedModeToggle").closest("label").classList.toggle("hidden", offline);
      if (offline) refreshPackages();
    }

    async function exportPayload() {
      if (packages.disabled || !packages.value) throw new Error("请选择已完成的生贺候选包。");
      const file = selection.files[0];
      if (!file) throw new Error("请先选择审核页下载的 selection.json。");
      let ids;
      try {
        ids = JSON.parse((await file.text()).replace(/^\uFEFF/, "")).selected_post_ids;
      } catch {
        throw new Error("无法读取入选清单，请使用审核页下载的 JSON 文件。");
      }
      if (!Array.isArray(ids) || !ids.length) throw new Error("清单中没有入选帖子，请重新审核并下载。");
      return { package: packages.value, selected_post_ids: ids, html_only: el("birthdayHtmlOnly").checked };
    }

    function openReview(path) {
      return post("/api/birthday/open-review", { package: path }).catch(err => showToast(err.message, "warning"));
    }

    function usePackage(path) {
      preferredPackage = path;
      selection.value = "";
      fields.reportMode.value = "birthday";
      step.value = "export";
      fields.reportMode.dispatchEvent(new Event("change"));
    }

    review.addEventListener("click", () => openReview(packages.value));
    el("birthdayReloadBtn").addEventListener("click", refreshPackages);
    packages.addEventListener("change", () => {
      selection.value = "";
      packages.title = packages.value;
    });

    return { sync, showInfo, isExport, exportPayload, usePackage, openReview };
  },
};
