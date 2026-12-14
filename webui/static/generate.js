(() => {
  const { fetchJson, postJson, loadSubjects } = window.ICSC;

  const state = {
    subjects: [],
    examTypes: [],
    selectedSubject: null,
    selectedExamType: null,
    chaptersCache: {},
    selectedTags: new Set(),
    initialized: false,
  };

  let els = {};

  function renderSubjects() {
    els.subjectsList.innerHTML = "";
    for (const subj of state.subjects) {
      const label = document.createElement("label");
      label.className = "choice-card";
      if (!subj.has_data) label.classList.add("disabled");
      if (state.selectedSubject === subj.folder) label.classList.add("selected");

      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "subject";
      radio.value = subj.folder;
      radio.disabled = !subj.has_data;
      radio.checked = state.selectedSubject === subj.folder;
      radio.addEventListener("change", () => {
        state.selectedSubject = subj.folder;
        state.selectedTags.clear();
        renderSubjects();
        if (state.selectedExamType === "practice") {
          loadChaptersForPractice();
        }
      });

      const textWrap = document.createElement("div");
      const title = document.createElement("span");
      title.className = "choice-title";
      title.textContent = subj.name;

      const meta = document.createElement("span");
      meta.className = "choice-meta";
      meta.textContent = subj.has_data ? `${subj.chapters} chương` : "Chưa có dữ liệu";

      textWrap.append(title, meta);
      label.append(radio, textWrap);
      els.subjectsList.appendChild(label);
    }
  }

  function renderExamTypes() {
    els.examTypesList.innerHTML = "";
    for (const et of state.examTypes) {
      const label = document.createElement("label");
      label.className = "choice-card";
      if (state.selectedExamType === et.type) label.classList.add("selected");

      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "exam_type";
      radio.value = et.type;
      radio.checked = state.selectedExamType === et.type;
      radio.addEventListener("change", () => {
        state.selectedExamType = et.type;
        renderExamTypes();
        updateOptionsView();
      });

      const textWrap = document.createElement("div");
      const title = document.createElement("span");
      title.className = "choice-title";
      title.textContent = et.name;

      const meta = document.createElement("span");
      meta.className = "choice-meta";
      meta.textContent = et.spec;

      textWrap.append(title, meta);
      label.append(radio, textWrap);
      els.examTypesList.appendChild(label);
    }
  }

  function updateOptionsView() {
    const et = state.examTypes.find((item) => item.type === state.selectedExamType);
    if (!et) return;

    if (et.type === "practice") {
      els.codeOptions.classList.add("hidden");
      els.practiceOptions.classList.remove("hidden");
      loadChaptersForPractice();
    } else {
      els.practiceOptions.classList.add("hidden");
      els.codeOptions.classList.remove("hidden");
      const defCode = et.default_code || "";
      els.examCodeInput.placeholder = defCode;
      els.examCodeHint.textContent = defCode
        ? `Để trống sẽ dùng mã mặc định "${defCode}".`
        : "";
    }
  }

  async function loadChaptersForPractice() {
    const subject = state.selectedSubject;
    if (!subject) {
      els.practiceStatus.textContent = "Vui lòng chọn môn học trước.";
      els.chaptersList.innerHTML = "";
      return;
    }

    if (state.chaptersCache[subject]) {
      renderChapters(state.chaptersCache[subject]);
      return;
    }

    els.practiceStatus.textContent = "Đang tải danh sách chương và tags…";
    els.chaptersList.innerHTML = "";
    try {
      const data = await fetchJson(`/api/chapters?subject=${encodeURIComponent(subject)}`);
      state.chaptersCache[subject] = data;
      renderChapters(data);
    } catch (err) {
      els.practiceStatus.textContent = `Không tải được chương: ${err.message}`;
    }
  }

  function renderChapters(data) {
    els.chaptersList.innerHTML = "";
    const chapters = data.chapters || [];
    if (!chapters.length) {
      els.practiceStatus.textContent = "Chưa có dữ liệu chương cho môn này.";
      return;
    }

    els.practiceStatus.textContent = `Tổng ${data.total_questions} câu hỏi. Đã chọn ${state.selectedTags.size} tag.`;

    for (const ch of chapters) {
      const box = document.createElement("div");
      box.className = "chapter-box";
      const chTags = (ch.tags || []).map((t) => t.tag);
      const hasTags = ch.question_count > 0 && chTags.length > 0;
      if (!hasTags) box.classList.add("disabled");

      const row = document.createElement("div");
      row.className = "chapter-row";

      const chLabel = document.createElement("label");
      chLabel.className = "chapter-check-label";

      const chCheckbox = document.createElement("input");
      chCheckbox.type = "checkbox";
      chCheckbox.disabled = !hasTags;
      const checkedCount = chTags.filter((t) => state.selectedTags.has(t)).length;
      chCheckbox.checked = hasTags && checkedCount === chTags.length;
      chCheckbox.indeterminate = hasTags && checkedCount > 0 && checkedCount < chTags.length;

      chCheckbox.addEventListener("change", () => {
        for (const t of chTags) {
          if (chCheckbox.checked) {
            state.selectedTags.add(t);
          } else {
            state.selectedTags.delete(t);
          }
        }
        renderChapters(data);
      });

      const chTitle = document.createElement("span");
      chTitle.textContent = ch.title;

      chLabel.append(chCheckbox, chTitle);

      const chCount = document.createElement("span");
      chCount.className = "chapter-count";
      chCount.textContent = `${ch.question_count} câu`;

      row.append(chLabel, chCount);
      box.appendChild(row);

      if (ch.tags && ch.tags.length > 0) {
        const details = document.createElement("details");
        details.className = "chapter-tags-details";
        const summary = document.createElement("summary");
        summary.textContent = `Chi tiết ${ch.tags.length} tags`;
        details.appendChild(summary);

        const tagsGrid = document.createElement("div");
        tagsGrid.className = "tags-grid";

        for (const item of ch.tags) {
          const tagLabel = document.createElement("label");
          tagLabel.className = "tag-check-label";

          const tagCheckbox = document.createElement("input");
          tagCheckbox.type = "checkbox";
          tagCheckbox.checked = state.selectedTags.has(item.tag);
          tagCheckbox.addEventListener("change", () => {
            if (tagCheckbox.checked) {
              state.selectedTags.add(item.tag);
            } else {
              state.selectedTags.delete(item.tag);
            }
            const nowChecked = chTags.filter((t) => state.selectedTags.has(t)).length;
            chCheckbox.checked = nowChecked === chTags.length;
            chCheckbox.indeterminate = nowChecked > 0 && nowChecked < chTags.length;
            els.practiceStatus.textContent = `Tổng ${data.total_questions} câu hỏi. Đã chọn ${state.selectedTags.size} tag.`;
          });

          const tagName = document.createElement("span");
          tagName.className = "tag-name";
          tagName.textContent = item.tag;

          const tagCount = document.createElement("span");
          tagCount.className = "tag-count";
          tagCount.textContent = String(item.count);

          tagLabel.append(tagCheckbox, tagName, tagCount);
          tagsGrid.appendChild(tagLabel);
        }

        details.appendChild(tagsGrid);
        box.appendChild(details);
      }

      els.chaptersList.appendChild(box);
    }
  }

  function handleSelectAll() {
    const data = state.chaptersCache[state.selectedSubject];
    if (!data || !data.chapters) return;

    const allTags = [];
    for (const ch of data.chapters) {
      for (const item of ch.tags || []) {
        allTags.push(item.tag);
      }
    }
    const allSelected = allTags.length > 0 && allTags.every((t) => state.selectedTags.has(t));
    if (allSelected) {
      state.selectedTags.clear();
    } else {
      for (const t of allTags) state.selectedTags.add(t);
    }
    renderChapters(data);
  }

  function showResult({ ok, message, texUrl, pdfUrl, log }) {
    els.resultSection.classList.remove("hidden");
    els.resultMessage.className = `result-message ${ok ? "ok" : "error"}`;
    els.resultMessage.textContent = message;

    els.resultLinks.innerHTML = "";
    if (pdfUrl) {
      const pdfLink = document.createElement("a");
      pdfLink.className = "link-btn";
      pdfLink.href = pdfUrl;
      pdfLink.target = "_blank";
      pdfLink.rel = "noopener noreferrer";
      pdfLink.textContent = "Mở PDF";
      els.resultLinks.appendChild(pdfLink);
    }
    if (texUrl) {
      const texLink = document.createElement("a");
      texLink.className = "link-btn";
      texLink.href = texUrl;
      texLink.setAttribute("download", "");
      texLink.textContent = "Tải .tex";
      els.resultLinks.appendChild(texLink);
    }

    els.resultLog.textContent = log || "(Không có nhật ký)";
    els.resultLogDetails.open = !ok || !pdfUrl;
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (!state.selectedSubject || !state.selectedExamType) return;

    const payload = {
      subject: state.selectedSubject,
      exam_type: state.selectedExamType,
    };

    if (state.selectedExamType === "practice") {
      const tags = Array.from(state.selectedTags);
      if (!tags.length) {
        showResult({
          ok: false,
          message: "Vui lòng chọn ít nhất một chương hoặc tag kiến thức.",
          log: "",
        });
        return;
      }
      const mode = document.querySelector('input[name="count-mode"]:checked').value;
      let count = null;
      if (mode === "fixed") {
        const parsed = parseInt(els.practiceCountInput.value, 10);
        if (!parsed || parsed <= 0) {
          showResult({
            ok: false,
            message: "Vui lòng nhập số câu cố định hợp lệ (> 0).",
            log: "",
          });
          return;
        }
        count = parsed;
      }
      payload.practice = { tags, count };
    } else {
      const code = els.examCodeInput.value.trim();
      if (code) {
        payload.exam_code = code;
      }
    }

    els.generateBtn.disabled = true;
    els.formStatus.textContent = "Đang tạo đề và biên dịch LaTeX…";

    try {
      const res = await postJson("/api/generate", payload);

      if (res.ok) {
        const message = res.pdf_url
          ? `Đã tạo đề thành công (${res.folder}).`
          : `Đã tạo file .tex (${res.folder}), nhưng chưa biên dịch được PDF (kiểm tra pdflatex trong nhật ký).`;
        showResult({
          ok: true,
          message,
          texUrl: res.tex_url,
          pdfUrl: res.pdf_url,
          log: res.log,
        });
      } else {
        showResult({
          ok: false,
          message: "Không thể tạo đề. Xem chi tiết trong nhật ký.",
          log: res.log,
        });
      }
    } catch (err) {
      showResult({
        ok: false,
        message: `Lỗi: ${err.message}`,
        log: "",
      });
    } finally {
      els.generateBtn.disabled = false;
      els.formStatus.textContent = "";
    }
  }

  async function ensureLoaded(forceSubjects = false) {
    try {
      const [subjects, examTypes] = await Promise.all([
        loadSubjects(forceSubjects),
        state.examTypes.length ? Promise.resolve(state.examTypes) : fetchJson("/api/exam-types"),
      ]);
      state.subjects = subjects;
      state.examTypes = examTypes;

      if (!state.selectedSubject || !subjects.some((s) => s.folder === state.selectedSubject && s.has_data)) {
        const firstWithData = subjects.find((s) => s.has_data);
        state.selectedSubject = firstWithData ? firstWithData.folder : null;
      }
      if (!state.selectedExamType && examTypes.length) {
        state.selectedExamType = examTypes[0].type;
      }

      renderSubjects();
      renderExamTypes();
      updateOptionsView();
      state.initialized = true;
    } catch (err) {
      els.formStatus.textContent = `Không khởi tạo được dữ liệu: ${err.message}`;
    }
  }

  window.ICSC.views.generate = {
    init() {
      els = {
        form: document.getElementById("exam-form"),
        subjectsList: document.getElementById("subjects-list"),
        examTypesList: document.getElementById("exam-types-list"),
        codeOptions: document.getElementById("code-options"),
        examCodeInput: document.getElementById("exam-code-input"),
        examCodeHint: document.getElementById("exam-code-hint"),
        practiceOptions: document.getElementById("practice-options"),
        selectAllBtn: document.getElementById("select-all-btn"),
        practiceStatus: document.getElementById("practice-status"),
        chaptersList: document.getElementById("chapters-list"),
        practiceCountInput: document.getElementById("practice-count-input"),
        generateBtn: document.getElementById("generate-btn"),
        formStatus: document.getElementById("form-status"),
        resultSection: document.getElementById("result-section"),
        resultMessage: document.getElementById("result-message"),
        resultLinks: document.getElementById("result-links"),
        resultLogDetails: document.getElementById("result-log-details"),
        resultLog: document.getElementById("result-log"),
      };

      els.selectAllBtn.addEventListener("click", handleSelectAll);
      els.form.addEventListener("submit", handleSubmit);

      document.querySelectorAll('input[name="count-mode"]').forEach((radio) => {
        radio.addEventListener("change", () => {
          els.practiceCountInput.disabled = radio.value !== "fixed" || !radio.checked;
        });
      });
    },
    onShow() {
      state.chaptersCache = {};
      ensureLoaded(state.initialized);
    },
  };
})();
