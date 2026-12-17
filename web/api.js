/* ==========================================================================
   统一前端 API 客户端（模块化接口层）
   职责：集中管理所有 FastAPI 接口路径、JWT 请求头、错误解析、401 回登录、
        JSON / 表单 / 文件下载 / SSE 流式请求，业务代码（app.js）不再直接 fetch。
   分组：ApiClient.auth         /api/auth/*
         ApiClient.system       /api/health
         ApiClient.conversations /api/conversations*
         ApiClient.uploads      /api/uploads、/api/knowledge/documents
         ApiClient.chat         /api/chat/generate|review|auto|resume（SSE）
   ========================================================================== */
"use strict";

const ApiClient = (() => {
  let tokenGetter = () => "";
  let unauthorizedHandler = () => {};

  /* 由 app.js 注入登录态读取与 401 处理回调 */
  function configure(options) {
    const opts = options || {};
    if (typeof opts.getToken === "function") tokenGetter = opts.getToken;
    if (typeof opts.onUnauthorized === "function") unauthorizedHandler = opts.onUnauthorized;
  }

  /* 统一附带 Bearer Token；FormData 请求不设置 Content-Type */
  function authHeaders(extra) {
    const headers = Object.assign({}, extra || {});
    const token = tokenGetter();
    if (token) headers.Authorization = "Bearer " + token;
    return headers;
  }

  function expireLogin() {
    unauthorizedHandler();
    throw new Error("登录已过期，请重新登录");
  }

  /* 统一处理响应：401 回登录；非 2xx 提取 FastAPI 的 detail 字段 */
  async function parseJsonResponse(response, fallback, redirectOn401) {
    if (response.status === 401 && redirectOn401 !== false) expireLogin();
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      const message = body.detail
        || (response.status === 401 ? "用户名或密码错误" : `${fallback || "请求失败"}（${response.status}）`);
      throw new Error(message);
    }
    return body;
  }

  /* 通用 JSON 请求：method + URL + 可选 JSON 请求体 */
  async function requestJson(method, url, payload, options) {
    const opts = options || {};
    const init = { method, headers: authHeaders() };
    if (payload !== undefined) {
      init.headers = authHeaders({ "Content-Type": "application/json" });
      init.body = JSON.stringify(payload);
    }
    if (opts.redirectOn401 === false) delete init.headers.Authorization;
    const response = await fetch(url, init);
    return parseJsonResponse(response, opts.fallback, opts.redirectOn401);
  }

  /* multipart/form-data 上传：浏览器自动生成 boundary，不手动设置 Content-Type */
  async function requestMultipart(url, formData, fallback) {
    const response = await fetch(url, {
      method: "POST",
      headers: authHeaders(),
      body: formData,
    });
    return parseJsonResponse(response, fallback, true);
  }

  /* 二进制下载（会话结果 ZIP） */
  async function requestBlob(url, fallback) {
    const response = await fetch(url, { headers: authHeaders() });
    if (response.status === 401) expireLogin();
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      throw new Error(detail.detail || `${fallback || "下载失败"}（HTTP ${response.status}）`);
    }
    return response.blob();
  }

  /* SSE 流式请求：按空行拆分事件，逐条回调 onEvent */
  async function streamSSE(url, body, onEvent) {
    const response = await fetch(url, {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(body),
    });
    if (response.status === 401) expireLogin();
    if (!response.ok) {
      const errBody = await response.json().catch(() => ({}));
      throw new Error(errBody.detail || `请求失败（${response.status}）`);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // SSE 以两个换行分隔事件，最后一段可能不完整，留到下一轮
      const chunks = buffer.split("\n\n");
      buffer = chunks.pop();
      for (const chunk of chunks) {
        const dataLine = chunk.split("\n").find((line) => line.startsWith("data:"));
        if (!dataLine) continue;
        const jsonText = dataLine.slice(5).trim();
        if (jsonText) onEvent(JSON.parse(jsonText));
      }
    }
  }

  const enc = encodeURIComponent;

  /* ---------------- 认证模块 ---------------- */
  const auth = {
    register(payload) {
      return requestJson("POST", "/api/auth/register", payload, { redirectOn401: false });
    },
    login(payload) {
      return requestJson("POST", "/api/auth/login", payload, { redirectOn401: false });
    },
    me() {
      return requestJson("GET", "/api/auth/me");
    },
    updateProfile(payload) {
      return requestJson("PATCH", "/api/auth/me", payload);
    },
    changePassword(payload) {
      return requestJson("PUT", "/api/auth/password", payload);
    },
  };

  /* ---------------- 系统状态模块 ---------------- */
  const system = {
    health() {
      return requestJson("GET", "/api/health");
    },
  };

  /* ---------------- 会话管理模块 ---------------- */
  const conversations = {
    list() {
      return requestJson("GET", "/api/conversations");
    },
    create(payload) {
      return requestJson("POST", "/api/conversations", payload);
    },
    get(id) {
      return requestJson("GET", "/api/conversations/" + enc(id));
    },
    rename(id, title) {
      return requestJson("PATCH", "/api/conversations/" + enc(id), { title });
    },
    remove(id) {
      return requestJson("DELETE", "/api/conversations/" + enc(id));
    },
    exportZip(id, scope) {
      const targetScope = scope || "latest";
      return requestBlob(
        `/api/conversations/${enc(id)}/export?format=zip&scope=${enc(targetScope)}`,
        "导出失败"
      );
    },
  };

  /* ---------------- 附件与知识库模块 ---------------- */
  const uploads = {
    upload(files, importToKnowledge) {
      const form = new FormData();
      files.forEach((file) => form.append("files", file, file.name));
      form.append("import_to_knowledge", importToKnowledge ? "true" : "false");
      return requestMultipart("/api/uploads", form, "上传失败");
    },
  };

  /* ---------------- 对话与代码生成/审核模块（SSE） ---------------- */
  const chat = {
    auto(payload, onEvent) {
      return streamSSE("/api/chat/auto", payload, onEvent);
    },
    resume(payload, onEvent) {
      return streamSSE("/api/chat/resume", payload, onEvent);
    },
    generate(payload, onEvent) {
      return streamSSE("/api/chat/generate", payload, onEvent);
    },
    review(payload, onEvent) {
      return streamSSE("/api/chat/review", payload, onEvent);
    },
  };

  return { configure, authHeaders, auth, system, conversations, uploads, chat, streamSSE };
})();