import {
  DEFAULTS,
  SCENARIOS,
  PARAMETER_HELP,
  STRONG,
  WEAK,
  FAILURE,
  prepare,
  score,
  summarize,
} from "./model.js";

const $ = (id) => document.getElementById(id);
const state = {
  catalog: null,
  payload: null,
  prepared: [],
  records: [],
  cursor: 0,
  playing: false,
  busy: false,
  timer: null,
  parameters: { ...DEFAULTS },
  scope: "all",
  agent: "all",
  repository: null,
  // A model belongs to one immutable release and repository selection. Keep
  // independent settings in memory when the user switches between those models.
  modelSettings: new Map(),
  page: 0,
};
const number = (value) => Number(value).toFixed(3);
const integer = (value) => Number(value).toLocaleString("en-US");
const formatBytes = (value) =>
  value >= 1e9
    ? `${(value / 1e9).toFixed(2)} GB`
    : `${(value / 1e6).toFixed(1)} MB`;
const escape = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (char) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        char
      ],
  );
const agentName = (value) => String(value || "Unknown").replaceAll("_", " ");
const date = (value) =>
  value
    ? new Date(value).toLocaleDateString("en-GB", {
        day: "2-digit",
        month: "short",
        year: "numeric",
        timeZone: "UTC",
      })
    : "Unknown date";
const repo = (record) =>
  String(record.repo_url || "")
    .replace("https://api.github.com/repos/", "")
    .replace("https://github.com/", "");

async function api(url, options) {
  const response = await fetch(url, options);
  const payload = await response.json();
  if (!response.ok)
    throw new Error(
      typeof payload.detail === "string"
        ? payload.detail
        : "The request could not be completed.",
    );
  return payload;
}

function notice(message, error = false, retryAction = loadWindow) {
  $("notice").hidden = !message;
  $("notice").classList.toggle("error", error);
  $("notice").textContent = message;
  if (error) {
    const retry = document.createElement("button");
    retry.textContent = "Retry download";
    retry.addEventListener("click", retryAction);
    $("notice").append(retry);
  }
}

function updateCatalog(catalog) {
  state.catalog = catalog;
  const previous = $("source").value;
  $("source").replaceChildren(
    ...catalog.sources.map((source) => new Option(source.label, source.id)),
  );
  if (catalog.sources.some((source) => source.id === previous))
    $("source").value = previous;
}

async function refreshCatalog() {
  $("refresh").disabled = true;
  $("refresh-status").textContent =
    "Checking Hugging Face for release tags and the current main revision…";
  try {
    updateCatalog(await api("/api/catalog?refresh=true"));
    $("refresh-status").textContent =
      `Releases checked ${new Date(state.catalog.checked_at).toLocaleString()}. Each download is pinned to an immutable revision.`;
  } catch (error) {
    $("refresh-status").textContent = error.message;
  } finally {
    $("refresh").disabled = false;
  }
}

async function pollJob(path, onProgress = () => {}) {
  let result;
  do {
    await new Promise((resolve) => setTimeout(resolve, 750));
    result = await api(path);
    onProgress(result);
  } while (result.status === "loading");
  if (result.status === "error") throw new Error(result.message);
  return result.data;
}

