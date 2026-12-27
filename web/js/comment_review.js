window.WeiboCommentReview = {
  createController({ ui, escapeHtml: e, escapeAttr: a, onChange }) {
    const names = { comment_count_top3: "评论数量榜", comment_quality_top3: "评论质量榜" };
    const PAGE_SIZE = 40;
    let jobId = "", candidates = {}, selected = {}, active = "posts", limit = PAGE_SIZE;
    let expanded = new Set();
    const tabs = ui.commentTabs, search = ui.commentSearch;

    function initialize(job) {
      if (jobId === job.id) return;
      jobId = job.id;
      candidates = job.comment_candidates || {};
      selected = job.saved_selection?.comments ? JSON.parse(JSON.stringify(job.saved_selection.comments)) : Object.fromEntries(Object.keys(names).map(key => [key, (candidates[key] || []).slice(0, 3).map(r => r.key)]));
      active = "posts"; limit = PAGE_SIZE; expanded = new Set();
      search.value = "";
    }
    function hasPeople() { return Object.values(candidates).some(rows => rows.length); }
    function renderControls() {
      tabs.hidden = !Object.keys(candidates).length;
      tabs.innerHTML = `<button type="button" data-review-tab="posts" aria-pressed="${active === 'posts'}">作品入选</button>` +
        Object.entries(names).map(([key, name]) => `<button type="button" data-review-tab="${key}" aria-pressed="${active === key}">${name}<span>${(selected[key] || []).length}/3</span></button>`).join("");
      search.hidden = active === "posts";
      ui.candidateFilterbar.hidden = active !== "posts";
    }
    function renderList() {
      const rows = candidates[active] || [], chosen = selected[active] || [];
      const query = search.value.trim().toLowerCase();
      const visible = rows.filter(r => `${r.user_name} ${r.user_id}`.toLowerCase().includes(query));
      const winners = chosen.map((key, index) => {
        const row = rows.find(r => r.key === key);
        return `<div class="review-winner"><span><b>${index + 1}.</b> @${e(row?.user_name)}</span><div>
          <button type="button" class="secondary small-button" data-review-move="${a(key)}" data-direction="-1" ${index === 0 ? 'disabled' : ''} aria-label="上移名次">↑</button>
          <button type="button" class="secondary small-button" data-review-move="${a(key)}" data-direction="1" ${index === chosen.length - 1 ? 'disabled' : ''} aria-label="下移名次">↓</button>
          <button type="button" class="secondary small-button" data-review-remove="${a(key)}">移除</button></div></div>`;
      }).join("");
      return `<section class="review-shortlist"><h3>${e(names[active])} · 最终名次</h3>
        ${winners || '<p class="muted">本榜暂不收录评论者</p>'}
        <button type="button" class="secondary small-button" data-review-clear>清空本榜</button></section>` +
        (visible.slice(0, limit).map(row => {
          const picked = chosen.includes(row.key), open = expanded.has(row.key);
          const samples = (row.samples || []).map(s => `<blockquote>${e(s.text)}${/^https:\/\/(?:weibo\.com|m\.weibo\.cn)\//.test(s.post_url) ? `<a href="${a(s.post_url)}" target="_blank" rel="noreferrer">查看原帖</a>` : ''}</blockquote>`).join('');
          return `<article class="review-person ${picked ? 'selected' : ''}"><div class="candidate-title"><strong>@${e(row.user_name)}</strong><span class="muted">系统排序 #${e(row.rank)}</span>
            ${row.profile_url ? `<a href="${a(row.profile_url)}" target="_blank" rel="noreferrer">查看主页</a>` : ''}</div>
            <div class="candidate-metrics"><span>评论 ${e(row.comment_count)}</span><span>覆盖 ${e(row.commented_post_count)} 帖</span><span>获赞 ${e(row.comment_likes_total)}</span><span>质量分 ${e(Number(row.quality_score || 0).toFixed(4))}</span></div>
            <div class="candidate-card-actions"><button type="button" class="${picked ? 'secondary' : 'primary'} small-button" data-review-pick="${a(row.key)}" ${!picked && chosen.length >= 3 ? 'disabled' : ''}>${picked ? '移出榜单' : '加入榜单'}</button>
            <button type="button" class="secondary small-button" data-review-samples="${a(row.key)}">${open ? '收起' : '查看'}评论样本</button></div>
            ${open ? `<div class="review-samples">${samples || '<p class="muted">暂无评论样本，请查看主页核对。</p>'}</div>` : ''}</article>`;
        }).join('') || '<p class="empty-state">没有匹配的评论者</p>') +
        (visible.length > limit ? `<button type="button" class="secondary" data-review-more>再显示${PAGE_SIZE}人（共 ${visible.length} 人）</button>` : '');
    }
    function handleClick(event) {
      if (active === 'posts') return false;
      const button = event.target.closest('button');
      if (!button) return false;
      const d = button.dataset, chosen = selected[active];
      let changed = false;
      if ('reviewPick' in d || 'reviewRemove' in d) {
        const key = d.reviewPick ?? d.reviewRemove, index = chosen.indexOf(key);
        if (index >= 0) chosen.splice(index, 1);
        else if (chosen.length < 3) chosen.push(key);
        changed = true;
      } else if ('reviewMove' in d) {
        const i = chosen.indexOf(d.reviewMove), j = i + Number(d.direction);
        if (i >= 0 && j >= 0 && j < chosen.length) [chosen[i], chosen[j]] = [chosen[j], chosen[i]];
        changed = true;
      } else if ('reviewClear' in d) { selected[active] = []; changed = true; }
      else if ('reviewSamples' in d) {
        if (expanded.has(d.reviewSamples)) expanded.delete(d.reviewSamples); else expanded.add(d.reviewSamples);
      } else if ('reviewMore' in d) limit += PAGE_SIZE;
      else return false;
      onChange(); return true;
    }
    tabs.addEventListener('click', event => {
      const button = event.target.closest('[data-review-tab]');
      if (!button) return;
      active = button.dataset.reviewTab;
      search.value = '';
      limit = PAGE_SIZE;
      onChange({ fromTop: true });
    });
    search.addEventListener('input', () => { limit = PAGE_SIZE; onChange({ fromTop: true }); });
    return { initialize, renderControls, renderList, handleClick,
      isPosts: () => active === 'posts', valid: () => true,
      selection: () => selected, reset: () => { jobId = ''; } };
  },
};
