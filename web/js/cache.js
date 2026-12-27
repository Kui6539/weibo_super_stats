window.WeiboCache = {
  createController({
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
    publication,
  }) {
    let autoPreviewResultKey = "";
    let lastCacheStatusKey = "";
    let lastCacheCanReexport = false;
    let currentRunDir = "";

    function renderResult(job, { reexport = false } = {}) {
      const result = job?.result;
      if (!result) {
        ui.resultPanel.classList.add("hidden");
        ui.monitorPanel.classList.remove("collapsed");
        controls.preview.classList.add("hidden");
        controls.preview.disabled = true;
        controls.openResultDir.classList.add("hidden");
        controls.openResultDir.disabled = true;
        if (ui.cacheStatusBox) ui.cacheStatusBox.textContent = "尚未检查缓存";
        if (controls.reexport) controls.reexport.disabled = true;
        lastCacheStatusKey = "";
        lastCacheCanReexport = false;
        previewController.reset();
        imagePreviewController?.reset();
        autoPreviewResultKey = "";
        return;
      }
      ui.resultPanel.classList.remove("hidden");
      ui.monitorPanel.classList.add("collapsed");
      controls.openResultDir.classList.remove("hidden");
      controls.openResultDir.disabled = false;
      currentRunDir = result.run_dir || result.manifest?.run_dir || "";
      syncImagePreview(result, reexport);
      renderResultList(result);
      const birthday = result.report_mode === "birthday";
      document.getElementById("cacheTools").classList.toggle("hidden", birthday);
      if (birthday) return;
      if (ui.reexportRunDir && result.run_dir && ui.reexportRunDir.value !== result.run_dir) {
        ui.reexportRunDir.value = result.run_dir;
      }
      if (!reexport && result.run_dir && result.run_dir !== lastCacheStatusKey) {
        checkCacheStatus({ silent: true });
      }
    }

    function resetPreviewCache() {
      autoPreviewResultKey = "";
      currentRunDir = "";
    }

    function renderResultList(result) {
      const manifest = result.manifest || {};
      const files = manifest.files || {};
      const warnings = result.warnings || manifest.warnings || [];
      const failedImageCount = Number(result.failed_image_count || manifest.failed_image_count || 0);
      const imagePages = firstNonEmpty(files.image_report_pages, result.image_report_pages);
      const activity = result.activity_coverage || manifest.activity_coverage;
      const q = manifest.integrity;
      const stages = { init: "初始化", crawl: "采集", hydrate: "正文", score: "评论与评分", selection: "人工确认", images: "配图", export: "导出" };
      if (result.report_mode === "birthday") stages.score = "生贺评论";
      const timing = Object.entries(result.stage_seconds || manifest.stage_seconds || {})
        .map(([key, time]) => `${stages[key] || key} ${Number(time).toFixed(1)} 秒`).join(" · ");
      const primaryRows = [
        result.birthday_review ? resultInfoRow("生贺候选", "共 " + result.total_posts + " 帖 · " + result.candidate_count + " 条候选") : "",
        resultFileRow("生贺审核页", normalizeFileItem(null, "生贺审核页", result.birthday_review, "birthday_review")),
        result.report_mode === "birthday" && result.selected_count ? resultInfoRow("生贺特辑", "入选 " + result.selected_count + " 条") : "",
        resultInfoRow("导出目录", result.run_dir || manifest.run_dir, true),
        resultFileRow("ZIP 压缩包", normalizeFileItem(result.zip_path, "ZIP 压缩包")),
        q ? resultInfoRow("数据核对", `总帖 ${q.total} · 合格 ${manifest.eligible_count ?? "未知"} · 候选 ${manifest.candidate_count} · 入选 ${manifest.selected_count} · 正文待核 ${q.text_partial} · 评论 ${q.captured}/${q.declared}（${q.comment_partial} 帖不全，${q.comment_missing} 帖未取得） · 配图已存 ${q.image_saved ?? "未知"}，失败 ${q.image_failed ?? "未知"}`, false, (q.comment_missing || q.comment_partial || q.image_failed || q.text_partial) ? "warning" : "") : "",
        timing ? resultInfoRow(result.stage_seconds ? "阶段用时" : "原任务用时（打包前）", timing, false) : "",
        activity ? resultInfoRow("活动采集状态", `参赛帖 ${activity.entry_count ?? "未知"} · 评论范围 ${activity.comment_scope_post_count ?? "未知"} 帖 · 实抓 ${activity.captured_comment_count ?? "未知"} 评论 · 待补抓 ${activity.partial_comment_posts ?? "未知"} 帖 · 缺口 ${activity.missing_comment_count ?? "未知"} 评论`, false, activity.status === "needs_review" ? "warning" : "") : "",
        resultFileRow("活动总览与离线复核页面", normalizeFileItem(files.activity_html, "活动总览与离线复核页面", result.activity_html, "open_activity")),
        resultFileRow("Markdown 文件", normalizeFileItem(files.markdown, "Markdown", result.md, "preview_markdown")),
        ...arrayFileRows("DOCX 文件", files.docx || result.docx),
        resultFileRow("总 DOCX", normalizeFileItem(files.docx_sum, "总 DOCX", result.docx_sum)),
        resultFileRow("XLSX 文件", normalizeFileItem(files.xlsx || files.excel, "XLSX", result.xlsx)),
        resultFileRow("CSV 文件", normalizeFileItem(files.csv, "CSV", result.csv)),
        resultFileRow("微博正文 txt", normalizeFileItem(files.weibo_body, "微博正文 txt", result.weibo_body)),
        resultFileRow("长图预览 HTML", normalizeFileItem(files.image_report_preview, "长图预览 HTML", result.image_report_preview, "preview_image_report")),
        ...imagePageRows("长图 JPG", imagePages),
      ].filter(Boolean);
      const auxiliaryRows = [
        resultFileRow("全超话评论覆盖核对 CSV", normalizeFileItem(files.activity_scope_csv, "评论覆盖核对", result.activity_scope_csv)),
        resultFileRow("活动抓取核对 JSON", normalizeFileItem(files.activity_audit, "抓取核对", result.activity_audit)),
        resultFileRow("活动总览与人工复核 XLSX", normalizeFileItem(files.activity_review, "活动总览与人工复核 XLSX", result.activity_review)),
        resultFileRow("二创区作品榜 CSV", normalizeFileItem(files.activity_fanwork_csv, "二创区作品榜 CSV", result.activity_fanwork_csv)),
        resultFileRow("非二创区作品榜 CSV", normalizeFileItem(files.activity_nonfanwork_csv, "非二创区作品榜 CSV", result.activity_nonfanwork_csv)),
        resultFileRow("评论数量榜 CSV", normalizeFileItem(files.activity_commenter_csv, "评论数量榜 CSV", result.activity_commenter_csv)),
        resultFileRow("活动参赛帖 CSV", normalizeFileItem(files.activity_posts_csv, "活动参赛帖 CSV", result.activity_posts_csv)),
        resultFileRow("活动全部评论 CSV", normalizeFileItem(files.activity_comments_csv, "活动全部评论 CSV", result.activity_comments_csv)),
        resultFileRow("活动完整数据 JSON", normalizeFileItem(files.activity_data_json, "活动完整数据 JSON", result.activity_data_json)),
        resultFileRow("summary txt 文件", normalizeFileItem(files.summary, "summary txt", result.summary)),
        resultFileRow("长图 metadata", normalizeFileItem(files.image_report_metadata, "长图 metadata", result.image_report_metadata)),
        resultFileRow("images 图片目录", normalizeFileItem(files.images || files.images_dir, "images 图片目录", result.image_dir, "open_result_dir")),
      ].filter(Boolean);
      const rows = [
        ...primaryRows,
        auxiliaryRows.length ? resultDetailsSection(auxiliaryRows) : "",
        failedImageCount ? resultInfoRow("失败图片数量", `${failedImageCount} 张`, false) : "",
        ...warnings.map((warning) => resultInfoRow("警告", warning, false, "warning")),
      ].filter(Boolean);
      ui.resultList.innerHTML = rows.join("");
    }

    function syncImagePreview(result, force) {
      const manifest = result?.manifest || {};
      const files = manifest.files || {};
      const runDir = currentRunDir;
      const mdPath = resolvePreviewPath(firstNonEmpty(result?.md, files.markdown), runDir);
      const pages = resolvePreviewPages(firstNonEmpty(result?.image_report_pages, files.image_report_pages), runDir);
      const previewHtml = resolvePreviewPath(firstNonEmpty(result?.image_report_preview, files.image_report_preview), runDir);
      imagePreviewController?.setPages({ pages, mdPath, runDir, previewHtml });
      const canPreview = Boolean(mdPath || pages.length);
      controls.preview.disabled = !canPreview;
      controls.preview.classList.toggle("hidden", !canPreview);
      if (!pages.length) imagePreviewController?.hide();
      if (!force && mdPath === autoPreviewResultKey) return;
      autoPreviewResultKey = mdPath;
      if (!mdPath) {
        previewController.reset();
        window.dispatchEvent(new CustomEvent("weibo:preview-mode-change"));
        return;
      }
      previewController.load({ auto: true, mdPath }).then(() => {
        window.dispatchEvent(new CustomEvent("weibo:preview-mode-change"));
      });
    }

    function resolvePreviewPages(value, runDir) {
      if (!value) return [];
      const rows = Array.isArray(value) ? value : [value];
      return rows.map((item) => resolvePreviewPath(item, runDir)).filter(Boolean);
    }

    function resolvePreviewPath(value, runDir) {
      const text = String(value?.path || value?.relative_path || value?.name || value || "").trim();
      if (!text) return "";
      if (/^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|\/\/)/.test(text) || text.startsWith("/") || /^[a-zA-Z]:[\\/]/.test(text)) {
        return text;
      }
      const base = String(runDir || "").trim();
      if (!base) return text;
      return `${base.replace(/[\\/]+$/, "")}/${text.replace(/^[\\/]+/, "")}`;
    }

    function firstNonEmpty(...values) {
      for (const value of values) {
        if (Array.isArray(value)) {
          if (value.length > 0) return value;
          continue;
        }
        if (value) return value;
      }
      return null;
    }

    function resultDetailsSection(rows) {
      return `
    <details class="result-details">
      <summary>查看辅助文件（${rows.length}）</summary>
      <div class="result-details-list">${rows.join("")}</div>
    </details>`;
    }

    function arrayFileRows(label, value) {
      if (!value) return [];
      const rows = Array.isArray(value) ? value : [value];
      return rows.map((item, index) => {
        const rowLabel = rows.length > 1 ? `${label} ${index + 1}` : label;
        return resultFileRow(rowLabel, normalizeFileItem(item, rowLabel));
      });
    }

    function imagePageRows(label, value) {
      if (!value) return [];
      const rows = Array.isArray(value) ? value : [value];
      return rows.map((item, index) => {
        const rowLabel = rows.length > 1 ? `${label} ${index + 1}` : label;
        return resultFileRow(
          rowLabel,
          normalizeFileItem(item, rowLabel, "", "preview_image_page", { previewIndex: index }),
        );
      });
    }

    function normalizeFileItem(item, label, fallbackPath = "", action = "", extra = {}) {
      if (!item && fallbackPath) return pathToFileItem(label, fallbackPath, action, extra);
      if (!item) return null;
      if (typeof item === "string") return pathToFileItem(label, item, action, extra);
      if (item.path || item.relative_path || item.name) return { ...item, ...extra, action: item.action || action };
      return pathToFileItem(label, String(item), action, extra);
    }

    function pathToFileItem(label, path, action = "", extra = {}) {
      if (!path) return null;
      const name = String(path).split(/[\\/]/).filter(Boolean).pop() || String(path);
      return { label, name, path: String(path), relative_path: String(path), exists: true, action, ...extra };
    }

    function resultFileRow(label, item) {
      if (!item) return "";
      const path = item.path || "";
      const exists = item.exists !== false;
      const action = item.action || "";
      const previewButton =
        action === "preview_markdown"
          ? `<button type="button" class="secondary small-button" data-preview-md="1">预览 Markdown</button>`
          : action === "preview_image_report" && (imagePreviewController?.hasPages() || autoPreviewResultKey)
            ? `<button type="button" class="secondary small-button" data-preview-image-report="1">预览长图</button>`
            : action === "preview_image_page"
              ? `<button type="button" class="secondary small-button" data-preview-image-page="${escapeAttr(String(item.previewIndex ?? 0))}">预览此张</button>`
              : "";
      const openButton =
        action === "birthday_review"
          ? '<button type="button" class="secondary small-button" data-birthday-review>打开审核页</button><button type="button" class="secondary small-button" data-birthday-publish>按清单导出</button>'
          : action === "open_activity"
          ? `<button type="button" class="secondary small-button" data-open-activity="1">打开活动复核页面</button>`
          : action === "open_result_dir"
          ? `<button type="button" class="secondary small-button" data-open-result="1">打开导出目录</button>`
          : "";
      return `
    <div class="result-row file-row ${exists ? "exists" : "missing"}">
      <div class="result-label">${escapeHtml(label)}</div>
      <div class="result-value">
        <div class="result-file-head">
          <strong>${escapeHtml(item.name || "未生成")}</strong>
          <span class="mini-badge">${exists ? "存在" : "不存在"}</span>
        </div>
        <div class="result-path">${escapeHtml(item.relative_path || path || "")}</div>
        <div class="result-actions">
          ${previewButton}
          ${openButton}
          ${path ? `<button type="button" class="secondary small-button" data-copy-path="${escapeAttr(path)}">复制路径</button>` : ""}
        </div>
      </div>
    </div>`;
    }

    function resultInfoRow(label, value, copyable = false, state = "") {
      return `
    <div class="result-row ${state}">
      <div class="result-label">${escapeHtml(label)}</div>
      <div class="result-value">
        <div class="result-path">${escapeHtml(value || "")}</div>
        ${copyable && value ? `<div class="result-actions"><button type="button" class="secondary small-button" data-copy-path="${escapeAttr(value)}">复制路径</button></div>` : ""}
      </div>
    </div>`;
    }

    function handleResultClick(event) {
      const copyButton = event.target.closest("[data-copy-path]");
      if (copyButton) {
        copyText(copyButton.dataset.copyPath || "", "路径已复制。");
        return;
      }
      if (event.target.closest("[data-preview-md]")) {
        previewController.load({ mdPath: autoPreviewResultKey }).then(() => {
          window.dispatchEvent(new CustomEvent("weibo:preview-mode-change", { detail: { mode: "md" } }));
        });
        return;
      }
      if (event.target.closest("[data-open-result]")) {
        openResultDir();
        return;
      }
      if (event.target.closest("[data-preview-image-report]")) {
        if (!imagePreviewController?.hasPages()) return imagePreviewController?.openInNewWindow();
        imagePreviewController.show();
        window.dispatchEvent(new CustomEvent("weibo:preview-mode-change", { detail: { mode: "pic" } }));
        return;
      }
      const imagePageButton = event.target.closest("[data-preview-image-page]");
      if (imagePageButton) {
        imagePreviewController?.showPage(imagePageButton.dataset.previewImagePage || 0);
        window.dispatchEvent(new CustomEvent("weibo:preview-mode-change", { detail: { mode: "pic" } }));
      }
      if (event.target.closest("[data-birthday-review]")) return publication.openReview(currentRunDir);
      if (event.target.closest("[data-birthday-publish]")) {
        publication.usePackage(currentRunDir);
        document.getElementById("birthdayPublish").scrollIntoView({ block: "center" });
        return;
      }
      if (event.target.closest("[data-open-activity]")) {
        api("/api/activity/open-review", {method: "POST", body: JSON.stringify({run_dir: currentRunDir || ui.reexportRunDir?.value})})
          .catch(err => appendClientLog(err.message));
      }
    }

    async function openResultDir() {
      setBusy(controls.openResultDir, true, "正在打开");
      try {
        const data = await api("/api/open-result-dir", { method: "POST", body: JSON.stringify({ run_dir: currentRunDir }) });
        showToast(`已打开：${data.path || "导出目录"}`);
      } catch (err) {
        appendClientLog(err.message);
      } finally {
        setBusy(controls.openResultDir, false);
      }
    }

    async function checkCacheStatus(options = {}) {
      const runDir = (ui.reexportRunDir?.value || "").trim();
      if (!runDir) {
        if (!options.silent) showToast("请先填写运行目录。", "warning");
        return null;
      }
      if (!options.silent) setBusy(controls.checkCache, true, "正在检查");
      try {
        const response = await api("/api/cache-status", {
          method: "POST",
          body: JSON.stringify({ run_dir: runDir }),
        });
        const data = response.data || response;
        lastCacheStatusKey = runDir;
        lastCacheCanReexport = Boolean(data.can_reexport);
        renderCacheStatus(data);
        controls.reexport.disabled = !lastCacheCanReexport;
        if (!options.silent) {
          showToast(lastCacheCanReexport ? "缓存完整，可以重新生成报告。" : "缓存不完整，无法重新生成。", lastCacheCanReexport ? "success" : "warning");
        }
        return data;
      } catch (err) {
        lastCacheCanReexport = false;
        controls.reexport.disabled = true;
        renderCacheStatus({ has_cache: false, can_reexport: false, missing: [err.message], files: {} });
        if (!options.silent) appendClientLog(err.message);
        return null;
      } finally {
        if (!options.silent) setBusy(controls.checkCache, false);
      }
    }

    async function reexportReport() {
      const runDir = (ui.reexportRunDir?.value || "").trim();
      if (!runDir) {
        showToast("请先填写运行目录。", "warning");
        return;
      }
      if (!selectedReexportTypes().length) return showToast("请至少选择一种重新生成格式。", "warning");
      setBusy(controls.reexport, true, "正在生成");
      try {
        const response = await api("/api/reexport", {
          method: "POST",
          body: JSON.stringify({
            run_dir: runDir,
            selected_post_ids: null,
            export_types: selectedReexportTypes(),
          }),
        });
        const data = response.data || response;
        showToast(data.message || "重新生成完成。", "success");
        if (data.result) {
          renderResult({ result: data.result }, { reexport: true });
        }
        await checkCacheStatus({ silent: true });
      } catch (err) {
        appendClientLog(err.message);
      } finally {
        setBusy(controls.reexport, false);
        controls.reexport.disabled = !lastCacheCanReexport;
      }
    }

    function selectedReexportTypes() {
      return Array.from(document.querySelectorAll("input[name='reexportType']:checked")).map((item) => item.value);
    }

    function renderCacheStatus(status) {
      if (!ui.cacheStatusBox) return;
      const files = status.files || {};
      const rows = [
        cacheStatusLine("cache/ 文件夹", Boolean(status.has_cache)),
        cacheStatusLine("原始帖子缓存", Boolean(files.posts_raw)),
        cacheStatusLine("正文补全缓存", Boolean(files.posts_hydrated)),
        cacheStatusLine("评分缓存", Boolean(files.posts_scored)),
        cacheStatusLine("候选缓存", Boolean(files.candidates)),
        cacheStatusLine("人工选择缓存", Boolean(files.selected_posts)),
        cacheStatusLine(`评论缓存 ${Number(status.comments_count || 0)} 个`, Number(status.comments_count || 0) > 0),
        cacheStatusLine("图片清单", Boolean(files.images_manifest)),
        cacheStatusLine("可重新生成报告", Boolean(status.can_reexport)),
      ];
      const missing = (status.missing || []).map((item) => `<div class="cache-status-line missing"><span>缺少</span><strong>${escapeHtml(item)}</strong></div>`);
      ui.cacheStatusBox.innerHTML = [...rows, ...missing].join("");
    }

    function cacheStatusLine(label, ok) {
      return `<div class="cache-status-line ${ok ? "ok" : "missing"}"><span>${ok ? "✓" : "✗"} ${escapeHtml(label)}</span><strong>${ok ? "是" : "否"}</strong></div>`;
    }

    function resetCacheStatus() {
      lastCacheStatusKey = "";
      lastCacheCanReexport = false;
      controls.reexport.disabled = true;
      ui.cacheStatusBox.textContent = "运行目录已修改，请重新检查缓存";
    }

    return {
      renderResult,
      handleResultClick,
      openResultDir,
      checkCacheStatus,
      reexportReport,
      resetCacheStatus,
      resetPreviewCache,
      hasMarkdown: () => Boolean(autoPreviewResultKey),
    };
  },
};
