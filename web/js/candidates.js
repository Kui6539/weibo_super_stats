window.WeiboCandidates = {
  createController({ ui, controls, escapeHtml, escapeAttr, getCurrentJob }) {
    let candidateJobId = "";
    let candidateSelections = new Set();
    let candidateExpanded = new Set();
    const commentReview = window.WeiboCommentReview.createController({
      ui, escapeHtml, escapeAttr, onChange: options => render(getCurrentJob?.(), options),
    });

    function render(job, { fromTop = false } = {}) {
      if (job?.status !== "awaiting_selection") {
        ui.layout.classList.remove("has-candidate");
        ui.candidatePanel.setAttribute("aria-hidden", "true");
        return;
      }

      ui.layout.classList.add("has-candidate");
      ui.candidatePanel.setAttribute("aria-hidden", "false");
      const required = requiredPickCount(job);
      const candidates = job.candidates || [];

      if (candidateJobId !== job.id) {
        fromTop = true;
        candidateJobId = job.id;
        candidateSelections = new Set(job.saved_selection?.indexes ?? candidates.slice(0, required).map(item => Number(item.index)));
        candidateExpanded = new Set();
      }

      const quality = document.getElementById("reviewQuality");
      if (quality && job.integrity?.total) {
        const q = job.integrity, saved = job.saved_selection || {};
        const notes = [`共 ${q.total} 帖 · 正文待核 ${q.text_partial} · 已取评论 ${q.captured}/${q.declared}`];
        if (q.comment_missing || q.comment_partial) {
          notes.push(`${q.comment_partial} 帖评论不全，${q.comment_missing} 帖未取得。榜单仅含已取得的评论。`);
        }
        if (q.comment_http_414) notes.push(`${q.comment_http_414} 帖遇到 HTTP 414，可在历史任务中补抓评论。`);
        if (saved.indexes) notes.push("已恢复原入选，请复核后提交。");
        if (saved.missing) notes.push(`${saved.missing} 条原入选已不在候选中，请手动补选。`);
        if (saved.comments_changed) notes.push("原榜单人选已不全，请重新选择评论者。");
        quality.textContent = notes.join(" ");
        quality.hidden = false;
      } else if (quality) quality.hidden = true;
      commentReview.initialize(job);
      commentReview.renderControls();
      const visible = commentReview.isPosts() ? filterAndSort(candidates) : [];
      ui.candidateList.innerHTML = !commentReview.isPosts() ? commentReview.renderList() : visible.length
        ? visible.map((item) => cardHtml(item)).join("")
        : `<div class="empty-state">没有匹配的候选帖子</div>`;
      if (fromTop) {
        // Both containers can scroll on small screens. Do not move the document
        // or jump back to the top when reordering, expanding or selecting rows.
        ui.candidatePanel.scrollTop = 0;
        ui.candidateList.scrollTop = 0;
      }
      updatePickCount(job);
    }

    function reset() {
      candidateJobId = "";
      candidateSelections = new Set();
      candidateExpanded = new Set();
      commentReview.reset();
    }

    function requiredPickCount(job) {
      return Number(job?.required_pick_count || 15);
    }

    function filterAndSort(candidates) {
      const filter = controls.candidateFilter.value || "all";
      const sort = controls.candidateSort.value || "score";
      const threshold = highCommentThreshold(candidates);
      return [...candidates]
        .filter((item) => {
          const index = Number(item.index);
          if (filter === "selected") return candidateSelections.has(index);
          if (filter === "unselected") return !candidateSelections.has(index);
          if (filter === "images") return Number(item.image_count || 0) > 0;
          if (filter === "high_comments") return Number(item.comments || 0) >= threshold;
          return true;
        })
        .sort((a, b) => compare(a, b, sort));
    }

    function highCommentThreshold(candidates) {
      const maxComments = Math.max(0, ...candidates.map((item) => Number(item.comments || 0)));
      return Math.max(10, Math.ceil(maxComments * 0.6));
    }

    function compare(a, b, sort) {
      if (sort === "publish_time") {
        const aTime = Date.parse(a.publish_time || "") || 0;
        const bTime = Date.parse(b.publish_time || "") || 0;
        return bTime - aTime;
      }
      return Number(b[sort] || 0) - Number(a[sort] || 0);
    }

    function scoreDetail(d) {
      if (d?.final_score == null) return "";
      const parts = [["点赞", d.likes_score], ["非作者评论", d.non_author_comment_score],
        ["作者回复", d.author_reply_score], ["转发", d.repost_score], ["基础分", d.base_score],
        ["校准前分数", d.initial_final_score], ["时间权重", d.time_weight], ["最终分数", d.final_score]];
      return `<details class="score-detail"><summary>评分明细</summary><div>${parts.filter(([,v]) => v != null)
        .map(([k,v]) => `<span>${k} <b>${escapeHtml(v)}</b></span>`).join("")}</div></details>`;
    }

    function cardHtml(item) {
      const index = Number(item.index);
      const checked = candidateSelections.has(index);
      const expanded = candidateExpanded.has(index);
      const rawContent = expanded ? item.content_full || item.content || "" : item.content_excerpt || item.content || "";
      const content = cleanCandidateText(rawContent);
      const imageCount = Number(item.image_count || 0);
      const previewPaths = Array.isArray(item.image_preview_paths) ? item.image_preview_paths : [];
      const previewUrls = previewPaths
        .map(candidatePreviewUrl)
        .filter(Boolean);
      const previews = previewUrls
        .map((src) => `<img src="${escapeAttr(src)}" alt="候选图片预览" loading="lazy" />`)
        .join("");
      const remainingImageCount = Math.max(0, imageCount - previewUrls.length);
      const imageMoreHint = remainingImageCount
        ? `<span class="candidate-image-more">另有 ${escapeHtml(remainingImageCount)} 张图</span>`
        : "";
      const imageUnavailableHint = !previews && imageCount
        ? `<div class="candidate-image-note">原帖有 ${escapeHtml(imageCount)} 张图，缩略图暂不可用</div>`
        : "";
      const postButton = item.post_url
        ? `<a class="candidate-link" href="${escapeAttr(item.post_url)}" target="_blank" rel="noreferrer">原帖链接</a>`
        : `<span class="candidate-link disabled">无原帖链接</span>`;

      return `
    <article class="candidate ${checked ? "selected" : ""}" data-index="${index}">
      <div class="candidate-check">
        <input type="checkbox" value="${index}" ${checked ? "checked" : ""} aria-label="选择第 ${escapeAttr(item.rank)} 条" />
        <span class="mini-badge">${checked ? "已选" : "未选"}</span>
      </div>
      <div class="candidate-body">
        <div class="candidate-title">
          <strong>#${escapeHtml(item.rank)} ${escapeHtml(item.user_name || "未知作者")}</strong>
          <span class="muted">${escapeHtml(item.publish_time || "")}</span>
          <span class="score">综合分 ${escapeHtml(item.score)}</span>
        </div>
        <div class="candidate-metrics">
          <span>赞 ${escapeHtml(item.likes)}</span>
          <span>评 ${escapeHtml(item.comments)}</span>
          <span>转 ${escapeHtml(item.reposts)}</span>
          ${imageCount ? `<span>图片 ${imageCount} 张</span>` : ""}
        </div>
        ${scoreDetail(item.score_detail)}
        <div class="candidate-content ${expanded ? "expanded" : ""}">${escapeHtml(content)}</div>
        ${item.full_text_status === "partial" ? '<p class="muted">正文补全未确认，请打开原帖核对。</p>' : ""}
        ${previews ? `<div class="candidate-previews">${previews}${imageMoreHint}</div>` : imageUnavailableHint}
        <div class="candidate-card-actions">
          ${postButton}
          <button type="button" class="secondary small-button" data-toggle-full="${index}">
            ${expanded ? "收起全文" : "展开全文"}
          </button>
        </div>
      </div>
    </article>`;
    }

    function candidatePreviewUrl(path) {
      const text = String(path || "").trim();
      if (!text) return "";
      if (/^https?:\/\//i.test(text) || text.startsWith("/")) return text;
      return "";
    }

    function cleanCandidateText(value) {
      return String(value || "")
        .replace(/[\u200b-\u200f\u202a-\u202e\ufeff\ufe0f\ufffc]/g, "")
        .replace(/[\ue000-\uf8ff]/g, "")
        .trim();
    }

    function updatePickCount(job = getCurrentJob?.()) {
      if (!job || job.status !== "awaiting_selection") return;
      const checked = candidateSelections.size;
      const required = requiredPickCount(job);
      const diff = required - checked;
      let hint = "作品数量正确";
      let valid = true;
      if (diff > 0) {
        hint = `还需选择 ${diff} 条`;
        valid = false;
      } else if (diff < 0) {
        hint = `已多选 ${Math.abs(diff)} 条`;
        valid = false;
      }
      ui.pickCount.textContent = `已选 ${checked} / ${required}；${hint}`;
      if (valid) ui.pickCount.textContent += "，可以确认入选";
      controls.select.disabled = !valid || Boolean(controls.select.dataset.busyText);
    }

    function selectedIndexes() {
      const prior = getCurrentJob?.()?.saved_selection?.indexes;
      if (prior && prior.length === candidateSelections.size && prior.every(i => candidateSelections.has(i))) {
        return [...prior];
      }
      return [...candidateSelections].sort((a, b) => a - b);
    }

    function handleClick(event) {
      if (commentReview.handleClick(event)) return;
      const toggle = event.target.closest("[data-toggle-full]");
      if (toggle) {
        const index = Number(toggle.dataset.toggleFull);
        if (candidateExpanded.has(index)) {
          candidateExpanded.delete(index);
        } else {
          candidateExpanded.add(index);
        }
        render(getCurrentJob?.());
      }
    }

    function handleChange(event) {
      const checkbox = event.target.closest("input[type=checkbox]");
      if (!checkbox) return;
      const index = Number(checkbox.value);
      if (checkbox.checked) {
        candidateSelections.add(index);
      } else {
        candidateSelections.delete(index);
      }
      render(getCurrentJob?.());
    }

    function currentSelectedCount(job) {
      if (!job || job.status !== "awaiting_selection") return 0;
      return candidateSelections.size;
    }

    return {
      render,
      reset,
      selectedIndexes,
      commentSelection: () => commentReview.selection(),
      handleClick,
      handleChange,
      currentSelectedCount,
    };
  },
};
