"use strict";

const $ = (id) => document.getElementById(id);
const countries = { "": "جميع الدول", italy: "إيطاليا", hungary: "هنغاريا", romania: "رومانيا", uk: "بريطانيا" };
let country = "";
let history = [];
let waiting = false;
let requestVersion = 0;
let lastStatus = {};
let chatController = null;
const MAX_QUESTION = 3500;
const MAX_HISTORY = 8;
const MAX_IMPORT_BYTES = 3 * 1024 * 1024;
const MAX_IMPORT_CHARS = 3000000;
const MAX_IMPORT_BODY = 6 * 1024 * 1024;
const textBytes = (value) => new TextEncoder().encode(value).length;
function tooManyCharacters(value, limit) {
  let count = 0;
  for (const _ of value) if (++count > limit) return true;
  return false;
}

function node(tag, className, content) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (content !== undefined) el.textContent = content;
  return el;
}

function setMode(mode, initial = false) {
  const badge = $("mode-indicator");
  const value = String(mode || "").toLowerCase();
  const live = ["agent", "live", "connected", "online", "openai", "langchain"].includes(value);
  badge.className = `mode-badge ${live ? "live" : value === "error" ? "offline" : "demo"}`;
  badge.lastElementChild.textContent = live ? (initial ? "الإيجنت مهيأ" : "إجابة عبر الإيجنت") : value === "error" ? "الاتصال غير متاح" : "بحث دون نموذج";
  badge.title = live ? (initial ? "إعداد النموذج متاح؛ نجاح الاتصال يظهر عند إجراء البحث" : "تم توليد الإجابة باستخدام النموذج") : value === "error" ? "تعذر الوصول إلى خدمة المشروع" : "استرجاع الأدلة دون إجابة مولدة من النموذج";
}

function showStats(stats) {
  const box = $("source-stats");
  const total = stats?.total ?? stats?.sources ?? stats?.count;
  const official = stats?.official;
  const community = stats?.community;
  box.replaceChildren(node("span", "status-dot"), node("span", "", typeof total === "number" ? `${total} سجل معرفة` : "قاعدة المعرفة جاهزة"));
  if (typeof official === "number" && typeof community === "number") box.append(node("small", "", `${official} رسمي • ${community} تجربة`));
  box.style.flexDirection = "column";
  box.style.alignItems = "flex-start";
  box.firstElementChild.style.display = "none";
  showSemantic(stats);
}

function showSemantic(stats) {
  const box = $("semantic-status");
  const semantic = stats?.semantic;
  if (!semantic || typeof semantic !== "object") { box.hidden = true; return; }
  box.hidden = false;
  const provider = {off:"معطّل", local:"محلي", openai:"OpenAI", injected:"مخصص"}[semantic.provider] || "غير محدد";
  const status = String(semantic.status || "");
  const label = {
    ready: `بحث دلالي جاهز · ${provider}`, configured: `بحث دلالي مهيأ · ${provider}`,
    unavailable: "البحث الدلالي غير متاح · البحث النصي بديل", disabled: "بحث نصي فقط"
  }[status] || "حالة البحث الدلالي غير محددة";
  box.replaceChildren(node("span", `capability-mark ${status === "ready" ? "ready" : ""}`), node("span", "", label));
  if (status !== "disabled" && Number.isFinite(semantic.indexed) && Number.isFinite(semantic.total)) {
    box.append(node("small", "", `المفهرس دلالياً: ${semantic.indexed} / ${semantic.total}`));
  }
}

function showCapabilities(result) {
  const box = $("service-status");
  box.replaceChildren();
  const capabilities = [];
  if (typeof result.mcp_enabled === "boolean") capabilities.push(`MCP: ${result.mcp_enabled ? "مهيأ" : result.mcp_configured ? "مهيأ، المكتبة غير متاحة" : "معطّل"}`);
  if (typeof result.web_enabled === "boolean") capabilities.push(`بحث الويب: ${result.web_enabled ? "مهيأ" : "معطّل"}`);
  $("open-import").disabled = result.import_enabled !== true;
  if (result.import_enabled === false) capabilities.push("الاستيراد: غير مهيأ للمشرف");
  box.hidden = !capabilities.length;
  for (const capability of capabilities) box.append(node("div", "capability-row", capability));
  $("import-privacy").hidden = !(result.mode === "agent" || result.web_enabled || result.stats?.semantic?.provider === "openai");
}

