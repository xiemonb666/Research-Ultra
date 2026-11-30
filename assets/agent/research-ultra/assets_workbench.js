"use strict";

const workspace = document.getElementById("workspace");
const dialog = document.getElementById("dialog");
const dialogTitle = document.getElementById("dialog-title");
const dialogContent = document.getElementById("dialog-content");
const announcement = document.getElementById("announcement");
let chineseUI = /^zh(?:-|$)/i.test(navigator.language);
const uiText = (zh, en) => chineseUI ? zh : en;
const openParams = new URLSearchParams(location.hash.slice(1));
let capability = openParams.get("token");
if (location.hash) history.replaceState(null, "", location.pathname);
const state = {
  tab: "rpg", principleView: "effective", view: "records", session: {}, projects: [], categories: { rpg: [], rkg: [] },
  filters: { rpg: {}, rkg: {} }, selected: { rpg: null, rkg: null }, overview: {},
  batch: [], graph: { layout: "network", mode: "neighborhood", depth: 2 },
};
const pane = {};
let screen = 0;
let listRequest = 0;
let overviewRequest = 0;
let detailRequest = 0;
let announcementTimer;

const array = (value) => Array.isArray(value) ? value : [];
const labelText = (value) => String(value ?? "").replaceAll("_", " ");
const laneTitle = (lane) => lane === "rpg" ? "Principles" : "Knowledge";
const recordRef = (entry) => `${entry.id}${entry.version ? `@${entry.version}` : ""}`;
const projectLabel = (id) => state.projects.find((entry) => entry.id === id)?.label || id;
const categoryLabel = (lane, id) => state.categories[lane].find((entry) => entry.id === id)?.label || id;
const rowRecord = (value) => value?.node || value?.edge || value?.principle || value;
const revision = (entry) => Number(entry.head ?? entry.version);
const pendingVersion = (entry) => Number(entry.pending?.version ?? entry.pending) ||
  (entry.state === "proposed" ? Number(entry.version) : undefined);
const dateLabel = (seconds) => Number.isFinite(seconds) ? new Date(seconds * 1000).toLocaleString() : "";
const currentProject = () => state.session.project;

function el(tag, className, ...children) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  for (const child of children.flat()) if (child !== undefined && child !== null && child !== false) element.append(child);
  return element;
}

function press(text, action, className = "button", id) {
  const control = el("button", className, text);
  control.type = "button";
  if (id) control.id = id;
  if (action) control.addEventListener("click", async () => {
    try { await action(); } catch (error) { notify(error.message, true); }
  });
  return control;
}

function sendButton(text, mode) {
  const button = el("button", mode ? "button" : "button primary", text);
  button.type = "submit";
  if (mode) button.dataset.mode = mode;
  return button;
}

function field(name, caption, { value = "", choices, blank, type = "text", required = false, help, ...attrs } = {}) {
  const key = name;
  let input;
  if (choices) {
    input = el("select");
    if (blank !== undefined) input.append(new Option(blank, ""));
    for (const item of choices) {
      const option = typeof item === "object" ? item : { id: item, label: labelText(item) };
      input.append(new Option(option.label ?? labelText(option.id), option.id));
    }
  } else if (type === "textarea") {
    input = el("textarea");
  } else {
    input = el("input");
    input.type = type;
  }
  input.name = key;
  input.required = required;
  for (const [attribute, attrValue] of Object.entries(attrs)) {
    if (typeof attrValue === "boolean") input.toggleAttribute(attribute, attrValue);
    else if (attrValue !== undefined) input.setAttribute(attribute, String(attrValue));
  }
  if (type === "checkbox") {
    input.checked = Boolean(value);
    return el("label", "field check", input, el("span", null, caption, help && el("small", "muted", ` ${help}`)));
  }
  if (attrs.multiple) {
    const values = new Set(array(value));
    for (const option of input.options) option.selected = values.has(option.value);
  } else {
    input.value = value ?? "";
  }
  return el("label", "field", el("span", null, caption), input, help && el("small", "muted", help));
}

const fields = (...children) => el("div", "fields", children);
const actions = (...children) => el("div", "actions", children);
const panelSection = (...children) => el("section", "panel-section", children);
const panel = (...children) => el("section", "panel", children);
const help = (text) => el("p", "help", text);
const empty = (text) => el("p", "empty", text);
const sectionHead = (title, ...children) => el("div", "panel-head", el("h2", null, title), ...children);
const submitActions = (...children) => el("div", "form-actions", children);
const get = (form, name) => form.elements.namedItem(name);
const value = (form, name) => get(form, name)?.value.trim() || "";
const numbers = (form, name) => value(form, name) === "" ? undefined : Number(value(form, name));
const selectedOptions = (form, name) => [...(get(form, name)?.selectedOptions || [])].map((option) => option.value);
const words = (text) => text.split(/[,\n]/).map((part) => part.trim()).filter(Boolean);

function instant(seconds) {
  if (!Number.isFinite(seconds)) return "";
  const date = new Date(seconds * 1000);
  date.setMinutes(date.getMinutes() - date.getTimezoneOffset());
  return date.toISOString().slice(0, 16);
}

function timeInput(form, name) {
  const text = value(form, name);
  return text ? new Date(text).getTime() / 1000 : undefined;
}

function optional(data, key, entry) {
  if (entry !== undefined && entry !== "") data[key] = entry;
}

function categoryOptions(lane) {
  return state.categories[lane].filter((entry) => !entry.redirect);
}

function knowledgeCategories() {
  const choices = new Map(categoryOptions("rkg").map((entry) => [entry.id, entry]));
  for (const { id } of catalog("category_counts")) if (!choices.has(id)) choices.set(id, { id, label: labelText(id) });
  return [...choices.values()];
}

function details(title, ...children) {
  return el("details", null, el("summary", null, title), ...children);
}

function badge(text, tone = "") {
  return el("span", `badge ${tone}`, labelText(text));
}

function statusTone(value) {
  if (["active", "approved", "accepted", "verified", "validated", "confirmed", "current"].includes(value)) return "good";
  if (["deleted", "rejected", "contradicted", "failed", "stale", "revoked"].includes(value)) return "danger";
  if (["pending", "proposed", "unverified", "draft", "paused", "expired", "needs_review"].includes(value)) return "warning";
  return "";
}

function notify(message, error = false) {
  clearTimeout(announcementTimer);
  announcement.textContent = message;
  announcement.classList.toggle("error", error);
  announcement.hidden = false;
  announcementTimer = setTimeout(() => { announcement.hidden = true; }, error ? 8000 : 4000);
}

function errorBox(error) {
  const node = el("p", "callout error", error.message || String(error));
  node.setAttribute("role", "alert");
  return node;
}

function openDialog(title, content) {
  dialogTitle.textContent = title;
  dialogContent.replaceChildren(content);
  if (!dialog.open) dialog.showModal();
}

function closeDialog() { if (dialog.open) dialog.close(); }

function localizeWorkbench() {
  if (!chineseUI) return;
  document.documentElement.lang = "zh-CN";
  for (const [id, title] of Object.entries({
    "skip-workspace": "跳到工作区", "brand-subtitle": "科研工作台", "principles-label": "科研原则",
    "knowledge-label": "知识图谱", "data-tools": "数据工具", "stop-session": "结束会话", "close-dialog": "关闭",
  })) document.getElementById(id).textContent = title;
  document.getElementById("close-dialog").setAttribute("aria-label", "关闭弹窗");
}

async function post(path, request = {}) {
  if (!capability) throw new Error("Open the workbench using the link from the research terminal.");
  let response;
  try {
    response = await fetch(path, {
      method: "POST", credentials: "omit", cache: "no-store", redirect: "error",
      mode: "same-origin", referrer: "", referrerPolicy: "same-origin",
      headers: { "Content-Type": "application/json", "X-Research-Assets-Token": capability },
      body: JSON.stringify(request),
    });
  } catch {
    throw new Error("The local workbench is unavailable. Check the current record before retrying a change.");
  }
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || `Workbench request failed (${response.status}).`);
  return payload.result;
}

function api(domain, operation, data = {}, key) {
  return post("/api", { domain, operation, data, key });
}

function stableRequest(form, handler) {
  let lastBody;
  let key;
  const status = el("div");
  form.append(status);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    status.replaceChildren();
    const submitters = [...form.querySelectorAll('button[type="submit"]')].filter((control) => !control.disabled);
    for (const control of submitters) control.disabled = true;
    try {
      await handler(event.submitter?.dataset.mode, (payload) => {
        const next = JSON.stringify(payload);
        if (next !== lastBody) {
          lastBody = next;
          key = crypto.randomUUID();
        }
        return key;
      });
    } catch (error) {
      status.append(errorBox(error));
    } finally {
      for (const control of submitters) control.disabled = false;
    }
  });
}

function mutationForm(title, domain, operation, form, read, {
  submit = "Save", batch = false, onResult, confirm,
} = {}) {
  if (confirm) form.append(field("_confirm", confirm, { type: "checkbox", required: true }));
  form.append(submitActions(sendButton(submit), batch && sendButton("Queue for batch", "batch"), press("Cancel", closeDialog)));
  stableRequest(form, async (mode, keyFor) => {
    const data = read(form);
    if (mode === "batch") {
      if (state.batch.length >= 32) throw new Error("A batch can hold up to 32 changes.");
      state.batch.push({ domain, operation, data });
      closeDialog();
      notify(`${state.batch.length} ${state.batch.length === 1 ? "change" : "changes"} queued. Open Data tools to review and apply.`);
      return;
    }
    const result = await api(domain, operation, data, keyFor(data));
    closeDialog();
    notify(result.state === "already_applied" ? "This change is already recorded." : "Change recorded.");
    await (onResult ? onResult(result) : afterEdit(domain, rowRecord(result).id || data.id));
  });
  openDialog(title, form);
}

function makeForm(id) {
  const form = el("form", "editor");
  if (id) form.id = id;
  return form;
}

function setTab(tab) {
  state.tab = tab;
  for (const control of document.querySelectorAll("[data-tab]")) {
    if (control.dataset.tab === tab) control.setAttribute("aria-current", "page");
    else control.removeAttribute("aria-current");
  }
  renderScreen();
}

function setPrincipleView(view, ref = null) {
  state.principleView = view;
  state.selected.rpg = ref;
  state.filters.rpg = {};
  renderScreen();
  if (ref && matchMedia("(max-width: 700px)").matches) pane.detail.focus();
}

async function setKnowledgeView(view) {
  if (view === "graph") await ensureKnowledgeCatalog();
  if (state.tab !== "rkg") return;
  state.view = view;
  renderScreen();
}

function renderScreen() {
  const epoch = ++screen;
  const { tab } = state;
  const rpg = tab === "rpg";
  const heading = rpg ? uiText("科研原则", "Research principles") : "Knowledge graph";
  const description = !rpg && "Research records, evidence, and the connections between them.";
  const buttons = rpg
    ? actions(press(uiText("新建提案", "New proposal"), () => principleEditor(), "button primary", "create-principle"))
    : actions(press("New knowledge", () => knowledgeEditor(), "button primary", "create-knowledge"),
      press("Link records", () => edgeEditor()));
  const header = el("header", "page-head",
    el("div", null, el("h1", null, heading), description && el("p", null, description)), buttons);
  pane.summary = panelSection(empty(rpg ? uiText("正在读取生效快照…", "Loading effective snapshot…") : "Loading overview…"));
  pane.summary.classList.add("panel", rpg ? "policy-overview" : "summary-panel");
  const content = [header, pane.summary];
  if (!rpg) {
    const records = press("Records", () => setKnowledgeView("records"), "", "knowledge-records");
    const graph = press("Graph", () => setKnowledgeView("graph"), "", "knowledge-graph");
    records.setAttribute("aria-pressed", String(state.view === "records"));
    graph.setAttribute("aria-pressed", String(state.view === "graph"));
    content.push(el("div", "panel-head", el("div", "segmented", records, graph)));
  }
  if (rpg) {
    content.push(principleInventory());
  } else if (state.view === "graph") {
    content.push(graphScreen());
  } else {
    pane.filters = panelSection(sectionHead("Find knowledge"), filterForm(tab));
    pane.results = panelSection(empty("Loading records…"));
    pane.detail = panel(panelSection(sectionHead("Record details"), empty("Select a record to read its details.")));
    pane.detail.classList.add("inspector");
    content.push(el("div", "inventory", el("div", "column", panel(pane.filters, pane.results)), pane.detail));
  }
  workspace.replaceChildren(...content);
  workspace.setAttribute("aria-busy", "false");
  refreshOverview(tab, epoch);
  if (!rpg && state.view === "graph") refreshGraph();
  else {
    if (!rpg || state.principleView !== "effective") refreshRecords();
    if (state.selected[tab]) refreshDetail(tab, state.selected[tab]);
  }
}

function principleInventory() {
  const views = [
    ["effective", uiText("当前生效", "Effective")],
    ["pending", uiText("待审提案", "Pending proposals")],
    ["all", uiText("全部原则", "All principles")],
  ];
  const navigation = el("nav", "principle-views", views.map(([view, label]) => {
    const id = `principles-${view}`;
    const button = press(label, () => {
      if (view !== state.principleView) {
        setPrincipleView(view);
        document.getElementById(id).focus({ preventScroll: true });
      }
    }, "", id);
    button.setAttribute("aria-current", view === state.principleView ? "true" : "false");
    return button;
  }));
  navigation.setAttribute("aria-label", uiText("原则列表", "Principle lists"));
  pane.filters = panelSection(state.principleView !== "effective" && filterForm("rpg"));
  pane.filters.classList.add("principle-filters");
  pane.filters.hidden = state.principleView === "effective";
  pane.results = panelSection(empty(uiText("正在读取原则…", "Loading principles…")));
  pane.results.classList.add("principle-results");
  pane.detail = el("div", null, principlePlaceholder());
  pane.detail.tabIndex = -1;
  const back = press(uiText("返回原则列表", "Back to principles"), () => {
    ++detailRequest;
    state.selected.rpg = null;
    pane.inventory.classList.remove("has-selection");
    pane.detail.replaceChildren(principlePlaceholder());
    pane.detail.removeAttribute("aria-busy");
    const selected = pane.results.querySelector('[aria-pressed="true"]');
    selected?.setAttribute("aria-pressed", "false");
    (selected || document.getElementById(`principles-${state.principleView}`)).focus();
  }, "button compact");
  const inspector = panel(el("div", "mobile-return", back), pane.detail);
  inspector.classList.add("inspector", "principle-inspector");
  pane.inventory = el("div", "inventory principle-inventory", panel(navigation, pane.filters, pane.results), inspector);
  pane.inventory.classList.toggle("has-selection", Boolean(state.selected.rpg));
  return pane.inventory;
}

function principlePlaceholder() {
  return panelSection(el("div", "principle-placeholder",
    el("h2", null, uiText("原则详情", "Principle details")),
    help(uiText("选择一条原则，查看正文和版本。", "Select a principle to read its text and revisions."))));
}

function metric(value, name) { return el("span", "metric", el("strong", null, String(value)), name); }

