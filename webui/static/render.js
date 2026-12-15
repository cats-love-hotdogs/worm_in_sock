(() => {
  const { el } = window.ICSC;

  const KEY_RE = /^(?:([a-z])_)?(line|inline_math|display_math|inline_matrix|display_matrix|inline_system|display_system)_(\d+)_(\d+)$/;

  function tex(target, src, displayMode) {
    const clean = src === null || src === undefined ? "" : String(src);
    if (window.katex && typeof window.katex.render === "function") {
      try {
        window.katex.render(clean, target, {
          throwOnError: false,
          displayMode: Boolean(displayMode),
          strict: "ignore",
        });
        return;
      } catch (_) {
        // Fallback sang văn bản thuần nếu KaTeX lỗi
      }
    }
    target.textContent = displayMode ? `$$${clean}$$` : `$${clean}$`;
  }

  function matrixToLatex(val) {
    if (typeof val === "string") return val;
    if (!val || typeof val !== "object") return String(val ?? "");
    const style = val.style || "pmatrix";
    const rows = Array.isArray(val.rows) ? val.rows : [];
    const inner = rows
      .map((row) => (Array.isArray(row) ? row.map((c) => String(c ?? "")).join(" & ") : String(row ?? "")))
      .join(" \\\\ ");
    if (style === "array") {
      const colSpec = val.col_spec || "c";
      return `\\begin{array}{${colSpec}} ${inner} \\end{array}`;
    }
    return `\\begin{${style}} ${inner} \\end{${style}}`;
  }

  function systemToLatex(val) {
    if (typeof val === "string") return val;
    if (!val || typeof val !== "object") return String(val ?? "");
    const style = val.style || "cases";
    const eqs = Array.isArray(val.eqs) ? val.eqs : [];
    const inner = eqs.map((eq) => String(eq ?? "")).join(" \\\\ ");
    if (style === "array") {
      const colSpec = val.col_spec || "l";
      return `\\begin{array}{${colSpec}} ${inner} \\end{array}`;
    }
    return `\\begin{${style}} ${inner} \\end{${style}}`;
  }

  function prefixesOf(block) {
    if (!block || typeof block !== "object") return [];
    const set = new Set();
    for (const key of Object.keys(block)) {
      const m = KEY_RE.exec(key);
      if (m && m[1]) {
        set.add(m[1]);
      }
    }
    return Array.from(set).sort();
  }

  function renderTextBlock(block, prefix = null) {
    const container = el("div", "tb");
    if (!block || typeof block !== "object") return container;

    const rowsMap = new Map();
    for (const [key, value] of Object.entries(block)) {
      const m = KEY_RE.exec(key);
      if (!m) continue;
      const [, keyPrefix, contentType, rowNum] = m;
      if (prefix === null) {
        if (keyPrefix) continue;
      } else if (keyPrefix !== prefix) {
        continue;
      }
      if (!rowsMap.has(rowNum)) {
        rowsMap.set(rowNum, []);
      }
      rowsMap.get(rowNum).push({ contentType, value });
    }

    for (const items of rowsMap.values()) {
      const rowEl = el("div", "tb-row");
      let hasChild = false;

      for (let i = 0; i < items.length; i++) {
        const { contentType, value } = items[i];
        const isDisplay = contentType === "display_math"
          || contentType === "display_matrix"
          || contentType === "display_system";

        if (isDisplay) {
          const mathBlock = el("div", "tb-display");
          let src = "";
          if (contentType === "display_math") src = String(value ?? "");
          else if (contentType === "display_matrix") src = matrixToLatex(value);
          else src = systemToLatex(value);
          tex(mathBlock, src, true);
          rowEl.appendChild(mathBlock);
          hasChild = true;
          continue;
        }

        if (hasChild && i > 0) {
          rowEl.appendChild(document.createTextNode(" "));
        }

        if (contentType === "line") {
          const span = el("span", "tb-line", value ?? "");
          rowEl.appendChild(span);
        } else {
          const span = el("span", "tb-inline");
          let src = "";
          if (contentType === "inline_math") src = String(value ?? "");
          else if (contentType === "inline_matrix") src = matrixToLatex(value);
          else if (contentType === "inline_system") src = systemToLatex(value);
          tex(span, src, false);
          rowEl.appendChild(span);
        }
        hasChild = true;
      }

      container.appendChild(rowEl);
    }

    return container;
  }

  function renderPrefixedItems(block, uppercaseLabel) {
    const prefixes = prefixesOf(block);
    if (!prefixes.length) return null;

    const listEl = el("div", uppercaseLabel ? "choices-grid" : "parts-list");
    for (const p of prefixes) {
      const item = el("div", uppercaseLabel ? "choice-item" : "part-item");
      const labelText = uppercaseLabel ? `${p.toUpperCase()}.` : `${p})`;
      const label = el("span", "item-label", labelText);
      const content = el("div", "item-content");
      content.appendChild(renderTextBlock(block, p));
      item.append(label, content);
      listEl.appendChild(item);
    }
    return listEl;
  }

  function renderQuestion(q) {
    const wrap = el("div", "question-body");
    if (!q || typeof q !== "object") return wrap;

    const qType = q.question_type || "";
    if (qType === "MCQ_SA" || qType === "MCQ_MA") {
      if (q.question) wrap.appendChild(renderTextBlock(q.question, null));
      const choicesEl = renderPrefixedItems(q.choices, true);
      if (choicesEl) wrap.appendChild(choicesEl);
    } else if (qType === "TFQ") {
      if (q.question) wrap.appendChild(renderTextBlock(q.question, null));
      const stmtEl = renderPrefixedItems(q.statements, false);
      if (stmtEl) wrap.appendChild(stmtEl);
    } else if (qType === "FRQ_MP") {
      if (q.main) wrap.appendChild(renderTextBlock(q.main, null));
      const partsEl = renderPrefixedItems(q.part, false);
      if (partsEl) wrap.appendChild(partsEl);
      if (q.end) {
        const endWrap = el("div", "question-end");
        endWrap.appendChild(renderTextBlock(q.end, null));
        wrap.appendChild(endWrap);
      }
    } else {
      if (q.question) wrap.appendChild(renderTextBlock(q.question, null));
      else if (q.main) wrap.appendChild(renderTextBlock(q.main, null));
    }

    return wrap;
  }

  function hasTextBlockKeys(obj) {
    return Boolean(
      obj
      && typeof obj === "object"
      && !Array.isArray(obj)
      && Object.keys(obj).some((k) => KEY_RE.test(k))
    );
  }

  function hasUnprefixedKeys(obj) {
    return Object.keys(obj).some((k) => {
      const m = KEY_RE.exec(k);
      return Boolean(m && !m[1]);
    });
  }

  function isNonEmptySolution(val) {
    if (val === null || val === undefined) return false;
    if (typeof val === "string") return val.trim().length > 0;
    if (Array.isArray(val)) return val.some(isNonEmptySolution);
    if (typeof val === "object") {
      if ("answer" in val || "full" in val) {
        return isNonEmptySolution(val.answer) || isNonEmptySolution(val.full);
      }
      if (hasTextBlockKeys(val)) {
        return Object.entries(val).some(
          ([k, v]) => KEY_RE.test(k) && v !== null && v !== undefined && v !== ""
            && !(Array.isArray(v) && !v.length)
            && !(typeof v === "object" && !Array.isArray(v) && !Object.keys(v).length)
        );
      }
      return Object.values(val).some(isNonEmptySolution);
    }
    return true;
  }

  function renderTextBlockOrPrefixed(target, block) {
    if (hasUnprefixedKeys(block)) {
      target.appendChild(renderTextBlock(block, null));
    }
    if (prefixesOf(block).length) {
      const prefEl = renderPrefixedItems(block, false);
      if (prefEl) target.appendChild(prefEl);
    }
  }

  function renderSolution(sol) {
    if (!isNonEmptySolution(sol)) return null;

    if (typeof sol === "string") {
      const box = el("div", "solution-box");
      box.appendChild(el("div", null, `Đáp án: ${sol}`));
      return box;
    }

    if (Array.isArray(sol)) {
      const cleanItems = sol.filter((v) => v !== null && v !== undefined && String(v).trim() !== "");
      if (!cleanItems.length) return null;
      const box = el("div", "solution-box");
      box.appendChild(el("div", null, `Đáp án: ${cleanItems.join(", ")}`));
      return box;
    }

    if (typeof sol === "object") {
      if ("answer" in sol || "full" in sol) {
        const hasAnswer = isNonEmptySolution(sol.answer);
        const hasFull = isNonEmptySolution(sol.full);
        if (!hasAnswer && !hasFull) return null;

        const box = el("div", "solution-box");
        if (hasAnswer) {
          const ansText = Array.isArray(sol.answer) ? sol.answer.join(", ") : String(sol.answer);
          box.appendChild(el("div", "tb-row", `Đáp án: ${ansText}`));
        }
        if (hasFull) {
          if (typeof sol.full === "string") {
            box.appendChild(el("div", "tb-row", sol.full));
          } else if (hasTextBlockKeys(sol.full)) {
            renderTextBlockOrPrefixed(box, sol.full);
          } else {
            const nested = renderSolution(sol.full);
            if (nested) box.appendChild(nested);
          }
        }
        return box.childNodes.length ? box : null;
      }

      if (hasTextBlockKeys(sol)) {
        const box = el("div", "solution-box");
        renderTextBlockOrPrefixed(box, sol);
        return box.childNodes.length ? box : null;
      }

      const entries = Object.entries(sol).filter(([, v]) => isNonEmptySolution(v));
      if (!entries.length) return null;

      const box = el("div", "solution-box solution-parts");
      for (const [k, v] of entries) {
        const row = el("div", "part-item");
        row.appendChild(el("span", "item-label", `${k})`));
        const content = el("div", "item-content");
        if (typeof v === "string") {
          content.textContent = v;
        } else if (Array.isArray(v)) {
          content.textContent = v.join(", ");
        } else if (typeof v === "object" && hasTextBlockKeys(v)) {
          renderTextBlockOrPrefixed(content, v);
        } else if (typeof v === "object") {
          const nested = renderSolution(v);
          if (nested) content.appendChild(nested);
          else content.textContent = JSON.stringify(v);
        } else {
          content.textContent = String(v);
        }
        row.appendChild(content);
        box.appendChild(row);
      }
      return box;
    }

    return null;
  }

  window.ICSC.render = {
    tex,
    prefixesOf,
    hasSolution: isNonEmptySolution,
    renderTextBlock,
    renderQuestion,
    renderSolution,
  };
})();
