(() => {
  const { el, fetchJson, postJson, loadSubjects, TYPE_LABELS } = window.ICSC;

  const CODE_TS_RE = /^(\d{4})-(\d{2})-(\d{2})-(\d{2})-(\d{2})(?:-\d+)?$/;

  const state = {
    subject: "",
    chapter: "",
    type: "",
    tag: "",
    used: "",
    sort: "",
    q: "",
    page: 1,
    pageSize: 20,
    searchTimer: null,
    requestSeq: 0,
    dirtyCards: new Set(),
  };

  let els = {};

  function computeEffectivePoint(q) {
    if (!q || typeof q !== "object") return 1;
    if (q.point !== null && q.point !== undefined) {
      const m = /\d+(?:\.\d+)?/.exec(String(q.point));
      if (m) {
        const val = Number(m[0]);
        if (!Number.isNaN(val)) return val;
      }
    }
    if (q.question_type === "FRQ_MP") {
      const partsCount = window.ICSC.render.prefixesOf(q.part).length;
      return partsCount > 0 ? partsCount : 2;
    }
    return 1;
  }

  function parseCreatedLabel(code) {
    const m = CODE_TS_RE.exec(String(code || "").trim());
    if (!m) return null;
    return `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}`;
  }

  function confirmDiscardIfDirty() {
    if (state.dirtyCards.size === 0) return true;
    return window.confirm("Có thay đổi JSON chưa lưu. Tiếp tục và bỏ các thay đổi này?");
  }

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
    const curCh = state.chapter;
    els.chapter.innerHTML = "";
    els.chapter.appendChild(el("option", null, "Tất cả")).value = "";
    for (const ch of facets.chapters || []) {
      const opt = el("option", null, `Chương ${ch.ch_num}: ${ch.title} (${ch.count})`);
      opt.value = String(ch.ch_num);
      els.chapter.appendChild(opt);
    }
    els.chapter.value = curCh;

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

    const cardState = {
      chapter: item.chapter,
      currentIndex: item.index,
      sourceFile: item.source_file || `chapter_${item.chapter}.json`,
      savedData: item.data,
      savedJsonText: JSON.stringify(item.data, null, 2),
      savedQuestionCode: item.question_code || "",
      usedRecency: item.used_recency,
      parsedData: item.data,
      isValid: true,
      isDirty: false,
      isSaving: false,
      solutionOpen: false,
      editorOpen: false,
    };

    const head = el("div", "question-head");
    const badges = el("div", "question-badges");
    const actions = el("div", "question-actions");

    const solToggleBtn = el("button", "btn-secondary btn-solution", "Xem lời giải");
    solToggleBtn.type = "button";
    solToggleBtn.setAttribute("aria-expanded", "false");

    const editToggleBtn = el("button", "btn-secondary btn-edit-json", "Chỉnh sửa JSON");
    editToggleBtn.type = "button";
    editToggleBtn.setAttribute("aria-expanded", "false");

    actions.append(solToggleBtn, editToggleBtn);
    head.append(badges, actions);
    card.appendChild(head);

    const tagsRow = el("div", "question-tags");
    card.appendChild(tagsRow);

    const previewWrap = el("div", "question-preview-wrap");
    const livePreviewLabel = el("div", "live-preview-label hidden", "Kết quả hiển thị (thời gian thực)");
    const bodySlot = el("div", "question-body-slot");
    const solutionPanel = el("div", "solution-panel hidden");
    previewWrap.append(livePreviewLabel, bodySlot, solutionPanel);
    card.appendChild(previewWrap);

    const editorPanel = el("div", "json-editor-panel hidden");
    const editorHeader = el("div", "json-editor-header");
    const editorTitle = el("div", "json-editor-title");
    editorTitle.appendChild(document.createTextNode("Tệp: "));
    editorTitle.appendChild(el("code", null, `${state.subject}/${cardState.sourceFile}`));

    const editorToolbar = el("div", "json-editor-toolbar");
    const formatBtn = el("button", "btn-secondary", "Định dạng");
    formatBtn.type = "button";
    const revertBtn = el("button", "btn-secondary", "Hoàn tác");
    revertBtn.type = "button";
    const saveBtn = el("button", "btn-primary btn-sm", "Lưu vào file");
    saveBtn.type = "button";
    editorToolbar.append(formatBtn, revertBtn, saveBtn);

    editorHeader.append(editorTitle, editorToolbar);

    const textarea = el("textarea", "json-editor-input");
    textarea.spellcheck = false;
    textarea.setAttribute("aria-label", "Chỉnh sửa JSON câu hỏi");
    textarea.value = cardState.savedJsonText;

    const statusEl = el("div", "json-editor-status", "Không có thay đổi.");
    statusEl.setAttribute("aria-live", "polite");

    editorPanel.append(editorHeader, textarea, statusEl);
    card.appendChild(editorPanel);

    function setStatus(text, tone = "") {
      statusEl.textContent = text;
      statusEl.className = tone ? `json-editor-status ${tone}` : "json-editor-status";
    }

    function syncDirtyRegistry() {
      if (cardState.isDirty) {
        state.dirtyCards.add(card);
      } else {
        state.dirtyCards.delete(card);
      }
    }

    function updateToolbarState() {
      formatBtn.disabled = cardState.isSaving || !cardState.isValid;
      revertBtn.disabled = cardState.isSaving || !cardState.isDirty;
      saveBtn.disabled = cardState.isSaving || !cardState.isValid || !cardState.isDirty;
      saveBtn.textContent = cardState.isSaving ? "Đang lưu…" : "Lưu vào file";
    }

    function renderBadges(data) {
      badges.innerHTML = "";
      const code = data && data.question_code ? String(data.question_code) : "";
      if (code) {
        badges.appendChild(el("span", "badge badge-accent", code));
      }

      const createdAt = parseCreatedLabel(code) || (code === item.question_code ? item.created_at : null);
      if (createdAt) {
        badges.appendChild(el("span", "badge badge-muted", `Tạo: ${createdAt}`));
      }

      const qType = data && data.question_type ? String(data.question_type) : "";
      const typeLabel = TYPE_LABELS[qType] || qType;
      if (typeLabel) {
        badges.appendChild(el("span", "badge", typeLabel));
      }

      badges.appendChild(el("span", "badge", `Chương ${cardState.chapter}`));
      badges.appendChild(el("span", "badge", `${computeEffectivePoint(data)} điểm`));

      const hasSol = window.ICSC.render.hasSolution(data ? data.solution : null);
      if (hasSol) {
        badges.appendChild(el("span", "badge badge-ok", "Có lời giải"));
      }

      if (cardState.usedRecency !== null && cardState.usedRecency !== undefined) {
        badges.appendChild(
          el("span", "badge badge-warn", `Đã dùng · đề gần thứ ${cardState.usedRecency + 1}`)
        );
      }

      if (cardState.isDirty) {
        badges.appendChild(el("span", "badge badge-warn", "Chưa lưu"));
      }
    }

    function syncSolutionVisibility(hasSol) {
      solToggleBtn.classList.toggle("hidden", !hasSol);
      if (!hasSol) {
        cardState.solutionOpen = false;
      }
      solToggleBtn.textContent = cardState.solutionOpen ? "Ẩn lời giải" : "Xem lời giải";
      solToggleBtn.setAttribute("aria-expanded", String(cardState.solutionOpen));
      solToggleBtn.classList.toggle("active", cardState.solutionOpen);
      solutionPanel.classList.toggle("hidden", !hasSol || !cardState.solutionOpen);
    }

    function renderCardPreview(data) {
      renderBadges(data);

      tagsRow.innerHTML = "";
      const tags = Array.isArray(data && data.section_tags) ? data.section_tags : [];
      if (tags.length) {
        tagsRow.classList.remove("hidden");
        for (const rawTag of tags) {
          const t = String(rawTag || "").trim();
          if (!t) continue;
          const chip = el("button", "tag-chip", t);
          chip.type = "button";
          chip.addEventListener("click", () => {
            if (!confirmDiscardIfDirty()) return;
            state.tag = t;
            els.tag.value = t;
            state.page = 1;
            loadBank();
          });
          tagsRow.appendChild(chip);
        }
      } else {
        tagsRow.classList.add("hidden");
      }

      bodySlot.innerHTML = "";
      bodySlot.appendChild(window.ICSC.render.renderQuestion(data));

      solutionPanel.innerHTML = "";
      const solEl = window.ICSC.render.renderSolution(data ? data.solution : null);
      const hasSol = Boolean(solEl);
      if (solEl) {
        solutionPanel.appendChild(el("div", "solution-heading", "Lời giải"));
        solutionPanel.appendChild(solEl);
      }
      syncSolutionVisibility(hasSol);
    }

    function handleEditorInput() {
      const raw = textarea.value;
      cardState.isDirty = raw !== cardState.savedJsonText;
      syncDirtyRegistry();

      let parsed;
      try {
        parsed = JSON.parse(raw);
      } catch (err) {
        cardState.isValid = false;
        textarea.classList.add("has-error");
        renderBadges(cardState.parsedData);
        setStatus(`Lỗi cú pháp JSON: ${err.message}`, "error");
        updateToolbarState();
        return;
      }

      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        cardState.isValid = false;
        textarea.classList.add("has-error");
        renderBadges(cardState.parsedData);
        setStatus("Dữ liệu câu hỏi phải là một JSON object ({...}).", "error");
        updateToolbarState();
        return;
      }

      cardState.isValid = true;
      cardState.parsedData = parsed;
      textarea.classList.remove("has-error");
      renderCardPreview(parsed);
      if (cardState.isDirty) {
        setStatus("JSON hợp lệ — đã cập nhật kết quả hiển thị (chưa lưu vào file).", "warn");
      } else {
        setStatus("Không có thay đổi.");
      }
      updateToolbarState();
    }

    async function handleSave() {
      if (cardState.isSaving || !cardState.isValid || !cardState.isDirty) return;
      cardState.isSaving = true;
      updateToolbarState();
      setStatus("Đang lưu vào tệp…");

      try {
        const res = await postJson("/api/bank/update", {
          subject: state.subject,
          chapter: cardState.chapter,
          index: cardState.currentIndex,
          original_question_code: cardState.savedQuestionCode,
          data: cardState.parsedData,
        });
        const updated = res.item;
        cardState.savedData = updated.data;
        cardState.savedJsonText = JSON.stringify(updated.data, null, 2);
        cardState.savedQuestionCode = updated.question_code || "";
        cardState.currentIndex = updated.index;
        cardState.usedRecency = updated.used_recency;
        cardState.parsedData = updated.data;
        cardState.isValid = true;
        cardState.isDirty = false;
        syncDirtyRegistry();

        textarea.value = cardState.savedJsonText;
        textarea.classList.remove("has-error");
        renderCardPreview(updated.data);
        setStatus(`Đã lưu vào ${cardState.sourceFile}.`, "ok");
      } catch (err) {
        setStatus(`Lỗi lưu tệp: ${err.message}`, "error");
      } finally {
        cardState.isSaving = false;
        updateToolbarState();
      }
    }

    solToggleBtn.addEventListener("click", () => {
      if (!window.ICSC.render.hasSolution(cardState.parsedData ? cardState.parsedData.solution : null)) {
        return;
      }
      cardState.solutionOpen = !cardState.solutionOpen;
      syncSolutionVisibility(true);
    });

    editToggleBtn.addEventListener("click", () => {
      cardState.editorOpen = !cardState.editorOpen;
      card.classList.toggle("is-editing", cardState.editorOpen);
      editorPanel.classList.toggle("hidden", !cardState.editorOpen);
      livePreviewLabel.classList.toggle("hidden", !cardState.editorOpen);
      editToggleBtn.textContent = cardState.editorOpen ? "Đóng trình sửa" : "Chỉnh sửa JSON";
      editToggleBtn.setAttribute("aria-expanded", String(cardState.editorOpen));
      editToggleBtn.classList.toggle("active", cardState.editorOpen);
      if (cardState.editorOpen) {
        textarea.focus();
      }
    });

    textarea.addEventListener("input", handleEditorInput);

    textarea.addEventListener("keydown", (e) => {
      if (e.key === "Tab") {
        e.preventDefault();
        const start = textarea.selectionStart;
        const end = textarea.selectionEnd;
        textarea.value = `${textarea.value.slice(0, start)}  ${textarea.value.slice(end)}`;
        textarea.selectionStart = textarea.selectionEnd = start + 2;
        handleEditorInput();
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        handleSave();
      }
    });

    formatBtn.addEventListener("click", () => {
      if (!cardState.isValid) return;
      const formatted = JSON.stringify(cardState.parsedData, null, 2);
      if (textarea.value !== formatted) {
        textarea.value = formatted;
        handleEditorInput();
      }
    });

    revertBtn.addEventListener("click", () => {
      if (cardState.isSaving) return;
      textarea.value = cardState.savedJsonText;
      textarea.classList.remove("has-error");
      cardState.parsedData = cardState.savedData;
      cardState.isValid = true;
      cardState.isDirty = false;
      syncDirtyRegistry();
      renderCardPreview(cardState.savedData);
      setStatus("Đã hoàn tác về bản đã lưu.");
      updateToolbarState();
    });

    saveBtn.addEventListener("click", handleSave);

    renderCardPreview(item.data);
    updateToolbarState();

    return card;
  }

  function renderResults(res) {
    renderFacetSelects(res.facets || {});

    const start = res.total === 0 ? 0 : (res.page - 1) * res.pageSizeSafe + 1;
    const end = Math.min(res.total, res.page * res.pageSizeSafe);
    els.summary.textContent = `Hiển thị ${start}–${end} / ${res.total} câu (tổng ${res.total_all} câu trong môn)`;

    state.dirtyCards.clear();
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
      state.dirtyCards.clear();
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
    if (state.sort) qs.set("sort", state.sort);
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
        sort: document.getElementById("bank-sort"),
        search: document.getElementById("bank-search"),
        refreshBtn: document.getElementById("bank-refresh-btn"),
        summary: document.getElementById("bank-summary"),
        items: document.getElementById("bank-items"),
        pagination: document.getElementById("bank-pagination"),
        prevBtn: document.getElementById("bank-prev-btn"),
        nextBtn: document.getElementById("bank-next-btn"),
        pageInfo: document.getElementById("bank-page-info"),
      };

      els.subject.addEventListener("change", () => {
        if (!confirmDiscardIfDirty()) {
          els.subject.value = state.subject;
          return;
        }
        state.subject = els.subject.value;
        resetFiltersForSubject();
        loadBank();
      });

      els.chapter.addEventListener("change", () => {
        if (!confirmDiscardIfDirty()) {
          els.chapter.value = state.chapter;
          return;
        }
        state.chapter = els.chapter.value;
        state.page = 1;
        loadBank();
      });

      els.type.addEventListener("change", () => {
        if (!confirmDiscardIfDirty()) {
          els.type.value = state.type;
          return;
        }
        state.type = els.type.value;
        state.page = 1;
        loadBank();
      });

      els.tag.addEventListener("change", () => {
        if (!confirmDiscardIfDirty()) {
          els.tag.value = state.tag;
          return;
        }
        state.tag = els.tag.value;
        state.page = 1;
        loadBank();
      });

      els.used.addEventListener("change", () => {
        if (!confirmDiscardIfDirty()) {
          els.used.value = state.used;
          return;
        }
        state.used = els.used.value;
        state.page = 1;
        loadBank();
      });

      els.sort.addEventListener("change", () => {
        if (!confirmDiscardIfDirty()) {
          els.sort.value = state.sort;
          return;
        }
        state.sort = els.sort.value;
        state.page = 1;
        loadBank();
      });

      els.search.addEventListener("input", () => {
        window.clearTimeout(state.searchTimer);
        state.searchTimer = window.setTimeout(() => {
          const nextQ = els.search.value.trim();
          if (nextQ === state.q) return;
          if (!confirmDiscardIfDirty()) {
            els.search.value = state.q;
            return;
          }
          state.q = nextQ;
          state.page = 1;
          loadBank();
        }, 300);
      });

      els.refreshBtn.addEventListener("click", () => {
        if (!confirmDiscardIfDirty()) return;
        loadBank();
      });

      els.prevBtn.addEventListener("click", () => {
        if (state.page > 1) {
          if (!confirmDiscardIfDirty()) return;
          state.page -= 1;
          loadBank();
        }
      });

      els.nextBtn.addEventListener("click", () => {
        if (!confirmDiscardIfDirty()) return;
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
        els.sort.value = state.sort;
        await loadBank();
      } catch (err) {
        els.summary.textContent = `Không tải được danh sách môn học: ${err.message}`;
      }
    },
  };
})();