async function refreshOverview(tab, epoch = screen) {
  const request = ++overviewRequest;
  try {
    const rpg = tab === "rpg";
    const overview = await api(tab, rpg ? "effective" : "overview", rpg ? scopeContext() : {});
    if (epoch !== screen || request !== overviewRequest) return;
    state.overview[tab] = overview;
    if (!rpg && pane.filters?.isConnected && pane.filters.dataset.ready !== "true") {
      const focus = document.activeElement;
      if (!pane.filters.contains(focus)) {
        pane.filters.replaceChildren(sectionHead("Find knowledge"), filterForm("rkg"));
        pane.filters.dataset.ready = "true";
      }
    }
    if (rpg) {
      renderPrincipleSnapshot(overview);
      if (state.principleView === "effective") {
        const records = array(overview.principles);
        pane.results.replaceChildren(records.length ? recordList("rpg", records) : emptyState(
          uiText("当前范围没有生效原则", "No effective principles in this scope"),
          uiText("原则批准并在此范围生效后，就会显示在这里。", "Principles appear here after approval when they take effect in this scope."),
          press(uiText("查看待审提案", "View pending proposals"), () => document.getElementById("principles-pending").click(), "button compact")));
      }
    } else {
      const suggestions = array(overview.suggestions);
      pane.summary.replaceChildren(sectionHead("Knowledge overview", suggestions.length > 0 &&
        press("Suggested links", () => showSuggestions(suggestions), "button compact")), el("div", "metrics",
        metric(overview.total ?? array(overview.recent).length, "visible records"), metric(array(overview.kinds).length, "record types"),
        metric(array(overview.edge_kinds).length, "relationship types")));
      pane.summary.append(actions(
        press("Success experiences", () => openResultView({kind: "success_experience"}), "button compact"),
        press("Failure experiences", () => openResultView({kind: "failure_experience"}), "button compact"),
        press("Pending review", () => openResultView({validation: "unverified"}), "button compact"),
        press("Cross-project contributions", () => openResultView({cross_project_contributions: true}), "button compact"),
      ), details("Projects and disciplines", el("div", "actions",
        ...array(overview.projects).map(({id, count}) => press(`${projectLabel(id)} (${count})`, () => openResultView({project: id}), "button compact")),
        ...array(overview.domain_counts).map(({id, count}) => press(`${id} (${count})`, () => openResultView({domain: id}), "button compact"))
      )), details("Classification", el("div", "actions", ...array(overview.category_counts).map(({id, count}) =>
        press(`${categoryLabel("rkg", id)} (${count})`, () => openResultView({category: id}), "button compact")))));
    }
  } catch (error) {
    if (epoch !== screen || request !== overviewRequest) return;
    pane.summary.replaceChildren(errorBox(error));
    if (tab === "rpg") pane.summary.append(actions(
      press(uiText("更改范围", "Change scope"), effectiveScopeEditor, "button compact"),
      press(uiText("重试", "Try again"), () => refreshOverview("rpg"), "button compact")));
    if (tab === "rpg" && state.principleView === "effective") {
      pane.results.replaceChildren(empty(uiText("生效原则读取失败。", "Could not load the effective principles.")));
    }
  }
}

function scopeContext() {
  return state.scope || {};
}

function effectiveScopeEditor() {
  const context = scopeContext();
  const form = makeForm();
  form.append(fields(
    field("project", uiText("项目", "Project"), { choices: state.projects, value: context.project, blank: uiText("当前项目", "Current project") }),
    field("session", uiText("会话 ID", "Native session"), { value: context.session || "", placeholder: state.session.nativeSession || uiText("会话 ID", "Session ID") }),
    field("actor", uiText("参与者 ID", "Actor"), { value: context.actor }),
    field("task_kind", uiText("任务类型", "Task kind"), { value: context.task_kind }),
  ), submitActions(sendButton(uiText("应用范围", "Apply scope"))));
  stableRequest(form, async () => {
    state.scope = {};
    for (const name of ["project", "session", "actor", "task_kind"]) optional(state.scope, name, value(form, name));
    closeDialog();
    state.selected.rpg = null;
    renderScreen();
  });
  openDialog(uiText("生效范围", "Effective scope"), form);
}

function renderPrincipleSnapshot(overview) {
  const { context, digest, blocked } = overview;
  const conflicts = array(overview.conflicts);
  const exceptions = array(overview.exceptions);
  const scope = el("p", "policy-scope", projectLabel(context.project),
    context.session && el("code", null, context.session),
    scopeContext().actor && el("code", null, context.actor),
    context.task_kind && el("code", null, context.task_kind));
  const summary = el("div", "policy-summary",
    el("h2", null, uiText("当前生效快照", "Effective snapshot")),
    scope,
    el("div", "metrics",
      metric(array(overview.principles).length, uiText("条生效", "effective")),
      metric(conflicts.length, uiText("个冲突", "conflicts")),
      metric(exceptions.length, uiText("个例外", "exceptions"))),
    actions(press(uiText("更改范围", "Change scope"), effectiveScopeEditor, "button compact"),
      press(uiText("审计记录", "Audit log"), () => showPrincipleChanges(), "button compact"),
      press(uiText("刷新快照", "Refresh snapshot"), () => refreshOverview("rpg"), "button compact")),
    blocked && el("p", "callout warning", uiText("有待解决的硬约束冲突，受治理决策已阻止。", "An unresolved HARD conflict blocks governed decisions.")),
    conflicts.length > 0 && details(uiText("查看冲突", "View conflicts"), structured(conflicts)),
    exceptions.length > 0 && details(uiText("查看例外", "View exceptions"), structured(exceptions)));
  pane.summary.replaceChildren(summary, snapshotFingerprint(digest));
}

function snapshotFingerprint(digest) {
  const full = el("code", "snapshot-value", digest);
  const status = el("p", "snapshot-status");
  status.setAttribute("role", "status");
  const form = el("form", "snapshot-form",
    field("fingerprint", uiText("核对 Agent 的指纹", "Check the Agent’s fingerprint"), {
      type: "search", placeholder: uiText("粘贴 16 位或完整指纹", "Paste 16 characters or the full fingerprint"),
      required: true, autocomplete: "off", spellcheck: "false",
    }), sendButton(uiText("核对", "Check")));
  form.addEventListener("input", () => { status.textContent = ""; });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const candidate = value(form, "fingerprint").toLowerCase();
    const valid = /^(?:[0-9a-f]{16}|[0-9a-f]{64})$/.test(candidate);
    const matches = valid && digest.startsWith(candidate);
    status.toggleAttribute("data-mismatch", !matches);
    if (!valid) {
      status.textContent = uiText("请输入 16 位或 64 位十六进制指纹。", "Enter a 16- or 64-character hexadecimal fingerprint.");
    } else if (matches) {
      status.textContent = uiText("匹配当前范围的生效快照。", "Matches the effective snapshot in this scope.");
    } else {
      status.textContent = uiText("与当前快照不同。请核对 Agent 所在项目、会话和快照时间。",
        "Different from this snapshot. Check the Agent’s project, session, and snapshot time.");
    }
  });
  return el("div", "policy-fingerprint",
    el("div", "fingerprint-head", el("h3", null, uiText("快照指纹", "Snapshot fingerprint")),
      press(uiText("复制", "Copy"), async () => {
        await navigator.clipboard.writeText(digest);
        notify(uiText("已复制完整指纹。", "Full fingerprint copied."));
      }, "button compact")),
    full, form, status);
}

function emptyState(title, description, action) {
  return el("div", "principle-empty", el("h3", null, title), help(description), action);
}

function catalog(kind) { return array(state.overview.rkg?.[kind]); }
const RPG_LEVELS = ["HARD", "DEFAULT", "GUIDANCE"];
const RPG_SCOPES = ["global", "project", "stage", "session"];
const RPG_STATES = ["proposed", "rejected", "scheduled", "active", "paused", "completed", "exited", "archived", "expired", "deleted"];
const KNOWLEDGE_SORTS = [
  { id: "relevance", label: "Relevance" }, { id: "recent", label: "Most recent" }, { id: "importance", label: "Importance" },
];

function filterForm(tab) {
  const rpg = tab === "rpg";
  const saved = state.filters[tab];
  const form = el("form", "filters");
  const query = field("query", rpg ? uiText("搜索原则", "Search principles") : "Search", {
    type: "search", value: saved.query, maxlength: rpg ? 140 : undefined,
    placeholder: rpg ? uiText("标题或摘要", "Title or summary") : "Title, text or method",
  });
  if (rpg) {
    form.classList.add("principle-search");
    form.append(el("div", "search-line", query, sendButton(uiText("搜索", "Search"))));
  } else {
    form.append(query, fields(
      field("kind", "Type", { choices: catalog("kinds"), blank: "All types", value: saved.kind }),
      field("category", "Category", { choices: knowledgeCategories(), blank: "All categories", value: saved.category }),
      field("project", "Project", { choices: state.projects, blank: "All accessible projects", value: saved.project }),
    ));
  }
  const more = rpg ? fields(
    field("level", uiText("等级", "Level"), { choices: RPG_LEVELS, blank: uiText("所有等级", "All levels"), value: saved.level }),
    field("category", uiText("分类", "Category"), { choices: categoryOptions(tab), blank: uiText("所有分类", "All categories"), value: saved.category }),
    state.principleView === "all" && field("state", uiText("状态", "State"), {
      choices: RPG_STATES.map((id) => ({ id, label: principleLabel(id) })), blank: uiText("所有状态", "All states"), value: saved.state,
    }),
    field("scope", uiText("范围", "Scope"), { choices: RPG_SCOPES.map((id) => ({ id, label: principleLabel(id) })),
      blank: uiText("所有范围", "All scopes"), value: saved.scope }),
    field("tag", uiText("标签", "Tag"), { value: saved.tag }),
  ) : fields(
    field("domain", "Domain", { value: saved.domain }), field("tag", "Tag", { value: saved.tag }),
    field("status", "Status", { choices: catalog("statuses"), blank: "All statuses", value: saved.status }),
    field("validation", "Validation", { choices: catalog("validations"), blank: "Any validation", value: saved.validation }),
    field("evidence_kind", "Evidence kind", { choices: ["receipt", "local", "task", "review", "evidence", "external"], blank: "Any evidence", value: saved.evidence_kind }),
    field("cross_project_contributions", "Cross-project contributions", { choices: [{ id: "yes", label: "Has a visible contribution" }],
      blank: "Any", value: saved.cross_project_contributions ? "yes" : "" }),
    field("sort", "Sort", { choices: KNOWLEDGE_SORTS, blank: "Default order", value: saved.sort }),
    field("importance", "Minimum importance", { type: "number", min: 0, max: 100, step: 1, value: saved.importance }),
    field("since", "Updated after", { type: "datetime-local", value: instant(saved.since) }),
    field("until", "Updated before", { type: "datetime-local", value: instant(saved.until) }),
  );
  const advanced = details(rpg ? uiText("筛选条件", "Filters") : "More filters", more);
  advanced.open = rpg && Object.keys(saved).some((name) => name !== "query");
  const reset = press(rpg ? uiText("清除筛选", "Clear filters") : "Reset", () => {
    state.filters[tab] = {};
    pane.filters.replaceChildren(rpg ? "" : sectionHead("Find knowledge"), filterForm(tab));
    if (rpg) pane.filters.querySelector('input[name="query"]').focus();
    refreshRecords();
  }, rpg ? "button compact" : "button");
  reset.hidden = rpg && !Object.keys(saved).length;
  form.append(advanced, actions(!rpg && sendButton("Search"), reset,
    !rpg && press("Save search…", () => saveSearchEditor(readFilters(form))),
    !rpg && press("Saved searches", () => showSavedSearches(readFilters(form)))));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    state.filters[tab] = readFilters(form);
    if (rpg) reset.hidden = !Object.keys(state.filters[tab]).length;
    refreshRecords();
  });
  return form;
}

function readFilters(form) {
  const params = {};
  for (const name of new FormData(form).keys()) {
    const entry = ["since", "until"].includes(name) ? timeInput(form, name) : name === "importance" ? numbers(form, name) : value(form, name);
    if (name === "cross_project_contributions") {
      if (entry === "yes") params[name] = true;
    } else optional(params, name, entry);
  }
  return params;
}

function openResultView(filters) {
  state.filters.rkg = filters;
  closeDialog();
  return setKnowledgeView("records");
}

function saveSearchEditor(filters, existing) {
  const form = makeForm("saved-search-form");
  form.append(field("name", "Search name", { value: existing?.name, required: true, maxLength: 80 }),
    submitActions(sendButton("Save search"), press("Cancel", closeDialog)));
  stableRequest(form, async (_mode, key) => {
    const payload = { action: "save", name: value(form, "name"), filters,
      ...(existing && { id: existing.id, expected: existing.revision }) };
    await api("common", "saved_search", payload, key(payload));
    closeDialog();
    notify("Saved search recorded.");
  });
  openDialog(existing ? "Edit saved search" : "Save current search", form);
}

async function showSavedSearches(current) {
  const { searches } = await api("common", "saved_search", { action: "list" });
  const list = searches.map((entry) => el("article", "list-item",
    el("strong", null, entry.name),
    el("p", "muted", Object.entries(entry.filters).map(([name, setting]) => `${labelText(name)} = ${setting}`).join(" · ") || "All visible records"),
    actions(press("Apply", () => openResultView(entry.filters)),
      press("Rename", () => saveSearchEditor(entry.filters, entry)),
      press("Replace filters", () => saveSearchEditor(current, entry)),
      press("Delete", async () => {
        await api("common", "saved_search", { action: "delete", id: entry.id, expected: entry.revision });
        await showSavedSearches(current);
      }, "button danger"))));
  openDialog("Saved searches", el("div", "stack", ...(list.length ? list : [empty("No searches saved for this project.")])));
}

async function refreshRecords(cursor, previous = []) {
  const request = ++listRequest;
  const epoch = screen;
  const { tab } = state;
  const params = { ...(tab === "rpg" ? scopeContext() : {}), ...state.filters[tab] };
  const pending = tab === "rpg" && state.principleView === "pending";
  if (pending) params.state = "proposed";
  if (cursor !== undefined && cursor !== null) params[tab === "rpg" ? "after" : "cursor"] = cursor;
  pane.results.setAttribute("aria-busy", "true");
  try {
    const result = await api(tab, tab === "rpg" ? "list" : "search", params);
    if (epoch !== screen || request !== listRequest) return;
    const records = previous.concat(array(tab === "rpg" ? result.principles : result.records));
    const more = tab === "rpg" ? result.next : result.next_cursor;
    pane.results.replaceChildren(sectionHead(tab === "rpg" ? uiText("原则列表", "Principles") : "Results",
      el("span", "muted result-count", tab === "rpg" ? uiText(`显示 ${records.length} 条`, `${records.length} shown`) : `${records.length} shown`)),
      records.length ? recordList(tab, records) : tab === "rpg" ? emptyState(
        pending && !Object.keys(state.filters.rpg).length ? uiText("当前范围没有待审提案", "No pending proposals in this scope")
          : uiText("未找到匹配的原则", "No matching principles"),
        pending ? uiText("新提案和待审批的修订会显示在这里。", "New proposals and revisions awaiting approval appear here.")
          : uiText("可以调整筛选条件或切换项目范围。", "Adjust the filters or change the project scope.")) : empty("No records match these filters."));
    if (more !== null && more !== undefined) {
      pane.results.append(press(tab === "rpg" ? uiText("加载更多", "Load more") : "Load more", () => refreshRecords(more, records), "button compact"));
    }
  } catch (error) {
    if (epoch === screen && request === listRequest) pane.results.replaceChildren(errorBox(error));
  } finally {
    if (epoch === screen && request === listRequest) pane.results.setAttribute("aria-busy", "false");
  }
}

function principleLabel(value) {
  if (!chineseUI) return labelText(value);
  return ({ global: "全局", project: "项目", stage: "阶段", session: "会话", proposed: "待审",
    active: "生效", rejected: "已驳回", scheduled: "待生效", paused: "已暂停", completed: "已完成",
    exited: "已退出", archived: "已归档", expired: "已过期", deleted: "已删除" })[value] || labelText(value);
}

function cardBadges(lane, item) {
  return el("span", "badges", (lane === "rpg" ? [item.level, item.scope, item.state] : [item.kind, item.status, item.validation])
    .filter(Boolean).map((itemValue) => badge(lane === "rpg" ? principleLabel(itemValue) : itemValue, statusTone(itemValue))));
}

function recordList(lane, records) {
  return el("ul", "record-list", records.map((item) => {
    const button = press("", () => {
      closeDialog();
      selectRecord(lane, lane === "rpg" ? { id: item.id, version: item.version } : { id: item.id });
      if (lane === "rpg" && matchMedia("(max-width: 700px)").matches) pane.detail.focus();
    }, "record-card");
    button.dataset.recordId = item.id;
    if (lane === "rpg") button.dataset.recordVersion = item.version;
    const selected = state.selected[lane];
    button.setAttribute("aria-pressed", String(selected?.id === item.id && (lane !== "rpg" || item.version === selected.version)));
    button.replaceChildren(el("span", "record-card-title", item.title || item.id), cardBadges(lane, item),
      item.summary && el("span", "record-card-summary", item.summary),
      el("span", "record-card-ref mono", recordRef(item)));
    return el("li", null, button);
  }));
}