async function request(url, options = {}) {
  const response = await fetch(url, options);
  let data;
  try { data = await response.json(); } catch { throw new Error("تعذر قراءة استجابة الخادم."); }
  if (!response.ok) throw new Error(typeof data?.error === "string" ? data.error : typeof data?.detail === "string" ? data.detail : "لم يكتمل الطلب. حاول مرة أخرى.");
  return data;
}

async function status({preserveMode = false} = {}) {
  try {
    const result = await request("/api/status");
    lastStatus = result;
    if (!preserveMode) setMode(result.mode, true);
    showStats(result.stats);
    showCapabilities(result);
  } catch {
    if (!preserveMode) setMode("error");
    $("source-stats").textContent = "تعذر الاتصال بقاعدة المعرفة";
    $("semantic-status").hidden = true;
    $("service-status").hidden = true;
    $("open-import").disabled = true;
  }
}

function selectCountry(next) {
  if (waiting) return;
  country = Object.prototype.hasOwnProperty.call(countries, next) ? next : "";
  document.querySelectorAll(".country").forEach((button) => {
    const selected = button.dataset.country === country;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", String(selected));
  });
  $("current-country").textContent = countries[country];
  $("composer-country").textContent = countries[country];
  const destination = country ? ` في ${countries[country]}` : "";
  const prompts = {
    start: `من وين أبدأ إذا بدي قدم على منحة${destination} كطالب سوري؟`,
    documents: `شو الأوراق اللي لازم جهزها للتقديم على المنح${destination} كطالب سوري؟`,
    official: `وين بلاقي المصادر الرسمية للتقديم على المنح${destination} كطالب سوري؟`,
    community: `شو في تجارب للطلاب السوريين اللي قدموا على المنح${destination}؟`
  };
  document.querySelectorAll(".suggestion").forEach((button) => { if (prompts[button.dataset.topic]) button.dataset.question = prompts[button.dataset.topic]; });
  closePanels();
}

function closePanels(restoreFocus = true) {
  const activePanel = $("sidebar").classList.contains("open") ? "sidebar" : $("evidence").classList.contains("open") ? "evidence" : null;
  $("sidebar").classList.remove("open");
  $("evidence").classList.remove("open");
  $("overlay").hidden = true;
  $("toggle-sidebar").setAttribute("aria-expanded", "false");
  $("toggle-evidence").setAttribute("aria-expanded", "false");
  if (restoreFocus && activePanel) $(activePanel === "sidebar" ? "toggle-sidebar" : "toggle-evidence").focus({preventScroll:true});
}

function openPanel(id) {
  const alreadyOpen = $(id).classList.contains("open");
  closePanels(false);
  if (alreadyOpen) return;
  $(id).classList.add("open");
  $("overlay").hidden = false;
  $(id === "sidebar" ? "toggle-sidebar" : "toggle-evidence").setAttribute("aria-expanded", "true");
  $(id === "sidebar" ? "close-sidebar" : "close-evidence").focus({preventScroll:true});
}

function safeLink(value) {
  try {
    const url = new URL(String(value));
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password && url.hostname ? url.href : null;
  } catch { return null; }
}

function showResponseEvidence(opts, citation) {
  renderEvidence(opts.steps, opts.sources);
  if (window.innerWidth <= 1120 && !$("evidence").classList.contains("open")) openPanel("evidence");
  if (citation) {
    const source = Array.from($("sources").querySelectorAll(".source-card")).find((card) => card.dataset.citation === citation);
    if (source) { source.classList.add("highlighted"); source.scrollIntoView({block:"nearest", behavior:"smooth"}); source.focus({preventScroll:true}); }
  }
}

