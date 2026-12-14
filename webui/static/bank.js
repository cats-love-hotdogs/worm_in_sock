(() => {
  const { el, fetchJson, loadSubjects, TYPE_LABELS } = window.ICSC;

  const state = {
    subject: "",
    chapter: "",
    type: "",
    tag: "",
    used: "",
    q: "",
    page: 1,
    pageSize: 20,
    searchTimer: null,
    requestSeq: 0,
  };

  let els = {};

  function populateSubjectSelect(subjects) {
    const withData = subjects.filter((s) => s.has_data);
    els.subject.innerHTML = "";
    if (!withData.length) {
      const opt = el("option", null, "Chưa có dữ liệu");
      opt.value = "";
      els.subject.appendChild(opt);
      state.subject = "";
      return;
    }

    for (const s of withData) {
      const opt = el("option", null, `${s.name} (${s.chapters} chương)`);
      opt.value = s.folder;
      els.subject.appendChild(opt);
    }

    if (!state.subject || !withData.some((s) => s.folder === state.subject)) {
      state.subject = withData[0].folder;
    }
    els.subject.value = state.subject;
  }

  function renderFacetSelects(facets) {
    // Chương
    const curCh = state.chapter;
    els.chapter.innerHTML = "";
    els.chapter.appendChild(el("option", null, "Tất cả")).value = "";
    for (const ch of facets.chapters || []) {
      const opt = el("option", null, `Chương ${ch.ch_num}: ${ch.title} (${ch.count})`);
      opt.value = String(ch.ch_num);
      els.chapter.appendChild(opt);
    }
    els.chapter.value = curCh;

    // Loại
    const curType = state.type;
    els.type.innerHTML = "";
    els.type.appendChild(el("option", null, "Tất cả")).value = "";
    for (const [tKey, count] of Object.entries(facets.types || {})) {
      const label = TYPE_LABELS[tKey] || tKey;
      const opt = el("option", null, `${label} (${count})`);
      opt.value = tKey;
      els.type.appendChild(opt);
    }
    els.type.value = curType;

    // Tag
    const curTag = state.tag;
    els.tag.innerHTML = "";
    els.tag.appendChild(el("option", null, "Tất cả")).value = "";
    for (const item of facets.tags || []) {
      const opt = el("option", null, `${item.tag} (${item.count})`);
      opt.value = item.tag;
      els.tag.appendChild(opt);
    }
    els.tag.value = curTag;
  }

  function renderQuestionCard(item) {
    const card = el("article", "card question-card");

    const badges = el("div", "question-badges");
    if (item.question_code) {
      badges.appendChild(el("span", "badge badge-accent", item.question_code));
    }
    const typeLabel = TYPE_LABELS[item.question_type] || item.question_type;
    if (typeLabel) {
      badges.appendChild(el("span", "badge", typeLabel));
    }
    badges.appendChild(el("span", "badge", `Chương ${item.chapter}`));
    badges.appendChild(el("span", "badge", `${item.effective_point} điểm`));
    if (item.used_recency !== null && item.used_recency !== undefined) {
      badges.appendChild(
        el("span", "badge badge-warn", `Đã dùng · đề gần thứ ${item.used_recency + 1}`)
      );
    }
    card.appendChild(badges);

    if (item.section_tags && item.section_tags.length) {
      const tagsRow = el("div", "question-tags");
      for (const t of item.section_tags) {
        const chip = el("button", "tag-chip", t);
        chip.type = "button";
        chip.addEventListener("click", () => {
          state.tag = t;
          els.tag.value = t;
          state.page = 1;
          loadBank();
        });
        tagsRow.appendChild(chip);
      }
      card.appendChild(tagsRow);
    }

    card.appendChild(window.ICSC.render.renderQuestion(item.data));

    const solEl = window.ICSC.render.renderSolution(item.data ? item.data.solution : null);
    if (solEl) {
      const solDetails = el("details", "q-details");
      solDetails.appendChild(el("summary", null, "Lời giải"));
      solDetails.appendChild(solEl);
      card.appendChild(solDetails);
    }

    const rawDetails = el("details", "q-details");
    rawDetails.appendChild(el("summary", null, "JSON gốc"));
    rawDetails.appendChild(el("pre", "log-pre", JSON.stringify(item.data, null, 2)));
    card.appendChild(rawDetails);

    return card;
  }

  function renderResults(res) {
    renderFacetSelects(res.facets || {});

    const start = res.total === 0 ? 0 : (res.page - 1) * res.pageSizeSafe + 1;
    const end = Math.min(res.total, res.page * res.pageSizeSafe);
    els.summary.textContent = `Hiển thị ${start}–${end} / ${res.total} câu (tổng ${res.total_all} câu trong môn)`;

    els.items.innerHTML = "";
    if (!res.items || !res.items.length) {
      const emptyCard = el("div", "card");
      emptyCard.appendChild(el("p", "hint", "Không tìm thấy câu hỏi nào phù hợp với bộ lọc."));
      els.items.appendChild(emptyCard);
      els.pagination.classList.add("hidden");
      return;
    }

    for (const item of res.items) {
      els.items.appendChild(renderQuestionCard(item));
    }

    els.pageInfo.textContent = `Trang ${res.page}/${res.pages}`;
    els.prevBtn.disabled = res.page <= 1;
    els.nextBtn.disabled = res.page >= res.pages;
    els.pagination.classList.toggle("hidden", res.pages <= 1);
  }

  async function loadBank() {
    if (!state.subject) {
      els.summary.textContent = "Chưa có môn học nào có dữ liệu câu hỏi.";
      els.items.innerHTML = "";
      els.pagination.classList.add("hidden");
      return;
    }

    const seq = ++state.requestSeq;
    els.summary.textContent = "Đang tải câu hỏi…";

    const qs = new URLSearchParams({
      subject: state.subject,
      page: String(state.page),
      page_size: String(state.pageSize),
    });
    if (state.chapter) qs.set("chapter", state.chapter);
    if (state.type) qs.set("type", state.type);
    if (state.tag) qs.set("tag", state.tag);
    if (state.used) qs.set("used", state.used);
    if (state.q) qs.set("q", state.q);

    try {
      const res = await fetchJson(`/api/bank?${qs.toString()}`);
      if (seq !== state.requestSeq) return;
      res.pageSizeSafe = res.page_size || state.pageSize;
      state.page = res.page;
      renderResults(res);
    } catch (err) {
      if (seq !== state.requestSeq) return;
      els.summary.textContent = `Lỗi tải kho câu hỏi: ${err.message}`;
    }
  }

  function resetFiltersForSubject() {
    state.chapter = "";
    state.type = "";
    state.tag = "";
    state.used = "";
    state.q = "";
    state.page = 1;
    els.chapter.value = "";
    els.type.value = "";
    els.tag.value = "";
    els.used.value = "";
    els.search.value = "";
  }

  window.ICSC.views.bank = {
    init() {
      els = {
        subject: document.getElementById("bank-subject"),
        chapter: document.getElementById("bank-chapter"),
        type: document.getElementById("bank-type"),
        tag: document.getElementById("bank-tag"),
        used: document.getElementById("bank-used"),
        search: document.getElementById("bank-search"),
        summary: document.getElementById("bank-summary"),
        items: document.getElementById("bank-items"),
        pagination: document.getElementById("bank-pagination"),
        prevBtn: document.getElementById("bank-prev-btn"),
        nextBtn: document.getElementById("bank-next-btn"),
        pageInfo: document.getElementById("bank-page-info"),
      };

      els.subject.addEventListener("change", () => {
        state.subject = els.subject.value;
        resetFiltersForSubject();
        loadBank();
      });

      els.chapter.addEventListener("change", () => {
        state.chapter = els.chapter.value;
        state.page = 1;
        loadBank();
      });

      els.type.addEventListener("change", () => {
        state.type = els.type.value;
        state.page = 1;
        loadBank();
      });

      els.tag.addEventListener("change", () => {
        state.tag = els.tag.value;
        state.page = 1;
        loadBank();
      });

      els.used.addEventListener("change", () => {
        state.used = els.used.value;
        state.page = 1;
        loadBank();
      });

      els.search.addEventListener("input", () => {
        window.clearTimeout(state.searchTimer);
        state.searchTimer = window.setTimeout(() => {
          state.q = els.search.value.trim();
          state.page = 1;
          loadBank();
        }, 300);
      });

      els.prevBtn.addEventListener("click", () => {
        if (state.page > 1) {
          state.page -= 1;
          loadBank();
        }
      });

      els.nextBtn.addEventListener("click", () => {
        state.page += 1;
        loadBank();
      });
    },
    async onShow(params = {}) {
      try {
        const subjects = await loadSubjects();
        if (params.subject && subjects.some((s) => s.folder === params.subject && s.has_data)) {
          state.subject = params.subject;
        }
        populateSubjectSelect(subjects);

        if (params.q !== undefined) {
          resetFiltersForSubject();
          state.q = String(params.q || "").trim();
          els.search.value = state.q;
        }
        await loadBank();
      } catch (err) {
        els.summary.textContent = `Không tải được danh sách môn học: ${err.message}`;
      }
    },
  };
})();