function selectRecord(lane, ref) {
  state.selected[lane] = ref;
  if (lane === "rkg") state.view = "records";
  if (state.tab !== lane || !pane.detail?.isConnected) setTab(lane);
  else {
    if (lane === "rpg") pane.inventory.classList.add("has-selection");
    for (const card of pane.results.querySelectorAll("[data-record-id]")) {
      const matches = card.dataset.recordId === ref.id && (lane !== "rpg" || Number(card.dataset.recordVersion) === ref.version);
      card.setAttribute("aria-pressed", String(matches));
    }
    refreshDetail(lane, ref);
  }
}

async function refreshDetail(lane, ref) {
  const request = ++detailRequest;
  const epoch = screen;
  const target = pane.detail;
  target.setAttribute("aria-busy", "true");
  try {
    const params = { id: ref.id, ...(lane === "rpg" ? scopeContext() : {}) };
    if (ref.version) params.version = ref.version;
    if (lane === "rpg" && !params.version) {
      const head = await api(lane, "history", { ...params, limit: 1 });
      if (!head.versions.length) throw new Error("Principle unavailable.");
      params.version = head.versions[0].version;
    }
    const result = rowRecord(await api(lane, "get", params));
    if (request === detailRequest && epoch === screen) renderRecord(lane, result, ref);
  } catch (error) {
    if (request === detailRequest && epoch === screen) target.replaceChildren(panelSection(errorBox(error)));
  } finally {
    if (request === detailRequest && epoch === screen) target.setAttribute("aria-busy", "false");
  }
}

async function afterEdit(lane, id) {
  if (lane !== state.tab) return;
  if (lane === "rkg" && state.view === "graph") {
    await Promise.all([refreshGraph(), refreshOverview(lane)]);
    return;
  }
  if (id) state.selected[lane] = { id };
  await Promise.all([refreshOverview(lane),
    (lane !== "rpg" || state.principleView !== "effective") && refreshRecords(),
    state.selected[lane] && refreshDetail(lane, state.selected[lane])]);
}

function meta(entries) {
  return el("dl", "detail-meta", Object.entries(entries).filter(([, value]) => value !== undefined && value !== null && value !== "")
    .map(([key, item]) => el("div", null, el("dt", null, key), el("dd", null, Array.isArray(item) ? item.join(", ") : String(item)))));
}

function structured(data) {
  return el("pre", "json-view", JSON.stringify(data, null, 2) ?? "");
}

function renderRecord(lane, item, ref) {
  const rpg = lane === "rpg";
  const historical = ref.pinned === true;
  const mutable = !historical && (rpg ? Number.isInteger(item.head) : item.project === currentProject());
  const main = panelSection(
    el("div", "panel-head", cardBadges(lane, item), el("code", null, recordRef(item))),
    el("h2", "inspector-title", item.title || item.id),
    item.summary && el("p", "inspector-subtitle", item.summary),
  );
  const tool = rpg ? panelSection(actions(
    mutable && pendingVersion(item) && press(uiText("审阅提案", "Review proposal"), () => reviewEditor(lane, item), "button primary"),
    historical && press(uiText("当前版本", "Current record"), () => selectRecord(lane, { id: item.id })),
    mutable && press(uiText("修订", "Revise"), () => principleEditor(item)),
    press(uiText("版本历史", "History"), () => showHistory(lane, item)),
  ), details(uiText("更多操作", "More actions"), actions(
    press(uiText("影响范围", "Impact"), () => showImpact(item)),
    press(uiText("导出版本", "Export version"), () => openDataTools("export", { lane, id: item.id, version: item.version })),
    mutable && press(uiText("分类", "Classify"), () => classifyEditor(lane, item)),
    mutable && press(uiText("更改状态", "Change state"), () => stateEditor(lane, item)),
    mutable && item.scope === "stage" && ["scheduled", "active", "paused"].includes(item.state) && press(uiText("阶段操作", "Stage actions"), () => stageEditor(item)),
    mutable && item.allow_exceptions && press(uiText("例外", "Exceptions"), () => exceptionEditor(item)),
  ))) : panelSection(actions(
    historical && press("Current record", () => selectRecord(lane, { id: item.id })),
    mutable && press("Edit", () => knowledgeEditor(item)),
    mutable && press("Classify", () => classifyEditor(lane, item)),
    press("History", () => showHistory(lane, item)),
    press("Focus graph", () => focusGraph(item.id)),
    press("Export version", () => openDataTools("export", { lane, id: item.id, version: item.version })),
  ));
  if (!historical && !rpg) tool.append(actions(
    press("Review", () => reviewEditor(lane, item)), mutable && press("Change status", () => stateEditor(lane, item)),
    press("Contribute", () => contributionEditor(item)), press("Link records", () => edgeEditor(null, item.id)),
  ));
  const category = rpg ? (item.category ? [item.category] : []) : array(item.category);
  const properties = panelSection(meta({
    Project: item.project ? projectLabel(item.project) : array(item.projects).map(projectLabel).join(", "),
    Category: category.map((id) => categoryLabel(lane, id)).join(" › "), Tags: array(item.tags).join(", "),
    Domains: array(item.domains).join(", "), Visibility: item.visibility, Audience: array(item.audience).map(projectLabel).join(", "),
    Review: item.review_state, Importance: item.importance, Updated: dateLabel(item.updated_at ?? item.at),
    Head: item.head, Current: item.current, Pending: pendingVersion(item), Starts: dateLabel(item.starts_at), Expires: dateLabel(item.expires_at),
  }));
  const prose = panelSection(sectionHead(rpg ? uiText("原则正文", "Principle text") : "Knowledge"),
    item.body ? markdown(item.body) : empty(rpg ? uiText("此版本没有正文。", "This version has no body text.") : "This version has no body text."));
  const sections = rpg ? [main, tool, prose, properties] : [main, tool, properties, prose];
  if (rpg) {
    const policy = Object.fromEntries(Object.entries({
      Reason: item.reason, Session: item.session, Priority: item.priority, Stage: item.stage, Cohort: item.cohort, Effect: item.effect,
      Conflicts: item.conflicts, Dependencies: item.dependencies, Supersedes: item.supersedes,
    }).filter(([, data]) => data !== undefined && data !== null && (!Array.isArray(data) || data.length)));
    if (Object.keys(policy).length) sections.push(panelSection(sectionHead("Policy details"), structured(policy)));
    if (item.audit) sections.push(panelSection(sectionHead("Revision audit"), auditEntry(item.audit),
      press("Show full audit log", () => showPrincipleChanges(item.id), "button compact")));
  } else {
    const typed = Object.entries(item.fields || {});
    if (typed.length) {
      const documents = typed.map(([name, body]) => details(labelText(name), markdown(body)));
      sections.push(panelSection(sectionHead("Type fields"), el("div", "stack", documents)));
    }
    if (item.applicability) sections.push(panelSection(sectionHead("Applicability"), typeof item.applicability === "string" ? markdown(item.applicability) : structured(item.applicability)));
    sections.push(panelSection(sectionHead("Evidence"), evidenceList(item.evidence)));
    const contributions = array(item.contributions).map((entry) => {
      const type = el("div", "badges", badge(entry.kind));
      const text = entry.body && markdown(entry.body);
      return el("article", "evidence-pointer", type, text, evidenceList(entry.evidence));
    });
    if (contributions.length) {
      sections.push(panelSection(sectionHead("Contributions"), el("div", "stack", contributions)));
    }
  }
  const reviews = array(item.reviews).map((review) => {
    const decision = review.decision || review.state || "review";
    const labels = el("div", "badges", badge(decision, statusTone(decision)), review.version && badge(`version ${review.version}`));
    const reason = review.reason && el("p", null, review.reason);
    const author = help([review.actor, dateLabel(review.at)].filter(Boolean).join(" · "));
    return el("article", "evidence-pointer", labels, reason, author);
  });
  if (reviews.length) sections.push(panelSection(sectionHead("Reviews"), el("div", "stack", reviews)));
  pane.detail.replaceChildren(...sections);
}

function parseRefs(text, exact = true) {
  return words(text).map((entry) => {
    const match = /^([^@\s]+)@([1-9]\d*)$/.exec(entry);
    if (match) return [match[1], Number(match[2])];
    if (exact || entry.includes("@")) throw new Error(`Use an exact ID@version reference for ${entry}.`);
    return entry;
  });
}

function refText(entries) {
  return array(entries).map((entry) => Array.isArray(entry) ? `${entry[0]}@${entry[1]}`
    : typeof entry === "object" ? recordRef(entry) : entry).join(", ");
}

function evidenceText(entries) {
  return array(entries).map((entry) => typeof entry === "object" && !Array.isArray(entry) && entry.stance && entry.stance !== "supports"
    ? `${recordRef(entry)}:${entry.stance}` : refText([entry])).join(", ");
}

function evidencePins(text) {
  return words(text).map((entry) => {
    const [ref] = parseRefs(entry.replace(/:(supports|contradicts|context)$/, ""));
    const stance = /:(supports|contradicts|context)$/.exec(entry)?.[1];
    return stance ? { id: ref[0], version: ref[1], stance } : ref;
  });
}

function evidenceField(entries) {
  return field("evidence", "Evidence versions", { value: evidenceText(entries), placeholder: "ev-…@1",
    help: "Separate ID@version pins with commas. Add :contradicts or :context when appropriate." });
}

function readEvidence(form, original, data) {
  const text = value(form, "evidence");
  if (!original || text !== evidenceText(original.evidence)) data.evidence = evidencePins(text);
}

function reasonField(required = true, initial = "", maximum = 1200) {
  return field("reason", "Reason", { type: "textarea", value: initial, required, maxlength: maximum });
}

async function principleEditor(item) {
  const editing = Boolean(item);
  if (editing && item.head && item.head !== item.version) {
    item = await api("rpg", "get", { ...scopeContext(), id: item.id, version: item.head });
  }
  const original = item || {};
  const form = makeForm(editing ? "principle-edit-form" : "principle-propose-form");
  const scopeControls = el("div", "stack",
    field("projects", uiText("适用项目", "Target projects"), { choices: state.projects, multiple: true, value: original.projects || [currentProject()] }),
    field("session", uiText("会话 ID", "Native session ID"), { value: original.session || state.session.nativeSession }));
  const stages = el("fieldset", null, el("legend", null, uiText("阶段条件", "Stage conditions")), el("div", "stack",
    ...[["start_condition", "开始条件"], ["completion_condition", "完成条件"], ["exit_condition", "退出条件"]].map(([name, label]) =>
      field(name, uiText(label, labelText(name)), { value: original.stage?.[name], type: "textarea", maxlength: 1200 }))));
  const cohort = original.cohort || {};
  form.append(
    fields(
      field("title", uiText("标题", "Title"), { value: original.title, required: true, maxlength: 140 }),
      field("id", uiText("原则 ID", "Principle ID"), { value: original.id, required: true, readonly: editing, placeholder: "reproducible-runs" }),
    ),
    field("summary", uiText("执行摘要", "Execution summary"), { value: original.summary, required: true, maxlength: 480 }),
    field("body", uiText("原则正文", "Principle text"), { value: original.body, required: true, type: "textarea", rows: 7, maxlength: 16384,
      help: uiText("支持 Markdown、表格和公式。", "Markdown supports tables, code and math.") }),
    fields(
      field("level", uiText("等级", "Level"), { choices: RPG_LEVELS, value: original.level || "DEFAULT", required: true }),
      field("scope", uiText("范围", "Scope"), { choices: RPG_SCOPES.map((id) => ({ id, label: principleLabel(id) })), value: original.scope || "project", required: true }),
      field("category", uiText("分类", "Category"), { choices: categoryOptions("rpg"), value: original.category, blank: uiText("未分类", "Uncategorized") }),
    ),
    scopeControls, stages,
    details(uiText("时间、适用条件与引用", "Timing, applicability and references"), el("div", "stack",
      fields(field("starts_at", "Starts", { type: "datetime-local", value: instant(original.starts_at) }),
        field("expires_at", "Expires", { type: "datetime-local", value: instant(original.expires_at) }),
        field("priority", "Priority", { type: "number", value: original.priority ?? 0, step: 1 })),
      field("tags", "Tags", { value: array(original.tags).join(", "), help: "Separate tags with commas." }),
      fields(
        field("roles", "Roles", { choices: ["main", "research-collaborator", "research-challenger"], value: cohort.roles, multiple: true }),
        field("actors", "Actors", { value: refText(cohort.actors), help: "Comma-separated native actor IDs." }),
        field("task_kinds", "Task kinds", { value: refText(cohort.task_kinds) }),
      ),
      fields(field("effect_key", "Effect key", { value: original.effect?.key }),
        field("effect_value", "Effect value", { value: original.effect ? JSON.stringify(original.effect.value) : "", help: "Text, an integer, true, or false." })),
      field("conflicts", "Conflicts", { value: refText(original.conflicts), placeholder: "principle-id or principle-id@2" }),
      field("dependencies", "Dependencies", { value: refText(original.dependencies), placeholder: "principle-id@2" }),
      field("supersedes", "Supersedes", { value: refText(original.supersedes), placeholder: "principle-id@2" }),
      field("allow_exceptions", "Allow exceptions to this DEFAULT principle", { type: "checkbox", value: original.allow_exceptions }),
    )), field("reason", uiText("提案理由", "Reason"), { type: "textarea", value: original.reason, maxlength: 1200 }),
  );
  function showScopeFields() {
    const scope = value(form, "scope");
    scopeControls.hidden = scope === "global";
    get(form, "projects").required = scope !== "global";
    get(form, "session").parentElement.hidden = scope !== "session";
    get(form, "session").required = scope === "session";
    stages.hidden = scope !== "stage";
    for (const input of stages.querySelectorAll("textarea")) input.required = !stages.hidden;
    get(form, "allow_exceptions").disabled = value(form, "level") !== "DEFAULT";
  }
  get(form, "scope").addEventListener("change", showScopeFields);
  get(form, "level").addEventListener("change", showScopeFields);
  showScopeFields();
  const title = editing ? uiText("修订原则", "Revise principle") : uiText("新建提案", "New proposal");
  mutationForm(title, "rpg", editing ? "revise" : "propose", form, () => {
    const scope = value(form, "scope");
    const projects = scope === "global" ? [] : selectedOptions(form, "projects");
    if (["project", "session"].includes(scope) && projects.length !== 1) {
      throw new Error(uiText("请为此范围选择一个项目。", "Choose exactly one target project for this scope."));
    }
    const effectKey = value(form, "effect_key");
    const effectText = value(form, "effect_value");
    let effectValue = effectText;
    if (effectText) {
      try { effectValue = JSON.parse(effectText); } catch { effectValue = effectText; }
    }
    const changes = {
      title: value(form, "title"), summary: value(form, "summary"), body: get(form, "body").value,
      level: value(form, "level"), scope, projects, reason: value(form, "reason"),
      session: scope === "session" ? value(form, "session") : null,
      stage: scope === "stage" ? Object.fromEntries(["start_condition", "completion_condition", "exit_condition"].map((name) => [name, value(form, name)])) : null,
      starts_at: timeInput(form, "starts_at") ?? null, expires_at: timeInput(form, "expires_at") ?? null,
      category: value(form, "category") || null, priority: numbers(form, "priority") ?? 0, tags: words(value(form, "tags")),
      cohort: { roles: selectedOptions(form, "roles"), actors: words(value(form, "actors")), task_kinds: words(value(form, "task_kinds")) },
      effect: effectKey ? { key: effectKey, value: effectValue } : null,
      conflicts: parseRefs(value(form, "conflicts"), false), dependencies: parseRefs(value(form, "dependencies")), supersedes: parseRefs(value(form, "supersedes")),
      allow_exceptions: !get(form, "allow_exceptions").disabled && get(form, "allow_exceptions").checked,
    };
    const id = value(form, "id");
    return editing ? { id, expected: revision(item), changes } : { id, expected: 0, ...changes };
  }, { submit: editing ? uiText("提交修订", "Submit revision") : uiText("提交提案", "Submit proposal"), batch: true,
    onResult: (result) => setPrincipleView("pending", { id: result.id, version: result.version }) });
}