async function loadWindow(
  event,
  repository = state.repository,
  selectedSource = null,
) {
  event?.preventDefault();
  if (state.busy || !state.catalog) return;
  if (!$("data-form").reportValidity()) return;
  pause();
  state.busy = true;
  for (const id of ["load", "source", "offset", "limit", "refresh"])
    $(id).disabled = true;
  $("data-dialog").close();
  const source =
    selectedSource ||
    state.catalog.sources.find((item) => item.id === $("source").value);
  notice(
    `Loading ${source.label}. Downloading and caching the selected PR window. The first download may take a minute…`,
  );
  render();
  try {
    const entireRelease = $("limit").value === "all";
    if (entireRelease) {
      const download = await api("/api/datasets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision: source.revision }),
      });
      await pollJob(`/api/datasets/${download.job_id}`, (progress) => {
        const downloaded = progress.downloaded_bytes || 0;
        const total = progress.total_bytes || 0;
        const amount = total
          ? `${((downloaded / total) * 100).toFixed(1)}% · ${formatBytes(downloaded)} / ${formatBytes(total)}`
          : formatBytes(downloaded);
        notice(
          `Downloading entire ${source.label} · ${amount}. The complete release is being saved to the local cache.`,
        );
      });
      notice(
        `Complete ${source.label} cached. Preparing a replay page from the local dataset…`,
      );
    }
    const job = await api("/api/windows", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        revision: source.revision,
        offset: Number($("offset").value),
        limit: entireRelease ? 2000 : Number($("limit").value),
        repository,
      }),
    });
    const data = await pollJob(`/api/windows/${job.job_id}`);
    // Commit the new selection after the download succeeds so a failed request
    // leaves the previous replay and its model settings available.
    if (state.payload) {
      state.modelSettings.set(modelKey(), { ...state.parameters });
    }
    state.payload = { ...data, label: source.label };
    state.repository = repository;
    state.parameters = { ...(state.modelSettings.get(modelKey()) || DEFAULTS) };
    syncParameterInputs();
    state.prepared = prepare(data.rows);
    state.scope = "all";
    state.agent = "all";
    $("agent").replaceChildren(
      new Option("All agents", "all"),
      ...[...new Set(state.prepared.map((record) => record.agent))]
        .sort()
        .map((value) => new Option(agentName(value), value)),
    );
    updateScopeButtons();
    rescore();
    state.cursor = Math.min(4, state.records.length);
    state.page = 0;
    const end = data.offset + data.rows.length;
    const matched = data.matched_total ?? data.total;
    const rowLabel = repository ? `${repository} rows` : "source rows";
    notice(
      data.rows.length
        ? `${data.dataset_cached ? "Entire release cached · " : ""}${data.cached ? "Opened from local cache" : "Downloaded and cached"} · ${integer(data.rows.length)} real PRs · ${rowLabel} ${integer(data.offset)}–${integer(end - 1)} of ${integer(matched)}. Four-stage preview ready.`
        : `No PRs at starting row ${integer(data.offset)}. ${repository || "This release"} contains ${integer(matched)} PRs. Choose another repository or starting row.`,
    );
    $("data-provenance").innerHTML =
      `<b>${escape(source.label)}</b> · ${integer(data.total)} source PRs<code>${escape(data.revision)}</code>${data.dataset_cached ? "Complete release saved locally<br>" : ""}${escape(repository || "All repositories")} · ${integer(matched)} matching PRs<br>Rows ${integer(data.offset)}–${integer(Math.max(data.offset, end - 1))} · ${integer(data.rows.length)} replay records<br>Downloaded ${escape(new Date(data.downloaded_at).toLocaleString())}<br>AIDev by Hao Li and collaborators · CC BY 4.0`;
    $("dataset-download-link").hidden = !data.dataset_cached;
    $("dataset-download-link").href = `/api/datasets/${data.revision}/file`;
  } catch (error) {
    notice(error.message, true, () => loadWindow(null, repository, source));
  } finally {
    state.busy = false;
    for (const id of ["load", "source", "offset", "limit", "refresh"])
      $(id).disabled = false;
    render();
  }
}

function modelKey() {
  return `${state.payload.revision}:${(state.repository || "all").toLowerCase()}`;
}

function syncParameterInputs() {
  $("weight").value = state.parameters.governanceWeight;
  $("kappa").value = state.parameters.kappa;
  $("threshold").value = state.parameters.threshold;
  $("gate").checked = state.parameters.gate;
}

let repositoryPage = 0;
let repositorySearchTimer;
let repositoryRequest = 0;

async function searchRepositories() {
  // Search, sorting and pagination can finish out of order. A request version
  // prevents older responses from replacing the user's newest result list.
  const request = ++repositoryRequest;
  const revision = state.payload.revision;
  $("repository-results-status").textContent =
    "Loading repositories and PR counts. The first load counts PRs across the release and caches the results…";
  $("repository-list").replaceChildren();
  $("repository-retry").hidden = true;
  $("repository-range").textContent = "";
  $("repository-previous").disabled = true;
  $("repository-next").disabled = true;
  const parameters = new URLSearchParams({
    revision,
    query: $("repository-search").value,
    offset: repositoryPage * 50,
    sort: $("repository-sort").value,
  });
  try {
    const result = await api(`/api/repositories?${parameters}`);
    if (request !== repositoryRequest || revision !== state.payload.revision)
      return;
    $("repository-results-status").textContent = result.total
      ? `${integer(result.total)} matching repositories in ${state.payload.label}`
      : "No repositories match this search.";
    // Accept the earlier name-only API during an application update as well.
    const repositories = result.repositories.map((repository) =>
      typeof repository === "string"
        ? { name: repository, pr_count: null }
        : repository,
    );
    $("repository-list").innerHTML = repositories
      .map(
        ({ name, pr_count }) =>
          `<li><button class="repository-choice" data-repository="${escape(name)}" aria-pressed="${state.repository?.toLowerCase() === name.toLowerCase()}"><span class="repository-choice-name">${escape(name)}</span><span class="repository-count">${Number.isInteger(pr_count) ? `${integer(pr_count)} ${pr_count === 1 ? "PR" : "PRs"}` : "Count unavailable"}</span></button></li>`,
      )
      .join("");
    $("repository-range").textContent = result.total
      ? `${integer(result.offset + 1)}–${integer(result.offset + result.repositories.length)} of ${integer(result.total)}`
      : "0 results";
    $("repository-previous").disabled = result.offset === 0;
    $("repository-next").disabled =
      result.offset + result.limit >= result.total;
  } catch (error) {
    if (request !== repositoryRequest) return;
    $("repository-results-status").textContent = error.message;
    $("repository-retry").hidden = false;
  }
}