function renderMessageText(container, value, opts = {}) {
  const text = String(value || "");
  const pattern = /(https?:\/\/[^\s<>()]+)|(\*\*[^*\n]+\*\*)|(\[S\d+\])/g;
  let offset = 0;
  for (const match of text.matchAll(pattern)) {
    container.append(document.createTextNode(text.slice(offset, match.index)));
    if (match[1] && safeLink(match[1])) {
      const link = node("a", "message-link", match[1]);
      link.href = safeLink(match[1]); link.target = "_blank"; link.rel = "noopener noreferrer";
      container.append(link);
    } else if (match[2]) container.append(node("strong", "", match[2].slice(2, -2)));
    else if (match[3] && Array.isArray(opts.sources) && opts.sources.some((source) => source?.citation === match[3].slice(1,-1))) {
      const ref = match[3].slice(1,-1);
      const citation = node("button", "citation-link", match[3]);
      citation.type = "button";
      citation.setAttribute("aria-label", `عرض المصدر ${ref}`);
      citation.addEventListener("click", () => showResponseEvidence(opts, ref));
      container.append(citation);
    }
    else container.append(document.createTextNode(match[0]));
    offset = match.index + match[0].length;
  }
  container.append(document.createTextNode(text.slice(offset)));
}

function scrollBottom() {
  const scroller = $("chat-scroll");
  scroller.scrollTop = scroller.scrollHeight;
}

function addMessage(role, text, opts = {}) {
  const row = node("article", `message ${role}${opts.error ? " error" : ""}`);
  const avatar = node("span", "msg-avatar", opts.error ? "!" : "✳");
  avatar.setAttribute("aria-hidden", "true");
  const bubble = node("div", "bubble");
  const label = node("span", "message-label", role === "user" ? "أنت" : "مسار");
  const msg = node("div", "msg-text");
  msg.dir = "auto";
  renderMessageText(msg, text, opts);
  bubble.append(label, msg);
  if (opts.loading) {
    const dots = node("span", "loading-dots");
    dots.setAttribute("aria-hidden", "true");
    for (let i=0;i<3;i++) dots.append(node("i"));
    msg.append(dots);
  }
  if (opts.sources || opts.steps) {
    const acts = node("div", "response-actions");
    const button = node("button", "text-button", `عرض البحث والمصادر (${opts.sources?.length || 0})`);
    button.type = "button";
    button.addEventListener("click", () => showResponseEvidence(opts));
    acts.append(button);
    bubble.append(acts);
  }
  row.append(avatar, bubble);
  $("messages").append(row);
  scrollBottom();
  return row;
}