function knowledgeKind(id) { return catalog("kinds").find((entry) => entry.id === id); }

async function ensureKnowledgeCatalog() {
  if (!state.overview.rkg) state.overview.rkg = await api("rkg", "overview");
}

function audienceFields(item, form) {
  const visibility = field("visibility", "Visibility", { choices: catalog("visibilities"), value: item?.visibility || "private", required: true });
  const audience = field("audience", "Shared with", { choices: state.projects.filter((project) => project.id !== currentProject()), multiple: true, value: item?.audience });
  const toggle = () => { audience.hidden = visibility.querySelector("select").value !== "shared"; };
  visibility.querySelector("select").addEventListener("change", toggle);
  form.append(fields(visibility, audience));
  toggle();
}

function readAudience(form) {
  const visibility = value(form, "visibility");
  return { visibility, audience: visibility === "shared" ? selectedOptions(form, "audience") : [] };
}

async function knowledgeEditor(item) {
  await ensureKnowledgeCatalog();
  const editing = Boolean(item);
  const original = item || {};
  const form = makeForm(editing ? "knowledge-edit-form" : "knowledge-create-form");
  const kindOptions = catalog("kinds");
  const typeFields = el("div", "stack");
  const path = el("div", "stack");
  form.append(fields(
    field("kind", "Type", { choices: kindOptions, value: original.kind || kindOptions[0]?.id, required: true }),
    editing ? field("id", "Knowledge ID", { value: original.id, readonly: true }) : field("id", "Knowledge ID (optional)", { placeholder: "Assigned automatically when blank" }),
  ), field("title", "Title", { value: original.title, required: true, maxlength: 200 }),
  field("summary", "Summary", { value: original.summary, maxlength: 1200 }),
  field("body", "Body", { type: "textarea", value: original.body, rows: 8, maxlength: 32768, help: "Use Markdown, fenced code, tables or $math$. A chart fence accepts label,value pairs." }),
  details("Classification and type fields", el("div", "stack", path,
    fields(field("domains", "Domains", { value: refText(original.domains) }), field("tags", "Tags", { value: refText(original.tags) })),
    field("importance", "Importance", { type: "number", min: 0, max: 100, step: 1, value: original.importance ?? 0 }),
    field("applicability", "Applicability", { type: "textarea", value: original.applicability, maxlength: 2000 }),
    typeFields,
  )));
  audienceFields(original, form);
  form.append(evidenceField(original.evidence));
  if (editing) form.append(reasonField(false));
  function renderType() {
    const kind = knowledgeKind(value(form, "kind"));
    const initial = original.kind === kind?.id ? original.fields || {} : {};
    typeFields.replaceChildren(...array(kind?.fields).map((name) =>
      field(`type_${name}`, labelText(name), { type: "textarea", value: initial[name], maxlength: 8000 })));
    path.replaceChildren(categoryFields("rkg", original.category, array(kind?.categories)));
  }
  get(form, "kind").addEventListener("change", renderType);
  renderType();
  mutationForm(editing ? "Revise knowledge" : "New knowledge", "rkg", editing ? "revise" : "create", form, () => {
    const kind = value(form, "kind");
    const typed = {};
    for (const name of array(knowledgeKind(kind)?.fields)) optional(typed, name, value(form, `type_${name}`));
    const data = {
      kind, title: value(form, "title"), summary: value(form, "summary"), body: get(form, "body").value,
      category: readCategory(form), fields: typed, domains: words(value(form, "domains")), tags: words(value(form, "tags")),
      importance: numbers(form, "importance") ?? 0, applicability: value(form, "applicability"), ...readAudience(form),
    };
    optional(data, "id", value(form, "id"));
    if (editing) Object.assign(data, { expected: revision(item), reason: value(form, "reason") });
    readEvidence(form, item, data);
    return data;
  }, { submit: editing ? "Save revision" : "Create knowledge", batch: true });
}

function categoryFields(lane, initial, kinds = []) {
  const choices = new Map(kinds.map((entry) => [entry, { id: entry, label: labelText(entry) }]));
  for (const entry of categoryOptions(lane)) choices.set(entry.id, entry);
  const path = field("category", "Category path", { value: refText(initial), help: "Separate path components with commas." });
  const add = field("category_pick", "Add a category", { choices: [...choices.values()], blank: "Choose category" });
  add.querySelector("select").addEventListener("change", (event) => {
    const input = path.querySelector("input");
    const parts = words(input.value);
    if (event.target.value && !parts.includes(event.target.value)) parts.push(event.target.value);
    input.value = parts.join(", ");
    event.target.value = "";
  });
  return fields(path, add);
}

function readCategory(form) {
  const path = words(value(form, "category"));
  const choice = value(form, "category_pick");
  if (choice && !path.includes(choice)) path.push(choice);
  return path;
}

function classifyEditor(lane, item) {
  const form = makeForm();
  const rpg = lane === "rpg";
  form.append(help(`Classification for ${recordRef(item)}.`), rpg
    ? field("category", "Category", { choices: categoryOptions(lane), value: item.category, blank: "Uncategorized" })
    : categoryFields(lane, item.category, array(knowledgeKind(item.kind)?.categories)),
    fields(field("tags", "Tags", { value: refText(item.tags) }), !rpg && field("domains", "Domains", { value: refText(item.domains) })),
    reasonField(false));
  mutationForm("Classify record", lane, "revise", form, () => {
    const reason = value(form, "reason");
    const id = item.id;
    const expected = revision(item);
    const tags = words(value(form, "tags"));
    return rpg ? { id, expected, changes: { tags, category: value(form, "category") || null, reason } }
      : { id, expected, tags, category: readCategory(form), domains: words(value(form, "domains")), reason };
  }, { submit: "Save classification", batch: true });
}

async function reviewEditor(lane, item, edge = false) {
  const rpg = lane === "rpg";
  const version = rpg ? pendingVersion(item) : item.version;
  const proposal = rpg && item.version !== version ? await api(lane, "get", { ...scopeContext(), id: item.id, version }) : item;
  const form = makeForm();
  const decisions = rpg ? [{ id: "approve", label: uiText("批准", "Approve") }, { id: "reject", label: uiText("驳回", "Reject") }]
    : ["approve", "reject"];
  const pin = `${item.id}@${version}`;
  const head = revision(item);
  const reviewNote = rpg && chineseUI ? `审阅 ${pin}。提交时会核对修订号 ${head}。` : `Review ${pin}. The write checks revision ${head}.`;
  form.append(el("p", "callout", reviewNote),
    rpg && proposal.body && details(uiText("阅读这个版本的原文", "Read the exact proposal"), markdown(proposal.body)),
    field("decision", rpg ? uiText("决定", "Decision") : "Decision", { choices: decisions, blank: rpg ? uiText("选择决定", "Choose a decision") : "Choose a decision", required: true }),
    rpg ? field("reason", uiText("审阅理由", "Reason"), { type: "textarea", required: true, maxlength: 4000 }) : reasonField(),
    field("_confirm", rpg ? uiText("确认记录对所示版本的审阅", "Record this review for the displayed revision") : "Record this review for the displayed revision", { type: "checkbox", required: true }),
    submitActions(sendButton(rpg ? uiText("提交审阅", "Record review") : "Record review"), press(rpg ? uiText("取消", "Cancel") : "Cancel", closeDialog)));
  stableRequest(form, async (_, keyFor) => {
    const decision = value(form, "decision");
    const data = { id: item.id, expected: revision(item), reason: value(form, "reason") };
    if (rpg) data.version = version;
    else Object.assign(data, { decision, ...(edge ? { edge: true } : {}) });
    await api(lane, rpg ? decision : "review", data, keyFor({ decision, data }));
    closeDialog();
    notify(rpg ? uiText("已记录审阅。", "Review recorded.") : "Review recorded.");
    await afterEdit(lane, edge ? undefined : item.id);
  });
  openDialog(rpg ? uiText("审阅原则", "Review principle") : edge ? "Review relationship" : "Review knowledge", form);
}

async function stateEditor(lane, item) {
  const rpg = lane === "rpg";
  let candidates;
  if (rpg) {
    const actual = item.current && item.current !== item.version
      ? await api(lane, "get", { ...scopeContext(), id: item.id, version: item.current }) : item;
    candidates = {
      proposed: ["archived", "deleted"], rejected: ["archived", "deleted"], scheduled: ["archived", "deleted"],
      active: ["paused", "archived", "deleted"], paused: ["active", "archived", "deleted"], archived: ["deleted"],
      completed: ["deleted"], exited: ["deleted"], expired: ["archived", "deleted"],
    }[actual.state] || [];
  } else {
    await ensureKnowledgeCatalog();
    candidates = array(knowledgeKind(item.kind)?.states).filter((status) => status !== item.status && status !== "verified");
    if (item.status === "archived") candidates = ["reactivated", "deleted"];
    if (item.status === "deleted") candidates = ["reactivated"];
  }
  if (!candidates.length) {
    openDialog("Change state", empty("There are no lifecycle transitions for this revision."));
    return;
  }
  const name = rpg ? "state" : "status";
  const form = makeForm();
  form.append(help(`Changing ${item.id} at revision ${revision(item)}.`),
    field(name, "New state", { choices: candidates, blank: "Choose a state", required: true }), reasonField(true, "", rpg ? 4000 : 1200));
  mutationForm("Change state", lane, "state", form, () => ({
    id: item.id, expected: revision(item), [name]: value(form, name), reason: value(form, "reason"),
  }), { submit: "Apply state", batch: true, confirm: "Apply the selected lifecycle change" });
}

function stageEditor(item) {
  const form = makeForm();
  const choices = item.state === "scheduled" ? ["start", "exited"] : ["completed", "exited"];
  form.append(item.stage && meta(item.stage),
    field("transition", "Stage action", { choices, blank: "Choose an action", required: true }), reasonField(),
    field("_confirm", "Apply this stage transition", { type: "checkbox", required: true }), submitActions(sendButton("Apply transition")));
  stableRequest(form, async (_, keyFor) => {
    const transition = value(form, "transition");
    const data = { id: item.id, expected: revision(item), reason: value(form, "reason") };
    if (transition !== "start") data.outcome = transition;
    await api("rpg", transition === "start" ? "start_stage" : "complete_stage", data, keyFor({ transition, data }));
    closeDialog();
    notify("Stage transition recorded.");
    await afterEdit("rpg", item.id);
  });
  openDialog("Stage actions", form);
}

function exceptionEditor(item) {
  const form = makeForm();
  const existing = array(item.exceptions).filter((entry) => !entry.revoked);
  form.append(field("action", "Action", { choices: ["grant", ...(existing.length ? ["revoke"] : [])], value: "grant", required: true }),
    field("exception", "Exception to revoke", { choices: existing.map((entry) => ({ id: entry.exception, label: `#${entry.exception} ${entry.project}` })), blank: "Choose an exception" }),
    fields(field("scope", "Scope", { choices: ["project", "session"], value: "project" }),
      field("project", "Project", { choices: state.projects, value: currentProject() }),
      field("session", "Native session", { value: state.session.nativeSession }),
      field("expires_at", "Expiry", { type: "datetime-local" })), reasonField());
  const toggle = () => {
    const grant = value(form, "action") === "grant";
    get(form, "exception").required = !grant;
    get(form, "exception").parentElement.hidden = grant;
    for (const name of ["scope", "project", "expires_at"]) get(form, name).parentElement.hidden = !grant;
    const session = grant && value(form, "scope") === "session";
    get(form, "session").required = session;
    get(form, "session").parentElement.hidden = !session;
  };
  form.addEventListener("change", toggle);
  toggle();
  mutationForm("Principle exceptions", "rpg", "exception", form, () => {
    const data = { id: item.id, expected: revision(item), action: value(form, "action"), reason: value(form, "reason") };
    if (data.action === "revoke") return { ...data, exception: numbers(form, "exception") };
    data.scope = value(form, "scope");
    optional(data, "project", value(form, "project"));
    if (data.scope === "session") optional(data, "session", value(form, "session"));
    optional(data, "expires_at", timeInput(form, "expires_at"));
    return data;
  }, { submit: "Record exception", confirm: "Apply the selected exception action" });
}

async function contributionEditor(item) {
  await ensureKnowledgeCatalog();
  const form = makeForm();
  form.append(field("kind", "Contribution type", { choices: catalog("contribution_kinds"), blank: "Choose a type", required: true }),
    field("body", "Contribution", { type: "textarea", required: true, rows: 6 }), evidenceField());
  mutationForm("Contribute knowledge", "rkg", "contribute", form, () => ({
    id: item.id, expected: revision(item), kind: value(form, "kind"), body: get(form, "body").value, evidence: evidencePins(value(form, "evidence")),
  }), { submit: "Record contribution", batch: true });
}

async function showHistory(lane, item, edge = false) {
  const rpg = lane === "rpg";
  const body = el("div", "stack", empty("Loading versions…"));
  openDialog(edge ? "Relationship history" : "Version history", body);
  const versions = [];
  async function load(cursor) {
    const data = { ...(rpg ? scopeContext() : {}), id: item.id, ...(edge ? { edge: true } : {}) };
    if (cursor !== undefined) data[rpg ? "before" : "cursor"] = cursor;
    try {
      const result = await api(lane, "history", data);
      versions.push(...array(result.versions));
      const latest = versions[0] || item;
      const head = { ...item, head: item.head ?? latest.version };
      const rows = versions.map((entry) => {
        const ref = { id: item.id, version: entry.version };
        const older = entry.version < revision(head) && !["deleted", ...(rpg ? ["proposed", "rejected"] : [])].includes(entry.state || entry.status);
        return el("div", "version-line", el("div", null, el("code", null, recordRef(ref)), " ", badge(entry.state || entry.status || "version"),
          help(dateLabel(entry.updated_at ?? entry.at))), actions(
          press("Read", () => edge ? openEdge(ref, true) : (closeDialog(), selectRecord(lane, { ...ref, pinned: true })), "button compact"),
          older && press("Restore", () => rollbackEditor(lane, head, entry.version, edge), "button compact"),
        ));
      });
      body.replaceChildren(help(`Visible versions for ${item.id}.`), ...rows);
      if (rpg && versions.length > 1) body.append(press("Compare versions", () => compareEditor(item.id, versions)));
      const next = rpg ? result.next : result.next_cursor;
      if (next !== undefined && next !== null) body.append(press("Load more versions", () => load(next)));
    } catch (error) { body.replaceChildren(errorBox(error)); }
  }
  await load();
}

function compareEditor(id, versions) {
  const form = makeForm();
  const result = el("div", "stack");
  const choices = versions.map((entry) => ({ id: entry.version, label: `Version ${entry.version} (${entry.state})` }));
  form.append(fields(field("from", "From", { choices, value: versions[1].version }), field("to", "To", { choices, value: versions[0].version })),
    submitActions(sendButton("Compare")), result);
  stableRequest(form, async () => {
    const diff = await api("rpg", "diff", { ...scopeContext(), id, from: numbers(form, "from"), to: numbers(form, "to") });
    result.replaceChildren(...Object.entries(diff.changes).map(([name, change]) => el("section", null,
      el("h3", null, labelText(name)), change.patch ? el("pre", "json-view", change.patch.map((line) =>
        el("div", line.startsWith("+") ? "diff-added" : line.startsWith("-") ? "diff-removed" : "", line || " "))) :
        el("div", "fields two", el("div", null, help("Before"), structured(change.from)), el("div", null, help("After"), structured(change.to))))));
    if (!result.childElementCount) result.append(empty("No fields changed between the selected versions."));
  });
  openDialog("Compare principle versions", form);
}