function selectRepository(repository) {
  const source = {
    revision: state.payload.revision,
    label: state.payload.label,
  };
  $("repository-dialog").close();
  $("offset").value = 0;
  loadWindow(null, repository || null, source);
}

function rescore() {
  state.records = state.prepared
    .map((record) => score(record, state.parameters))
    .filter(
      (record) =>
        (state.agent === "all" || record.agent === state.agent) &&
        (state.scope === "all" ||
          (state.scope === "control" ? record.control : !record.control)),
    );
  state.cursor = Math.min(state.cursor, state.records.length);
}

function pause() {
  state.playing = false;
  clearInterval(state.timer);
  state.timer = null;
}

function schedule() {
  clearInterval(state.timer);
  state.timer = setInterval(
    () => {
      state.cursor++;
      state.page = 0;
      if (state.cursor >= state.records.length) pause();
      render();
    },
    1000 / Number($("speed").value),
  );
}

function togglePlay() {
  if (state.busy || !state.records.length) return;
  if (state.playing) pause();
  else {
    if (state.cursor >= state.records.length) state.cursor = 0;
    state.playing = true;
    schedule();
  }
  render();
}

function renderParameters() {
  const p = state.parameters;
  $("weight-value").textContent = p.governanceWeight.toFixed(2);
  $("execution-weight").textContent = (1 - p.governanceWeight).toFixed(2);
  $("kappa-value").textContent = p.kappa.toFixed(2);
  $("threshold-value").textContent = p.threshold.toFixed(2);
  $("threshold").disabled = !p.gate;
  $("policy-status").innerHTML =
    `<i class="status-dot"></i> ${p.gate ? "Approval gate active" : "Observed merge policy"}`;
}

function card(record, stage) {
  const status = [
    "Arrived",
    record.confidence === "default"
      ? "No control indicator"
      : `${record.confidence} confidence`,
    record.held ? "Human review required" : "Policy evaluated",
    record.decision,
  ][stage];
  return `<button class="pr-card ${record.control ? "control" : ""}" data-pr="${record.index}" aria-label="Inspect pull request ${escape(record.number)} ${escape(record.title)}"><span class="card-top"><span>⑂ #${escape(record.number ?? record.id)}</span><span>${escape(agentName(record.agent).replace("OpenAI ", "").replace("GitHub ", ""))}</span></span><span class="card-scope">${record.control ? "◇ Control-plane" : "● Data-plane"}</span><span class="card-title">${escape(record.title)}</span><span class="card-scores"><span><small>C<sub>exec</sub></small>${number(record.execution)}</span><span><small>R<sub>gov</sub></small>${number(record.governance)}</span><span><small>P(M)</small>${number(record.penalty)}</span></span><span class="card-status">${escape(status)}</span></button>`;
}

