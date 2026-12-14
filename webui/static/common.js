(() => {
  const TYPE_LABELS = {
    MCQ_SA: "Trắc nghiệm 1 đáp án",
    MCQ_MA: "Trắc nghiệm nhiều đáp án",
    TFQ: "Đúng/Sai",
    FRQ_SP: "Tự luận",
    FRQ_MP: "Tự luận nhiều ý",
  };

  let subjectsPromise = null;
  let pendingParams = null;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  async function fetchJson(url, options) {
    const resp = await fetch(url, options);
    let data;
    try {
      data = await resp.json();
    } catch (_) {
      data = {};
    }
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  function postJson(url, body) {
    return fetchJson(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  function formatBytes(bytes) {
    if (bytes === null || bytes === undefined) return "";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function formatTime(iso) {
    if (!iso) return "";
    return String(iso).replace("T", " ").slice(0, 16);
  }

  function loadSubjects(forceRefresh = false) {
    if (!subjectsPromise || forceRefresh) {
      subjectsPromise = fetchJson("/api/subjects").catch((err) => {
        subjectsPromise = null;
        throw err;
      });
    }
    return subjectsPromise;
  }

  function parseHash() {
    const raw = (window.location.hash || "#generate").replace(/^#/, "");
    const [namePart, queryPart] = raw.split("?");
    const viewName = ICSC.views[namePart] ? namePart : "generate";
    const params = {};
    if (queryPart) {
      const sp = new URLSearchParams(queryPart);
      for (const [k, v] of sp.entries()) {
        params[k] = v;
      }
    }
    return { viewName, params };
  }

  function activateView(viewName, params = {}) {
    document.querySelectorAll(".view").forEach((sec) => {
      sec.classList.toggle("hidden", sec.dataset.view !== viewName);
    });
    document.querySelectorAll(".nav-link").forEach((link) => {
      link.classList.toggle("active", link.dataset.nav === viewName);
    });

    const view = ICSC.views[viewName];
    if (view && typeof view.onShow === "function") {
      view.onShow(params);
    }
  }

  function navigate(viewName, params = {}) {
    pendingParams = params;
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null && v !== "") {
        qs.set(k, String(v));
      }
    }
    const qStr = qs.toString();
    const targetHash = `#${viewName}${qStr ? `?${qStr}` : ""}`;
    if (window.location.hash === targetHash) {
      activateView(viewName, params);
      pendingParams = null;
    } else {
      window.location.hash = targetHash;
    }
  }

  const ICSC = {
    views: {},
    TYPE_LABELS,
    el,
    fetchJson,
    postJson,
    formatBytes,
    formatTime,
    loadSubjects,
    navigate,
  };

  window.ICSC = ICSC;

  window.addEventListener("hashchange", () => {
    const { viewName, params } = parseHash();
    const merged = pendingParams ? { ...params, ...pendingParams } : params;
    pendingParams = null;
    activateView(viewName, merged);
  });

  document.addEventListener("DOMContentLoaded", () => {
    for (const view of Object.values(ICSC.views)) {
      if (view && typeof view.init === "function") {
        view.init();
      }
    }
    const { viewName, params } = parseHash();
    activateView(viewName, params);
  });
})();