function rollbackEditor(lane, item, version, edge = false) {
  const form = makeForm();
  form.append(el("p", "callout", `Restore the contents of ${item.id}@${version} as a new ${lane === "rpg" ? "proposal" : "revision"}.`),
    reasonField(true, "", lane === "rpg" ? 4000 : edge ? 2000 : 1200));
  mutationForm("Restore an earlier version", lane, edge ? "edge" : "rollback", form, () => ({
    id: item.id, expected: revision(item), version, reason: value(form, "reason"), ...(edge ? { action: "rollback" } : {}),
  }), { submit: "Restore version", batch: true, confirm: "Restore the displayed version" });
}

async function showImpact(item) {
  const result = await api("rpg", "impact", { ...scopeContext(), id: item.id, version: item.version });
  const rows = array(result.sessions);
  const summary = meta({ Version: recordRef(result), Scope: result.scope, State: result.state,
    Projects: array(result.projects).map(projectLabel).join(", "), Starts: dateLabel(result.starts_at), Expires: dateLabel(result.expires_at) });
  const table = el("table", null, el("thead", null, el("tr", null, ["Project", "Session", "Actor", "Role"].map((name) => el("th", null, name)))),
    el("tbody", null, rows.map((row) => el("tr", null,
      [projectLabel(row.project), row.session, row.actor, row.role].map((entry) => el("td", null, entry))))));
  openDialog("Principle impact", el("div", "stack", summary, result.all_enrolled && help("Scope includes all enrolled projects."),
    rows.length ? el("div", "table-scroll", table) : empty("No matching native sessions.")));
}

async function edgeEditor(item, source = "", target = "", kind = "supports") {
  await ensureKnowledgeCatalog();
  const form = makeForm(item ? "relationship-edit-form" : "relationship-create-form");
  const catalogKinds = catalog("edge_kinds").filter((name) => item?.kind === name || !["merged_from", "split_from"].includes(name));
  form.append(fields(
    field("source", "Source ID or ID@version", { value: item ? recordRef({ id: item.source, version: item.source_version }) : source, required: true }),
    field("target", "Target ID or ID@version", { value: item ? recordRef({ id: item.target, version: item.target_version }) : target, required: true }),
  ), fields(
    field("kind", "Relationship type", { choices: catalogKinds, value: item?.kind || kind, required: true }),
    !item && field("id", "Relationship ID (optional)"),
    item && field("status", "State", { choices: catalog("edge_states").filter((name) => name !== "deleted"), value: item.status === "verified" ? "proposed" : item.status }),
  ), reasonField(true, item?.reason, 2000));
  audienceFields(item, form);
  form.append(evidenceField(item?.evidence));
  mutationForm(item ? "Revise relationship" : "Link records", "rkg", "edge", form, () => {
    const data = { action: item ? "revise" : "create", kind: value(form, "kind"), reason: value(form, "reason"), ...readAudience(form) };
    for (const side of ["source", "target"]) {
      const [ref] = parseRefs(value(form, side), false);
      if (!ref) throw new Error(`Enter a ${side} ID.`);
      const [id, version] = Array.isArray(ref) ? ref : [ref];
      if (item && id !== item[side]) throw new Error("Create a new relationship to change its endpoint IDs.");
      if (!item) data[side] = id;
      optional(data, `${side}_version`, version);
    }
    optional(data, "id", item?.id || value(form, "id"));
    if (item) {
      data.expected = revision(item);
      optional(data, "status", value(form, "status"));
    }
    readEvidence(form, item, data);
    return data;
  }, { submit: item ? "Save relationship" : "Create relationship", batch: true, onResult: () => afterEdit("rkg") });
}

function deleteEdge(item) {
  const form = makeForm();
  form.append(help(`Delete relationship ${recordRef(item)}.`), reasonField());
  mutationForm("Delete relationship", "rkg", "edge", form, () => ({
    action: "delete", id: item.id, expected: revision(item), reason: value(form, "reason"),
  }), { submit: "Delete relationship", confirm: "Confirm deletion of this relationship", batch: true, onResult: () => afterEdit("rkg") });
}

async function openEdge(ref, pinned = false) {
  const item = rowRecord(await api("rkg", "edge", { action: "get", ...ref }));
  openDialog("Relationship details", el("div", "stack", edgeDetail(item, pinned)));
}

function edgeDetail(item, pinned = false) {
  const current = !pinned && item.status !== "deleted";
  const mutable = current && item.project === currentProject();
  return el("div", "stack", el("h3", null, labelText(item.kind)), el("code", null, recordRef(item)),
    meta({ Project: projectLabel(item.project), Status: item.status, Validation: item.validation, Visibility: item.visibility }),
    actions(...["source", "target"].map((side) => press(`${labelText(side)} · ${item[side]}@${item[`${side}_version`]}`, () => {
      closeDialog();
      selectRecord("rkg", { id: item[side], version: item[`${side}_version`], pinned: true });
    }, "button compact"))),
    item.reason && markdown(item.reason), evidenceList(item.evidence),
    actions(
      pinned && press("Current relationship", () => openEdge({ id: item.id })),
      mutable && press("Edit", () => edgeEditor(item)), current && press("Review", () => reviewEditor("rkg", item, true)),
      press("History", () => showHistory("rkg", item, true)), mutable && press("Delete", () => deleteEdge(item), "button danger"),
    ));
}

const SVG_NS = "http://www.w3.org/2000/svg";
const NODE_WIDTH = 152;
const NODE_HEIGHT = 53;
const VIEW_WIDTH = 1000;
const VIEW_HEIGHT = 600;
const LINEAGE_KINDS = ["derived_from", "supersedes", "merged_from", "split_from"];
let graphRequest = 0;
let graphSelection = 0;
let graphView;

function svgElement(name, attrs = {}, text = undefined) {
  const node = document.createElementNS(SVG_NS, name);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  if (text !== undefined) node.textContent = text;
  return node;
}

function graphScreen() {
  const settings = state.graph;
  const controls = makeForm("graph-controls");
  controls.className = "graph-tools";
  const edgeFilter = field("edge_kind", "Relationship", { choices: catalog("edge_kinds"), blank: "All relationships", value: settings.edge_kind });
  controls.append(fields(
    field("id", "Focus node ID", { value: settings.id, placeholder: "Whole visible graph" }),
    field("mode", "Traversal", { choices: ["neighborhood", "ancestors", "descendants"], value: settings.mode }),
    field("depth", "Depth", { type: "number", value: settings.depth, min: 0, max: 8, step: 1, required: true }),
    field("layout", "Layout", { choices: ["network", { id: "mindmap", label: "Mind map" }, "timeline"], value: settings.layout }),
    field("at", "As of", { type: "datetime-local", value: instant(settings.at) }), edgeFilter,
  ), details("Node filters", fields(
    field("query", "Search text", { value: settings.query }),
    field("kind", "Type", { choices: catalog("kinds"), blank: "All types", value: settings.kind }),
    field("project", "Project", { choices: state.projects, blank: "All accessible projects", value: settings.project }),
    field("category", "Category", { choices: knowledgeCategories(), blank: "All categories", value: settings.category }),
    field("tag", "Tag", { value: settings.tag }),
    field("status", "Status", { choices: catalog("statuses"), blank: "All statuses", value: settings.status }),
    field("validation", "Validation", { choices: catalog("validations"), blank: "Any validation", value: settings.validation }),
    field("domain", "Domain", { value: settings.domain }),
    field("projects", "Joint projects (comma-separated IDs)", { value: settings.projects?.join(", ") }),
    field("evidence_kind", "Evidence kind", { choices: ["receipt", "local", "task", "review", "evidence", "external"], blank: "Any evidence", value: settings.evidence_kind }),
  )), actions(sendButton("Update graph"), press("Clear focus", () => focusGraph("")), press("Locate a node", graphLocator)));
  const mode = get(controls, "mode");
  const edgeSelect = get(controls, "edge_kind");
  function syncTraversal() {
    const lineage = mode.value !== "neighborhood";
    get(controls, "id").required = lineage;
    for (const option of edgeSelect.options) {
      option.disabled = lineage && Boolean(option.value) && !LINEAGE_KINDS.includes(option.value);
    }
    if (edgeSelect.selectedOptions[0]?.disabled) edgeSelect.value = "";
  }
  mode.addEventListener("change", syncTraversal);
  syncTraversal();
  get(controls, "layout").addEventListener("change", (event) => {
    state.graph.layout = event.target.value;
    if (graphView?.data) drawGraph(graphView.data);
  });
  controls.addEventListener("submit", (event) => {
    event.preventDefault();
    const next = { layout: value(controls, "layout"), mode: value(controls, "mode"), depth: numbers(controls, "depth") };
    for (const key of ["id", "edge_kind", "query", "kind", "project", "category", "tag", "status", "validation", "domain", "evidence_kind"]) {
      optional(next, key, value(controls, key));
    }
    const projects = value(controls, "projects").split(",").map((project) => project.trim()).filter(Boolean);
    if (projects.length) {
      delete next.project;
      next.projects = projects;
    }
    optional(next, "at", timeInput(controls, "at"));
    state.graph = next;
    refreshGraph();
  });
  const canvas = svgElement("svg", { id: "graph-canvas", viewBox: `0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`, tabindex: 0, "aria-label": "Knowledge relationship graph" });
  const message = el("div", "graph-overlay", el("p", null, "Loading relationships…"));
  const footer = el("div", "graph-footer", help("Drag nodes to rearrange them. Drag the background to pan. Scroll to zoom."));
  const selection = panelSection(sectionHead("Graph selection"), empty("Select a node or a relationship to inspect it."));
  graphView = { canvas, message, footer, selection, pages: [], data: null };
  bindGraphInput(graphView);
  graphView.layout = el("div", "graph-layout",
    panel(panelSection(controls), el("div", "graph-surface", canvas, message), panelSection(footer)), panel(selection));
  return graphView.layout;
}

function graphLocator() {
  const form = makeForm("graph-locate-form");
  const matches = el("div", "stack");
  form.append(field("query", "Node title, ID or search text", { type: "search", required: true }), submitActions(sendButton("Find nodes")), matches);
  stableRequest(form, async () => {
    const query = { query: value(form, "query"), limit: 12 };
    if (state.graph.at) query.at = state.graph.at;
    const result = query.at ? await api("rkg", "graph", query) : await api("rkg", "search", query);
    const nodes = array(result.records || result.nodes);
    matches.replaceChildren(...(nodes.length ? nodes.map((node) => press(`${node.title} · ${recordRef(node)}`, () => {
      closeDialog();
      state.graph.query = undefined;
      focusGraph(node.id);
    })) : [empty("No visible node matches the search.")]));
  });
  if (document.fullscreenElement) return document.exitFullscreen().then(() => openDialog("Locate a node", form));
  openDialog("Locate a node", form);
}

function branch(id, depth, mode = state.graph.mode) {
  state.graph.depth = Math.max(0, Math.min(8, depth));
  state.graph.mode = mode;
  if (!LINEAGE_KINDS.includes(state.graph.edge_kind) && mode !== "neighborhood") state.graph.edge_kind = undefined;
  focusGraph(id);
}

function focusGraph(id) {
  state.graph.id = id || undefined;
  if (!id) state.graph.mode = "neighborhood";
  state.view = "graph";
  if (state.tab !== "rkg") setTab("rkg");
  else renderScreen();
}

async function refreshGraph(cursor, pages = []) {
  const view = graphView;
  const request = ++graphRequest;
  if (!view?.canvas.isConnected) return;
  const { layout, ...query } = state.graph;
  if (cursor !== undefined) query.cursor = cursor;
  try {
    view.message.replaceChildren(el("p", null, "Loading relationships…"));
    const data = await api("rkg", "graph", { ...query, limit: 48 });
    if (request !== graphRequest || !view.canvas.isConnected) return;
    const nodes = array(data.nodes);
    const ids = new Set(nodes.map((node) => node.id));
    const edges = array(data.edges).filter((edge) => ids.has(edge.source) && ids.has(edge.target));
    view.pages = pages;
    view.cursor = cursor;
    drawGraph({ ...data, nodes, edges });
  } catch (error) {
    if (request !== graphRequest || !view.canvas.isConnected) return;
    view.data = null;
    graphSelection++;
    view.selection.replaceChildren(sectionHead("Graph selection"), empty("No graph revision is available to inspect."));
    view.canvas.replaceChildren();
    view.message.replaceChildren(errorBox(error));
    view.footer.replaceChildren(help("Change the graph filters and try again."));
  }
}

function networkPositions(nodes, edges) {
  const inbound = new Map(nodes.map((node) => [node.id, 0]));
  const outgoing = new Map(nodes.map((node) => [node.id, []]));
  const ranks = new Map();
  for (const edge of edges) {
    inbound.set(edge.target, inbound.get(edge.target) + 1);
    outgoing.get(edge.source).push(edge.target);
  }
  const queue = nodes.filter((node) => inbound.get(node.id) === 0).map((node) => node.id);
  for (let i = 0; i < queue.length; i++) {
    const source = queue[i];
    const rank = ranks.get(source) || 0;
    ranks.set(source, rank);
    for (const target of outgoing.get(source)) {
      ranks.set(target, Math.max(ranks.get(target) || 0, rank + 1));
      const pending = inbound.get(target) - 1;
      inbound.set(target, pending);
      if (!pending) queue.push(target);
    }
  }
  const columns = new Map();
  const wrap = edges.length ? 12 : Math.max(1, Math.ceil(Math.sqrt(nodes.length)));
  for (const node of nodes) {
    const rank = ranks.get(node.id) ?? node.distance ?? 0;
    if (!columns.has(rank)) columns.set(rank, []);
    columns.get(rank).push(node.id);
  }
  const positions = new Map();
  let x = 0;
  for (const [, ids] of [...columns].sort(([a], [b]) => a - b)) {
    ids.forEach((id, index) => {
      const column = Math.floor(index / wrap);
      const rows = Math.min(wrap, ids.length - column * wrap);
      const y = (index % wrap - (rows - 1) / 2) * 88;
      positions.set(id, { x: x + column * 182, y });
    });
    x += 215 + (Math.ceil(ids.length / wrap) - 1) * 182;
  }
  return { positions, labels: [] };
}

function mindmapPositions(nodes, edges, root) {
  const neighbors = new Map(nodes.map((node) => [node.id, []]));
  for (const edge of edges) {
    neighbors.get(edge.source).push(edge.target);
    neighbors.get(edge.target).push(edge.source);
  }
  const center = nodes.find((node) => node.id === root)?.id || nodes[0]?.id;
  const queue = center ? [center] : [];
  const distance = new Map(center ? [[center, 0]] : []);
  for (let index = 0; index < queue.length; index++) {
    const next = queue[index];
    for (const neighbor of neighbors.get(next)) {
      if (distance.has(neighbor)) continue;
      distance.set(neighbor, distance.get(next) + 1);
      queue.push(neighbor);
    }
  }
  const rings = new Map();
  const unconnected = 1 + Math.max(0, ...distance.values());
  for (const node of nodes) {
    const level = node.distance ?? distance.get(node.id) ?? unconnected;
    if (!rings.has(level)) rings.set(level, []);
    rings.get(level).push(node.id);
  }
  let radius = 0;
  const positions = new Map();
  for (const [ring, members] of [...rings].sort(([a], [b]) => a - b)) {
    radius = ring ? Math.max(radius + 170, members.length * 36) : 0;
    members.forEach((id, index) => {
      const theta = (index / members.length + (members.length === 1 ? -.25 : 0)) * Math.PI * 2;
      positions.set(id, { x: Math.cos(theta) * radius, y: Math.sin(theta) * radius });
    });
  }
  return { positions, labels: [] };
}

function timelinePositions(nodes) {
  const ordered = [...nodes].sort((a, b) => (a.updated_at ?? 0) - (b.updated_at ?? 0) || a.id.localeCompare(b.id));
  const rows = Math.max(1, Math.ceil(Math.sqrt(ordered.length) / 1.5));
  const positions = new Map();
  const labels = [];
  for (const [index, node] of ordered.entries()) {
    const row = index % rows;
    const x = Math.floor(index / rows) * 211;
    positions.set(node.id, { x, y: 52 + row * 93 });
    if (!row && Number.isFinite(node.updated_at)) {
      labels.push(svgElement("text", { x, y: -4, class: "graph-time", "text-anchor": "middle" },
        new Date(node.updated_at * 1000).toLocaleDateString()));
    }
  }
  return { positions, labels };
}