function render() {
  const seen = state.records.slice(0, state.cursor);
  const summary = summarize(seen);
  const repositoryLabel = state.repository || "All repositories";
  $("repository-name").textContent = repositoryLabel;
  $("model-scope").textContent = repositoryLabel;
  $("model-scope").title = repositoryLabel;
  $("repository-button").disabled = state.busy || !state.payload;
  $("all-repositories").setAttribute("aria-pressed", String(!state.repository));
  $("all-repositories-count").textContent = state.payload
    ? `Combined model · ${integer(state.payload.total)} PRs`
    : "Combined model";
  $("repository-context").textContent = state.payload
    ? `${integer(state.payload.matched_total ?? state.payload.total)} ${state.repository ? "repository" : "release"} PRs · ${integer(state.payload.rows.length)} loaded · Model settings retained per repository in this session`
    : "Choose a repository to replay and tune its model.";
  $("stat-replayed").innerHTML =
    `${integer(state.cursor)} <small>/ ${integer(state.records.length)}</small>`;
  $("stat-control").textContent = integer(summary.control);
  $("stat-penalty").textContent = number(summary.mean);
  $("stat-held").textContent = integer(summary.held);
  $("stat-exposure").textContent =
    `${number(summary.baseline - summary.governed)} exposure units withheld`;
  $("stat-source").textContent = state.payload
    ? `${state.payload.label} · ${integer(state.payload.total)} source PRs`
    : "AIDev · paper release";
  $("chart-saving").innerHTML =
    `${number(summary.baseline - summary.governed)} <small>units withheld</small>`;
  $("play").textContent = state.playing
    ? "Ⅱ Pause"
    : state.cursor === state.records.length && state.cursor > 0
      ? "↺ Replay"
      : "▶ Play";
  const disabled = state.busy || !state.records.length;
  $("play").disabled = disabled;
  $("step").disabled = disabled || state.cursor >= state.records.length;
  $("reset").disabled = disabled || state.cursor === 0;
  $("next-window").disabled =
    state.busy ||
    !state.payload ||
    !state.payload.rows.length ||
    state.payload.offset + state.payload.rows.length >=
      (state.payload.matched_total ?? state.payload.total);
  $("seek").disabled = disabled;
  $("export").disabled = !seen.length;
  $("seek").max = state.records.length;
  $("seek").value = state.cursor;
  $("position").textContent =
    `${integer(state.cursor)} / ${integer(state.records.length)}`;
  const status = state.busy
    ? "Loading data"
    : state.playing
      ? "Replaying"
      : state.cursor === state.records.length && state.cursor > 0
        ? "Complete"
        : state.cursor > 0
          ? "Paused"
          : "Ready";
  $("replay-status").innerHTML = `<i class="status-dot"></i> ${status}`;
  const empty = [
    "Waiting for PRs",
    "Classify title & body",
    "Apply approval policy",
    "Merge, hold or reject",
  ];
  for (let stage = 0; stage < 4; stage++) {
    const record = seen[seen.length - stage - 1];
    $("stage-" + stage).innerHTML = record
      ? card(record, stage)
      : `<div class="empty-stage"><span aria-hidden="true">${["⑂", "⌕", "◇", "✓"][stage]}</span>${empty[stage]}</div>`;
  }
  const last = seen.at(-1);
  $("pipeline-note").textContent = last
    ? `${date(last.created_at)} UTC · 1× = 1 PR/second · Select a card to inspect its evidence.`
    : state.records.length
      ? "Press Play or step through one PR at a time. 1× = 1 PR/second."
      : state.payload
        ? "No matching PRs in this window. Adjust the filters or load another window."
        : "Load an AIDev window to begin the replay.";
  renderChart(summary.series);
  renderPenaltyChart(seen);
  renderLedger(seen);
  renderParameters();
}

function renderPenaltyChart(records) {
  const element = $("penalty-chart");
  const width = Math.max(320, element.clientWidth);
  const height = 183;
  const left = 42,
    right = width - 15,
    top = 16,
    bottom = height - 35;
  const start = Date.parse(state.records[0]?.created_at) || 0;
  const end = Date.parse(state.records.at(-1)?.created_at) || start + 1;
  const x = (record) =>
    left +
    ((Date.parse(record.created_at) - start) / Math.max(1, end - start)) *
      (right - left);
  const y = (value) => bottom - value * (bottom - top);
  const grid = [0, 0.25, 0.5, 0.75, 1]
    .map(
      (value) =>
        `<line x1="${left}" x2="${right}" y1="${y(value)}" y2="${y(value)}" stroke="#27404a" stroke-dasharray="3 4"/><text x="${left - 9}" y="${y(value) + 3}" text-anchor="end" fill="#809fa9" font-size="8">${value.toFixed(2)}</text>`,
    )
    .join("");
  const labels = state.records.length
    ? [0, 0.5, 1]
        .map(
          (fraction) =>
            `<text x="${left + fraction * (right - left)}" y="${height - 13}" text-anchor="${fraction === 0 ? "start" : fraction === 1 ? "end" : "middle"}" fill="#809fa9" font-size="8">${escape(date(new Date(start + fraction * (end - start)).toISOString()))}</text>`,
        )
        .join("")
    : "";
  const path = records
    .map(
      (record, index) =>
        `${index ? "L" : "M"}${x(record).toFixed(1)},${y(record.penalty).toFixed(1)}`,
    )
    .join(" ");
  const points = records
    .map(
      (record) =>
        `<circle data-pr="${record.index}" cx="${x(record)}" cy="${y(record.penalty)}" r="3" fill="${record.control ? "#f2ae79" : "#4bd3bc"}" stroke="#10252c" stroke-width="1"><title>${escape(record.title)} · P(M) ${number(record.penalty)}</title></circle>`,
    )
    .join("");
  const threshold = state.parameters.gate
    ? `<line data-threshold="${state.parameters.threshold}" x1="${left}" x2="${right}" y1="${y(state.parameters.threshold)}" y2="${y(state.parameters.threshold)}" stroke="#c3b7e8" stroke-dasharray="5 4"/>`
    : "";
  element.innerHTML = `<svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true">${grid}${threshold}<path d="${path}" fill="none" stroke="#89a8b0" stroke-width="1.2"/>${points}${labels}${records.length ? "" : `<text x="${(left + right) / 2}" y="${(top + bottom) / 2}" text-anchor="middle" fill="#99b0b7" font-size="10">Replay PRs to see their P(M) values</text>`}</svg><div class="chart-tooltip" hidden></div>`;
  const last = records.at(-1);
  $("latest-penalty").innerHTML =
    `${number(last?.penalty ?? 0)} <small>latest PR</small>`;
  $("penalty-policy-status").textContent = state.parameters.gate
    ? `Review threshold ${state.parameters.threshold.toFixed(2)}`
    : "Approval gate off";
  element.setAttribute(
    "aria-label",
    `P(M) over time for ${records.length} replayed PRs. Latest joint penalty ${number(last?.penalty ?? 0)}.`,
  );
  const showRecord = (record) => {
    const tooltip = element.querySelector(".chart-tooltip");
    tooltip.hidden = false;
    tooltip.textContent = `#${record.number ?? record.id} · ${new Date(record.created_at).toLocaleString("en-GB", { timeZone: "UTC" })} UTC · P(M) ${number(record.penalty)} · Cexec ${number(record.execution)} · Rgov ${number(record.governance)}`;
  };
  // Include vertical distance so PRs with identical timestamps can be inspected
  // individually when their scores differ.
  element.onpointermove = (event) => {
    if (!records.length) return;
    const bounds = element.getBoundingClientRect();
    const pointerX = ((event.clientX - bounds.left) * width) / bounds.width;
    const pointerY = ((event.clientY - bounds.top) * height) / bounds.height;
    const distance = (record) =>
      (x(record) - pointerX) ** 2 + (y(record.penalty) - pointerY) ** 2;
    showRecord(
      records.reduce((best, record) =>
        distance(record) < distance(best) ? record : best,
      ),
    );
  };
  element.onfocus = () => {
    if (last) showRecord(last);
  };
  element.onpointerleave = element.onblur = () => {
    element.querySelector(".chart-tooltip").hidden = true;
  };
}