function renderEvidence(steps, sources) {
  const stepsBox = $("tool-steps"), sourcesBox = $("sources");
  steps = Array.isArray(steps) ? steps : [];
  sources = Array.isArray(sources) ? sources : [];
  stepsBox.replaceChildren();
  stepsBox.className = steps.length ? "steps" : "empty-state";
  if (!steps.length) stepsBox.append(node("p", "", "لا توجد خطوات بحث لعرضها."));
  steps.forEach((step) => {
    const info = typeof step === "string" ? {label: step} : step || {};
    const row = node("div", "step");
    const state = info.status === "error" ? "error" : info.status === "unavailable" ? "unavailable" : "ok";
    const icon = node("span", `step-icon ${state}`, state === "error" ? "!" : state === "unavailable" ? "−" : "✓");
    const details = node("div");
    details.append(node("div", "step-name", info.label || info.name || info.tool || "البحث"));
    const extra = [info.tool && info.label ? info.tool : null, state === "ok" && typeof info.count === "number" ? `${info.count} نتيجة` : null, info.detail, state === "error" ? "لم يكتمل" : state === "unavailable" ? "غير متاح" : null].filter(Boolean).join(" • ");
    if (extra) details.append(node("div", "step-detail", extra));
    row.append(icon, details);
    stepsBox.append(row);
  });
  $("source-count").textContent = String(sources.length);
  sourcesBox.replaceChildren();
  sourcesBox.className = sources.length ? "source-list" : "empty-state";
  if (!sources.length) sourcesBox.append(node("p", "", "لم يتم استرجاع مصادر لهذا السؤال."));
  sources.forEach((source, index) => {
    source = source || {};
    const card = node("article", "source-card");
    card.tabIndex = -1;
    const citation = source.citation || `S${index+1}`;
    card.dataset.citation = citation;
    const kind = String(source.kind || source.type || "").toLowerCase();
    const meta = node("div", "source-meta");
    const typeText = kind === "official" ? "مرجع مصنّف رسمي" : kind === "community" ? "تجربة طالب" : kind === "demo" ? "مصدر تجريبي" : "مصدر آخر";
    meta.append(node("span", `source-type ${["official","community"].includes(kind) ? kind : ""}`, typeText));
    const ref = node("span", "source-ref", `[${citation}]`);
    if (source.id) ref.title = String(source.id);
    meta.append(ref);
    card.append(meta, node("h4", "", source.title || "مصدر بدون عنوان"));
    const excerpt = String(source.text || source.snippet || source.excerpt || "");
    if (excerpt) card.append(node("p", "", excerpt.length > 250 ? `${excerpt.slice(0,250)}…` : excerpt));
    let verification = String(source.verification || (source.verified === true ? "verified" : "unverified"));
    if (verification) {
      const verificationLabels = {
        verified: "تم التحقق", unverified: "لم يتم التحقق", portal: "رابط بوابة — يحتاج مراجعة", unverified_portal: "بوابة مرجعية غير محققة حديثاً",
        portal_reference: "بوابة مرجعية غير محققة حديثاً", user_supplied: "مقدم من المستخدم — لم يتم التحقق", user_supplied_unverified: "مقدم من المستخدم — لم يتم التحقق",
        user_supplied_official_unverified: "مرجع أضافه المستخدم — لم يتم التحقق", community_report: "تجربة شخصية — غير مؤكدة", live_search_excerpt: "مقتطف من بحث مباشر — تحقق من الصفحة الأصلية",
        official_snapshot: "ملخص لمصدر رسمي تمت مراجعته سابقاً — لا يؤكد الشروط الحالية", demo: "بيانات تجريبية"
      };
      const lower = verification.toLowerCase();
      verification = verificationLabels[lower] || (lower.includes("unverified") ? "لم يتم التحقق" : lower.includes("portal") ? "بوابة مرجعية — تحتاج مراجعة" : verification);
      card.append(node("p", "", `التحقق: ${verification}`));
    }
    const isSnapshot = String(source.verification || "").toLowerCase() === "official_snapshot";
    const date = source.date || source.updated_at || source.published_at;
    if (isSnapshot) {
      const checkedAt = source.checked_at || date;
      card.append(node("small", "", checkedAt ? `تاريخ المراجعة: ${checkedAt}` : "تاريخ المراجعة: غير محدد"));
      if (source.published_at) card.append(node("small", "source-detail", `تاريخ النشر: ${source.published_at}`));
    } else {
      card.append(node("small", "", date ? `تاريخ المصدر: ${date}` : "تاريخ النشر: غير محدد"));
    }
    if (source.retrieved_at) card.append(node("small", "source-detail", `تاريخ الاسترجاع: ${source.retrieved_at}`));
    const retrieval = {lexical:"مطابقة نصية", hybrid:"مطابقة نصية ودلالية", semantic:"مطابقة دلالية", web:"بحث على الويب"}[source.retrieval];
    if (retrieval) card.append(node("small", "source-detail", `طريقة الاسترجاع: ${retrieval}`));
    const url = safeLink(source.url || source.source_url);
    if (url) {
      const p = node("p"), link = node("a", "", "زيارة المصدر ↗");
      link.href = url; link.target = "_blank"; link.rel = "noopener noreferrer";
      p.append(link); card.append(p);
    }
    sourcesBox.append(card);
  });
}

function autoSizeQuestion() {
  const input = $("question");
  input.style.height = "auto";
  input.style.height = `${Math.min(130, input.scrollHeight)}px`;
}

function setChatBusy(busy) {
  waiting = busy;
  $("send").disabled = busy;
  document.querySelectorAll(".country").forEach((button) => { button.disabled = busy; });
}