function shorten(text, length) {
  const chars = Array.from(String(text ?? ""));
  return chars.length > length ? chars.slice(0, length - 1).join("") + "…" : chars.join("");
}

function graphTarget(group, kind, id, description, action) {
  group.dataset[kind === "node" ? "nodeId" : "edgeId"] = id;
  group.setAttribute("tabindex", "0");
  group.setAttribute("role", "button");
  group.setAttribute("aria-label", description);
  group.setAttribute("aria-pressed", "false");
  group.append(svgElement("title", {}, description));
  group.addEventListener("click", action);
  group.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    action();
  });
}

function drawGraph(data) {
  const view = graphView;
  const { canvas } = view;
  graphSelection++;
  view.data = data;
  view.drag = null;
  view.nodes = new Map(data.nodes.map((node) => [node.id, node]));
  view.nodeGroups = new Map();
  view.incident = new Map(data.nodes.map((node) => [node.id, []]));
  const root = state.graph.id;
  const { positions, labels } = state.graph.layout === "mindmap" ? mindmapPositions(data.nodes, data.edges, root)
    : state.graph.layout === "timeline" ? timelinePositions(data.nodes) : networkPositions(data.nodes, data.edges);
  view.positions = positions;
  const marker = svgElement("marker", { id: "graph-arrowhead", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto" });
  marker.append(svgElement("path", { class: "graph-arrow", d: "M0 0L10 5L0 10Z" }));
  const defs = svgElement("defs");
  defs.append(marker);
  view.viewport = svgElement("g");
  canvas.replaceChildren(defs, view.viewport);
  view.viewport.append(...labels);

  const parallel = new Map();
  for (const edge of data.edges) {
    const key = JSON.stringify([edge.source, edge.target].sort());
    if (!parallel.has(key)) parallel.set(key, []);
    parallel.get(key).push(edge);
  }
  for (const family of parallel.values()) {
    family.forEach((edge, index) => {
      const group = svgElement("g", { class: "graph-edge", "data-validation": edge.validation || "unverified" });
      const line = svgElement("path", { class: "edge-line", "marker-end": "url(#graph-arrowhead)" });
      const hit = svgElement("path", { class: "edge-hit" });
      const label = svgElement("text", { "text-anchor": "middle" }, shorten(labelText(edge.kind), 23));
      group.append(line, hit, label);
      graphTarget(group, "edge", edge.id, `${edge.source} → ${edge.target} · ${labelText(edge.kind)}`, () => selectGraph("edge", edge, group));
      const direction = edge.source < edge.target ? 1 : -1;
      const offset = (index - (family.length - 1) / 2) * 37 * direction;
      const drawing = { edge, line, hit, label, offset };
      view.incident.get(edge.source).push(drawing);
      view.incident.get(edge.target).push(drawing);
      moveEdge(view, drawing);
      view.viewport.append(group);
    });
  }
  const timeline = state.graph.layout === "timeline";
  for (const node of data.nodes) {
    const group = svgElement("g", { class: `graph-node${node.id === root ? " is-root" : ""}`,
      "data-status": node.status, "data-validation": node.validation || "unverified" });
    group.append(svgElement("rect", { x: -NODE_WIDTH / 2, y: -NODE_HEIGHT / 2, width: NODE_WIDTH, height: NODE_HEIGHT, rx: 8 }),
      svgElement("text", { x: -NODE_WIDTH / 2 + 10, y: -4 }, shorten(node.title || node.id, 22)),
      svgElement("text", { class: "node-meta", x: -NODE_WIDTH / 2 + 10, y: 14 }, shorten(
        timeline ? dateLabel(node.updated_at) || node.kind : `${labelText(node.status)} · v${node.version}`, 23)));
    graphTarget(group, "node", node.id, `${node.title || node.id} · ${recordRef(node)} · ${labelText(node.kind)} · ${labelText(node.status)}`, () => selectGraph("node", node, group));
    view.nodeGroups.set(node.id, group);
    moveNode(view, node.id);
    view.viewport.append(group);
  }
  fitGraph(view);
  view.selection.replaceChildren(sectionHead("Graph selection"), empty("Select a node or a relationship to inspect it."));
  const notices = [];
  if (data.at !== null && data.at !== undefined) notices.push(`As of ${dateLabel(data.at)}`);
  if (data.truncated || data.edges_truncated) notices.push("Graph results are bounded. Narrow the focus or filters to see specific connections.");
  if (!data.nodes.length) notices.push("No visible nodes match this view.");
  view.message.replaceChildren(...notices.map((text) => el("p", null, text)));
  const count = `${data.nodes.length} ${data.nodes.length === 1 ? "node" : "nodes"} · ${data.edges.length} ${data.edges.length === 1 ? "relationship" : "relationships"}`;
  view.footer.replaceChildren(help(count), actions(
    press("Zoom in", () => centerZoom(view, 1.25), "button compact"),
    press("Zoom out", () => centerZoom(view, .8), "button compact"),
    press("Fit", () => fitGraph(view), "button compact"),
    press("Toggle fullscreen", async () => {
      if (document.fullscreenElement === view.layout) await document.exitFullscreen();
      else await view.layout.requestFullscreen();
    }, "button compact"),
    press("Export SVG", () => exportGraph(view, "svg"), "button compact"),
    press("Export JSON", () => exportGraph(view, "json"), "button compact"),
    view.pages.length > 0 && press("Previous page", () => refreshGraph(view.pages.at(-1), view.pages.slice(0, -1)), "button compact"),
    data.next_cursor && press("Next page", () => refreshGraph(data.next_cursor, [...view.pages, view.cursor]), "button compact"),
  ));
}

function nodeBoundary(from, toward, padding = 0) {
  const dx = toward.x - from.x;
  const dy = toward.y - from.y;
  const scale = 1 / Math.max(Math.abs(dx) / (NODE_WIDTH / 2 + padding), Math.abs(dy) / (NODE_HEIGHT / 2 + padding), 1e-6);
  return { x: from.x + dx * scale, y: from.y + dy * scale };
}

function moveEdge(view, drawing) {
  const { edge, line, hit, label, offset } = drawing;
  const source = view.positions.get(edge.source);
  const target = view.positions.get(edge.target);
  const dx = target.x - source.x;
  const dy = target.y - source.y;
  const distance = Math.hypot(dx, dy) || 1;
  const mid = { x: (source.x + target.x) / 2 - dy / distance * offset, y: (source.y + target.y) / 2 + dx / distance * offset };
  const start = nodeBoundary(source, mid);
  const end = nodeBoundary(target, mid, 3);
  const path = `M${start.x},${start.y} Q${mid.x},${mid.y} ${end.x},${end.y}`;
  line.setAttribute("d", path);
  hit.setAttribute("d", path);
  label.setAttribute("x", (start.x + 2 * mid.x + end.x) / 4);
  label.setAttribute("y", (start.y + 2 * mid.y + end.y) / 4 - 5);
}

function moveNode(view, id) {
  const { x, y } = view.positions.get(id);
  view.nodeGroups.get(id).setAttribute("transform", `translate(${x} ${y})`);
}

function graphBounds(view) {
  const points = [...view.positions.values()];
  if (!points.length) return { x: 0, y: 0, width: VIEW_WIDTH, height: VIEW_HEIGHT };
  const x = Math.min(...points.map((point) => point.x)) - NODE_WIDTH / 2 - 65;
  const y = Math.min(...points.map((point) => point.y)) - NODE_HEIGHT / 2 - 65;
  const width = Math.max(...points.map((point) => point.x)) + NODE_WIDTH / 2 + 65 - x;
  const height = Math.max(...points.map((point) => point.y)) + NODE_HEIGHT / 2 + 65 - y;
  return { x, y, width, height };
}

function transformGraph(view) {
  view.viewport.setAttribute("transform", `translate(${view.x} ${view.y}) scale(${view.scale})`);
}

function fitGraph(view) {
  if (!view.data) return;
  const { x, y, width, height } = graphBounds(view);
  view.scale = Math.min(1.36, VIEW_WIDTH / width, VIEW_HEIGHT / height);
  view.x = (VIEW_WIDTH - width * view.scale) / 2 - x * view.scale;
  view.y = (VIEW_HEIGHT - height * view.scale) / 2 - y * view.scale;
  transformGraph(view);
}

function zoomGraph(view, factor, center) {
  if (!view.data) return;
  const previous = view.scale;
  view.scale = Math.min(5, Math.max(.035, previous * factor));
  const ratio = view.scale / previous;
  view.x = center.x - (center.x - view.x) * ratio;
  view.y = center.y - (center.y - view.y) * ratio;
  transformGraph(view);
}

function centerZoom(view, factor) { zoomGraph(view, factor, { x: VIEW_WIDTH / 2, y: VIEW_HEIGHT / 2 }); }

function cursorPoint(canvas, event) {
  const point = canvas.createSVGPoint();
  point.x = event.clientX;
  point.y = event.clientY;
  return point.matrixTransform(canvas.getScreenCTM().inverse());
}

function bindGraphInput(view) {
  const { canvas } = view;
  canvas.addEventListener("keydown", (event) => {
    if (event.target !== canvas || !view.data) return;
    const movement = { ArrowLeft: [45,0], ArrowRight: [-45,0], ArrowUp: [0,45], ArrowDown: [0,-45] }[event.key];
    if (!movement) return;
    event.preventDefault();
    view.x += movement[0];
    view.y += movement[1];
    transformGraph(view);
  });
  canvas.addEventListener("wheel", (event) => {
    if (!view.data) return;
    event.preventDefault();
    zoomGraph(view, Math.exp(-event.deltaY * (event.deltaMode === 1 ? .018 : .0016)), cursorPoint(canvas, event));
  }, { passive: false });
  canvas.addEventListener("pointerdown", (event) => {
    if (!view.data || event.button !== 0 || view.drag || event.target.closest("[data-edge-id]")) return;
    const group = event.target.closest("[data-node-id]");
    view.drag = { pointer: event.pointerId, last: cursorPoint(canvas, event), id: group?.dataset.nodeId, moved: false };
    if (group) group.focus();
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", (event) => {
    const drag = view.drag;
    if (!drag || event.pointerId !== drag.pointer) return;
    const point = cursorPoint(canvas, event);
    const dx = point.x - drag.last.x;
    const dy = point.y - drag.last.y;
    if (!drag.moved && Math.hypot(dx, dy) < 3) return;
    drag.last = point;
    drag.moved = true;
    canvas.classList.add("is-dragging");
    if (drag.id) {
      const point = view.positions.get(drag.id);
      point.x += dx / view.scale;
      point.y += dy / view.scale;
      moveNode(view, drag.id);
      for (const edge of view.incident.get(drag.id)) moveEdge(view, edge);
    } else {
      view.x += dx;
      view.y += dy;
      transformGraph(view);
    }
  });
  function endDrag(event) {
    const drag = view.drag;
    if (!drag || event.pointerId !== drag.pointer) return;
    view.drag = null;
    canvas.classList.remove("is-dragging");
    if (!drag.moved && drag.id && event.type === "pointerup") {
      selectGraph("node", view.nodes.get(drag.id), view.nodeGroups.get(drag.id));
    }
  }
  canvas.addEventListener("pointerup", endDrag);
  canvas.addEventListener("pointercancel", endDrag);
  canvas.addEventListener("lostpointercapture", endDrag);
}

async function selectGraph(kind, ref, target) {
  const view = graphView;
  const selection = ++graphSelection;
  const previous = view.viewport.querySelector(".selected");
  previous?.classList.remove("selected");
  previous?.setAttribute("aria-pressed", "false");
  target.classList.add("selected");
  target.setAttribute("aria-pressed", "true");
  view.selection.replaceChildren(sectionHead(kind === "edge" ? "Relationship" : "Knowledge node"), empty("Reading the exact revision…"));
  try {
    const data = { id: ref.id, version: ref.version };
    const item = rowRecord(await (kind === "edge" ? api("rkg", "edge", { action: "get", ...data }) : api("rkg", "get", data)));
    if (selection !== graphSelection || !view.canvas.isConnected) return;
    if (kind === "edge") view.selection.replaceChildren(sectionHead("Relationship"), edgeDetail(item, Boolean(state.graph.at)));
    else view.selection.replaceChildren(sectionHead("Knowledge node"), el("div", "stack",
      el("h3", null, item.title || item.id), el("code", null, recordRef(item)), cardBadges("rkg", item),
      item.summary && markdown(item.summary), meta({ Project: projectLabel(item.project), Updated: dateLabel(item.updated_at) }),
      evidenceList(item.evidence), actions(press("Read revision", () => selectRecord("rkg", { ...data, pinned: true })),
        press("Focus here", () => focusGraph(item.id)),
        press("Expand branch", () => branch(item.id, Math.max(1, state.graph.depth + 1))),
        press("Collapse branch", () => branch(item.id, 0)),
        press("Ancestors", () => branch(item.id, Math.max(1, state.graph.depth), "ancestors")),
        press("Descendants", () => branch(item.id, Math.max(1, state.graph.depth), "descendants")),
        press("Current record", () => selectRecord("rkg", { id: item.id })))));
  } catch (error) {
    if (selection === graphSelection && view.canvas.isConnected) view.selection.replaceChildren(errorBox(error));
  }
}

const EXPORTED_GRAPH_STYLE = `
  .graph-node rect{fill:#fff;stroke:#6e9e93;stroke-width:1.5}
  .graph-node.is-root rect{stroke:#08705e;stroke-width:2.3}
  text{font:13px system-ui,sans-serif;fill:#173a35}
  .graph-node text{font-weight:700}
  .graph-node .node-meta,.graph-edge text,.graph-time{font-size:11px;font-weight:400;fill:#466760}
  .graph-edge .edge-line{fill:none;stroke:#5c8179;stroke-width:1.6}
  .graph-edge .edge-hit{display:none}
  .graph-edge text{paint-order:stroke;stroke:#f3f8f6;stroke-width:3px}
  .graph-arrow{fill:#5c8179}`;

function exportGraph(view, format) {
  if (format === "json") {
    download("research-knowledge-graph.json", "application/json", JSON.stringify(view.data, null, 2));
    return;
  }
  const clone = view.canvas.cloneNode(true);
  const bounds = graphBounds(view);
  clone.removeAttribute("id");
  clone.setAttribute("viewBox", `${bounds.x} ${bounds.y} ${bounds.width} ${bounds.height}`);
  clone.setAttribute("width", bounds.width);
  clone.setAttribute("height", bounds.height);
  clone.querySelector(":scope > g")?.removeAttribute("transform");
  for (const item of clone.querySelectorAll("[tabindex]")) item.removeAttribute("tabindex");
  clone.prepend(svgElement("style", {}, EXPORTED_GRAPH_STYLE));
  download("research-knowledge-graph.svg", "image/svg+xml", new XMLSerializer().serializeToString(clone));
}

function download(name, mime, content) {
  const href = URL.createObjectURL(new Blob([content], { type: mime }));
  const link = el("a");
  link.href = href;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(href), 2000);
}

function openDataTools(view = "batch", reference) {
  const tabs = [
    ["batch", `Batch${state.batch.length ? ` (${state.batch.length})` : ""}`], ["categories", "Categories"],
    ["import", "Import"], ["export", "Export"], ["revert", "Revert import"], ["evidence", "Evidence"],
  ];
  const navigation = el("div", "segmented", tabs.map(([id, text]) => {
    const button = press(text, () => openDataTools(id), "");
    button.setAttribute("aria-pressed", String(id === view));
    return button;
  }));
  const body = el("div", "stack", navigation);
  openDialog("Data tools", body);
  if (view === "batch") body.append(batchEditor());
  if (view === "categories") body.append(categoryManager(state.tab));
  if (view === "export") body.append(exportEditor(reference));
  if (view === "revert") body.append(revertEditor());
  if (view === "evidence") body.append(evidenceEditor());
  if (view === "import") return ensureKnowledgeCatalog().then(() => body.append(importEditor()));
}

function batchEditor() {
  const content = el("section", "stack", el("h3", null, "Queued changes"),
    help("Queue changes from record forms. The service commits the complete batch together after checking every expected revision."));
  if (!state.batch.length) {
    content.append(empty("There are no queued changes."));
    return content;
  }
  const form = makeForm("asset-batch-form");
  form.append(el("div", "stack", state.batch.map((item, index) => el("article", "evidence-pointer",
    el("div", "panel-head", el("h4", null, `${laneTitle(item.domain)} · ${labelText(item.operation)}`),
      press("Remove", () => { state.batch.splice(index, 1); openDataTools("batch"); }, "button compact")),
    meta({ ID: item.data.id || item.data.title, "Expected revision": item.data.expected }),
    details("Review payload", structured(item.data))))),
    field("confirm", `Apply all ${state.batch.length} queued changes`, { type: "checkbox", required: true }),
    submitActions(sendButton("Apply batch")));
  stableRequest(form, async (_, keyFor) => {
    const data = { operations: state.batch };
    const result = await api("common", "batch", data, keyFor(data));
    state.batch = [];
    openDataTools("batch");
    notify(result.state === "already_applied" ? "This batch is already recorded." : `${result.results.length} changes committed.`);
    await afterEdit(state.tab);
  });
  content.append(form);
  return content;
}

function categoryManager(lane) {
  const stack = el("section", "stack");
  function draw(tab) {
    const domain = field("domain", "Taxonomy", { choices: [{ id: "rpg", label: "Principles" }, { id: "rkg", label: "Knowledge" }], value: tab });
    domain.querySelector("select").addEventListener("change", (event) => draw(event.target.value));
    stack.replaceChildren(el("h3", null, "Categories"), domain,
      press("New category", () => categoryEditor(tab), "button primary"),
      ...(state.categories[tab].length ? state.categories[tab].map((item) => el("div", "version-line",
        el("div", null, el("strong", null, item.label), " ", el("code", null, recordRef(item)),
          help([item.parent && `Parent ${categoryLabel(tab, item.parent)}`, item.redirect && `Redirects to ${categoryLabel(tab, item.redirect)}`].filter(Boolean).join(" · "))),
        press("Edit", () => categoryEditor(tab, item), "button compact"))) : [empty("No categories have been defined.")]));
  }
  draw(lane);
  return stack;
}

function categoryEditor(lane, item) {
  const form = makeForm();
  const choices = categoryOptions(lane).filter((entry) => entry.id !== item?.id);
  form.append(fields(field("id", "Category ID", { required: true, readonly: Boolean(item), value: item?.id }),
    field("label", "Label", { required: true, maxlength: 100, value: item?.label })),
    fields(field("parent", "Parent", { choices, blank: "No parent", value: item?.parent }),
      field("redirect", "Redirect to", { choices, blank: "Keep category active", value: item?.redirect })));
  mutationForm(item ? "Edit category" : "Create category", "common", "category", form, () => ({
    domain: lane, id: value(form, "id"), expected: item?.version ?? 0, label: value(form, "label"),
    parent: value(form, "parent") || null, redirect: value(form, "redirect") || null,
  }), { submit: "Save category", onResult: async () => {
    state.categories[lane] = (await api("common", "categories", { domain: lane })).categories;
    renderScreen();
    openDataTools("categories");
  } });
}

function importSource() {
  const source = el("fieldset", "stack", el("legend", null, "Source selection"));
  const ranges = el("div", "stack");
  const kinds = el("div");
  const category = el("div");
  const domain = field("domain", "Destination", { choices: [{ id: "rpg", label: "Principles" }, { id: "rkg", label: "Knowledge" }], value: state.tab });
  const proof = field("sha256", "Source SHA-256", { required: true, pattern: "[A-Fa-f0-9]{64}", minlength: 64, maxlength: 64 });
  source.append(fields(field("project", "Source project", { choices: state.projects, required: true, value: currentProject() }),
    field("path", "Project-relative file", { required: true, placeholder: "research/notes.md" })), proof,
  fields(domain, kinds, field("sensitivity", "Sensitivity", { choices: ["private", "project", "shared", "public"], value: "private", required: true })),
  fields(field("anchor", "Stable source anchor", { required: true, placeholder: "naming-convention" }), field("title", "Record title", { required: true, maxlength: 200 })),
  fields(category, field("tags", "Tags", { help: "Separate tags with commas." }),
    field("expected", "Expected revision (optional)", { type: "number", min: 0, max: 2147483647, step: 1 })), ranges);
  const addRange = () => {
    if (ranges.children.length >= 8) return;
    const range = fields(field("start", "First line", { type: "number", min: 1, step: 1, required: true }),
      field("end", "Last line", { type: "number", min: 1, step: 1, required: true }));
    if (ranges.children.length) range.append(press("Remove range", () => range.remove(), "button compact"));
    ranges.append(range);
  };
  addRange();
  source.append(actions(press("Add range", addRange, "button compact"), press("Remove source", () => source.remove(), "button compact danger")));
  const select = domain.querySelector("select");
  function updateDomain() {
    const rpg = select.value === "rpg";
    kinds.replaceChildren(field("kind", "Record type", { choices: rpg ? ["principle"] : catalog("kinds"), value: rpg ? "principle" : catalog("kinds")[0]?.id, required: true }));
    category.replaceChildren(rpg ? field("category", "Category", { choices: categoryOptions("rpg"), blank: "Uncategorized" })
      : field("category", "Category path", { help: "Separate path components with commas." }));
  }
  updateDomain();
  select.addEventListener("change", updateDomain);
  function read() {
    const read = (name) => source.querySelector(`[name="${name}"]`).value.trim();
    const span = [...ranges.children].map((row) => ({ start: Number(row.querySelector('[name="start"]').value), end: Number(row.querySelector('[name="end"]').value) }));
    const data = { project: read("project"), path: read("path"), sha256: read("sha256"), domain: read("domain"),
      kind: read("kind"), sensitivity: read("sensitivity"), anchor: read("anchor"), title: read("title"), ranges: span,
      category: words(read("category")), tags: words(read("tags")) };
    if (read("expected")) data.expected = Number(read("expected"));
    return data;
  }
  return { source, read };
}

function importEditor() {
  const form = makeForm("asset-import-form");
  const sourceList = el("div", "stack");
  const sources = new Map();
  const previewOutput = el("div", "stack");
  const preview = sendButton("Preview import", "preview");
  const apply = sendButton("Apply import", "apply");
  apply.classList.add("primary");
  apply.disabled = true;
  const confirmed = field("confirm", "Apply the reviewed sources and exact line ranges", { type: "checkbox" });
  confirmed.hidden = true;
  let plan;
  function addSource() {
    if (sourceList.children.length >= 16) return;
    const entry = importSource();
    sources.set(entry.source, entry.read);
    sourceList.append(entry.source);
  }
  addSource();
  form.append(el("h3", null, "Import exact source excerpts"),
    help("Choose an enrolled project, file hash, and line ranges. The preview shows the exact excerpts that the registry will import."),
    sourceList, press("Add source", addSource), submitActions(preview, apply), confirmed, previewOutput);
  stableRequest(form, async (mode, keyFor) => {
    const selection = [...sourceList.children].map((source) => sources.get(source)());
    if (!selection.length) throw new Error("Add at least one source selection.");
    if (mode !== "apply") {
      plan = null;
      apply.disabled = true;
      confirmed.hidden = true;
      previewOutput.replaceChildren(empty("Reading exact source ranges…"));
      try {
        const result = await api("common", "import_preview", { sources: selection });
        plan = { selection: JSON.stringify(selection), digest: result.digest };
        previewOutput.replaceChildren(el("code", null, result.digest), ...array(result.candidates).map((entry) =>
          el("article", "evidence-pointer stack", el("h4", null, entry.title || entry.id), meta({ ID: entry.id, Action: entry.action, Classification: entry.classification }),
            ...array(entry.excerpts).map((excerpt) => typeof excerpt === "string" ? markdown(excerpt) : structured(excerpt)))));
        get(form, "confirm").checked = false;
        confirmed.hidden = false;
        apply.disabled = false;
      } catch (error) {
        previewOutput.replaceChildren();
        throw error;
      }
    } else {
      if (!plan || JSON.stringify(selection) !== plan.selection) throw new Error("The source selection changed. Preview the new selection first.");
      if (!get(form, "confirm").checked) throw new Error("Confirm the exact selections before applying the import.");
      const data = { digest: plan.digest, sources: selection };
      const result = await api("common", "import_apply", data, keyFor(data));
      plan = null;
      confirmed.hidden = true;
      previewOutput.replaceChildren(el("p", "callout", result.batch ? `Committed import batch ${result.batch}.` : "Import selection already matched the current records."),
        structured(result.results || result));
      if (result.batch) previewOutput.append(press("Export import batch", () => openDataTools("export", { batch: result.batch })));
      await afterEdit(state.tab);
    }
  });
  return form;
}

function exportEditor(reference) {
  const form = makeForm("asset-export-form");
  const from = field("from", "Export selection", { choices: [{ id: "versions", label: "Exact asset versions" }, { id: "batch", label: "Import batch" }], value: reference?.batch ? "batch" : "versions" });
  const refs = el("div", "stack", fields(field("domain", "Asset type", { choices: [{ id: "rpg", label: "Principles" }, { id: "rkg", label: "Knowledge" }], value: reference?.lane || state.tab }),
    field("references", "Versions", { value: reference?.id ? recordRef(reference) : "", placeholder: "record-id@2", help: "Separate ID@version references with commas." })));
  const batch = field("batch", "Import batch ID", { value: reference?.batch });
  const output = el("div", "stack");
  form.append(el("h3", null, "Export assets"), from, refs, batch,
    field("format", "Format", { choices: ["json", "markdown"], value: "json" }), submitActions(sendButton("Download export")), output);
  const toggle = () => {
    refs.hidden = value(form, "from") === "batch";
    batch.hidden = !refs.hidden;
    get(form, "references").required = !refs.hidden;
    get(form, "batch").required = refs.hidden;
  };
  get(form, "from").addEventListener("change", toggle);
  toggle();
  stableRequest(form, async () => {
    const data = { format: value(form, "format") };
    if (value(form, "from") === "batch") data.batch = value(form, "batch");
    else Object.assign(data, { domain: value(form, "domain"), references: parseRefs(value(form, "references")).map(([id, version]) => ({ id, version })) });
    const result = await api("common", "export", data);
    const json = result.format === "json";
    const content = typeof result.content === "string" ? result.content : JSON.stringify(result.content, null, 2);
    download(`research-assets.${json ? "json" : "md"}`, json ? "application/json" : "text/markdown", content);
    output.replaceChildren(el("p", "callout", `Exported ${array(result.references).length} references.`));
  });
  return form;
}

function revertEditor() {
  const form = makeForm("asset-revert-form");
  const output = el("div", "stack");
  let inspected;
  form.append(el("h3", null, "Revert import"), help("Review the service's report before archiving records from this batch."),
    field("batch", "Import batch ID", { required: true }),
    field("confirm", "Archive the records eligible for reversion", { type: "checkbox" }),
    submitActions(sendButton("Inspect batch", "inspect"), sendButton("Apply reversion", "apply")), output);
  stableRequest(form, async (mode, keyFor) => {
    const batch = value(form, "batch");
    const apply = mode === "apply";
    if (apply && (batch !== inspected || !get(form, "confirm").checked)) throw new Error("Inspect this batch and confirm before applying a reversion.");
    const data = { batch, apply };
    const report = await api("common", "import_revert", data, apply ? keyFor(data) : undefined);
    inspected = apply ? null : batch;
    output.replaceChildren(...array(report.results).map((entry) => el("article", "evidence-pointer", meta({
      ID: entry.id, Version: entry.version, Action: entry.action, Reason: entry.reason,
    }))));
    if (!output.childElementCount) output.append(structured(report));
    if (apply) await afterEdit(state.tab);
  });
  return form;
}

function evidenceList(entries) {
  const records = array(entries);
  if (!records.length) return empty("No visible evidence is attached to this revision.");
  return el("div", "stack", records.map((value) => {
    const entry = Array.isArray(value) ? { id: value[0], version: value[1] } : value;
    return el("article", "evidence-pointer stack", el("div", "badges", badge(entry.kind || "evidence"),
      entry.stance && badge(entry.stance), entry.status && badge(entry.status, statusTone(entry.status))),
    el("div", "actions", el("code", null, recordRef(entry)),
      press("Open evidence", () => openEvidence(entry), "button compact")));
  }));
}

function evidenceDetails(entry) {
  if (entry.status === "unavailable") return el("p", "callout warning", "The evidence is unavailable for this project.");
  return el("div", "stack", el("div", "badges", entry.kind && badge(entry.kind), entry.status && badge(entry.status, statusTone(entry.status))),
    meta({ Reference: entry.id ? recordRef(entry) : undefined, Project: projectLabel(entry.project), ...(entry.verification || {}) }),
    entry.source && details("Source locator", structured(entry.source)),
    entry.text && el("section", "stack", el("h3", null, "Verified excerpt"), markdown(entry.text)));
}

async function openEvidence(entry) {
  const detail = await api("rkg", "evidence:open", { id: entry.id, version: entry.version });
  openDialog("Evidence details", evidenceDetails(detail));
}

function evidenceEditor() {
  const form = makeForm("asset-evidence-form");
  const descriptor = el("div", "stack");
  const output = el("div", "stack");
  form.append(el("h3", null, "Verify and register evidence"),
    fields(field("kind", "Source type", { choices: ["local", "receipt", "task", "review", "evidence", "external"], value: "local" }),
      field("project", "Source project", { choices: state.projects, value: currentProject(), required: true })), descriptor,
    details("Audience and existing evidence revision", el("div", "stack", fields(
      field("existing_id", "Existing evidence ID", { placeholder: "Leave blank for new evidence" }),
      field("expected", "Expected revision", { type: "number", min: 0, max: 2147483646, value: 0, step: 1, required: true })),
      field("audience", "Share with projects", { choices: state.projects.filter((entry) => entry.id !== currentProject()), multiple: true }))),
    submitActions(sendButton("Verify source", "verify"), sendButton("Register evidence", "append")), output);
  function sourceFields() {
    const kind = value(form, "kind");
    if (kind === "external") descriptor.replaceChildren(field("url", "URL", { required: true, type: "url" }));
    else if (kind === "receipt" || kind === "local") {
      descriptor.replaceChildren(field("path", "Project-relative path", { required: true }),
        ...(kind === "local" ? [field("sha256", "SHA-256", { required: true, pattern: "[A-Fa-f0-9]{64}" }),
          fields(field("start", "First line (optional)", { type: "number", min: 1, step: 1 }), field("end", "Last line", { type: "number", min: 1, step: 1 })),
          field("share_excerpt", "Allow the selected evidence audience to read this exact excerpt", { type: "checkbox" })] : []));
    } else {
      descriptor.replaceChildren(fields(field("source_id", "Source ID", { required: true }),
        field("source_version", "Source version", { type: "number", required: true, min: 1, step: 1 })),
      ...(kind === "review" ? [fields(field("review", "Review receipt", { type: "number", required: true, min: 1, step: 1 }),
        field("gate", "Gate", { choices: ["acceptance", "evidence"], value: "acceptance" }))] : []));
    }
  }
  get(form, "kind").addEventListener("change", sourceFields);
  sourceFields();
  stableRequest(form, async (mode, keyFor) => {
    const kind = value(form, "kind");
    const source = { kind, project: value(form, "project") };
    if (kind === "external") source.url = value(form, "url");
    else if (kind === "receipt" || kind === "local") {
      source.path = value(form, "path");
      if (kind === "local") {
        source.sha256 = value(form, "sha256");
        const first = numbers(form, "start");
        const last = numbers(form, "end");
        if (first || last) {
          if (!first || !last || first > last) throw new Error("Choose both endpoints of a valid line range.");
          source.lines = [first, last];
        }
      }
    } else {
      source.id = value(form, "source_id");
      source.version = numbers(form, "source_version");
      if (kind === "review") Object.assign(source, { review: numbers(form, "review"), gate: value(form, "gate") });
    }
    const data = { source };
    if (mode === "append") {
      data.expected = numbers(form, "expected");
      data.audience = selectedOptions(form, "audience");
      if (get(form, "share_excerpt")?.checked) data.share_excerpt = true;
      optional(data, "id", value(form, "existing_id"));
    }
    const result = await api("rkg", mode === "append" ? "evidence:append" : "evidence:verify", data, mode === "append" ? keyFor(data) : undefined);
    output.replaceChildren(evidenceDetails(result));
    if (result.id) output.append(press("Open registered evidence", () => openEvidence(result)));
  });
  return form;
}

const MATH_NS = "http://www.w3.org/1998/Math/MathML";
const TEX_SYMBOLS = {
  alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ε", varepsilon: "ϵ", zeta: "ζ", eta: "η",
  theta: "θ", lambda: "λ", mu: "μ", nu: "ν", xi: "ξ", pi: "π", rho: "ρ", sigma: "σ", tau: "τ",
  phi: "φ", varphi: "ϕ", chi: "χ", psi: "ψ", omega: "ω", Gamma: "Γ", Delta: "Δ", Theta: "Θ",
  Lambda: "Λ", Pi: "Π", Sigma: "Σ", Phi: "Φ", Psi: "Ψ", Omega: "Ω", infty: "∞", partial: "∂", nabla: "∇",
  sum: "∑", prod: "∏", int: "∫", times: "×", cdot: "·", pm: "±", mp: "∓", div: "÷", neq: "≠", le: "≤", leq: "≤",
  ge: "≥", geq: "≥", approx: "≈", equiv: "≡", to: "→", rightarrow: "→", leftarrow: "←", implies: "⇒", mapsto: "↦",
  in: "∈", notin: "∉", subset: "⊂", subseteq: "⊆", cup: "∪", cap: "∩", forall: "∀", exists: "∃", ldots: "…", cdots: "⋯",
  langle: "⟨", rangle: "⟩", lvert: "|", rvert: "|", lVert: "‖", rVert: "‖", mid: "|",
};

function mathNode(tag, ...children) {
  const node = document.createElementNS(MATH_NS, tag);
  node.append(...children);
  return node;
}

function math(source, block = false) {
  const tokens = source.match(/\\[A-Za-z]+|\\.|\d+(?:\.\d+)?|[^\s]/gu) || [];
  let index = 0;
  function atom(depth) {
    const token = tokens[index++];
    if (!token) return mathNode("mrow");
    if (depth > 24) return mathNode("mtext", token);
    if (token === "{") {
      const group = sequence(depth + 1, true);
      if (tokens[index] === "}") index++;
      return group;
    }
    if (token.startsWith("\\")) {
      const name = token.slice(1);
      if (["frac", "dfrac", "tfrac"].includes(name)) return mathNode("mfrac", atom(depth + 1), atom(depth + 1));
      if (name === "sqrt") return mathNode("msqrt", atom(depth + 1));
      if (name === "left" || name === "right") return atom(depth + 1);
      if (["hat", "bar", "vec", "tilde"].includes(name)) return mathNode("mover", atom(depth + 1), mathNode("mo", { hat: "^", bar: "¯", vec: "→", tilde: "~" }[name]));
      if (["text", "operatorname", "mathrm", "mathbf", "mathbb", "mathcal"].includes(name)) {
        const inner = atom(depth + 1);
        const variant = { mathrm: "normal", mathbf: "bold", mathbb: "double-struck", mathcal: "script" }[name];
        if (variant) {
          const style = mathNode("mstyle", inner);
          style.setAttribute("mathvariant", variant);
          return style;
        }
        return mathNode(name === "text" ? "mtext" : "mi", inner.textContent);
      }
      if (["log", "ln", "exp", "sin", "cos", "tan", "min", "max", "lim", "argmin", "argmax", "det"].includes(name)) return mathNode("mi", name);
      if (Object.hasOwn(TEX_SYMBOLS, name)) return mathNode(/^[\p{L}]$/u.test(TEX_SYMBOLS[name]) ? "mi" : "mo", TEX_SYMBOLS[name]);
      if (name.length === 1) return mathNode("mo", name);
      return mathNode("mtext", token);
    }
    return mathNode(/^\d/.test(token) ? "mn" : /^\p{L}$/u.test(token) ? "mi" : "mo", token === "-" ? "−" : token);
  }
  function sequence(depth, inGroup) {
    const list = mathNode("mrow");
    while (index < tokens.length && !(inGroup && tokens[index] === "}")) {
      let base = atom(depth);
      let sub;
      let sup;
      while (tokens[index] === "^" || tokens[index] === "_") {
        const mark = tokens[index++];
        if (mark === "^") sup = atom(depth + 1);
        else sub = atom(depth + 1);
      }
      if (sub && sup) base = mathNode("msubsup", base, sub, sup);
      else if (sub) base = mathNode("msub", base, sub);
      else if (sup) base = mathNode("msup", base, sup);
      list.append(base);
    }
    return list;
  }
  if (tokens.length > 1500) return el("code", null, source);
  const root = mathNode("math", sequence(0, false));
  root.setAttribute("aria-label", source);
  if (!block) return root;
  root.setAttribute("display", "block");
  return el("div", "math-block", root);
}

function embeddedPng(alt, src) {
  const match = /^data:image\/png;base64,([A-Za-z0-9+/]+={0,2})$/.exec(src);
  if (!match || match[1].length < 32 || match[1].length > 40000) return null;
  const header = atob(match[1].slice(0, 32));
  if (header.slice(0, 8) !== "\x89PNG\r\n\x1a\n" || header.slice(12, 16) !== "IHDR") return null;
  const size = (at) => ((header.charCodeAt(at) << 24) + (header.charCodeAt(at + 1) << 16) + (header.charCodeAt(at + 2) << 8) + header.charCodeAt(at + 3)) >>> 0;
  const width = size(16);
  const height = size(20);
  if (!width || !height || width > 4096 || height > 4096 || width * height > 8000000) return null;
  const img = el("img", "document-image");
  img.alt = alt;
  img.decoding = "async";
  img.loading = "lazy";
  img.src = src;
  return img;
}

function inline(parent, line) {
  const pattern = /!\[([^\]\n]{0,160})\]\(([^\s)]+)\)|\[([^\]\n]{1,160})\]\(([^\s)]+)\)|`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*|(?<!\\)\$([^$\n]+)\$|\\\((.+?)\\\)/gu;
  let prior = 0;
  for (const match of line.matchAll(pattern)) {
    parent.append(line.slice(prior, match.index));
    if (match[1] !== undefined) {
      parent.append(embeddedPng(match[1], match[2]) || el("span", "markdown-link", `Image: ${match[1] || match[2]}`));
    } else if (match[3] !== undefined) {
      const label = el("span", "markdown-link", match[3]);
      label.title = match[4];
      parent.append(label);
    } else if (match[5] !== undefined) parent.append(el("code", null, match[5]));
    else if (match[6] !== undefined) parent.append(el("strong", null, match[6]));
    else if (match[7] !== undefined) parent.append(el("em", null, match[7]));
    else parent.append(math(match[8] ?? match[9]));
    prior = match.index + match[0].length;
  }
  parent.append(line.slice(prior));
  return parent;
}

function chart(source) {
  const rows = [];
  for (const line of source.split("\n")) {
    if (!line.trim()) continue;
    const comma = line.lastIndexOf(",");
    if (comma < 1 || rows.length >= 40 || !line.slice(comma + 1).trim()) return null;
    const value = Number(line.slice(comma + 1));
    if (!Number.isFinite(value)) return null;
    rows.push({ label: line.slice(0, comma).trim(), value });
  }
  if (!rows.length) return null;
  const max = Math.max(1, ...rows.map((row) => Math.abs(row.value)));
  const min = Math.min(0, ...rows.map((row) => row.value / max));
  const end = Math.max(0, ...rows.map((row) => row.value / max));
  const offset = (value) => 165 + (value / max - min) / (end - min || 1) * 345;
  const zero = offset(0);
  const svg = svgElement("svg", { class: "document-chart", viewBox: `0 0 600 ${rows.length * 28 + 20}`, role: "img", "aria-label": "Bar chart" });
  svg.append(svgElement("desc", {}, rows.map((row) => `${row.label}: ${row.value}`).join("; ")));
  for (const [index, row] of rows.entries()) {
    const x = offset(row.value);
    const y = 10 + index * 28;
    svg.append(svgElement("text", { x: 12, y: y + 14 }, shorten(row.label, 20)),
      svgElement("rect", { x: Math.min(x, zero), y, width: Math.max(1, Math.abs(x - zero)), height: 16, rx: 2 }),
      svgElement("text", { x: 520, y: y + 14 }, shorten(row.value, 12)));
  }
  return svg;
}

function tableCells(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split(/(?<!\\)\|/).map((cell) => cell.trim().replaceAll("\\|", "|"));
}

function markdown(raw) {
  const content = el("div", "markdown");
  const lines = String(raw).replaceAll("\r\n", "\n").replaceAll("\r", "\n").split("\n");
  let paragraph = [];
  function flush() {
    if (paragraph.length) content.append(inline(el("p"), paragraph.join(" ")));
    paragraph = [];
  }
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) { flush(); continue; }
    const fence = /^(`{3,}|~{3,})\s*([\w+-]*)\s*$/.exec(trimmed);
    if (fence) {
      flush();
      const code = [];
      const marker = fence[1];
      const closingFence = new RegExp(`^${marker[0]}{${marker.length},}$`);
      while (++i < lines.length && !closingFence.test(lines[i].trim())) code.push(lines[i]);
      const text = code.join("\n");
      const visual = fence[2] === "chart" ? chart(text) : null;
      content.append(visual || el("pre", null, el("code", null, text)));
      continue;
    }
    if (trimmed.startsWith("$$") || trimmed.startsWith("\\[")) {
      flush();
      const mark = trimmed.startsWith("$$") ? "$$" : "\\]";
      let formula = trimmed.slice(2);
      while (!formula.endsWith(mark) && i + 1 < lines.length) formula += `\n${lines[++i].trim()}`;
      if (formula.endsWith(mark)) content.append(math(formula.slice(0, -mark.length), true));
      else content.append(el("p", null, trimmed.slice(0, 2) + formula));
      continue;
    }
    const heading = /^(#{1,6})\s+(.+)$/.exec(trimmed);
    if (heading) {
      flush();
      content.append(inline(el(`h${Math.min(6, 2 + heading[1].length)}`), heading[2]));
      continue;
    }
    if (trimmed.includes("|") && lines[i + 1]?.includes("|") && tableCells(lines[i + 1]).every((cell) => /^:?-{3,}:?$/.test(cell))) {
      flush();
      const header = tableCells(trimmed);
      const rows = [];
      i++;
      while (i + 1 < lines.length && lines[i + 1].includes("|")) rows.push(tableCells(lines[++i]));
      const table = el("table", null,
        el("thead", null, el("tr", null, header.map((cell) => {
          const node = inline(el("th"), cell);
          node.scope = "col";
          return node;
        }))), el("tbody", null, rows.map((row) => el("tr", null, row.slice(0, header.length).map((cell) => inline(el("td"), cell))))));
      content.append(el("div", "table-scroll", table));
      continue;
    }
    const list = /^(?:([-+*])|(\d+)\.)\s+(.*)$/.exec(trimmed);
    if (list) {
      flush();
      const ordered = Boolean(list[2]);
      const itemPattern = ordered ? /^\d+\.\s+(.*)$/ : /^[-+*]\s+(.*)$/;
      const node = el(ordered ? "ol" : "ul", null, inline(el("li"), list[3]));
      if (ordered) node.start = Number(list[2]);
      while (i + 1 < lines.length) {
        const item = itemPattern.exec(lines[i + 1].trim());
        if (!item) break;
        i++;
        node.append(inline(el("li"), item[1]));
      }
      content.append(node);
      continue;
    }
    if (trimmed.startsWith(">")) {
      flush();
      content.append(el("blockquote", null, inline(el("p"), trimmed.slice(1).trim())));
      continue;
    }
    paragraph.push(trimmed);
  }
  flush();
  return content;
}

