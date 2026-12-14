(() => {
  const { el, fetchJson, postJson, formatTime, navigate } = window.ICSC;

  let els = {};

  async function loadOutputs() {
    try {
      const items = await fetchJson("/api/outputs?limit=100");
      els.outputsList.innerHTML = "";
      if (!items.length) {
        els.outputsList.appendChild(el("p", "hint", "Chưa có đề nào được tạo."));
        return;
      }

      for (const item of items) {
        const row = el("div", "output-item");

        const info = el("div");
        info.appendChild(el("div", "output-name", item.name));
        info.appendChild(el("div", "output-time", formatTime(item.modified)));

        const links = el("div", "output-links");
        if (item.pdf_url) {
          const pdfA = document.createElement("a");
          pdfA.href = item.pdf_url;
          pdfA.target = "_blank";
          pdfA.rel = "noopener noreferrer";
          pdfA.textContent = "Mở PDF";
          links.appendChild(pdfA);
        }
        if (item.tex_url) {
          const texA = document.createElement("a");
          texA.href = item.tex_url;
          texA.setAttribute("download", "");
          texA.textContent = "Tải .tex";
          links.appendChild(texA);
        }

        const delBtn = el("button", "btn-danger", "Xoá");
        delBtn.type = "button";
        delBtn.addEventListener("click", async () => {
          if (!window.confirm(`Xoá thư mục ${item.name}?`)) return;
          try {
            await postJson("/api/outputs/delete", { name: item.name });
            await loadOutputs();
          } catch (err) {
            window.alert(`Không xoá được: ${err.message}`);
          }
        });
        links.appendChild(delBtn);

        row.append(info, links);
        els.outputsList.appendChild(row);
      }
    } catch (err) {
      els.outputsList.innerHTML = "";
      els.outputsList.appendChild(el("p", "hint", `Không tải được danh sách: ${err.message}`));
    }
  }

  async function loadHistory() {
    try {
      const items = await fetchJson("/api/history");
      els.historyList.innerHTML = "";
      if (!items.length) {
        els.historyList.appendChild(el("p", "hint", "Chưa có lịch sử tạo đề nào."));
        return;
      }

      for (const entry of items) {
        const box = el("div", "history-item");
        const head = el("div", "history-head");
        const title = el(
          "div",
          "output-name",
          `${entry.subject_name} · ${entry.exam_type_name} (${entry.question_count} câu)`
        );
        const time = el("div", "output-time", formatTime(entry.timestamp));
        head.append(title, time);
        box.appendChild(head);

        if (entry.question_codes && entry.question_codes.length) {
          const details = el("details", "q-details");
          details.appendChild(
            el("summary", null, `Danh sách ${entry.question_codes.length} mã câu`)
          );
          const codesWrap = el("div", "history-codes");
          for (const code of entry.question_codes) {
            const btn = el("button", "code-link-btn", code);
            btn.type = "button";
            btn.addEventListener("click", () => {
              navigate("bank", { subject: entry.subject, q: code });
            });
            codesWrap.appendChild(btn);
          }
          details.appendChild(codesWrap);
          box.appendChild(details);
        }

        els.historyList.appendChild(box);
      }
    } catch (err) {
      els.historyList.innerHTML = "";
      els.historyList.appendChild(el("p", "hint", `Không tải được lịch sử: ${err.message}`));
    }
  }

  window.ICSC.views.outputs = {
    init() {
      els = {
        outputsList: document.getElementById("outputs-list"),
        refreshOutputsBtn: document.getElementById("refresh-outputs-btn"),
        historyList: document.getElementById("history-list"),
        refreshHistoryBtn: document.getElementById("refresh-history-btn"),
      };
      els.refreshOutputsBtn.addEventListener("click", loadOutputs);
      els.refreshHistoryBtn.addEventListener("click", loadHistory);
    },
    onShow() {
      loadOutputs();
      loadHistory();
    },
  };
})();