async function ask(question) {
  question = String(question || "").trim();
  if (!question || waiting) return;
  if ([...question].length > MAX_QUESTION) {
    addMessage("assistant", "الحد الأقصى للسؤال هو 3500 حرف.", {error:true});
    return;
  }
  setChatBusy(true);
  const version = ++requestVersion;
  const requestCountry = country;
  const controller = new AbortController();
  chatController = controller;
  const timer = setTimeout(() => controller.abort(), 60000);
  $("question").value = "";
  autoSizeQuestion();
  $("welcome").hidden = true;
  addMessage("user", question);
  const loading = addMessage("assistant", "أبحث في المصادر المتاحة", {loading:true});
  $("tool-steps").replaceChildren(node("p", "", "جاري البحث..."));
  $("tool-steps").className = "empty-state";
  $("sources").replaceChildren(node("p", "", "بانتظار النتائج..."));
  $("sources").className = "empty-state";
  $("source-count").textContent = "0";
  try {
    const result = await request("/api/chat", {method:"POST", headers:{"Content-Type":"application/json"}, signal:controller.signal, body:JSON.stringify({question,country:requestCountry || null,history:history.slice(-MAX_HISTORY)})});
    if (version !== requestVersion) return;
    loading.remove();
    const answer = typeof result.answer === "string" ? result.answer : "لم يتم توليد إجابة.";
    const steps = Array.isArray(result.steps) ? result.steps : [];
    const sources = Array.isArray(result.sources) ? result.sources : [];
    addMessage("assistant", answer, {steps,sources});
    history.push({role:"user",content:question},{role:"assistant",content:answer});
    history = history.slice(-MAX_HISTORY);
    renderEvidence(steps,sources);
    if (result.mode) setMode(result.mode);
    if (lastStatus.stats?.semantic && lastStatus.stats.semantic.status !== "disabled") status({preserveMode:true});
  } catch (error) {
    if (version !== requestVersion) return;
    loading.remove();
    addMessage("assistant", error.name === "AbortError" ? "انتهت مهلة انتظار البحث. جرّب مرة أخرى." : `تعذر إتمام البحث. ${error.message || "تحقق من الاتصال بالخادم ثم حاول مرة أخرى."}`, {error:true});
    renderEvidence([],[]);
    $("question").value = question;
    autoSizeQuestion();
  } finally {
    clearTimeout(timer);
    if (chatController === controller) chatController = null;
    if (version === requestVersion) { setChatBusy(false); $("question").focus(); }
  }
}

function newChat() {
  requestVersion++;
  if (chatController) chatController.abort();
  chatController = null;
  setChatBusy(false);
  history = [];
  $("messages").replaceChildren();
  $("welcome").hidden = false;
  $("question").value = "";
  $("send").disabled = false;
  autoSizeQuestion();
  renderEvidence([], []);
  closePanels();
  $("question").focus();
}

document.querySelectorAll(".country").forEach((button) => button.addEventListener("click", () => selectCountry(button.dataset.country)));
document.querySelectorAll(".suggestion").forEach((button) => button.addEventListener("click", () => ask(button.dataset.question)));
$("chat-form").addEventListener("submit", (event) => { event.preventDefault(); ask($("question").value); });
$("question").addEventListener("input", autoSizeQuestion);
$("question").addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("chat-form").requestSubmit(); } });
$("new-chat").addEventListener("click", newChat);
$("toggle-sidebar").addEventListener("click", () => openPanel("sidebar"));
$("close-sidebar").addEventListener("click", () => closePanels());
$("toggle-evidence").addEventListener("click", () => openPanel("evidence"));
$("close-evidence").addEventListener("click", closePanels);
$("overlay").addEventListener("click", closePanels);
document.addEventListener("keydown", (event) => { if (event.key === "Escape") closePanels(); });
window.addEventListener("resize", () => {
  if ((window.innerWidth > 700 && $("sidebar").classList.contains("open")) || (window.innerWidth > 1120 && $("evidence").classList.contains("open"))) closePanels(false);
});