function stopEditor() {
  const form = makeForm();
  form.append(el("p", null, "End access through this local workbench. Committed changes will remain in the research registry."),
    field("confirm", "End this browser session", { type: "checkbox", required: true }),
    submitActions(sendButton("End session"), press("Cancel", closeDialog)));
  stableRequest(form, async () => {
    await post("/stop");
    capability = null;
    closeDialog();
    screen++;
    for (const button of document.querySelectorAll(".topbar button")) button.disabled = true;
    workspace.replaceChildren(el("p", "initial-status", "Workbench session ended. You can close this tab."));
  });
  openDialog("End workbench session", form);
}

async function start() {
  workspace.querySelector(".initial-status").textContent = uiText("正在连接本机工作台…", "Connecting to the local workbench…");
  try {
    const [session, meta, principles, knowledge] = await Promise.all([
      post("/session"), api("common", "projects"), api("common", "categories", { domain: "rpg" }), api("common", "categories", { domain: "rkg" }),
    ]);
    if (session.opening.language) chineseUI = session.opening.language === "zh-CN";
    localizeWorkbench();
    state.session = { project: meta.project, nativeSession: session.opening.session ?? meta.session };
    state.projects = array(meta.projects);
    state.categories = { rpg: array(principles.categories), rkg: array(knowledge.categories) };
    const project = document.getElementById("project-label");
    project.textContent = session.opening.label || projectLabel(meta.project);
    project.title = project.textContent;
    document.getElementById("close-dialog").addEventListener("click", closeDialog);
    for (const control of document.querySelectorAll("[data-tab]")) control.addEventListener("click", () => setTab(control.dataset.tab));
    const dataTools = document.getElementById("data-tools");
    dataTools.addEventListener("click", () => openDataTools());
    dataTools.disabled = false;
    const stop = document.getElementById("stop-session");
    stop.addEventListener("click", stopEditor);
    stop.disabled = false;
    setTab(session.initial);
  } catch (error) {
    localizeWorkbench();
    workspace.replaceChildren(el("div", "initial-status", errorBox(error)));
    workspace.setAttribute("aria-busy", "false");
  }
}