function renderChart(series) {
  const width = Math.max(320, $("chart").clientWidth);
  const height = 183;
  const left = 42,
    right = width - 15,
    top = 16,
    bottom = height - 35;
  const maxY = Math.max(1, Math.ceil(series.at(-1).baseline * 1.15 * 2) / 2);
  const start = Date.parse(state.records[0]?.created_at) || 0;
  const end = Date.parse(state.records.at(-1)?.created_at) || start + 1;
  const x = (point) =>
    left +
    (((point.time ? Date.parse(point.time) : start) - start) /
      Math.max(1, end - start)) *
      (right - left);
  const y = (value) => bottom - (value / maxY) * (bottom - top);
  const path = (key) =>
    series
      .map(
        (point, index) =>
          `${index ? "L" : "M"}${x(point).toFixed(1)},${y(point[key]).toFixed(1)}`,
      )
      .join(" ");
  const lastX = x(series.at(-1));
  const grid = [0, 0.25, 0.5, 0.75, 1]
    .map(
      (fraction) =>
        `<line x1="${left}" x2="${right}" y1="${y(maxY * fraction)}" y2="${y(maxY * fraction)}" stroke="#27404a" stroke-dasharray="3 4"/><text x="${left - 9}" y="${y(maxY * fraction) + 3}" text-anchor="end" fill="#809fa9" font-size="8">${(maxY * fraction).toFixed(1)}</text>`,
    )
    .join("");
  const labels = state.records.length
    ? [0, 0.5, 1]
        .map(
          (fraction) =>
            `<text x="${left + fraction * (right - left)}" y="${height - 13}" text-anchor="${fraction === 0 ? "start" : fraction === 1 ? "end" : "middle"}" fill="#809fa9" font-size="8">${escape(date(new Date(start + fraction * (end - start)).toISOString()))}</text>`,
        )
        .join("")
    : `<text x="${(left + right) / 2}" y="${height - 13}" text-anchor="middle" fill="#809fa9" font-size="8">PR creation time · UTC</text>`;
  $("chart").innerHTML =
    `<svg viewBox="0 0 ${width} ${height}" aria-hidden="true"><defs><linearGradient id="exposure-fill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#f2ae79" stop-opacity=".12"/><stop offset="1" stop-color="#f2ae79" stop-opacity="0"/></linearGradient></defs>${grid}<path d="${path("baseline")} L${lastX},${bottom} L${left},${bottom}Z" fill="url(#exposure-fill)"/><path d="${path("baseline")}" fill="none" stroke="#f2ae79" stroke-width="2"/><path d="${path("governed")}" fill="none" stroke="#4bd3bc" stroke-width="2.5"/><circle cx="${lastX}" cy="${y(series.at(-1).baseline)}" r="3" fill="#f2ae79"/><circle cx="${lastX}" cy="${y(series.at(-1).governed)}" r="3" fill="#4bd3bc"/>${labels}</svg><div class="chart-tooltip" hidden></div>`;
  $("chart").setAttribute(
    "aria-label",
    `Accumulated exposure at PR ${state.cursor}. Observed merges ${number(series.at(-1).baseline)} units. With approval policy ${number(series.at(-1).governed)} units.`,
  );
  $("chart").onpointermove = (event) => {
    const coordinate = event.clientX - $("chart").getBoundingClientRect().left;
    const closest = series.reduce(
      (best, point) =>
        Math.abs(x(point) - coordinate) < Math.abs(x(best) - coordinate)
          ? point
          : best,
      series[0],
    );
    const tip = $("chart").querySelector(".chart-tooltip");
    tip.hidden = false;
    tip.textContent = `PR ${closest.x} · Observed ${number(closest.baseline)} · With policy ${number(closest.governed)}`;
  };
  $("chart").onpointerleave = () => {
    $("chart").querySelector(".chart-tooltip").hidden = true;
  };
}