const dialog = $("import-dialog");
function updateImportKind() {
  const official = $("import-kind").value === "official";
  $("source-url").required = official;
  const optionalLabel = document.querySelector('label[for="source-url"] .optional');
  if (optionalLabel) optionalLabel.hidden = official;
  if (official) $("import-format").value = "text";
}
$("import-kind").addEventListener("change", updateImportKind);
$("open-import").addEventListener("click", () => {
  closePanels();
  $("import-country").value = country;
  $("admin-token").value = "";
  $("import-feedback").textContent = "";
  updateImportKind();
  dialog.showModal();
});
$("close-import").addEventListener("click", () => dialog.close());
dialog.addEventListener("close", () => { $("admin-token").value = ""; });
function setFeedback(message, cls = "") { const box = $("import-feedback"); box.className = `feedback ${cls}`; box.textContent = message; }

$("import-file").addEventListener("change", async (event) => {
  const file = event.target.files?.[0];
  if (!file) return;
  if (file.size > MAX_IMPORT_BYTES) { setFeedback("الحد الأقصى للملف هو 3 ميغابايت.", "error"); event.target.value = ""; return; }
  if (!/\.(txt|json)$/i.test(file.name)) { setFeedback("اختر ملف TXT أو JSON.", "error"); event.target.value = ""; return; }
  try {
    $("import-text").value = await file.text();
    $("import-format").value = file.name.toLowerCase().endsWith(".json") ? "telegram" : $("import-kind").value === "official" ? "text" : "whatsapp";
    if (!$("import-title").value) $("import-title").value = file.name.slice(0,200);
    setFeedback("تم تحميل الملف محلياً. راجع المحتوى ثم أكد الإذن قبل الإرسال.");
  } catch { setFeedback("تعذرت قراءة الملف.", "error"); }
});

$("import-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!$("import-consent").checked) { setFeedback("يجب تأكيد الإذن باستخدام هذه البيانات.", "error"); return; }
  const text = $("import-text").value.trim();
  if (!text) { setFeedback("يجب إدخال محتوى المصدر.", "error"); return; }
  if (textBytes(text) > MAX_IMPORT_BYTES || tooManyCharacters(text, MAX_IMPORT_CHARS)) { setFeedback("الحد الأقصى للنص هو 3 ميغابايت و3 ملايين حرف.", "error"); return; }
  const format = $("import-format").value;
  const kind = $("import-kind").value;
  if (kind === "official" && format !== "text") { setFeedback("تصدير المحادثات يصنف كتجربة طلاب، وليس مصدراً رسمياً.", "error"); return; }
  if (format === "telegram") { try { JSON.parse(text); } catch { setFeedback("ملف Telegram JSON غير صالح.", "error"); return; } }
  const sourceUrl = $("source-url").value.trim();
  if (sourceUrl && !safeLink(sourceUrl)) { setFeedback("أدخل رابط HTTP أو HTTPS صالحاً.", "error"); return; }
  const payload = {text,title:$("import-title").value.trim(),country:$("import-country").value || null,kind,format,consent:true,source_url:sourceUrl || null};
  const body = JSON.stringify(payload);
  if (textBytes(body) > MAX_IMPORT_BODY) { setFeedback("الطلب كبير جداً؛ قسّم المصدر إلى ملفات أصغر.", "error"); return; }
  const adminField = $("admin-token");
  const adminToken = adminField.value;
  if (!/^[A-Za-z0-9_-]{32,256}$/.test(adminToken)) { setFeedback("أدخل رمز الإدارة الصحيح.", "error"); return; }
  adminField.value = "";
  const button = $("import-submit");
  button.disabled = true;
  setFeedback("جاري استيراد المصدر...");
  try {
    const result = await request("/api/import", {method:"POST",headers:{"Content-Type":"application/json","Authorization":`Bearer ${adminToken}`},redirect:"error",body});
    setFeedback(result.count > 0 ? `تمت إضافة ${Number(result.count)} سجل معرفة بنجاح.` : "لا توجد سجلات جديدة قابلة للإضافة (قد تكون مكررة أو فارغة).", "success");
    if (result.stats) { lastStatus.stats = result.stats; showStats(result.stats); showCapabilities(lastStatus); } else status();
    if (result.count > 0) {
      $("import-form").reset();
      $("import-country").value = country;
      updateImportKind();
    }
  } catch (error) { setFeedback(error.message || "تعذر استيراد المصدر.", "error"); }
  finally { button.disabled = false; }
});

status();