function auditEntry(event) {
  return el("article", "evidence-pointer stack", meta({
    Event: event.seq, Action: labelText(event.action), Actor: event.actor, Authority: event.authority,
    At: dateLabel(event.at), Version: event.version, ID: event.id,
  }), event.detail?.reason && markdown(event.detail.reason),
  event.detail && details("Event details", structured(event.detail)));
}

async function showPrincipleChanges(id) {
  const content = el("div", "stack", empty(uiText("正在读取审计记录…", "Loading visible audit events…")));
  openDialog(uiText("原则审计记录", "Principle audit log"), content);
  async function load(after) {
    try {
      const filter = { ...scopeContext(), limit: 40 };
      optional(filter, "id", id);
      optional(filter, "after", after);
      const log = await api("rpg", "changes", filter);
      content.replaceChildren(...array(log.changes).map(auditEntry));
      if (!content.childElementCount) content.append(empty("No visible events match this scope."));
      if (log.more) content.append(press("Next events", () => load(log.cursor)));
      if (after) content.append(press("First events", () => load()));
    } catch (error) { content.replaceChildren(errorBox(error)); }
  }
  await load();
}

function showSuggestions(items) {
  const suggestions = items.map((entry) => {
    const inspect = entry.id ? press("Read link", () => openEdge({ id: entry.id }), "button compact")
      : press("Review link proposal", () => edgeEditor(null, entry.source, entry.target, entry.kind), "button compact");
    return el("article", "evidence-pointer stack",
      meta({ Source: entry.source, Target: entry.target, Type: labelText(entry.kind), Rank: entry.rank, Validation: entry.validation }),
      array(entry.basis).length > 0 && help(array(entry.basis).map(labelText).join(", ")),
      actions(press("Focus source", () => { closeDialog(); focusGraph(entry.source); }, "button compact"), inspect));
  });
  openDialog("Suggested links", el("div", "stack", suggestions));
}

start();