function renderLedger(seen) {
  const pages = Math.max(1, Math.ceil(seen.length / 8));
  state.page = Math.max(0, Math.min(state.page, pages - 1));
  const records = [...seen].reverse().slice(state.page * 8, state.page * 8 + 8);
  $("ledger-body").innerHTML = records.length
    ? records
        .map(
          (record) =>
            `<tr><td><button data-pr="${record.index}">${escape(record.title)}</button><span class="repo-line">#${escape(record.number ?? record.id)} · ${escape(repo(record))}</span></td><td><span class="scope-badge ${record.control ? "control" : ""}">${record.control ? "◇ Control-plane" : "● Data-plane"}</span></td><td>${escape(agentName(record.agent))}</td><td class="numeric">${number(record.execution)}</td><td class="numeric">${number(record.governance)}</td><td class="numeric penalty-cell">${number(record.penalty)}</td><td class="${record.held ? "held-text" : ""}">${escape(record.decision)}</td></tr>`,
        )
        .join("")
    : `<tr><td colspan="7" class="empty-ledger">${state.busy ? "Loading real AIDev pull requests…" : "Replay pull requests to inspect their classification, scores and outcomes."}</td></tr>`;
  $("ledger-count").textContent = seen.length
    ? `Showing ${state.page * 8 + 1}–${Math.min(state.page * 8 + 8, seen.length)} of ${integer(seen.length)} replayed PRs · latest first`
    : "No PRs replayed";
  $("ledger-page").textContent = `${state.page + 1} / ${pages}`;
  $("previous-page").disabled = state.page === 0;
  $("next-page").disabled = state.page >= pages - 1;
}

function openPR(index) {
  const record = state.records.find((item) => item.index === index);
  if (!record) return;
  pause();
  render();
  $("pr-meta").textContent =
    `${agentName(record.agent)} · #${record.number ?? record.id} · ${record.control ? "CONTROL-PLANE" : "DATA-PLANE"}`;
  $("pr-title").textContent = record.title;
  let safeURL = "";
  try {
    const url = new URL(record.html_url);
    if (url.protocol === "https:" && url.hostname === "github.com")
      safeURL = url.href;
  } catch {
    /* Missing source URLs remain plain text. */
  }
  const latency = record.validLatency
    ? `${record.hours.toFixed(2)} hours`
    : record.open
      ? "Unresolved (zero friction)"
      : "Unavailable (zero friction)";
  $("pr-detail").innerHTML =
    `<p>${escape(repo(record))} · Created ${date(record.created_at)} UTC</p>${safeURL ? `<a href="${escape(safeURL)}" target="_blank" rel="noreferrer">Open original pull request ↗</a>` : ""}<div class="detail-metrics"><div>C<sub>exec</sub><strong>${number(record.execution)}</strong></div><div>R<sub>gov</sub><strong>${number(record.governance)}</strong></div><div>P(M)<strong>${number(record.penalty)}</strong></div></div><p><b>Classification</b> · ${escape(record.confidence)} confidence. ${record.control ? `Matched ${escape(record.matches.join(", "))}.` : "Fewer than two weak indicators and no strong indicators."}</p><p><b>Effort</b> · ${escape(record.complexity)}, Ĉ = ${record.effort.toFixed(2)}. <b>Latency</b> · ${latency}, Ŵ = ${number(record.friction)}.</p><p><b>Governance flags</b> · Rejection ${record.override} · Policy ${record.policy} · Regression ${record.regress} · Structural premium ${record.control ? state.parameters.kappa.toFixed(2) : "0.00"}.</p><p><b>Evidence</b> · ${record.rapid ? "Merged in under five minutes. " : ""}${record.failure.length ? `Failure language matched ${escape(record.failure.join(", "))}.` : "No failure phrases matched."}</p><p><b>Historical outcome</b> · ${record.open ? "Open" : record.merged ? "Merged" : "Closed without merge"}. <b>Simulated outcome</b> · ${escape(record.decision)}.</p><h3>Original description</h3><pre>${escape(record.body || "(No description supplied)")}</pre>`;
  $("pr-dialog").showModal();
}

