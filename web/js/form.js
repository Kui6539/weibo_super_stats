window.WeiboForm = {
  createController({ fields, controls, ui, getTheme, publication }) {
    const formats = () => [...document.querySelectorAll('input[name="reportType"]')];
    function selectedFormats() {
      return formats().filter(input => input.checked).map(input => input.value);
    }
    function applyFormats(values) {
      if (values !== undefined) {
        for (const input of formats()) input.checked = !values?.length || values.includes(input.value);
      }
      const count = selectedFormats().length;
      const summary = document.getElementById("formatCount");
      if (summary) summary.textContent = count === formats().length ? `全部 ${count} 种` : `已选 ${count} 种`;
    }

    function applyMonthlyWindow() {
      const match = String(fields.reportMonth.value || "").match(/^(\d{4})-(\d{2})$/);
      if (!match) return;
      const year = Number(match[1]);
      const month = Number(match[2]);
      const nextYear = month === 12 ? year + 1 : year;
      const nextMonth = month === 12 ? 1 : month + 1;
      fields.windowStart.value = `${year}-${String(month).padStart(2, "0")}-01T00:00`;
      fields.windowEnd.value = `${nextYear}-${String(nextMonth).padStart(2, "0")}-01T00:00`;
    }

    function applyActivityWindow() {
      fields.windowStart.value = "2026-07-11T00:00";
      fields.windowEnd.value = "2026-09-11T00:00";
    }

    let previousMode = "";
    let weeklyDates = null;
    function syncPeriodMode() {
      const mode = fields.reportMode.value;
      const monthly = mode === "monthly";
      const activity = mode === "activity";
      const birthday = mode === "birthday";
      const fixed = activity || birthday;
      const offline = publication.isExport();
      if (previousMode === "weekly" && mode !== "weekly") {
        weeklyDates = [fields.windowStart.value, fields.windowEnd.value];
      }
      if (mode === "weekly" && previousMode !== "weekly" && weeklyDates) {
        [fields.windowStart.value, fields.windowEnd.value] = weeklyDates;
      }
      previousMode = mode;
      for (const id of ["reportFormats", "weightHeading", "weightFields"]) {
        document.getElementById(id).classList.toggle("hidden", fixed);
      }
      document.getElementById("activityOptions").classList.toggle("hidden", !activity);
      document.getElementById("birthdayOptions").classList.toggle("hidden", !birthday);
      document.getElementById("birthdayActionField").classList.toggle("hidden", !birthday);
      document.getElementById("periodFields").classList.toggle("single", !monthly && !birthday);
      ui.reportMonthField.classList.toggle("hidden", !monthly);
      ui.weeklyWindowFields.classList.toggle("hidden", mode !== "weekly");
      fields.maxPages.disabled = mode !== "weekly";
      fields.maxPages.closest("label").classList.toggle("hidden", mode !== "weekly");
      [fields.topicCommentFactor, fields.likesWeight, fields.commentWeight, fields.authorReplyWeight, fields.repostWeight]
        .forEach(field => {
          field.disabled = fixed;
          field.closest("label")?.classList.toggle("hidden", fixed);
        });
      if (monthly) applyMonthlyWindow();
      if (activity) applyActivityWindow();
      publication.sync();
      const label = {
        weekly: ["开始抓取并导出", "微博超话周报工具", "周报编辑预览"],
        monthly: ["开始抓取并生成月刊", "微博超话月刊工具", "月刊编辑预览"],
        activity: ["开始抓取暑期活动", "Warma 2026 暑期活动统计", "活动复核预览"],
        birthday: [offline ? "导出生贺特辑" : "采集生贺候选", "Warma 超话生贺特辑", "生贺预览"],
      }[mode];
      controls.start.textContent = label[0];
      document.title = label[1];
      const heading = document.querySelector(".topbar-title h1");
      if (heading) heading.textContent = document.title;
      if (controls.preview) controls.preview.title = label[2];
    }

    function showPeriodInfo() {
      const descriptions = {
        weekly: [
          "自选开始和结束时间，包含开始时刻，不含结束时刻。最多抓取 " + (fields.maxPages.value || 80) + " 页，可在高级模式中修改。",
          "按评分列出最多 25 条候选，人工选出 15 条。候选不足时全部入选。可分别复核评论数量榜和质量榜。",
        ],
        monthly: [
          "统计所选自然月的全部日期。不设页数上限，到达该月后连续 5 页没有窗口内帖子才停止。",
          "从最多 40 条候选中人工选出 30 条，候选不足时全部入选。沿用月刊的时间权重与评论榜复核流程。",
        ],
        activity: [
          "统计北京时间 2026 年 7 月 11 日至 9 月 10 日全天。按公告标签采集，可逐行补充遗漏的帖子链接。",
          "二创与非二创分区排名，同作者每区取最高分。公告分为点赞 × 0.3、非楼主评论 × 0.5、楼主有效回复轮次 × 0.2、转发 × 0.1 之和，另列三套非线性时间模型和综合分。",
          "评论员统计覆盖活动窗口内全部超话帖和超话外参赛帖。默认复用 12 小时内核验完整的数据并补抓缺口。全量采集可取消后续抓。",
          "导出分区作品榜、评论榜、覆盖核对表和可填写备注的离线复核页。",
        ],
        birthday: [
          "按所选年份的北京时间 10 月 20 日至 10 月 31 日全天采集。宽松模式保留生日相关内容、图片帖、较长正文和已知生贺作者的帖子。可改为只匹配明确生日关键词。",
          "每次采集都会新建审核包。默认复用 12 小时内的完整评论缓存。仅保留昵称精确匹配 _warma_ 的评论，不按热度打分。",
          "在「审核与导出」中打开审核页，勾选作品并下载 selection.json。回到这里选择入选清单并导出。已有候选包可直接审核，无需再次采集。",
          "导出到独立文件夹，包含预览、微博正文、入选清单和 ZIP。勾选仅生成 HTML 预览时跳过 JPG。",
        ],
      };
      publication.showInfo(descriptions[fields.reportMode.value]);
    }

    function birthdaySettings() {
      return {
        birthday_year: document.getElementById("birthdayYear").value,
        birthday_strict: document.getElementById("birthdayStrict").checked,
      };
    }

    function applyBirthday(config) {
      document.getElementById("birthdayYear").value = config.birthday_year || 2026;
      document.getElementById("birthdayStrict").checked = config.birthday_strict === true;
      document.getElementById("birthdayAction").value = "collect";
      document.getElementById("birthdayRefresh").checked = false;
    }

    function readForm() {
      if (fields.reportMode.value === "monthly") applyMonthlyWindow();
      if (fields.reportMode.value === "activity") applyActivityWindow();
      return {
        super_topic: fields.superTopic.value.trim(),
        ...(fields.reportMode.value === "weekly" ? { issue: fields.issue.value.trim() } : {}),
        cookie: fields.cookie.value.trim(),
        report_mode: fields.reportMode.value,
        ...birthdaySettings(),
        report_exports: selectedFormats(),
        report_month: fields.reportMonth.value,
        activity_extra_urls: document.getElementById("activityExtraUrls")?.value || "",
        birthday_refresh: document.getElementById("birthdayRefresh").checked,
        activity_force_refresh: document.getElementById("activityForceRefresh")?.checked || false,
        window_start: fields.windowStart.value,
        window_end: fields.windowEnd.value,
        max_pages: fields.maxPages.value,
        topic_comment_factor: fields.topicCommentFactor.value,
        pause_seconds: fields.pauseSeconds.value,
        likes_weight: fields.likesWeight.value,
        comment_weight: fields.commentWeight.value,
        author_reply_weight: fields.authorReplyWeight.value,
        repost_weight: fields.repostWeight.value,
        output_dir: fields.outputDir.value.trim(),
        theme: getTheme(),
        advanced_mode: controls.advancedMode.checked,
      };
    }

    function configPayload() {
      return {
        activity_extra_urls: document.getElementById("activityExtraUrls")?.value || "",
        super_topic: fields.superTopic.value.trim(),
        issue: fields.issue.value.trim(),
        cookie: fields.cookie.value.trim(),
        report_mode: fields.reportMode.value,
        ...birthdaySettings(),
        report_exports: selectedFormats(),
        report_month: fields.reportMonth.value,
        max_pages: fields.maxPages.value,
        topic_comment_factor: fields.topicCommentFactor.value,
        pause_seconds: fields.pauseSeconds.value,
        likes_weight: fields.likesWeight.value,
        comment_weight: fields.commentWeight.value,
        author_reply_weight: fields.authorReplyWeight.value,
        repost_weight: fields.repostWeight.value,
        output_dir: fields.outputDir.value.trim(),
        theme: getTheme(),
        advanced_mode: controls.advancedMode.checked,
      };
    }

    function setAdvancedMode(enabled) {
      const nextEnabled = Boolean(enabled);
      controls.advancedMode.checked = nextEnabled;
      ui.loginOptions.classList.toggle("hidden", !nextEnabled);
      ui.advancedFields.classList.toggle("expanded", nextEnabled);
      ui.advancedFields.setAttribute("aria-hidden", nextEnabled ? "false" : "true");
    }

    function applyDefaults(defaults) {
      const extraUrls = document.getElementById("activityExtraUrls");
      if (extraUrls) extraUrls.value = defaults.activity_extra_urls || "";
      fields.superTopic.value = defaults.super_topic || "";
      fields.issue.value = defaults.issue || "";
      fields.cookie.value = defaults.cookie || "";
      applyBirthday(defaults);
      fields.reportMode.value = ["weekly", "monthly", "activity", "birthday"].includes(defaults.report_mode) ? defaults.report_mode : "weekly";
      fields.reportMonth.value = defaults.report_month || "";
      fields.windowStart.value = defaults.window_start || "";
      fields.windowEnd.value = defaults.window_end || "";
      fields.maxPages.value = defaults.max_pages || 80;
      fields.topicCommentFactor.value = defaults.topic_comment_factor || 1;
      fields.pauseSeconds.value = defaults.pause_seconds || 1;
      fields.likesWeight.value = defaults.likes_weight ?? 0.3;
      fields.commentWeight.value = defaults.comment_weight ?? 0.5;
      fields.authorReplyWeight.value = defaults.author_reply_weight ?? 0.2;
      fields.repostWeight.value = defaults.repost_weight ?? 0.1;
      fields.outputDir.value = defaults.output_dir || "";
      weeklyDates = [fields.windowStart.value, fields.windowEnd.value];
      previousMode = "";
      applyFormats(defaults.report_exports || []);
      setAdvancedMode(defaults.advanced_mode === true || defaults.advanced_mode === "true");
      syncPeriodMode();
    }

    return {
      readForm,
      applyFormats,
      configPayload,
      setAdvancedMode,
      syncPeriodMode,
      applyBirthday,
      showPeriodInfo,
      applyDefaults,
    };
  },
};
