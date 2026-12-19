(() => {
  const { el, fetchJson, postJson, formatBytes, formatTime, loadSubjects } = window.ICSC;

  const state = {
    nextLine: 0,
    pollTimer: null,
    wasRunning: false,
    uploading: false,
  };

  let els = {};

  function selectedMode() {
    const checked = document.querySelector('input[name="pipeline-mode"]:checked');
    return checked ? checked.value : "full";
  }

  function updateModeControls() {
    const isSortOnly = selectedMode() === "sort";
    els.subjectSelect.disabled = isSortOnly;
    els.ocrModelSelect.disabled = isSortOnly;
    els.ocrModelCustom.disabled = isSortOnly;
    els.tagModelSelect.disabled = isSortOnly;
    els.tagModelCustom.disabled = isSortOnly;
    els.reprocessCheck.disabled = isSortOnly;
  }

  function toggleCustomModelInput(selectEl, customEl) {
    const isCustom = selectEl.value === "__custom__";
    customEl.classList.toggle("hidden", !isCustom);
  }

  function populateModelSelect(selectEl, customEl, presets, defaultModel) {
    const current = selectEl.value;
    selectEl.innerHTML = "";
    const list = Array.isArray(presets) ? [...presets] : [];
    if (defaultModel && !list.includes(defaultModel)) {
      list.unshift(defaultModel);
    }

    for (const m of list) {
      const label = m === defaultModel ? `${m} (mặc định)` : m;
      const opt = el("option", null, label);
      opt.value = m;
      selectEl.appendChild(opt);
    }

    const customOpt = el("option", null, "Tùy chỉnh…");
    customOpt.value = "__custom__";
    selectEl.appendChild(customOpt);

    if (current && (list.includes(current) || current === "__custom__")) {
      selectEl.value = current;
    } else if (defaultModel && list.includes(defaultModel)) {
      selectEl.value = defaultModel;
    }
    toggleCustomModelInput(selectEl, customEl);
  }

  function readModelValue(selectEl, customEl, label) {
    if (selectEl.value === "__custom__") {
      const val = customEl.value.trim();
      if (!val) {
        throw new Error(`Vui lòng nhập tên ${label}.`);
      }
      return val;
    }
    return selectEl.value;
  }

  function renderApiKeyStatus(configured) {
    // Chỉ hiển thị banner khi CHƯA cấu hình key; ẩn hoàn toàn khi đã cấu hình.
    els.apiKeyStatus.hidden = !!configured;
    els.apiKeyStatus.className = configured ? "status-banner" : "status-banner error";
    els.apiKeyStatus.textContent = configured
      ? ""
      : "Chưa cấu hình GEMINI_API_KEY — thêm vào Initializing/OCR/.env";
  }

  function renderInputFiles(files) {
    els.inputsList.innerHTML = "";
    if (!files || !files.length) {
      els.inputsList.appendChild(el("p", "hint", "Chưa có tệp đầu vào nào trong Initializing/OCR/input/."));
      return;
    }

    for (const f of files) {
      const row = el("div", "file-item");
      const main = el("div", "file-main");

      if (f.kind === "image") {
        const img = document.createElement("img");
        img.className = "file-thumb";
        img.src = f.url;
        img.alt = f.name;
        img.loading = "lazy";
        main.appendChild(img);
      } else {
        main.appendChild(el("div", "file-pdf-badge", "PDF"));
      }

      const metaWrap = el("div", "file-meta-wrap");
      metaWrap.appendChild(el("div", "file-name", f.name));
      metaWrap.appendChild(
        el("div", "file-sub", `${formatBytes(f.size)} · ${formatTime(f.modified)}`)
      );
      main.appendChild(metaWrap);

      const actions = el("div", "file-actions");
      const badge = el(
        "span",
        `badge ${f.processed ? "badge-ok" : "badge-warn"}`,
        f.processed ? "Đã OCR" : "Chưa xử lý"
      );
      actions.appendChild(badge);

      const viewLink = document.createElement("a");
      viewLink.href = f.url;
      viewLink.target = "_blank";
      viewLink.rel = "noopener noreferrer";
      viewLink.textContent = "Xem";
      actions.appendChild(viewLink);

      const delBtn = el("button", "btn-danger", "Xoá");
      delBtn.type = "button";
      delBtn.addEventListener("click", async () => {
        if (!window.confirm(`Xoá tệp "${f.name}"?`)) return;
        try {
          await postJson("/api/inputs/delete", { name: f.name });
          await refreshInputs();
        } catch (err) {
          els.uploadStatus.textContent = `Lỗi khi xoá: ${err.message}`;
        }
      });
      actions.appendChild(delBtn);

      row.append(main, actions);
      els.inputsList.appendChild(row);
    }
  }

  function renderOcrOutputs(items) {
    els.ocrOutputsList.innerHTML = "";
    if (!items || !items.length) {
      els.ocrOutputsList.appendChild(el("p", "hint", "Chưa có kết quả OCR nào."));
      return;
    }

    for (const item of items) {
      const row = el("div", "file-item");
      const info = el("div", "file-meta-wrap");
      info.appendChild(el("div", "file-name", item.name));

      const detailParts = [];
      if (item.title) detailParts.push(item.title);
      if (item.subject) detailParts.push(item.subject);
      if (item.question_count !== null && item.question_count !== undefined) {
        detailParts.push(`${item.question_count} câu`);
      }
      if (detailParts.length) {
        info.appendChild(el("div", "file-sub", detailParts.join(" · ")));
      }

      const actions = el("div", "file-actions");
      if (item.is_raw) {
        actions.appendChild(el("span", "badge badge-error", "Raw"));
      } else if (item.error) {
        actions.appendChild(el("span", "badge badge-error", "Lỗi JSON"));
      } else if (item.sorted) {
        actions.appendChild(el("span", "badge badge-ok", "Đã phân loại"));
      } else {
        actions.appendChild(el("span", "badge badge-warn", "Chưa phân loại"));
      }

      const link = document.createElement("a");
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = item.is_raw ? "Xem Raw" : "Xem JSON";
      actions.appendChild(link);

      row.append(info, actions);
      els.ocrOutputsList.appendChild(row);
    }
  }

  async function refreshInputs(refreshModels = false) {
    try {
      const url = refreshModels ? "/api/inputs?refresh_models=1" : "/api/inputs";
      const data = await fetchJson(url);
      renderApiKeyStatus(Boolean(data.api_key_configured));
      if (data.models) {
        populateModelSelect(
          els.ocrModelSelect,
          els.ocrModelCustom,
          data.models.presets,
          data.models.default_ocr_model
        );
        populateModelSelect(
          els.tagModelSelect,
          els.tagModelCustom,
          data.models.presets,
          data.models.default_tag_model
        );
      }
      renderInputFiles(data.files || []);
      renderOcrOutputs(data.ocr_outputs || []);
    } catch (err) {
      els.uploadStatus.textContent = `Không tải được danh sách dữ liệu: ${err.message}`;
    }
  }

  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length || state.uploading) return;

    state.uploading = true;
    const errors = [];
    let uploadedCount = 0;

    try {
      for (let i = 0; i < files.length; i++) {
        const f = files[i];
        els.uploadStatus.textContent = `Đang tải ${i + 1}/${files.length}: ${f.name}…`;
        try {
          const resp = await fetch(`/api/inputs/upload?name=${encodeURIComponent(f.name)}`, {
            method: "POST",
            headers: { "Content-Type": "application/octet-stream" },
            body: f,
          });
          const body = await resp.json().catch(() => ({}));
          if (!resp.ok) {
            errors.push(`${f.name}: ${body.error || `HTTP ${resp.status}`}`);
          } else {
            uploadedCount += 1;
          }
        } catch (err) {
          errors.push(`${f.name}: ${err.message}`);
        }
      }
    } finally {
      state.uploading = false;
      els.fileInput.value = "";
    }

    if (errors.length) {
      els.uploadStatus.textContent = `Đã tải ${uploadedCount}/${files.length} tệp. Lỗi: ${errors.join("; ")}`;
    } else {
      els.uploadStatus.textContent = `Đã tải xong ${uploadedCount} tệp.`;
    }
    await refreshInputs();
  }

  function stopPolling() {
    if (state.pollTimer) {
      window.clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function applyPipelineStatus(status) {
    const running = Boolean(status.running);
    els.runBtn.disabled = running;
    els.stopBtn.disabled = !running;

    if (running) {
      els.pipelineStatusText.textContent = "Đang chạy…";
    } else if (status.returncode === 0) {
      els.pipelineStatusText.textContent = "Hoàn tất (mã 0)";
    } else if (status.returncode !== null && status.returncode !== undefined) {
      els.pipelineStatusText.textContent = `Lỗi (mã ${status.returncode})`;
    } else {
      els.pipelineStatusText.textContent = "Chưa chạy";
    }

    if (Array.isArray(status.lines) && status.lines.length) {
      const existing = els.pipelineLog.textContent;
      const chunk = status.lines.join("\n");
      els.pipelineLog.textContent = existing ? `${existing}\n${chunk}` : chunk;
      els.pipelineLog.scrollTop = els.pipelineLog.scrollHeight;
    }
    state.nextLine = status.next || state.nextLine;

    if (running) {
      state.wasRunning = true;
      stopPolling();
      state.pollTimer = window.setTimeout(pollPipeline, 1000);
    } else {
      stopPolling();
      if (state.wasRunning) {
        state.wasRunning = false;
        refreshInputs();
        loadSubjects(true).catch(() => {});
      }
    }
  }

  async function pollPipeline() {
    try {
      const status = await fetchJson(`/api/pipeline/status?since=${state.nextLine}`);
      applyPipelineStatus(status);
    } catch (err) {
      els.pipelineStatusText.textContent = `Lỗi đọc trạng thái: ${err.message}`;
      stopPolling();
    }
  }

  async function startPipeline() {
    const mode = selectedMode();
    let ocrModel = "";
    let tagModel = "";
    if (mode !== "sort") {
      try {
        ocrModel = readModelValue(els.ocrModelSelect, els.ocrModelCustom, "model OCR");
        tagModel = readModelValue(els.tagModelSelect, els.tagModelCustom, "model gắn tag");
      } catch (err) {
        els.pipelineStatusText.textContent = err.message;
        return;
      }
    }

    stopPolling();
    els.pipelineLog.textContent = "";
    state.nextLine = 0;
    state.wasRunning = true;

    try {
      const status = await postJson("/api/pipeline/run", {
        mode,
        subject: els.subjectSelect.value,
        reprocess: els.reprocessCheck.checked,
        ocr_model: ocrModel,
        tag_model: tagModel,
      });
      applyPipelineStatus(status);
    } catch (err) {
      state.wasRunning = false;
      els.pipelineStatusText.textContent = `Lỗi: ${err.message}`;
    }
  }

  async function stopPipeline() {
    try {
      await postJson("/api/pipeline/stop", {});
    } catch (err) {
      els.pipelineStatusText.textContent = `Không dừng được: ${err.message}`;
    }
  }

  async function populateSubjects() {
    try {
      const subjects = await loadSubjects();
      const current = els.subjectSelect.value;
      els.subjectSelect.innerHTML = "";
      els.subjectSelect.appendChild(el("option", null, "Tự nhận diện")).value = "";
      for (const s of subjects) {
        const opt = el("option", null, s.name);
        opt.value = s.name;
        els.subjectSelect.appendChild(opt);
      }
      els.subjectSelect.value = current;
    } catch (_) {
      // Giữ nguyên mặc định
    }
  }

  window.ICSC.views.data = {
    init() {
      els = {
        refreshBtn: document.getElementById("refresh-data-btn"),
        dropzone: document.getElementById("upload-dropzone"),
        fileInput: document.getElementById("upload-file-input"),
        uploadStatus: document.getElementById("upload-status"),
        inputsList: document.getElementById("inputs-list"),
        apiKeyStatus: document.getElementById("api-key-status"),
        subjectSelect: document.getElementById("pipeline-subject"),
        ocrModelSelect: document.getElementById("pipeline-ocr-model"),
        ocrModelCustom: document.getElementById("pipeline-ocr-model-custom"),
        tagModelSelect: document.getElementById("pipeline-tag-model"),
        tagModelCustom: document.getElementById("pipeline-tag-model-custom"),
        reprocessCheck: document.getElementById("pipeline-reprocess"),
        runBtn: document.getElementById("pipeline-run-btn"),
        stopBtn: document.getElementById("pipeline-stop-btn"),
        pipelineStatusText: document.getElementById("pipeline-status-text"),
        pipelineLog: document.getElementById("pipeline-log"),
        ocrOutputsList: document.getElementById("ocr-outputs-list"),
      };

      els.refreshBtn.addEventListener("click", () => refreshInputs(true));

      els.dropzone.addEventListener("click", () => els.fileInput.click());
      els.dropzone.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          els.fileInput.click();
        }
      });
      els.fileInput.addEventListener("change", () => uploadFiles(els.fileInput.files));

      els.dropzone.addEventListener("dragover", (e) => {
        e.preventDefault();
        els.dropzone.classList.add("dragover");
      });
      els.dropzone.addEventListener("dragleave", () => {
        els.dropzone.classList.remove("dragover");
      });
      els.dropzone.addEventListener("drop", (e) => {
        e.preventDefault();
        els.dropzone.classList.remove("dragover");
        if (e.dataTransfer && e.dataTransfer.files) {
          uploadFiles(e.dataTransfer.files);
        }
      });

      document.querySelectorAll('input[name="pipeline-mode"]').forEach((r) => {
        r.addEventListener("change", updateModeControls);
      });
      els.ocrModelSelect.addEventListener("change", () => {
        toggleCustomModelInput(els.ocrModelSelect, els.ocrModelCustom);
      });
      els.tagModelSelect.addEventListener("change", () => {
        toggleCustomModelInput(els.tagModelSelect, els.tagModelCustom);
      });
      els.runBtn.addEventListener("click", startPipeline);
      els.stopBtn.addEventListener("click", stopPipeline);
      updateModeControls();
    },
    async onShow() {
      await populateSubjects();
      await refreshInputs();
      els.pipelineLog.textContent = "";
      state.nextLine = 0;
      await pollPipeline();
    },
  };
})();