function updateScopeButtons() {
  document.querySelectorAll("[data-scope]").forEach((button) => {
    const active = button.dataset.scope === state.scope;
    button.classList.toggle("selected", active);
    button.setAttribute("aria-pressed", String(active));
  });
}

function filterReplay() {
  pause();
  state.cursor = 0;
  state.page = 0;
  rescore();
  render();
}

function exportScores() {
  const fields = [
    "id",
    "number",
    "title",
    "html_url",
    "repo_url",
    "agent",
    "created_at",
    "scope",
    "confidence",
    "execution",
    "governance",
    "penalty",
    "override",
    "policy",
    "regress",
    "decision",
    "revision",
    "offset",
    "window_limit",
    "model_repository",
    "governance_weight",
    "kappa",
    "approval_gate",
    "threshold",
  ];
  const cell = (value) => {
    // PR titles and repository metadata are external text. Prefix characters
    // that spreadsheet software could otherwise interpret as a formula.
    let text = String(value ?? "");
    if (/^[=+@\-\t\r\n]/.test(text)) text = "'" + text;
    return '"' + text.replaceAll('"', '""') + '"';
  };
  const rows = state.records.slice(0, state.cursor).map((record) => {
    const row = {
      ...record,
      scope: record.control ? "control-plane" : "data-plane",
      revision: state.payload.revision,
      offset: state.payload.offset,
      window_limit: state.payload.limit,
      model_repository: state.repository || "all",
      governance_weight: state.parameters.governanceWeight,
      kappa: state.parameters.kappa,
      approval_gate: state.parameters.gate,
      threshold: state.parameters.threshold,
    };
    return fields.map((field) => cell(row[field])).join(",");
  });
  const url = URL.createObjectURL(
    new Blob(["\uFEFF" + fields.join(",") + "\r\n" + rows.join("\r\n")], {
      type: "text/csv;charset=utf-8;",
    }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = `pm-scores-${state.payload.revision.slice(0, 8)}-row-${state.payload.offset}.csv`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

$("play").addEventListener("click", togglePlay);
$("step").addEventListener("click", () => {
  pause();
  state.cursor = Math.min(state.cursor + 1, state.records.length);
  state.page = 0;
  render();
});
$("reset").addEventListener("click", () => {
  pause();
  state.cursor = 0;
  state.page = 0;
  render();
});
$("next-window").addEventListener("click", () => {
  $("offset").value = state.payload.offset + state.payload.rows.length;
  loadWindow(null, state.repository, {
    revision: state.payload.revision,
    label: state.payload.label,
  });
});
$("seek").addEventListener("input", () => {
  pause();
  state.cursor = Number($("seek").value);
  state.page = 0;
  render();
});
$("speed").addEventListener("change", () => {
  if (state.playing) schedule();
});
for (const [id, parameter] of [
  ["weight", "governanceWeight"],
  ["kappa", "kappa"],
  ["threshold", "threshold"],
  ["gate", "gate"],
]) {
  $(id).addEventListener("input", () => {
    state.parameters[parameter] =
      id === "gate" ? $(id).checked : Number($(id).value);
    rescore();
    render();
  });
}
$("defaults").addEventListener("click", () => {
  state.parameters = { ...DEFAULTS };
  syncParameterInputs();
  rescore();
  render();
});
document.querySelectorAll("[data-scope]").forEach((button) =>
  button.addEventListener("click", () => {
    state.scope = button.dataset.scope;
    updateScopeButtons();
    filterReplay();
  }),
);
$("agent").addEventListener("change", () => {
  state.agent = $("agent").value;
  filterReplay();
});
$("previous-page").addEventListener("click", () => {
  state.page--;
  render();
});
$("next-page").addEventListener("click", () => {
  state.page++;
  render();
});
$("export").addEventListener("click", exportScores);
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-pr]");
  if (button) openPR(Number(button.dataset.pr));
  const repository = event.target.closest("[data-repository]");
  if (repository) selectRepository(repository.dataset.repository);
  const scenario = event.target.closest("[data-scenario]");
  if (scenario) {
    state.parameters = { ...SCENARIOS[scenario.dataset.scenario].parameters };
    syncParameterInputs();
    rescore();
    render();
    $("method-dialog").close();
  }
});
$("repository-button").addEventListener("click", () => {
  pause();
  render();
  repositoryPage = 0;
  $("repository-search").value = "";
  $("repository-dialog").showModal();
  $("repository-search").focus();
  searchRepositories();
});
$("repository-search").addEventListener("input", () => {
  clearTimeout(repositorySearchTimer);
  repositoryRequest++;
  repositoryPage = 0;
  repositorySearchTimer = setTimeout(searchRepositories, 250);
});
$("repository-sort").addEventListener("change", () => {
  clearTimeout(repositorySearchTimer);
  repositoryPage = 0;
  searchRepositories();
});
$("repository-previous").addEventListener("click", () => {
  repositoryPage--;
  searchRepositories();
});
$("repository-next").addEventListener("click", () => {
  repositoryPage++;
  searchRepositories();
});
$("repository-retry").addEventListener("click", searchRepositories);
for (const id of ["method-button", "explain-button"])
  $(id).addEventListener("click", () => $("method-dialog").showModal());
$("data-button").addEventListener("click", () => $("data-dialog").showModal());
document
  .querySelectorAll("dialog .close")
  .forEach((button) =>
    button.addEventListener("click", () => button.closest("dialog").close()),
  );
document.querySelectorAll("dialog").forEach((dialog) =>
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) {
      const bounds = dialog.getBoundingClientRect();
      if (
        event.clientX < bounds.left ||
        event.clientX > bounds.right ||
        event.clientY < bounds.top ||
        event.clientY > bounds.bottom
      )
        dialog.close();
    }
  }),
);
$("data-form").addEventListener("submit", loadWindow);
$("refresh").addEventListener("click", refreshCatalog);
$("indicators").textContent =
  `Strong indicators — ${STRONG.join(", ")}. Weak indicators — ${WEAK.join(", ")}.`;
$("failure-phrases").textContent = FAILURE.join(", ");
$("framework-scenarios").innerHTML = Object.entries(SCENARIOS)
  .map(
    ([id, scenario]) =>
      `<article class="framework-scenario"><h4>${escape(scenario.name)}</h4><p>${escape(scenario.description)}</p><button class="button secondary small" data-scenario="${id}">Use these settings</button></article>`,
  )
  .join("");

// A fixed-position tooltip avoids clipping inside the parameter panel and also
// exposes the same explanations when a control receives keyboard focus.
let parameterHelpTarget = null;
function showParameterHelp(event) {
  const target = event.target.closest("[data-parameter-help]");
  parameterHelpTarget = target;
  const tooltip = $("parameter-tooltip");
  if (!target) {
    tooltip.hidden = true;
    return;
  }
  tooltip.textContent = PARAMETER_HELP[target.dataset.parameterHelp];
  tooltip.hidden = false;
  positionParameterHelp();
}

function positionParameterHelp() {
  const tooltip = $("parameter-tooltip");
  if (!parameterHelpTarget || tooltip.hidden) return;
  const bounds = parameterHelpTarget.getBoundingClientRect();
  tooltip.style.left = `${Math.max(10, Math.min(bounds.left, innerWidth - tooltip.offsetWidth - 10))}px`;
  const spaceBelow = innerHeight - bounds.bottom;
  tooltip.style.top = `${Math.max(10, spaceBelow > tooltip.offsetHeight + 16 ? bounds.bottom + 10 : bounds.top - tooltip.offsetHeight - 10)}px`;
}
document.querySelectorAll("[data-parameter-help]").forEach((element) => {
  element.setAttribute("aria-describedby", "parameter-tooltip");
  if (element.classList.contains("parameter")) element.tabIndex = 0;
});
document.addEventListener("pointerover", showParameterHelp);
document.addEventListener("focusin", showParameterHelp);
document.querySelector(".parameters").addEventListener("pointerleave", () => {
  $("parameter-tooltip").hidden = true;
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") $("parameter-tooltip").hidden = true;
});
window.addEventListener("scroll", positionParameterHelp, true);
const resizeCharts = new ResizeObserver(() => {
  const records = state.records.slice(0, state.cursor);
  renderChart(summarize(records).series);
  renderPenaltyChart(records);
});
resizeCharts.observe($("chart"));
resizeCharts.observe($("penalty-chart"));

render();
try {
  updateCatalog(await api("/api/catalog"));
  await loadWindow();
} catch (error) {
  notice(`Could not reach the simulator server. ${error.message}`, true);
}
