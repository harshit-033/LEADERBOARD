const state = {
  tab: "leaderboard",
  page: 1,
  limit: 50,
  totalPages: 1,
  q: "",
  branch: "ALL",
  status: "ALL",
  rankedOnly: false,
  sortBy: "codingRank",
  sortOrder: "asc",
  overview: null,
  selectedRoll: null,
  selectedStudent: null,
  selectedCoding: null,
  selectedScoreBreakdown: null,
  compareQueue: [], // [{ rollNo, name, branch, codingRank }] max 4
  compareData: null,
  doomHistory: [],
  syncPollTimer: null,
  lastSyncRefreshProcessed: 0,
  contestsData: null,
  contestsPlatform: "ALL",
  contestsTimer: null,
};

function esc(val) {
  if (val === null || val === undefined) return "";
  return String(val)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(msg) {
  const existing = document.querySelector(".toast");
  if (existing) existing.remove();
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 3200);
}

async function apiJson(url, options = {}) {
  const resp = await fetch(url, { cache: "no-store", ...options });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Request failed (${resp.status})`);
  }
  return data;
}

function statusClass(status) {
  const s = (status || "").toLowerCase();
  if (s.includes("attendancepro")) return "status-pro";
  if (s.includes("satisfactory")) return "status-ok";
  if (s.includes("warning")) return "status-warn";
  if (s.includes("hold") || s.includes("debarred")) return "status-bad";
  return "status-neutral";
}

function validUrl(url) {
  const s = (url || "").trim();
  return s.startsWith("http://") || s.startsWith("https://") ? s : null;
}

function renderProfileBadges(s) {
  const specs = [
    { label: "LC", name: "LeetCode", url: validUrl(s.leetcodeUrl), cls: "lc" },
    { label: "CF", name: "Codeforces", url: validUrl(s.codeforcesUrl), cls: "cf" },
    { label: "CC", name: "CodeChef", url: validUrl(s.codechefUrl), cls: "cc" },
  ];
  return `<div class="profile-links-inline">${specs
    .map((p) =>
      p.url
        ? `<a class="plat-link ${p.cls}" href="${esc(p.url)}" target="_blank" rel="noopener noreferrer" title="Open ${esc(p.name)} profile" onclick="event.stopPropagation()">${p.label} ↗</a>`
        : `<span class="plat-link is-missing" title="${esc(p.name)} not submitted" onclick="event.stopPropagation()">${p.label} -</span>`
    )
    .join("")}</div>`;
}

function rankBadgeHtml(rankStr, rankNum) {
  if (!rankNum) return `<span class="rank-pill unranked">-</span>`;
  let cls = "rank-pill";
  if (rankNum === 1) cls += " top-1";
  else if (rankNum === 2) cls += " top-2";
  else if (rankNum === 3) cls += " top-3";
  return `<span class="${cls}">#${esc(rankStr)}</span>`;
}

function isInCompare(rollNo) {
  return state.compareQueue.some((s) => s.rollNo === rollNo);
}

function syncUrlHash() {
  let nextHash = "";
  if (state.tab === "profile" && state.selectedRoll) {
    nextHash = `#profile=${encodeURIComponent(state.selectedRoll)}`;
  } else if (state.tab === "compare") {
    const rolls = state.compareQueue.map((s) => s.rollNo).join(",");
    nextHash = rolls ? `#compare=${encodeURIComponent(rolls)}` : "#compare";
  } else if (state.tab === "analytics") {
    nextHash = "#analytics";
  } else if (state.tab === "contests") {
    nextHash = "#contests";
  } else {
    nextHash = "#leaderboard";
  }
  if (window.location.hash !== nextHash) {
    try {
      history.replaceState(null, "", nextHash);
    } catch (_) {}
  }
}

function switchTab(tabName, skipCompareRender = false) {
  state.tab = tabName;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
  updateFloatingTray();
  if (tabName === "compare" && !skipCompareRender) {
    renderCompareView();
  } else if (tabName === "analytics" && state.overview) {
    renderAnalytics();
  } else if (tabName === "contests") {
    ensureContestsLoaded();
    if (!state.contestsTimer) {
      state.contestsTimer = setInterval(() => {
        if (state.tab === "contests" && state.contestsData) renderContestsView();
      }, 30000);
    }
  }
  if (tabName !== "contests" && state.contestsTimer) {
    clearInterval(state.contestsTimer);
    state.contestsTimer = null;
  }
  updateDoomContextLabel();
  syncUrlHash();
}

function updateFloatingTray() {
  const count = state.compareQueue.length;
  document.getElementById("navCompareCount").textContent = `${count}/4`;
  const tray = document.getElementById("floatingTray");
  const slotBadge = document.getElementById("compareSlotStatus");
  if (slotBadge) slotBadge.textContent = `${count} / 4 selected`;

  const refreshCompareBtn = document.getElementById("refreshCompareBtn");
  if (refreshCompareBtn) refreshCompareBtn.disabled = count < 2;
  const genCmpReportBtn = document.getElementById("generateCompareReportBtn");
  if (genCmpReportBtn) genCmpReportBtn.disabled = count < 2;

  if (count === 0 || state.tab === "compare") {
    tray.classList.add("hidden");
    document.body.classList.remove("has-tray");
  } else {
    tray.classList.remove("hidden");
    document.body.classList.add("has-tray");
  }

  document.getElementById("trayCount").textContent = String(count);
  document.getElementById("trayChips").innerHTML = state.compareQueue
    .map(
      (s) =>
        `<span class="tray-chip">${esc(s.name)} <span class="mono">(${esc(s.rollNo)})</span><button type="button" data-remove-compare="${esc(s.rollNo)}" aria-label="Remove">&times;</button></span>`
    )
    .join("");
  document.getElementById("trayGoBtn").disabled = count < 2;
}

function addToCompare(studentSummary) {
  if (isInCompare(studentSummary.rollNo)) {
    state.compareQueue = state.compareQueue.filter((s) => s.rollNo !== studentSummary.rollNo);
    state.compareData = null;
    updateFloatingTray();
    renderLeaderboardRows(state.lastLeaderboardItems || []);
    if (state.selectedStudent && state.selectedStudent.rollNo === studentSummary.rollNo) {
      renderProfileView();
    }
    if (state.tab === "compare") renderCompareView();
    return;
  }
  if (state.compareQueue.length >= 4) {
    showToast("You can compare at most 4 students at a time.");
    return;
  }
  state.compareQueue.push({
    rollNo: studentSummary.rollNo,
    name: studentSummary.name,
    branch: studentSummary.branch,
    codingRank: studentSummary.codingRank,
  });
  state.compareData = null;
  updateFloatingTray();
  syncUrlHash();
  renderLeaderboardRows(state.lastLeaderboardItems || []);
  if (state.selectedStudent && state.selectedStudent.rollNo === studentSummary.rollNo) {
    renderProfileView();
  }
  if (state.tab === "compare") {
    renderCompareView();
  }
}

function removeFromCompare(rollNo) {
  state.compareQueue = state.compareQueue.filter((s) => s.rollNo !== rollNo);
  state.compareData = null;
  updateFloatingTray();
  syncUrlHash();
  renderLeaderboardRows(state.lastLeaderboardItems || []);
  if (state.selectedStudent && state.selectedStudent.rollNo === rollNo) {
    renderProfileView();
  }
  if (state.tab === "compare") {
    renderCompareView();
  }
}

function clearCompare() {
  state.compareQueue = [];
  state.compareData = null;
  updateFloatingTray();
  syncUrlHash();
  renderLeaderboardRows(state.lastLeaderboardItems || []);
  if (state.selectedStudent) renderProfileView();
  if (state.tab === "compare") renderCompareView();
}

async function loadOverview() {
  const data = await apiJson("/api/overview");
  state.overview = data;

  const branchSel = document.getElementById("branchFilter");
  const statusSel = document.getElementById("statusFilter");
  branchSel.innerHTML =
    `<option value="ALL">All Branches (${data.branches.length})</option>` +
    data.branches.map((b) => `<option value="${esc(b.branch)}">${esc(b.branch)} (${b.total})</option>`).join("");
  statusSel.innerHTML =
    `<option value="ALL">All Statuses</option>` +
    data.statuses.map((s) => `<option value="${esc(s.status)}">${esc(s.status)} (${s.count})</option>`).join("");
  branchSel.value = state.branch;
  statusSel.value = state.status;

  document.getElementById("kpiGrid").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Total Students</div>
      <div class="kpi-value">${data.totalStudents.toLocaleString()}</div>
      <div class="kpi-sub">Batch 2028 across ${data.branches.length} branches</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Ranked in Coding</div>
      <div class="kpi-value">${data.rankedStudents.toLocaleString()}</div>
      <div class="kpi-sub">${data.unrankedStudents.toLocaleString()} unranked (-)</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Batch Assessments Avg</div>
      <div class="kpi-value">${data.overallAvgAssessment ?? "-"}</div>
      <div class="kpi-sub">Mean across CDC assessments</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Batch Avg CP Score</div>
      <div class="kpi-value">${data.overallAvgCpScore != null ? `${data.overallAvgCpScore}%` : "-"}</div>
      <div class="kpi-sub">Competitive programming mean</div>
    </div>
  `;
}

async function loadLeaderboard() {
  const params = new URLSearchParams({
    q: state.q,
    branch: state.branch,
    status: state.status,
    ranked_only: String(state.rankedOnly),
    sort_by: state.sortBy,
    order: state.sortOrder,
    page: String(state.page),
    limit: String(state.limit),
  });
  const data = await apiJson(`/api/students?${params.toString()}`);
  state.totalPages = data.totalPages;
  state.lastLeaderboardItems = data.items;

  const start = data.total === 0 ? 0 : (data.page - 1) * data.limit + 1;
  const end = Math.min(data.page * data.limit, data.total);
  document.getElementById("tableCountInfo").textContent = `Showing ${start}-${end} of ${data.total} students`;
  document.getElementById("pageInfo").textContent = `Page ${data.page} of ${data.totalPages}`;
  document.getElementById("prevPageBtn").disabled = data.page <= 1;
  document.getElementById("nextPageBtn").disabled = data.page >= data.totalPages;

  renderLeaderboardRows(data.items);
}

const RANK_HEADER_LABELS = {
  codingRank: "Rank",
  assessmentsAvg: "Assess. Rank",
  cpScore: "CP Rank",
  commScore: "Comm. Rank",
  oddAttendance: "Att. Rank",
};

function renderLeaderboardRows(items) {
  const rankHeaderEl = document.getElementById("rankColHeader");
  if (rankHeaderEl) {
    rankHeaderEl.textContent = RANK_HEADER_LABELS[state.sortBy] || "Rank";
  }
  const showParamSubRank = ["assessmentsAvg", "cpScore", "commScore", "oddAttendance"].includes(state.sortBy);

  const tbody = document.getElementById("leaderboardBody");
  const mobileList = document.getElementById("mobileLeaderboardList");
  if (!items || items.length === 0) {
    const queryTrim = state.q.trim();
    const liveHint =
      /^\d{6,}$/.test(queryTrim)
        ? ` <button class="btn btn-primary btn-sm" type="button" onclick="openStudent('${esc(queryTrim)}', true)">Fetch ${esc(queryTrim)} Live from CDC</button>`
        : "";
    tbody.innerHTML = `<tr><td colspan="11" class="empty-cell">No matching students found in local cache.${liveHint}</td></tr>`;
    if (mobileList) {
      mobileList.innerHTML = `<div class="empty-cell">No matching students found in local cache.${liveHint}</div>`;
    }
    return;
  }

  tbody.innerHTML = items
    .map((s) => {
      const added = isInCompare(s.rollNo);
      const dispRank = showParamSubRank ? s.activeRank : s.codingRank;
      const dispRankNum = showParamSubRank ? s.activeRankNum : s.codingRankNum;
      const subRankHtml = showParamSubRank
        ? `<div class="sub-rank-note">CDC ${s.codingRankNum ? `#${esc(s.codingRank)}` : "-"}</div>`
        : "";
      return `
        <tr data-roll="${esc(s.rollNo)}">
          <td class="col-center">${rankBadgeHtml(dispRank, dispRankNum)}${subRankHtml}</td>
          <td class="mono">${esc(s.rollNo)}</td>
          <td><strong>${esc(s.name)}</strong></td>
          <td class="col-center"><span class="branch-pill">${esc(s.branch)}</span></td>
          <td class="col-center">${renderProfileBadges(s)}</td>
          <td class="col-right num">${esc(s.assessmentsAvg)}</td>
          <td class="col-right num">${esc(s.cpScore)}</td>
          <td class="col-right num">${esc(s.commScore)}</td>
          <td class="col-right num">${esc(s.oddAttendance)}</td>
          <td class="col-center"><span class="status-pill ${statusClass(s.status)}">${esc(s.status)}</span></td>
          <td class="col-center">
            <div class="row-actions">
              <button class="btn btn-secondary btn-sm" type="button" data-view-roll="${esc(s.rollNo)}">View</button>
              <button class="btn ${added ? "btn-primary" : "btn-outline-brand"} btn-sm" type="button" data-compare-roll="${esc(s.rollNo)}">
                ${added ? "Added ✓" : "+ Compare"}
              </button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");

  if (mobileList) {
    mobileList.innerHTML = items
      .map((s) => {
        const added = isInCompare(s.rollNo);
        const dispRank = showParamSubRank ? s.activeRank : s.codingRank;
        const dispRankNum = showParamSubRank ? s.activeRankNum : s.codingRankNum;
        const subRankHtml = showParamSubRank
          ? `<div class="sub-rank-note" style="text-align:right">CDC ${s.codingRankNum ? `#${esc(s.codingRank)}` : "-"}</div>`
          : "";
        return `
          <div class="mobile-student-card" data-roll="${esc(s.rollNo)}">
            <div class="mobile-card-top">
              <div class="mobile-card-identity">
                <div class="mobile-card-name">${esc(s.name)}</div>
                <div class="mobile-card-sub">
                  <span class="mono">${esc(s.rollNo)}</span>
                  <span class="branch-pill">${esc(s.branch)}</span>
                </div>
              </div>
              <div>${rankBadgeHtml(dispRank, dispRankNum)}${subRankHtml}</div>
            </div>
            <div class="mobile-card-metrics">
              <div class="mobile-metric-box">
                <div class="mobile-metric-lbl">Assess AVG</div>
                <div class="mobile-metric-val">${esc(s.assessmentsAvg)}</div>
              </div>
              <div class="mobile-metric-box">
                <div class="mobile-metric-lbl">CP Score</div>
                <div class="mobile-metric-val">${esc(s.cpScore)}</div>
              </div>
              <div class="mobile-metric-box">
                <div class="mobile-metric-lbl">Odd Att.</div>
                <div class="mobile-metric-val">${esc(s.oddAttendance)}</div>
              </div>
            </div>
            <div class="mobile-card-footer">
              ${renderProfileBadges(s)}
              <span class="status-pill ${statusClass(s.status)}">${esc(s.status)}</span>
            </div>
            <div class="mobile-card-footer">
              <div class="row-actions" style="width:100%">
                <button class="btn btn-secondary btn-sm" style="flex:1" type="button" data-view-roll="${esc(s.rollNo)}">View Scorecard</button>
                <button class="btn ${added ? "btn-primary" : "btn-outline-brand"} btn-sm" style="flex:1" type="button" data-compare-roll="${esc(s.rollNo)}">
                  ${added ? "Added ✓" : "+ Compare"}
                </button>
              </div>
            </div>
          </div>
        `;
      })
      .join("");
  }
}

async function openStudent(rollNo, live = false, refreshCoding = false) {
  const cleanRoll = String(rollNo || "").trim();
  if (!cleanRoll) return;
  switchTab("profile");
  state.selectedRoll = cleanRoll;
  syncUrlHash();
  document.getElementById("profileEmptyState").classList.add("hidden");
  const container = document.getElementById("profileContent");
  container.classList.remove("hidden");
  container.innerHTML = `<div class="card empty-state"><p>${live ? "Fetching live data from CDC page..." : "Loading student scorecard..."}</p></div>`;

  try {
    const stuResp = await apiJson(`/api/student/${encodeURIComponent(cleanRoll)}?live=${live ? "true" : "false"}`);
    state.selectedStudent = stuResp.student;
    state.selectedCoding = null;
    state.selectedScoreBreakdown = null;
    renderProfileView();
    if (live) {
      if (stuResp.liveRefreshed) {
        showToast(`Live CDC data refreshed for ${stuResp.student.name}`);
        loadLeaderboard();
      } else if (stuResp.liveError) {
        showToast("Loaded cached CDC data (live CDC refresh unavailable)");
      }
    }
    loadStudentCoding(cleanRoll, refreshCoding);
  } catch (err) {
    container.innerHTML = `
      <div class="card empty-state">
        <h2>Could not load Roll No. ${esc(cleanRoll)}</h2>
        <p>${esc(err.message)}</p>
        <button class="btn btn-secondary" type="button" onclick="switchTab('leaderboard')">Back to Leaderboard</button>
      </div>
    `;
  }
}

async function loadStudentCoding(rollNo, refresh = false) {
  const codingSlot = document.getElementById("codingProfilesSlot");
  if (codingSlot) {
    codingSlot.innerHTML = `<div class="card empty-state"><p>${refresh ? "Refreshing live LeetCode, Codeforces & CodeChef data..." : "Fetching real-time LeetCode, Codeforces & CodeChef profiles..."}</p></div>`;
  }
  try {
    const data = await apiJson(`/api/student/${encodeURIComponent(rollNo)}/coding?refresh=${refresh ? "true" : "false"}`);
    if (state.selectedRoll === rollNo) {
      state.selectedCoding = data.coding;
      state.selectedScoreBreakdown = data.scoreBreakdown || null;
      updateProfileDoomCpSummary(state.selectedScoreBreakdown, state.selectedStudent);
      renderCodingProfilesSection();
      if (refresh) showToast("Coding profiles refreshed live.");
    }
  } catch (err) {
    if (codingSlot) {
      codingSlot.innerHTML = `<div class="card empty-state"><p>Error loading coding profiles: ${esc(err.message)}</p></div>`;
    }
    updateProfileDoomCpSummary(null, state.selectedStudent);
  }
}

function renderProfileView() {
  const s = state.selectedStudent;
  if (!s) return;
  const container = document.getElementById("profileContent");
  const inCmp = isInCompare(s.rollNo);
  const maxScore = Math.max(500, ...s.assessments.map((a) => a.score || 0));

  const assessmentBarsHtml = s.assessments
    .map((a) => {
      const pct = a.score !== null ? Math.max(8, Math.round((a.score / maxScore) * 100)) : 0;
      const isAbsent = a.score === null;
      return `
        <div class="a-bar-col">
          <div class="a-bar-track">
            <div class="a-bar-fill ${isAbsent ? "is-absent" : ""}" style="height:${pct}%"></div>
          </div>
          <div class="a-bar-score">${esc(a.raw)}</div>
          <div class="a-bar-label">${esc(a.label)}</div>
        </div>
      `;
    })
    .join("");

  const rankSummary = s.codingRankNum
    ? `#${s.codingRank} / ${s.rankedTotal}`
    : "Unranked (-)";
  const branchRankSummary = s.branchRank
    ? `#${s.branchRank} / ${s.branchRankedTotal} in ${s.branch}`
    : `Unranked in ${s.branch}`;
  const pctSummary = s.percentile !== null ? `Top ${(100 - s.percentile + 0.1).toFixed(1)}%` : "-";

  container.innerHTML = `
    <div class="card profile-hero">
      <div class="hero-left">
        <div class="hero-title-row">
          <h2>${esc(s.name)}</h2>
          <span class="branch-pill">${esc(s.branch)}</span>
          <span class="status-pill ${statusClass(s.status)}">${esc(s.status)}</span>
        </div>
        <div class="hero-meta">
          <span>Roll No: <strong class="mono">${esc(s.rollNo)}</strong></span>
          <span>Email: <strong>${esc(s.email)}</strong></span>
          ${s.seating && s.seating.slot ? `<span>Test Slot: ${esc(s.seating.slot)}</span>` : ""}
        </div>
        <div class="hero-badges">
          <div class="metric-chip is-clickable" data-jump-rank="codingRank">Coding Rank: <strong>${esc(rankSummary)}</strong></div>
          <div class="metric-chip">Branch Rank: <strong>${esc(branchRankSummary)}</strong></div>
          <div class="metric-chip">Batch Percentile: <strong>${s.percentile !== null ? `${s.percentile}%` : "-"}</strong> (${esc(pctSummary)})</div>
        </div>
        ${
          s.parameterRanks
            ? `<div class="param-ranks-strip">
                ${[
                  { key: "assessmentsAvg", label: "Assessments Rank" },
                  { key: "cpScore", label: "CP Score Rank" },
                  { key: "commScore", label: "Comm. Rank" },
                  { key: "oddAttendance", label: "Attendance Rank" },
                ]
                  .map((p) => {
                    const info = s.parameterRanks[p.key] || {};
                    const txt = info.rank ? `#${info.rank} / ${info.total}` : "Unranked (-)";
                    return `<button class="metric-chip is-clickable" type="button" data-jump-rank="${esc(p.key)}" title="View leaderboard ranked by ${esc(p.label)}">${esc(p.label)}: <strong>${esc(txt)}</strong></button>`;
                  })
                  .join("")}
              </div>`
            : ""
        }
        <div class="submitted-links-bar">
          ${[
            { name: "LeetCode", url: validUrl(s.leetcodeUrl) },
            { name: "Codeforces", url: validUrl(s.codeforcesUrl) },
            { name: "CodeChef", url: validUrl(s.codechefUrl) },
          ]
            .map((p) =>
              p.url
                ? `<a class="submitted-link-pill" href="${esc(p.url)}" target="_blank" rel="noopener noreferrer">${esc(p.name)} Profile ↗</a>`
                : `<span class="submitted-link-pill muted">${esc(p.name)}: Not Submitted</span>`
            )
            .join("")}
        </div>
      </div>
      <div class="hero-actions">
        <button class="btn btn-doom" type="button" id="generateProfileReportBtn">
          <img class="btn-mascot-icon" src="/static/doom_doom_mascot.png" alt="" aria-hidden="true">
          <span>Generate Report</span>
        </button>
        <button class="btn btn-primary" type="button" id="refreshLiveCdcBtn">Refresh Live from CDC</button>
        <button class="btn btn-secondary" type="button" id="refreshCodingBtn">Refresh Coding Profiles</button>
        <button class="btn ${inCmp ? "btn-primary" : "btn-outline-brand"}" type="button" id="profileCompareBtn">
          ${inCmp ? "In Compare ✓" : "+ Add to Compare"}
        </button>
      </div>
      <div class="sync-note">CDC synced at: <span class="mono">${esc(s.fetchedAt || "-")}</span></div>
    </div>

    <div id="doomProfileReportSlot" class="hidden"></div>

    <div class="two-col-grid">
      <div class="card section-card">
        <div class="section-title">
          <span>Personal &amp; Training Information</span>
        </div>
        <div class="kv-list">
          <div class="kv-item"><div class="kv-label">Name</div><div class="kv-val">${esc(s.name)}</div></div>
          <div class="kv-item"><div class="kv-label">Roll No.</div><div class="kv-val mono">${esc(s.rollNo)}</div></div>
          <div class="kv-item"><div class="kv-label">Branch</div><div class="kv-val">${esc(s.branch)}</div></div>
          <div class="kv-item"><div class="kv-label">Email Address</div><div class="kv-val">${esc(s.email)}</div></div>
          <div class="kv-item"><div class="kv-label">Training Cycle - 1</div><div class="kv-val">${esc(s.cycle1)}</div></div>
          <div class="kv-item"><div class="kv-label">Training Cycle - 2</div><div class="kv-val">${esc(s.cycle2)}</div></div>
          <div class="kv-item"><div class="kv-label">Training Cycle - 3</div><div class="kv-val">${esc(s.cycle3)}</div></div>
          <div class="kv-item"><div class="kv-label">Current Status</div><div class="kv-val">${esc(s.status)}</div></div>
        </div>
      </div>

      <div class="card section-card">
        <div class="section-title">
          <span>CDC Assessments &amp; Performance</span>
        </div>
        <div class="kv-list">
          <div class="kv-item"><div class="kv-label">Coding Rank</div><div class="kv-val">${s.codingRankNum ? `#${esc(s.codingRank)}` : "-"}</div></div>
          <div class="kv-item"><div class="kv-label">Assessments AVG</div><div class="kv-val">${esc(s.assessmentsAvg)}</div></div>
          <div class="kv-item"><div class="kv-label">Odd Sem (TT-Att.)</div><div class="kv-val">${esc(s.oddAttendance)}</div></div>
          <div class="kv-item"><div class="kv-label">Even Sem (TT-Att.)</div><div class="kv-val">${esc(s.evenAttendance)}</div></div>
          <div class="kv-item"><div class="kv-label">CP Score (CDC Official)</div><div class="kv-val">${esc(s.cpScore)}</div></div>
          <div class="kv-item"><div class="kv-label">CP Score (DOOM-DOOM)</div><div class="kv-val" id="profileDoomCpVal"><span class="muted">Calculating...</span></div></div>
          <div class="kv-item"><div class="kv-label">Comm. Score</div><div class="kv-val">${esc(s.commScore)}</div></div>
        </div>
        <div class="assessment-bars">${assessmentBarsHtml}</div>
      </div>
    </div>

    <div id="codingProfilesSlot"></div>
  `;

  document.getElementById("generateProfileReportBtn").addEventListener("click", () => {
    generateDoomReport("profile", [s.rollNo], "doomProfileReportSlot", "generateProfileReportBtn");
  });
  document.getElementById("refreshLiveCdcBtn").addEventListener("click", () => openStudent(s.rollNo, true));
  document.getElementById("refreshCodingBtn").addEventListener("click", () => loadStudentCoding(s.rollNo, true));
  document.getElementById("profileCompareBtn").addEventListener("click", () => addToCompare(s));
  updateDoomContextLabel();
  renderCodingProfilesSection();
}

function renderDistRows(entries, colorFn) {
  const maxVal = Math.max(1, ...entries.map(([, v]) => v));
  return `
    <div class="dist-list">
      ${entries
        .map(([label, val]) => {
          const w = Math.round((val / maxVal) * 100);
          return `
            <div class="dist-row">
              <span class="dist-label" title="${esc(label)}">${esc(label)}</span>
              <div class="dist-track"><div class="dist-fill ${colorFn(label)}" style="width:${w}%"></div></div>
              <span class="dist-val">${val}</span>
            </div>
          `;
        })
        .join("")}
    </div>
  `;
}

function formatCpDeltaHtml(doomNum, cdcNum) {
  if (doomNum == null || cdcNum == null) return "";
  const diff = +(doomNum - cdcNum).toFixed(2);
  if (Math.abs(diff) < 0.01) {
    return `<span class="doom-cp-delta is-flat">Matches CDC</span>`;
  }
  const sign = diff > 0 ? "+" : "";
  const cls = diff > 0 ? "is-up" : "is-down";
  return `<span class="doom-cp-delta ${cls}">${sign}${diff.toFixed(2)}% vs CDC</span>`;
}

function updateProfileDoomCpSummary(bd, stu) {
  const el = document.getElementById("profileDoomCpVal");
  if (!el) return;
  if (!bd) {
    el.innerHTML = `<span class="muted">-</span>`;
    return;
  }
  const deltaHtml = formatCpDeltaHtml(bd.doomCpScoreNum, stu?.cpScoreNum);
  el.innerHTML = `${esc(bd.doomCpScore)} ${deltaHtml}`;
}

function renderDoomScoreCard(bd, stu) {
  if (!bd) return "";
  const plats = [
    { key: "codeforces", name: "Codeforces", scoreKey: "S_CF", platCls: "is-codeforces" },
    { key: "codechef", name: "CodeChef", scoreKey: "S_CC", platCls: "is-codechef" },
    { key: "leetcode", name: "LeetCode", scoreKey: "S_LC", platCls: "is-leetcode" },
  ];
  const deltaHtml = formatCpDeltaHtml(bd.doomCpScoreNum, stu?.cpScoreNum);

  return `
    <div class="card doom-cp-card" id="doomCpBreakdownCard">
      <div class="doom-cp-head">
        <div class="doom-cp-title">
          <div class="doom-avatar"><img class="doom-avatar-img" src="/static/doom_doom_mascot.png" alt="DOOM-DOOM"></div>
          <div>
            <h3>CP Score by DOOM-DOOM (Scoring Guide 15 / 25 / 60)</h3>
            <div class="muted">Live calculation from Codeforces, CodeChef &amp; LeetCode per official CDC formula</div>
          </div>
        </div>
        <div class="doom-cp-badges">
          <span class="doom-cp-pill">CDC Website: <strong>${esc(stu?.cpScore || "-")}</strong></span>
          <span class="doom-cp-pill is-doom">DOOM-DOOM: <strong>${esc(bd.doomCpScore)}</strong> ${deltaHtml}</span>
        </div>
      </div>

      <div class="doom-cp-plat-grid">
        ${plats
          .map((p) => {
            const info = (bd.platforms && bd.platforms[p.key]) || {};
            const sVal = info[p.scoreKey] ?? 0;
            const eligBadge = info.eligible
              ? `<span class="status-pill status-pro">${esc(info.weightLabel || "Eligible")}</span>`
              : `<span class="status-pill status-warn">Ineligible (0%)</span>`;
            const note = info.eligible
              ? `Contest (60%): ${info.contestScore ?? 0} · Problem (40%): ${info.problemScore ?? 0}`
              : (info.missing && info.missing.length ? info.missing.join(", ") : `Status: ${info.reason || "unavailable"}`);
            return `
              <div class="doom-cp-plat-box">
                <div class="doom-cp-plat-top">
                  <span class="contest-plat-badge ${p.platCls}">${esc(p.name)}</span>
                  ${eligBadge}
                </div>
                <div class="doom-cp-plat-score">${esc(p.scoreKey)} = ${sVal}</div>
                <div class="doom-cp-plat-meta">
                  <div>Solved: <strong>${info.solved ?? 0}</strong> · Contests: <strong>${info.contests ?? 0}</strong> · Eff. Rating: <strong>${info.effectiveRating ?? "-"}</strong></div>
                  <div>${esc(note)}</div>
                </div>
              </div>
            `;
          })
          .join("")}
      </div>

      <div class="doom-cp-summary-strip">
        <div class="doom-cp-step">
          <div class="doom-cp-step-lbl">Primary Score</div>
          <div class="doom-cp-step-val">${bd.primaryScore}</div>
          <div class="doom-cp-step-sub">80% ${esc(bd.dominant80PercentPlatform)} / 10% / 10%</div>
        </div>
        <div class="doom-cp-step">
          <div class="doom-cp-step-lbl">Confidence</div>
          <div class="doom-cp-step-val">${bd.confidence}</div>
          <div class="doom-cp-step-sub">Eligible contest platforms</div>
        </div>
        <div class="doom-cp-step">
          <div class="doom-cp-step-lbl">Consistency (90d)</div>
          <div class="doom-cp-step-val">${bd.consistency}</div>
          <div class="doom-cp-step-sub">${bd.distinctActiveDays90 ?? 0} / 45 active days</div>
        </div>
        <div class="doom-cp-step">
          <div class="doom-cp-step-lbl">Gate × Bonus</div>
          <div class="doom-cp-step-val">${bd.gate} × ${bd.bonus}</div>
          <div class="doom-cp-step-sub">0.05×Conf + 0.05×Cons</div>
        </div>
        <div class="doom-cp-step">
          <div class="doom-cp-step-lbl">DOOM-DOOM CP Score</div>
          <div class="doom-cp-step-val">${esc(bd.doomCpScore)}</div>
          <div class="doom-cp-step-sub">0.90×Primary + Gate×Bonus</div>
        </div>
      </div>
    </div>
  `;
}

function renderCodingProfilesSection() {
  const slot = document.getElementById("codingProfilesSlot");
  if (!slot) return;
  if (!state.selectedCoding) {
    slot.innerHTML = `<div class="card empty-state"><p>Loading live LeetCode, Codeforces, and CodeChef details...</p></div>`;
    return;
  }

  const { leetcode: lc, codeforces: cf, codechef: cc, fetchedAt, fromCache } = state.selectedCoding;

  slot.innerHTML = `
    ${renderDoomScoreCard(state.selectedScoreBreakdown, state.selectedStudent)}
    <div class="coding-grid">
      ${renderLeetcodeCard(lc)}
      ${renderCodeforcesCard(cf)}
      ${renderCodechefCard(cc)}
    </div>
    <div class="sync-note">Coding profiles ${fromCache ? "served from cache" : "fetched live"} at <span class="mono">${esc(fetchedAt || "-")}</span></div>
  `;
}

function renderPlatformUnavailable(title, obj) {
  if (!obj || obj.status === "not_submitted") {
    return `
      <div class="card platform-card">
        <div class="platform-head"><h3>${esc(title)}</h3><span class="status-pill status-neutral">Not Submitted</span></div>
        <p class="muted">Student has not submitted a ${esc(title)} profile URL on the CDC portal.</p>
      </div>
    `;
  }
  return `
    <div class="card platform-card">
      <div class="platform-head">
        <div>
          <h3>${esc(title)}</h3>
          ${obj.url ? `<a class="handle-link" href="${esc(obj.url)}" target="_blank" rel="noopener noreferrer">${esc(obj.handle || obj.url)}</a>` : ""}
        </div>
        <span class="status-pill status-warn">${esc(obj.status === "not_found" ? "Not Found" : "Unavailable")}</span>
      </div>
      <p class="muted">${esc(obj.error || "Could not load profile details.")}</p>
    </div>
  `;
}

function renderLeetcodeCard(lc) {
  if (!lc || lc.status !== "ok") return renderPlatformUnavailable("LeetCode", lc);
  const rows = [
    ["Easy", lc.easy],
    ["Medium", lc.medium],
    ["Hard", lc.hard],
  ];
  const colorFn = (lbl) => (lbl === "Easy" ? "easy" : lbl === "Medium" ? "medium" : "hard");
  const tagsHtml = (lc.topTags || [])
    .map((t) => `<span class="tag-pill">${esc(t.tag)} (${t.count})</span>`)
    .join("");

  return `
    <div class="card platform-card">
      <div class="platform-head">
        <div>
          <h3>LeetCode</h3>
          <a class="handle-link" href="${esc(lc.url)}" target="_blank" rel="noopener noreferrer">@${esc(lc.handle)} ↗</a>
        </div>
        <span class="status-pill status-pro">Live</span>
      </div>
      <div class="stat-mini-grid">
        <div class="stat-mini"><div class="stat-mini-label">Contest Rating</div><div class="stat-mini-val">${lc.contestRating ?? "-"}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Total Solved</div><div class="stat-mini-val">${lc.totalSolved}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Active Days (1Y)</div><div class="stat-mini-val">${lc.activeDays ?? 0}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Max Streak (1Y)</div><div class="stat-mini-val">${lc.maxStreak ? `${lc.maxStreak}d` : "-"}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Contests</div><div class="stat-mini-val">${lc.contestsAttended}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Global Rank</div><div class="stat-mini-val">${lc.contestGlobalRanking ? `#${lc.contestGlobalRanking.toLocaleString()}` : lc.profileRanking ? `#${lc.profileRanking.toLocaleString()}` : "-"}</div></div>
      </div>
      <div class="subblock-title">Questions by Difficulty</div>
      ${renderDistRows(rows, colorFn)}
      ${tagsHtml ? `<div class="subblock-title">Top Topics</div><div class="tag-cloud">${tagsHtml}</div>` : ""}
    </div>
  `;
}

function renderCodeforcesCard(cf) {
  if (!cf || cf.status !== "ok") return renderPlatformUnavailable("Codeforces", cf);
  const ratingRows = Object.entries(cf.ratingBuckets || {});
  const divRows = Object.entries(cf.divisionBuckets || {}).filter(([, v]) => v > 0);
  const colorFn = (lbl) => {
    if (lbl.startsWith("Easy")) return "easy";
    if (lbl.startsWith("Medium")) return "medium";
    if (lbl.startsWith("Hard")) return "hard";
    if (lbl.startsWith("Very")) return "veryhard";
    return "neutral";
  };

  return `
    <div class="card platform-card">
      <div class="platform-head">
        <div>
          <h3>Codeforces</h3>
          <a class="handle-link" href="${esc(cf.url)}" target="_blank" rel="noopener noreferrer">${esc(cf.handle)} ↗</a>
        </div>
        <span class="status-pill status-ok">${esc(cf.rank)}</span>
      </div>
      <div class="stat-mini-grid">
        <div class="stat-mini"><div class="stat-mini-label">Contest Rating</div><div class="stat-mini-val">${cf.rating ?? "Unrated"}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Max Rating</div><div class="stat-mini-val">${cf.maxRating ?? "-"}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Total Solved</div><div class="stat-mini-val">${cf.totalSolved}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Active Days</div><div class="stat-mini-val">${cf.activeDays ?? 0}${cf.activeDays365 != null ? ` (${cf.activeDays365} in 1Y)` : ""}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Max Streak</div><div class="stat-mini-val">${cf.maxStreak ? `${cf.maxStreak}d` : "-"}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Contests</div><div class="stat-mini-val">${cf.contestsAttended}</div></div>
      </div>
      <div class="subblock-title">Solved by Problem Rating</div>
      ${renderDistRows(ratingRows, colorFn)}
      <div class="subblock-title">Solved by Contest Division</div>
      ${divRows.length ? renderDistRows(divRows, () => "div") : `<p class="muted">No solved contest problems recorded.</p>`}
    </div>
  `;
}

function renderCodechefCard(cc) {
  if (!cc || cc.status !== "ok") return renderPlatformUnavailable("CodeChef", cc);
  const rows = Object.entries(cc.ratingBuckets || {});
  const colorFn = (lbl) => {
    if (lbl.startsWith("Easy")) return "easy";
    if (lbl.startsWith("Med-Easy") || lbl.startsWith("Medium")) return "medium";
    if (lbl.startsWith("Hard")) return "hard";
    if (lbl.startsWith("Very")) return "veryhard";
    return "neutral";
  };

  return `
    <div class="card platform-card">
      <div class="platform-head">
        <div>
          <h3>CodeChef</h3>
          <a class="handle-link" href="${esc(cc.url)}" target="_blank" rel="noopener noreferrer">@${esc(cc.handle)} ↗</a>
        </div>
        <span class="status-pill status-warn">${esc(cc.stars || "-")}</span>
      </div>
      <div class="stat-mini-grid">
        <div class="stat-mini"><div class="stat-mini-label">Contest Rating</div><div class="stat-mini-val">${cc.rating ?? "-"}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Highest Rating</div><div class="stat-mini-val">${cc.maxRating ?? "-"}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Total Solved</div><div class="stat-mini-val">${cc.totalSolved}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Active Days</div><div class="stat-mini-val">${cc.activeDays ?? 0}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Max Streak</div><div class="stat-mini-val">${cc.maxStreak ? `${cc.maxStreak}d` : "-"}</div></div>
        <div class="stat-mini"><div class="stat-mini-label">Contests</div><div class="stat-mini-val">${cc.contestsAttended}</div></div>
      </div>
      <div class="subblock-title">Recent Solved by Problem Rating (${cc.analyzedSolvedCount} analyzed)</div>
      ${renderDistRows(rows, colorFn)}
      ${cc.globalRank ? `<p class="muted">Global Rank: #${cc.globalRank.toLocaleString()}${cc.countryRank ? ` · Country Rank: #${cc.countryRank.toLocaleString()}` : ""}</p>` : ""}
    </div>
  `;
}

/* Compare View */
async function renderCompareView(forceRefresh = false) {
  const chipsEl = document.getElementById("compareChips");
  const resEl = document.getElementById("compareResults");

  chipsEl.innerHTML = state.compareQueue
    .map(
      (s) => `
        <div class="student-chip">
          <span><strong>${esc(s.name)}</strong> <span class="mono">(${esc(s.rollNo)})</span> · ${esc(s.branch)}</span>
          <button type="button" class="chip-remove" data-remove-compare="${esc(s.rollNo)}" aria-label="Remove">&times;</button>
        </div>
      `
    )
    .join("");

  document.getElementById("compareSlotStatus").textContent = `${state.compareQueue.length} / 4 selected`;
  document.getElementById("refreshCompareBtn").disabled = state.compareQueue.length < 2;
  const cmpRepBtn = document.getElementById("generateCompareReportBtn");
  if (cmpRepBtn) cmpRepBtn.disabled = state.compareQueue.length < 2;
  if (!state.compareData) {
    const cmpSlot = document.getElementById("doomCompareReportSlot");
    if (cmpSlot) {
      cmpSlot.classList.add("hidden");
      cmpSlot.innerHTML = "";
    }
  }
  updateDoomContextLabel();

  if (state.compareQueue.length < 2) {
    resEl.innerHTML = `
      <div class="card empty-state">
        <h2>Select ${2 - state.compareQueue.length} More Student${state.compareQueue.length === 1 ? "" : "s"}</h2>
        <p>Add 2 to 4 students by entering their Roll No. or Name above (or clicking <strong>+ Compare</strong> in the Leaderboard).</p>
      </div>
    `;
    return;
  }

  if (!forceRefresh && state.compareData && state.compareData.count === state.compareQueue.length) {
    drawCompareMatrix(state.compareData.items);
    return;
  }

  resEl.innerHTML = `<div class="card empty-state"><p>Fetching live CDC &amp; coding profile comparison for ${state.compareQueue.length} students...</p></div>`;
  try {
    const data = await apiJson("/api/compare", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        rolls: state.compareQueue.map((s) => s.rollNo),
        refresh: forceRefresh,
      }),
    });
    state.compareData = data;
    drawCompareMatrix(data.items);
    if (forceRefresh) showToast("Comparison refreshed live.");
  } catch (err) {
    resEl.innerHTML = `<div class="card empty-state"><p>Comparison failed: ${esc(err.message)}</p></div>`;
  }
}

function drawCompareMatrix(items) {
  const resEl = document.getElementById("compareResults");
  const n = items.length;

  const sections = [
    {
      title: "CDC Profile & Ranking",
      rows: [
        { label: "Roll No.", val: (it) => it.student.rollNo, mono: true },
        { label: "Branch", val: (it) => it.student.branch },
        { label: "Current Status", val: (it) => it.student.status },
        { label: "Coding Rank", val: (it) => (it.student.codingRankNum ? `#${it.student.codingRank}` : "-"), num: (it) => it.student.codingRankNum, best: "min" },
        { label: "Branch Rank", val: (it) => (it.student.branchRank ? `#${it.student.branchRank} / ${it.student.branchRankedTotal}` : "-"), num: (it) => it.student.branchRank, best: "min" },
        { label: "Batch Percentile", val: (it) => (it.student.percentile !== null ? `${it.student.percentile}%` : "-"), num: (it) => it.student.percentile, best: "max" },
      ],
    },
    {
      title: "CDC Assessments & Attendance",
      rows: [
        { label: "Assessments AVG", val: (it) => it.student.assessmentsAvg, num: (it) => it.student.assessmentsAvgNum, best: "max" },
        { label: "Assessment 1, 2, 3", val: (it) => it.student.assessment1 },
        { label: "Assessment 4, 5, 6", val: (it) => it.student.assessment2 },
        { label: "Odd Sem (TT-Att.)", val: (it) => it.student.oddAttendance, num: (it) => it.student.oddAttendanceNum, best: "max" },
        { label: "Even Sem (TT-Att.)", val: (it) => it.student.evenAttendance, num: (it) => it.student.evenAttendanceNum, best: "max" },
        { label: "CP Score (CDC Official)", val: (it) => it.student.cpScore, num: (it) => it.student.cpScoreNum, best: "max" },
        { label: "CP Score (DOOM-DOOM Live)", val: (it) => it.scoreBreakdown?.doomCpScore ?? "-", num: (it) => it.scoreBreakdown?.doomCpScoreNum ?? null, best: "max" },
        { label: "Primary Score (80/10/10)", val: (it) => (it.scoreBreakdown ? `${it.scoreBreakdown.primaryScore}` : "-"), num: (it) => it.scoreBreakdown?.primaryScore ?? null, best: "max" },
        { label: "Platform Confidence", val: (it) => (it.scoreBreakdown ? `${it.scoreBreakdown.confidence}` : "-"), num: (it) => it.scoreBreakdown?.confidence ?? null, best: "max" },
        { label: "Consistency (90d)", val: (it) => (it.scoreBreakdown ? `${it.scoreBreakdown.consistency} (${it.scoreBreakdown.distinctActiveDays90}d)` : "-"), num: (it) => it.scoreBreakdown?.consistency ?? null, best: "max" },
        { label: "Comm. Score", val: (it) => it.student.commScore, num: (it) => it.student.commScoreNum, best: "max" },
        { label: "Training Cycle 1 / 2 / 3", val: (it) => `${it.student.cycle1} | ${it.student.cycle2} | ${it.student.cycle3}` },
      ],
    },
    {
      title: "LeetCode (Real-Time)",
      rows: [
        {
          label: "Profile Link",
          html: (it) => {
            const lc = it.coding.leetcode;
            const u = validUrl(lc?.url || it.student.leetcodeUrl);
            if (lc?.status === "ok" && u) return `<a class="handle-link" href="${esc(u)}" target="_blank" rel="noopener noreferrer">@${esc(lc.handle)} ↗</a>`;
            if (u) return `<a class="handle-link" href="${esc(u)}" target="_blank" rel="noopener noreferrer">Open Profile ↗</a>`;
            return "Not Submitted";
          },
        },
        { label: "Contest Rating", val: (it) => it.coding.leetcode?.contestRating ?? "-", num: (it) => it.coding.leetcode?.contestRating ?? null, best: "max" },
        { label: "Contests Attended", val: (it) => it.coding.leetcode?.contestsAttended ?? "-", num: (it) => it.coding.leetcode?.contestsAttended ?? null, best: "max" },
        { label: "Active Days (1Y)", val: (it) => it.coding.leetcode?.activeDays ?? "-", num: (it) => it.coding.leetcode?.activeDays ?? null, best: "max" },
        { label: "Total Solved", val: (it) => it.coding.leetcode?.totalSolved ?? "-", num: (it) => it.coding.leetcode?.totalSolved ?? null, best: "max" },
        { label: "Easy Solved", val: (it) => it.coding.leetcode?.easy ?? "-", num: (it) => it.coding.leetcode?.easy ?? null, best: "max" },
        { label: "Medium Solved", val: (it) => it.coding.leetcode?.medium ?? "-", num: (it) => it.coding.leetcode?.medium ?? null, best: "max" },
        { label: "Hard Solved", val: (it) => it.coding.leetcode?.hard ?? "-", num: (it) => it.coding.leetcode?.hard ?? null, best: "max" },
      ],
    },
    {
      title: "Codeforces (Real-Time)",
      rows: [
        {
          label: "Profile Link & Rank",
          html: (it) => {
            const cf = it.coding.codeforces;
            const u = validUrl(cf?.url || it.student.codeforcesUrl);
            if (cf?.status === "ok" && u) return `<a class="handle-link" href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(cf.handle)} ↗</a> <span class="muted">(${esc(cf.rank)})</span>`;
            if (u) return `<a class="handle-link" href="${esc(u)}" target="_blank" rel="noopener noreferrer">Open Profile ↗</a>`;
            return "Not Submitted";
          },
        },
        { label: "Contest Rating", val: (it) => it.coding.codeforces?.rating ?? "-", num: (it) => it.coding.codeforces?.rating ?? null, best: "max" },
        { label: "Max Rating", val: (it) => it.coding.codeforces?.maxRating ?? "-", num: (it) => it.coding.codeforces?.maxRating ?? null, best: "max" },
        { label: "Active Days", val: (it) => it.coding.codeforces?.activeDays ?? "-", num: (it) => it.coding.codeforces?.activeDays ?? null, best: "max" },
        { label: "Total Solved", val: (it) => it.coding.codeforces?.totalSolved ?? "-", num: (it) => it.coding.codeforces?.totalSolved ?? null, best: "max" },
        { label: "Easy (800-1100)", val: (it) => it.coding.codeforces?.ratingBuckets?.["Easy (800-1100)"] ?? "-", num: (it) => it.coding.codeforces?.ratingBuckets?.["Easy (800-1100)"] ?? null, best: "max" },
        { label: "Medium (1200-1500)", val: (it) => it.coding.codeforces?.ratingBuckets?.["Medium (1200-1500)"] ?? "-", num: (it) => it.coding.codeforces?.ratingBuckets?.["Medium (1200-1500)"] ?? null, best: "max" },
        { label: "Hard (1600-1900)", val: (it) => it.coding.codeforces?.ratingBuckets?.["Hard (1600-1900)"] ?? "-", num: (it) => it.coding.codeforces?.ratingBuckets?.["Hard (1600-1900)"] ?? null, best: "max" },
        { label: "Very Hard (2000+)", val: (it) => it.coding.codeforces?.ratingBuckets?.["Very Hard (2000+)"] ?? "-", num: (it) => it.coding.codeforces?.ratingBuckets?.["Very Hard (2000+)"] ?? null, best: "max" },
        { label: "By Division (1/2/3/4/Edu)", val: (it) => {
          const d = it.coding.codeforces?.divisionBuckets;
          if (!d) return "-";
          return `D1:${d["Div. 1"] || 0} · D2:${d["Div. 2"] || 0} · D3:${d["Div. 3"] || 0} · D4:${d["Div. 4"] || 0} · Edu:${d["Educational"] || 0}`;
        }},
      ],
    },
    {
      title: "CodeChef (Real-Time)",
      rows: [
        {
          label: "Profile Link & Stars",
          html: (it) => {
            const cc = it.coding.codechef;
            const u = validUrl(cc?.url || it.student.codechefUrl);
            if (cc?.status === "ok" && u) return `<a class="handle-link" href="${esc(u)}" target="_blank" rel="noopener noreferrer">@${esc(cc.handle)} ↗</a> <span class="muted">(${esc(cc.stars)})</span>`;
            if (u) return `<a class="handle-link" href="${esc(u)}" target="_blank" rel="noopener noreferrer">Open Profile ↗</a>`;
            return "Not Submitted";
          },
        },
        { label: "Contest Rating", val: (it) => it.coding.codechef?.rating ?? "-", num: (it) => it.coding.codechef?.rating ?? null, best: "max" },
        { label: "Highest Rating", val: (it) => it.coding.codechef?.maxRating ?? "-", num: (it) => it.coding.codechef?.maxRating ?? null, best: "max" },
        { label: "Active Days", val: (it) => it.coding.codechef?.activeDays ?? "-", num: (it) => it.coding.codechef?.activeDays ?? null, best: "max" },
        { label: "Total Solved", val: (it) => it.coding.codechef?.totalSolved ?? "-", num: (it) => it.coding.codechef?.totalSolved ?? null, best: "max" },
        { label: "Easy (<1200)", val: (it) => it.coding.codechef?.ratingBuckets?.["Easy (<1200)"] ?? "-", num: (it) => it.coding.codechef?.ratingBuckets?.["Easy (<1200)"] ?? null, best: "max" },
        { label: "Med-Easy (1200-1499)", val: (it) => it.coding.codechef?.ratingBuckets?.["Med-Easy (1200-1499)"] ?? "-", num: (it) => it.coding.codechef?.ratingBuckets?.["Med-Easy (1200-1499)"] ?? null, best: "max" },
        { label: "Medium (1500-1799)", val: (it) => it.coding.codechef?.ratingBuckets?.["Medium (1500-1799)"] ?? "-", num: (it) => it.coding.codechef?.ratingBuckets?.["Medium (1500-1799)"] ?? null, best: "max" },
        { label: "Hard+ (1800+)", val: (it) => {
          const b = it.coding.codechef?.ratingBuckets;
          if (!b) return "-";
          return (b["Hard (1800-2099)"] || 0) + (b["Very Hard (2100+)"] || 0);
        }, num: (it) => {
          const b = it.coding.codechef?.ratingBuckets;
          if (!b) return null;
          return (b["Hard (1800-2099)"] || 0) + (b["Very Hard (2100+)"] || 0);
        }, best: "max" },
      ],
    },
  ];

  // Visual chart blocks
  const visualMetrics = [
    { title: "Assessments AVG", getVal: (it) => it.student.assessmentsAvgNum, fmt: (v) => v.toFixed(1), cls: "medium" },
    { title: "CP Score — CDC Official (%)", getVal: (it) => it.student.cpScoreNum, fmt: (v) => `${v.toFixed(2)}%`, cls: "div" },
    { title: "CP Score — DOOM-DOOM Live (%)", getVal: (it) => it.scoreBreakdown?.doomCpScoreNum ?? null, fmt: (v) => `${v.toFixed(2)}%`, cls: "easy" },
    { title: "LeetCode Total Solved", getVal: (it) => it.coding.leetcode?.totalSolved ?? null, fmt: (v) => String(v), cls: "easy" },
    {
      title: "Total Active Days (LC + CF + CC)",
      getVal: (it) => {
        const lcD = it.coding.leetcode?.activeDays;
        const cfD = it.coding.codeforces?.activeDays;
        const ccD = it.coding.codechef?.activeDays;
        if (lcD == null && cfD == null && ccD == null) return null;
        return (lcD || 0) + (cfD || 0) + (ccD || 0);
      },
      fmt: (v) => `${v}d`,
      cls: "veryhard",
    },
  ];

  const visualHtml = `
    <div class="visual-compare-grid">
      ${visualMetrics
        .map((vm) => {
          const vals = items.map((it) => vm.getVal(it) || 0);
          const maxV = Math.max(1, ...vals);
          return `
            <div class="card visual-compare-card">
              <h3>${esc(vm.title)}</h3>
              <div class="dist-list">
                ${items
                  .map((it) => {
                    const v = vm.getVal(it);
                    const pct = v !== null ? Math.round((v / maxV) * 100) : 0;
                    return `
                      <div class="dist-row">
                        <span class="dist-label">${esc(it.student.name)}</span>
                        <div class="dist-track"><div class="dist-fill ${vm.cls}" style="width:${pct}%"></div></div>
                        <span class="dist-val">${v !== null ? esc(vm.fmt(v)) : "-"}</span>
                      </div>
                    `;
                  })
                  .join("")}
              </div>
            </div>
          `;
        })
        .join("")}
    </div>
  `;

  const tableHeaderCols = items
    .map(
      (it) => `
        <th>
          <div style="font-size:14px;font-weight:750;color:var(--text)">${esc(it.student.name)}</div>
          <div class="mono" style="font-size:12px;color:var(--text-muted)">${esc(it.student.rollNo)} · ${esc(it.student.branch)}</div>
        </th>
      `
    )
    .join("");

  const tableBodyHtml = sections
    .map((sec) => {
      const secRow = `<tr class="compare-section-row"><td colspan="${n + 1}">${esc(sec.title)}</td></tr>`;
      const rowsHtml = sec.rows
        .map((row) => {
          let bestVal = null;
          if (row.num && row.best) {
            const nums = items.map(row.num).filter((v) => v !== null && v !== undefined);
            if (nums.length > 0) {
              bestVal = row.best === "min" ? Math.min(...nums) : Math.max(...nums);
            }
          }
          const cells = items
            .map((it) => {
              const displayHtml = row.html ? row.html(it) : esc(row.val(it));
              const numeric = row.num ? row.num(it) : null;
              const isBest = bestVal !== null && numeric !== null && numeric === bestVal && items.length > 1;
              return `<td class="compare-val-cell ${row.mono ? "mono" : ""} ${isBest ? "is-best" : ""}">${displayHtml}${isBest ? `<span class="best-badge">Best</span>` : ""}</td>`;
            })
            .join("");
          return `<tr><td class="compare-metric-col">${esc(row.label)}</td>${cells}</tr>`;
        })
        .join("");
      return secRow + rowsHtml;
    })
    .join("");

  resEl.innerHTML = `
    ${visualHtml}
    <div class="card compare-table-card">
      <div class="table-wrap">
        <table class="compare-table">
          <thead>
            <tr>
              <th class="compare-metric-col">Metric</th>
              ${tableHeaderCols}
            </tr>
          </thead>
          <tbody>${tableBodyHtml}</tbody>
        </table>
      </div>
    </div>
  `;
}

/* Batch Analytics */
function renderAnalytics() {
  const data = state.overview;
  if (!data) return;
  const container = document.getElementById("analyticsContent");
  const maxStatus = Math.max(1, ...data.statuses.map((s) => s.count));

  container.innerHTML = `
    <div class="card section-card">
      <div class="section-title"><span>Branch-Wise CDC Summary</span></div>
      <div class="table-wrap">
        <table class="data-table" style="min-width:680px">
          <thead>
            <tr>
              <th>Branch</th>
              <th class="col-right">Students</th>
              <th class="col-right">Ranked</th>
              <th class="col-center">Best Coding Rank</th>
              <th class="col-right">Avg Assessments</th>
              <th class="col-right">Avg CP Score</th>
              <th class="col-right">Avg Odd Att.</th>
            </tr>
          </thead>
          <tbody>
            ${data.branches
              .map(
                (b) => `
                  <tr onclick="filterByBranch('${esc(b.branch)}')">
                    <td><span class="branch-pill">${esc(b.branch)}</span></td>
                    <td class="col-right num">${b.total}</td>
                    <td class="col-right num">${b.ranked}</td>
                    <td class="col-center num">${b.bestRank ? `#${b.bestRank}` : "-"}</td>
                    <td class="col-right num">${b.avgAssessment ?? "-"}</td>
                    <td class="col-right num">${b.avgCpScore != null ? `${b.avgCpScore}%` : "-"}</td>
                    <td class="col-right num">${b.avgAttendance != null ? `${b.avgAttendance}%` : "-"}</td>
                  </tr>
                `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>

    <div class="card section-card">
      <div class="section-title"><span>Current CDC Status Distribution</span></div>
      <div class="dist-list">
        ${data.statuses
          .map((s) => {
            const w = Math.round((s.count / maxStatus) * 100);
            const pct = ((s.count / data.totalStudents) * 100).toFixed(1);
            return `
              <div class="status-dist-row">
                <span class="dist-label">${esc(s.status)}</span>
                <div class="dist-track"><div class="dist-fill" style="width:${w}%"></div></div>
                <span class="dist-val">${s.count} (${pct}%)</span>
              </div>
            `;
          })
          .join("")}
      </div>
    </div>
  `;
}

window.filterByBranch = function (branch) {
  state.branch = branch;
  state.page = 1;
  document.getElementById("branchFilter").value = branch;
  switchTab("leaderboard");
  loadLeaderboard();
};

/* Autocomplete Helper */
function setupAutocomplete(inputEl, dropdownEl, onSelectStudent) {
  let timer = null;
  inputEl.addEventListener("input", () => {
    clearTimeout(timer);
    const q = inputEl.value.trim();
    if (!q) {
      dropdownEl.classList.add("hidden");
      dropdownEl.innerHTML = "";
      return;
    }
    timer = setTimeout(async () => {
      const latestQ = inputEl.value.trim();
      if (!latestQ) return;
      try {
        const res = await apiJson(`/api/students?q=${encodeURIComponent(latestQ)}&limit=8`);
        let html = res.items
          .map(
            (s) => `
              <div class="ac-item" data-ac-roll="${esc(s.rollNo)}">
                <div class="ac-main">
                  <div class="ac-name">${esc(s.name)}</div>
                  <div class="ac-sub"><span class="mono">${esc(s.rollNo)}</span> · ${esc(s.branch)} · Rank ${s.codingRankNum ? `#${s.codingRank}` : "-"}</div>
                </div>
                <div class="ac-actions">
                  <span class="status-pill ${statusClass(s.status)}">${esc(s.status)}</span>
                </div>
              </div>
            `
          )
          .join("");

        if (res.items.length === 0 && /^\d{6,}$/.test(q)) {
          html = `
            <div class="ac-item" data-ac-live="${esc(q)}">
              <div class="ac-main">
                <div class="ac-name">Fetch Roll No. ${esc(q)} live from CDC</div>
                <div class="ac-sub">Not in local cache — query the CDC page directly</div>
              </div>
            </div>
          `;
        } else if (!html) {
          html = `<div class="ac-item"><div class="ac-sub">No matching students found</div></div>`;
        }

        dropdownEl.innerHTML = html;
        dropdownEl.classList.remove("hidden");

        dropdownEl.querySelectorAll("[data-ac-roll]").forEach((el) => {
          el.addEventListener("click", () => {
            const r = el.getAttribute("data-ac-roll");
            const found = res.items.find((x) => x.rollNo === r);
            dropdownEl.classList.add("hidden");
            inputEl.value = "";
            if (found) onSelectStudent(found, false);
          });
        });

        dropdownEl.querySelectorAll("[data-ac-live]").forEach((el) => {
          el.addEventListener("click", () => {
            const r = el.getAttribute("data-ac-live");
            dropdownEl.classList.add("hidden");
            inputEl.value = "";
            onSelectStudent({ rollNo: r, name: r, branch: "-" }, true);
          });
        });
      } catch (_) {}
    }, 180);
  });

  document.addEventListener("click", (e) => {
    if (!dropdownEl.contains(e.target) && e.target !== inputEl) {
      dropdownEl.classList.add("hidden");
    }
  });
}

/* Event Bindings */
function init() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("brandHome").addEventListener("click", () => switchTab("leaderboard"));

  let tableSearchTimer = null;
  document.getElementById("tableSearch").addEventListener("input", (e) => {
    clearTimeout(tableSearchTimer);
    tableSearchTimer = setTimeout(() => {
      state.q = e.target.value;
      state.page = 1;
      loadLeaderboard();
    }, 200);
  });

  document.getElementById("branchFilter").addEventListener("change", (e) => {
    state.branch = e.target.value;
    state.page = 1;
    loadLeaderboard();
  });

  document.getElementById("statusFilter").addEventListener("change", (e) => {
    state.status = e.target.value;
    state.page = 1;
    loadLeaderboard();
  });

  document.getElementById("sortBy").addEventListener("change", (e) => {
    const val = e.target.value;
    state.sortBy = val;
    const defaultOrder = ["assessmentsAvg", "cpScore", "commScore", "oddAttendance"].includes(val) ? "desc" : "asc";
    state.sortOrder = defaultOrder;
    const orderEl = document.getElementById("sortOrder");
    if (orderEl) orderEl.value = defaultOrder;
    state.page = 1;
    loadLeaderboard();
  });

  document.getElementById("sortOrder").addEventListener("change", (e) => {
    state.sortOrder = e.target.value;
    state.page = 1;
    loadLeaderboard();
  });

  document.getElementById("rankedOnlyToggle").addEventListener("change", (e) => {
    state.rankedOnly = e.target.checked;
    state.page = 1;
    loadLeaderboard();
  });

  document.getElementById("resetFiltersBtn").addEventListener("click", () => {
    state.q = "";
    state.branch = "ALL";
    state.status = "ALL";
    state.rankedOnly = false;
    state.sortBy = "codingRank";
    state.sortOrder = "asc";
    state.page = 1;
    document.getElementById("tableSearch").value = "";
    document.getElementById("branchFilter").value = "ALL";
    document.getElementById("statusFilter").value = "ALL";
    document.getElementById("rankedOnlyToggle").checked = false;
    document.getElementById("sortBy").value = "codingRank";
    document.getElementById("sortOrder").value = "asc";
    loadLeaderboard();
  });

  document.getElementById("prevPageBtn").addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      loadLeaderboard();
    }
  });

  document.getElementById("nextPageBtn").addEventListener("click", () => {
    if (state.page < state.totalPages) {
      state.page += 1;
      loadLeaderboard();
    }
  });

  function handleListClick(e) {
    if (e.target.closest("a.plat-link, .plat-link")) return;
    const cmpBtn = e.target.closest("[data-compare-roll]");
    if (cmpBtn) {
      e.stopPropagation();
      const roll = cmpBtn.getAttribute("data-compare-roll");
      const item = (state.lastLeaderboardItems || []).find((x) => x.rollNo === roll);
      if (item) addToCompare(item);
      return;
    }
    const viewBtn = e.target.closest("[data-view-roll]");
    if (viewBtn) {
      e.stopPropagation();
      openStudent(viewBtn.getAttribute("data-view-roll"), false);
      return;
    }
    const row = e.target.closest("[data-roll]");
    if (row) {
      openStudent(row.getAttribute("data-roll"), false);
    }
  }

  document.getElementById("leaderboardBody").addEventListener("click", handleListClick);
  const mobileListEl = document.getElementById("mobileLeaderboardList");
  if (mobileListEl) mobileListEl.addEventListener("click", handleListClick);

  document.getElementById("refreshLeaderboardBtn").addEventListener("click", async () => {
    const btn = document.getElementById("refreshLeaderboardBtn");
    btn.disabled = true;
    btn.textContent = "Refreshing...";
    try {
      await Promise.all([loadOverview(), loadLeaderboard()]);
      await startLiveCdcSync(true);
      showToast("Live CDC data sync started for leaderboard.");
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Refresh";
    }
  });

  async function runProfileSearch() {
    const inputEl = document.getElementById("profileSearchInput");
    const dropdownEl = document.getElementById("profileSearchDropdown");
    const q = inputEl.value.trim();
    if (!q) {
      showToast("Enter a student Roll No. or Name.");
      return;
    }
    dropdownEl.classList.add("hidden");
    try {
      const res = await apiJson(`/api/students?q=${encodeURIComponent(q)}&limit=1`);
      if (res.items && res.items.length > 0) {
        inputEl.value = "";
        openStudent(res.items[0].rollNo, false);
      } else if (/^\d{5,}$/.test(q)) {
        inputEl.value = "";
        openStudent(q, true);
      } else {
        showToast("No matching student found.");
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  document.getElementById("profileSearchBtn").addEventListener("click", runProfileSearch);
  document.getElementById("profileSearchInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runProfileSearch();
    }
  });

  document.getElementById("refreshProfilePageBtn").addEventListener("click", async () => {
    const btn = document.getElementById("refreshProfilePageBtn");
    btn.disabled = true;
    btn.textContent = "Refreshing...";
    try {
      if (state.selectedRoll) {
        await openStudent(state.selectedRoll, true, true);
      } else {
        await Promise.all([loadOverview(), loadLeaderboard()]);
        showToast("Student directory refreshed.");
      }
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Refresh";
    }
  });

  document.getElementById("refreshAnalyticsBtn").addEventListener("click", async () => {
    const btn = document.getElementById("refreshAnalyticsBtn");
    btn.disabled = true;
    btn.textContent = "Refreshing...";
    try {
      await loadOverview();
      renderAnalytics();
      await startLiveCdcSync(true);
      const note = document.getElementById("analyticsUpdatedNote");
      if (note) {
        note.textContent = `Live CDC sync started at ${new Date().toLocaleTimeString()} · ${state.overview.totalStudents} students`;
      }
      showToast("Batch analytics & live CDC sync started.");
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Refresh";
    }
  });

  setupAutocomplete(
    document.getElementById("globalSearchInput"),
    document.getElementById("globalSearchDropdown"),
    (stu, isLive) => openStudent(stu.rollNo, isLive)
  );

  setupAutocomplete(
    document.getElementById("profileSearchInput"),
    document.getElementById("profileSearchDropdown"),
    (stu, isLive) => openStudent(stu.rollNo, isLive)
  );

  setupAutocomplete(
    document.getElementById("compareSearchInput"),
    document.getElementById("compareSearchDropdown"),
    async (stu, isLive) => {
      if (isLive) {
        try {
          const resp = await apiJson(`/api/student/${encodeURIComponent(stu.rollNo)}?live=true`);
          addToCompare(resp.student);
        } catch (err) {
          showToast(err.message);
        }
      } else {
        addToCompare(stu);
      }
    }
  );

  document.getElementById("generateCompareReportBtn").addEventListener("click", () => {
    const rolls = state.compareQueue.map((s) => s.rollNo);
    generateDoomReport("compare", rolls, "doomCompareReportSlot", "generateCompareReportBtn");
  });
  document.getElementById("refreshCompareBtn").addEventListener("click", () => renderCompareView(true));
  document.getElementById("clearCompareBtn").addEventListener("click", clearCompare);
  document.getElementById("trayClearBtn").addEventListener("click", clearCompare);
  document.getElementById("trayGoBtn").addEventListener("click", () => switchTab("compare"));

  initDoom();

  document.getElementById("refreshContestsBtn").addEventListener("click", () => loadContests(true));
  document.getElementById("contestsPlatformFilter").addEventListener("click", (e) => {
    const pill = e.target.closest("[data-contest-plat]");
    if (!pill) return;
    state.contestsPlatform = pill.getAttribute("data-contest-plat");
    document.querySelectorAll("#contestsPlatformFilter .contest-pill-btn").forEach((b) => {
      b.classList.toggle("active", b === pill);
    });
    if (state.contestsData) renderContestsView();
  });

  document.addEventListener("click", (e) => {
    const rem = e.target.closest("[data-remove-compare]");
    if (rem) {
      removeFromCompare(rem.getAttribute("data-remove-compare"));
      return;
    }
    const rankJump = e.target.closest("[data-jump-rank]");
    if (rankJump) {
      const param = rankJump.getAttribute("data-jump-rank");
      const order = ["assessmentsAvg", "cpScore", "commScore", "oddAttendance"].includes(param) ? "desc" : "asc";
      state.sortBy = param;
      state.sortOrder = order;
      state.page = 1;
      document.getElementById("sortBy").value = param;
      document.getElementById("sortOrder").value = order;
      switchTab("leaderboard");
      loadLeaderboard();
    }
  });

  updateFloatingTray();
  updateDoomContextLabel();
  restoreFromHashAndSync();
}

function renderSyncPill(status) {
  const pill = document.getElementById("syncStatusPill");
  if (!pill || !status) return;
  if (status.running) {
    pill.classList.remove("hidden", "is-done");
    pill.innerHTML = `<span class="sync-dot"></span><span>Live CDC sync: ${status.processed || 0}/${status.total || 0}</span>`;
  } else if (status.lastCompletedAt) {
    pill.classList.remove("hidden");
    pill.classList.add("is-done");
    pill.innerHTML = `<span class="sync-dot"></span><span>Live CDC synced</span>`;
  } else if (status.error) {
    pill.classList.remove("hidden", "is-done");
    pill.textContent = "Live CDC sync paused";
  }
}

async function startLiveCdcSync(force = false) {
  const priorityRolls = (state.lastLeaderboardItems || []).slice(0, 20).map((s) => s.rollNo);
  try {
    const st = await apiJson("/api/sync/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force, priorityRolls }),
    });
    renderSyncPill(st);
    if (st.running) {
      state.lastSyncRefreshProcessed = st.processed || 0;
      ensureSyncPolling();
    }
  } catch (_) {}
}

function ensureSyncPolling() {
  if (state.syncPollTimer) return;
  state.syncPollTimer = setInterval(async () => {
    try {
      const st = await apiJson("/api/sync/status");
      renderSyncPill(st);
      const curProc = st.processed || 0;
      if (curProc - state.lastSyncRefreshProcessed >= 20 || !st.running) {
        state.lastSyncRefreshProcessed = curProc;
        await Promise.all([loadOverview(), loadLeaderboard()]);
        if (state.tab === "analytics" && state.overview) {
          renderAnalytics();
        }
      }
      if (!st.running) {
        clearInterval(state.syncPollTimer);
        state.syncPollTimer = null;
      }
    } catch (_) {
      clearInterval(state.syncPollTimer);
      state.syncPollTimer = null;
    }
  }, 3000);
}

async function restoreFromHashAndSync() {
  try {
    await loadOverview();
    await loadLeaderboard();
  } catch (err) {
    const msg = err && err.message ? err.message : "Failed to load student data.";
    document.getElementById("tableCountInfo").textContent = msg;
    document.getElementById("leaderboardBody").innerHTML = `<tr><td colspan="11" class="empty-cell">${esc(msg)} <button class="btn btn-primary btn-sm" type="button" onclick="location.reload()">Retry</button></td></tr>`;
  }

  const hash = window.location.hash || "";
  if (hash.startsWith("#profile=")) {
    const roll = decodeURIComponent(hash.slice("#profile=".length)).trim();
    if (roll) {
      await openStudent(roll, true, true);
      startLiveCdcSync(false);
      return;
    }
  } else if (hash.startsWith("#compare=")) {
    const rawRolls = decodeURIComponent(hash.slice("#compare=".length))
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
      .slice(0, 4);
    if (rawRolls.length > 0) {
      try {
        const stuList = await Promise.all(
          rawRolls.map((r) => apiJson(`/api/student/${encodeURIComponent(r)}?live=false`).then((d) => d.student))
        );
        state.compareQueue = stuList.map((s) => ({
          rollNo: s.rollNo,
          name: s.name,
          branch: s.branch,
          codingRank: s.codingRank,
        }));
        state.compareData = null;
        switchTab("compare", state.compareQueue.length >= 2);
        if (state.compareQueue.length >= 2) {
          await renderCompareView(true);
        }
        startLiveCdcSync(false);
        return;
      } catch (_) {}
    }
  } else if (hash === "#analytics") {
    switchTab("analytics");
  } else if (hash === "#contests") {
    switchTab("contests");
  }

  loadContests(false, true);
  startLiveCdcSync(false);
}

/* Upcoming Contests (LeetCode, CodeChef, Codeforces) */
function formatContestDuration(sec) {
  const mins = Math.round((Number(sec) || 0) / 60);
  if (mins <= 0) return "-";
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return h > 0 ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m`;
}

function formatContestCountdown(startEpoch, endEpoch) {
  const nowSec = Math.floor(Date.now() / 1000);
  if (startEpoch <= nowSec && endEpoch > nowSec) return "Live Now";
  const diff = Math.max(0, startEpoch - nowSec);
  const days = Math.floor(diff / 86400);
  const hours = Math.floor((diff % 86400) / 3600);
  const mins = Math.floor((diff % 3600) / 60);
  if (days > 0) return `In ${days}d ${hours}h`;
  if (hours > 0) return `In ${hours}h ${mins}m`;
  return `In ${Math.max(1, mins)}m`;
}

function formatContestStartTime(startEpoch) {
  const d = new Date(startEpoch * 1000);
  return d.toLocaleString(undefined, {
    weekday: "short",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function bucketizeContests(contests) {
  const now = new Date();
  const nowSec = Math.floor(now.getTime() / 1000);
  const endOfTodaySec = Math.floor(
    new Date(now.getFullYear(), now.getMonth(), now.getDate(), 23, 59, 59, 999).getTime() / 1000
  );
  const endOfWeekSec = Math.floor(
    new Date(now.getFullYear(), now.getMonth(), now.getDate() + 7, 23, 59, 59, 999).getTime() / 1000
  );

  const today = [];
  const thisWeek = [];
  const upcomingWeeks = [];

  for (const c of contests) {
    const startSec = Number(c.startEpoch || 0);
    const endSec = Number(c.endEpoch || startSec);
    if (endSec <= nowSec) continue;
    if (startSec <= endOfTodaySec) today.push(c);
    else if (startSec <= endOfWeekSec) thisWeek.push(c);
    else upcomingWeeks.push(c);
  }
  return { today, thisWeek, upcomingWeeks };
}

async function ensureContestsLoaded() {
  if (!state.contestsData) {
    await loadContests(false);
  } else {
    renderContestsView();
  }
}

async function loadContests(refresh = false, silent = false) {
  const btn = document.getElementById("refreshContestsBtn");
  const container = document.getElementById("contestsContent");
  if (!silent && btn) {
    btn.disabled = true;
    btn.textContent = "Refreshing...";
  }
  try {
    const data = await apiJson(`/api/contests?refresh=${refresh ? "true" : "false"}`);
    state.contestsData = data;
    const badge = document.getElementById("navContestsCount");
    if (badge) {
      badge.textContent = String(data.count || 0);
      badge.classList.toggle("hidden", !data.count);
    }
    renderContestsView();
    if (refresh && !silent) showToast(`Loaded ${data.count} upcoming contests.`);
  } catch (err) {
    if (!silent && container) {
      container.innerHTML = `<div class="card empty-state"><p>Could not load upcoming contests: ${esc(err.message)}</p></div>`;
    }
  } finally {
    if (!silent && btn) {
      btn.disabled = false;
      btn.textContent = "Refresh Contests";
    }
  }
}

function renderContestBucket(title, subtitle, items, emptyMsg) {
  return `
    <div class="card contests-bucket-card">
      <div class="contests-bucket-head">
        <div class="contests-bucket-title">
          <h3>${esc(title)}</h3>
          <span class="contests-bucket-count">${items.length}</span>
        </div>
        <span class="muted">${esc(subtitle)}</span>
      </div>
      ${
        items.length === 0
          ? `<p class="muted" style="margin:0">${esc(emptyMsg)}</p>`
          : `<div class="contest-grid">
              ${items
                .map(
                  (c) => `
                  <article class="contest-card">
                    <div class="contest-card-top">
                      <span class="contest-plat-badge is-${esc(c.platform)}">${esc(c.platformLabel)}${c.contestType ? ` · ${esc(c.contestType)}` : ""}</span>
                      <span class="contest-countdown">${esc(formatContestCountdown(c.startEpoch, c.endEpoch))}</span>
                    </div>
                    <div class="contest-name">${esc(c.name)}</div>
                    <div class="contest-card-foot">
                      <div class="contest-meta">
                        <span><strong>Starts:</strong> ${esc(formatContestStartTime(c.startEpoch))}</span>
                        <span><strong>Duration:</strong> ${esc(formatContestDuration(c.durationSeconds))}</span>
                      </div>
                      <a class="btn btn-outline-brand btn-sm" href="${esc(c.url)}" target="_blank" rel="noopener noreferrer">Open Contest ↗</a>
                    </div>
                  </article>
                `
                )
                .join("")}
            </div>`
      }
    </div>
  `;
}

function renderContestsView() {
  const data = state.contestsData;
  const kpiEl = document.getElementById("contestsKpiGrid");
  const contentEl = document.getElementById("contestsContent");
  const statusEl = document.getElementById("contestsPlatformStatus");
  const noteEl = document.getElementById("contestsUpdatedNote");
  if (!data || !contentEl) return;

  if (statusEl && data.platformStatus) {
    const labels = { leetcode: "LeetCode", codechef: "CodeChef", codeforces: "Codeforces" };
    statusEl.innerHTML = Object.entries(labels)
      .map(([k, lbl]) => {
        const st = data.platformStatus[k] || "unknown";
        const ok = st === "ok";
        return `<span class="contest-status-chip ${ok ? "is-ok" : "is-err"}" title="${esc(st)}">${esc(lbl)}: ${ok ? "Live" : "Unavailable"}</span>`;
      })
      .join("");
  }

  if (noteEl && data.fetchedAt) {
    noteEl.textContent = `Live schedules from LeetCode, CodeChef & Codeforces · Synced at ${data.fetchedAt}`;
  }

  const all = data.contests || [];
  const filtered = state.contestsPlatform === "ALL" ? all : all.filter((c) => c.platform === state.contestsPlatform);
  const buckets = bucketizeContests(filtered);

  if (kpiEl) {
    kpiEl.innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Today</div>
        <div class="kpi-value">${buckets.today.length}</div>
        <div class="kpi-sub">Starting before midnight</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">This Week</div>
        <div class="kpi-value">${buckets.thisWeek.length}</div>
        <div class="kpi-sub">Next 7 days after today</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Upcoming Weeks</div>
        <div class="kpi-value">${buckets.upcomingWeeks.length}</div>
        <div class="kpi-sub">Beyond 7 days ahead</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Total Listed</div>
        <div class="kpi-value">${filtered.length}</div>
        <div class="kpi-sub">${state.contestsPlatform === "ALL" ? "Across LC, CC & CF" : `Filtered: ${state.contestsPlatform}`}</div>
      </div>
    `;
  }

  contentEl.innerHTML = [
    renderContestBucket(
      "Today",
      "Contests starting today (local time)",
      buckets.today,
      "No coding contests scheduled for the rest of today."
    ),
    renderContestBucket(
      "This Week",
      "Contests scheduled over the next 7 days",
      buckets.thisWeek,
      "No additional contests scheduled within the next 7 days."
    ),
    renderContestBucket(
      "Upcoming Weeks",
      "Future contests scheduled beyond 7 days",
      buckets.upcomingWeeks,
      "No contests announced beyond 7 days yet."
    ),
  ].join("");
}

/* DOOM-DOOM AI Assistant & On-Demand Report Generator */
function normalizeMathTokens(text) {
  let out = String(text || "");
  for (let i = 0; i < 3; i++) {
    out = out.replace(/\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}/g, "($1) / ($2)");
    out = out.replace(/\\(?:text|textbf|textit|mathrm|mathbf|operatorname)\s*\{([^{}]*)\}/g, "$1");
  }
  out = out
    .replace(/\\left\b|\\right\b/g, "")
    .replace(/\\(?:times|cdot)\b/g, "×")
    .replace(/\\div\b/g, "÷")
    .replace(/\\(?:geq|ge)\b/g, "≥")
    .replace(/\\(?:leq|le)\b/g, "≤")
    .replace(/\\neq\b/g, "≠")
    .replace(/\\approx\b/g, "≈")
    .replace(/\\(?:rightarrow|longrightarrow|implies|to)\b/g, "→")
    .replace(/\\(max|min|clamp|log|sqrt)\b/g, "$1")
    .replace(/([A-Za-z])_\{([A-Za-z0-9]+)\}/g, "$1_$2")
    .replace(/\\([%&_#{}])/g, "$1")
    .replace(/\\[,;:!\s]/g, " ")
    .replace(/\\\(/g, "")
    .replace(/\\\)/g, "");
  // Unwrap inline $...$ math expressions (while preserving plain prices like $100)
  out = out.replace(/\$([^\n$]+?)\$/g, (full, inner) => {
    const trimmed = inner.trim();
    if (/^\d+(?:[.,]\d+)?$/.test(trimmed)) return full;
    if (/[\\=<>+\-×÷≥≤≠≈→_()]/.test(trimmed) || /^(?:max|min|clamp|S_|Total|Contest|Problem)/i.test(trimmed)) {
      return trimmed;
    }
    return full;
  });
  return out;
}

function renderMarkdown(md) {
  const raw = String(md || "");
  const lines = raw.replace(/\r\n/g, "\n").split("\n");
  let html = "";
  let inUl = false;
  let inOl = false;
  let inCode = false;
  let codeLines = [];
  let inDisplayMath = false;
  let displayMathLines = [];
  let tableRows = [];

  const formatInline = (text) => {
    const normalized = normalizeMathTokens(text);
    let safe = esc(normalized);
    safe = safe.replace(/&lt;br\s*\/?&gt;/gi, "<br>");
    safe = safe.replace(/`([^`]+)`/g, "<code>$1</code>");
    safe = safe.replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
    );
    safe = safe.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    // Only match italics when * is not surrounded by whitespace (avoids breaking multiplication a * b)
    safe = safe.replace(/(^|[\s(])\*([^\s*][^*]*?[^\s*])\*(?=[\s).,!?:;]|$)/g, "$1<em>$2</em>");
    return safe;
  };

  const closeLists = () => {
    if (inUl) { html += "</ul>"; inUl = false; }
    if (inOl) { html += "</ol>"; inOl = false; }
  };

  const flushTable = () => {
    if (!tableRows.length) return;
    const parseRow = (r) => r.replace(/^\|/, "").replace(/\|$/, "").split(/(?<!\\)\|/).map((c) => c.replace(/\\\|/g, "|").trim());
    const header = parseRow(tableRows[0]);
    let bodyStart = 1;
    if (tableRows.length > 1 && /^[\s|:-]+$/.test(tableRows[1])) {
      bodyStart = 2;
    }
    html += `<div class="doom-table-wrap"><table><thead><tr>${header.map((c) => `<th>${formatInline(c)}</th>`).join("")}</tr></thead><tbody>`;
    for (let i = bodyStart; i < tableRows.length; i++) {
      const cols = parseRow(tableRows[i]);
      html += `<tr>${cols.map((c) => `<td>${formatInline(c)}</td>`).join("")}</tr>`;
    }
    html += "</tbody></table></div>";
    tableRows = [];
  };

  for (const line of lines) {
    const trimmed = line.trim();

    if (/^```/.test(trimmed)) {
      flushTable();
      closeLists();
      if (inCode) {
        html += `<pre class="doom-code-block"><code>${esc(codeLines.join("\n"))}</code></pre>`;
        codeLines = [];
        inCode = false;
      } else {
        inCode = true;
      }
      continue;
    }
    if (inCode) {
      codeLines.push(line);
      continue;
    }

    // Handle $$...$$ display math blocks (single-line or multi-line)
    if (inDisplayMath) {
      if (trimmed.endsWith("$$")) {
        displayMathLines.push(trimmed.slice(0, -2).trim());
        const expr = normalizeMathTokens(displayMathLines.filter(Boolean).join(" "));
        html += `<div class="doom-formula">${esc(expr)}</div>`;
        displayMathLines = [];
        inDisplayMath = false;
      } else {
        displayMathLines.push(trimmed);
      }
      continue;
    }
    if (trimmed.startsWith("$$")) {
      flushTable();
      closeLists();
      const rest = trimmed.slice(2).trim();
      if (rest.endsWith("$$") && rest.length >= 2) {
        const expr = normalizeMathTokens(rest.slice(0, -2).trim());
        html += `<div class="doom-formula">${esc(expr)}</div>`;
      } else {
        inDisplayMath = true;
        displayMathLines = rest ? [rest] : [];
      }
      continue;
    }

    if (/^\|.*\|$/.test(trimmed)) {
      closeLists();
      tableRows.push(trimmed);
      continue;
    }
    flushTable();

    if (!trimmed) {
      closeLists();
      continue;
    }
    if (/^[-*_]{3,}$/.test(trimmed)) {
      closeLists();
      html += "<hr>";
      continue;
    }
    if (trimmed.startsWith("> ")) {
      closeLists();
      html += `<blockquote>${formatInline(trimmed.slice(2))}</blockquote>`;
      continue;
    }
    const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      closeLists();
      const lvl = Math.min(4, Math.max(2, hMatch[1].length + 1));
      html += `<h${lvl}>${formatInline(hMatch[2])}</h${lvl}>`;
      continue;
    }
    const ulMatch = trimmed.match(/^[-*•]\s+(.+)$/);
    if (ulMatch) {
      if (inOl) { html += "</ol>"; inOl = false; }
      if (!inUl) { html += "<ul>"; inUl = true; }
      html += `<li>${formatInline(ulMatch[1])}</li>`;
      continue;
    }
    const olMatch = trimmed.match(/^\d+[.)]\s+(.+)$/);
    if (olMatch) {
      if (inUl) { html += "</ul>"; inUl = false; }
      if (!inOl) { html += "<ol>"; inOl = true; }
      html += `<li>${formatInline(olMatch[1])}</li>`;
      continue;
    }
    closeLists();
    html += `<p>${formatInline(trimmed)}</p>`;
  }
  if (inCode && codeLines.length) {
    html += `<pre class="doom-code-block"><code>${esc(codeLines.join("\n"))}</code></pre>`;
  }
  if (inDisplayMath && displayMathLines.length) {
    html += `<div class="doom-formula">${esc(normalizeMathTokens(displayMathLines.join(" ")))}</div>`;
  }
  flushTable();
  closeLists();
  return html || `<p>${esc(normalizeMathTokens(raw))}</p>`;
}

function getCurrentDoomContext() {
  if (state.tab === "profile" && state.selectedStudent) {
    return {
      contextType: "profile",
      rolls: [state.selectedStudent.rollNo],
      label: `Viewing: ${state.selectedStudent.name} (${state.selectedStudent.rollNo})`,
    };
  }
  if (state.tab === "compare" && state.compareQueue.length > 0) {
    return {
      contextType: "compare",
      rolls: state.compareQueue.map((s) => s.rollNo),
      label: `Comparing ${state.compareQueue.length} student${state.compareQueue.length > 1 ? "s" : ""}`,
    };
  }
  if (state.tab === "contests") {
    return {
      contextType: "contests",
      rolls: [],
      label: "Upcoming Contests · LC, CC & CF",
    };
  }
  return {
    contextType: state.tab,
    rolls: [],
    label: "Batch 2028 · CDC AI Mentor",
  };
}

function updateDoomContextLabel() {
  const el = document.getElementById("doomContextLabel");
  if (!el) return;
  el.textContent = getCurrentDoomContext().label;
}

const DOOM_REPORT_BTN_HTML = `<img class="btn-mascot-icon" src="/static/doom_doom_mascot.png" alt="" aria-hidden="true"><span>Generate Report</span>`;

function buildDoomReportFilename(mode, rolls, ext) {
  const safeRolls = (rolls || [])
    .map((r) => String(r || "").replace(/[^a-zA-Z0-9_-]/g, ""))
    .filter(Boolean)
    .slice(0, 4);
  const slug = safeRolls.length ? safeRolls.join("-") : "student";
  const prefix = mode === "compare" ? "doom-doom-compare" : "doom-doom-report";
  return `${prefix}-${slug}.${ext}`;
}

function triggerBlobDownload(filename, content, mimeType) {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function buildStandaloneDoomReportHtml({ title, subtitle, renderedBodyHtml }) {
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>${esc(title)}</title>
  <style>
    :root { color-scheme: light; }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 28px 20px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      color: #1c1917;
      background: #f8f6f2;
      line-height: 1.6;
    }
    .sheet {
      max-width: 900px;
      margin: 0 auto;
      background: #ffffff;
      border: 1px solid #e7e2d8;
      border-top: 5px solid #15803d;
      border-radius: 12px;
      padding: 24px 28px;
    }
    .header {
      border-bottom: 1px solid #e7e2d8;
      padding-bottom: 14px;
      margin-bottom: 18px;
    }
    .badge {
      display: inline-block;
      padding: 2px 9px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      background: #dcfce7;
      color: #166534;
      margin-bottom: 6px;
    }
    h1 {
      margin: 0 0 4px;
      font-size: 21px;
      color: #0f172a;
    }
    .meta {
      font-size: 12.5px;
      color: #57534e;
    }
    h2, h3, h4 {
      color: #6b2737;
      margin: 16px 0 6px;
      line-height: 1.3;
    }
    h2 { font-size: 17px; }
    h3 { font-size: 15px; }
    h4 { font-size: 14px; }
    p { margin: 6px 0; }
    ul, ol { margin: 6px 0 10px; padding-left: 22px; }
    li { margin: 4px 0; }
    code {
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 12.5px;
      background: #f5f3ee;
      border: 1px solid #e7e2d8;
      padding: 1px 5px;
      border-radius: 4px;
    }
    hr {
      border: none;
      border-top: 1px solid #e7e2d8;
      margin: 14px 0;
    }
    .doom-table-wrap { overflow-x: auto; margin: 10px 0 14px; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td {
      border: 1px solid #e7e2d8;
      padding: 7px 10px;
      text-align: left;
      vertical-align: top;
    }
    th { background: #f5f3ee; font-weight: 700; }
    tr:nth-child(even) td { background: #fcfbf9; }
    .doom-formula {
      margin: 8px 0;
      padding: 8px 12px;
      border-radius: 8px;
      background: #faf8f5;
      border: 1px solid #e7e2d8;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 12.5px;
      white-space: pre-wrap;
    }
    blockquote {
      margin: 8px 0;
      padding: 6px 12px;
      border-left: 3px solid #15803d;
      background: #f0fdf4;
    }
    @media print {
      body { background: #ffffff; padding: 0; }
      .sheet { border: none; border-radius: 0; padding: 0; max-width: none; }
    }
  </style>
</head>
<body>
  <article class="sheet">
    <header class="header">
      <div class="badge">CDC Batch 2028 · DOOM-DOOM AI Mentor</div>
      <h1>${esc(title)}</h1>
      <div class="meta">${esc(subtitle)}</div>
    </header>
    <main>${renderedBodyHtml}</main>
  </article>
</body>
</html>`;
}

function printHtmlDocument(htmlDoc) {
  const frame = document.createElement("iframe");
  frame.style.position = "fixed";
  frame.style.right = "0";
  frame.style.bottom = "0";
  frame.style.width = "0";
  frame.style.height = "0";
  frame.style.border = "0";
  frame.setAttribute("aria-hidden", "true");
  document.body.appendChild(frame);

  const cleanup = () => {
    setTimeout(() => frame.remove(), 1000);
  };
  frame.onload = () => {
    try {
      frame.contentWindow.focus();
      frame.contentWindow.print();
    } catch (_) {
      showToast("Could not open print dialog.");
    } finally {
      cleanup();
    }
  };
  frame.srcdoc = htmlDoc;
}

async function generateDoomReport(mode, rolls, slotId, btnId) {
  const slot = document.getElementById(slotId);
  const btn = document.getElementById(btnId);
  if (!slot) return;

  slot.classList.remove("hidden");
  slot.innerHTML = `
    <div class="card doom-report-card">
      <div class="doom-report-head">
        <div class="doom-report-title">
          <div class="doom-avatar"><img class="doom-avatar-img is-animated" src="/static/doom_doom_mascot.png" alt="DOOM-DOOM"></div>
          <div>
            <strong>DOOM-DOOM Performance Report</strong>
            <div class="muted">Analyzing CDC scorecard, coding profiles &amp; priority action plan...</div>
          </div>
        </div>
      </div>
      <p class="muted">Generating report on demand...</p>
    </div>
  `;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Generating...";
  }

  try {
    const data = await apiJson("/api/doom/report", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode, rolls }),
    });
    const rawReport = data.report || "";
    const renderedReportHtml = renderMarkdown(rawReport);
    const reportTitle = `DOOM-DOOM ${mode === "compare" ? "Comparison" : "Personal"} Improvement Report`;
    const reportSubtitle = `Rolls: ${rolls.join(", ")} · Model: ${data.model || "gemini"} · Generated at ${data.generatedAt || ""}`;
    slot.innerHTML = `
      <div class="card doom-report-card">
        <div class="doom-report-head">
          <div class="doom-report-title">
            <div class="doom-avatar"><img class="doom-avatar-img" src="/static/doom_doom_mascot.png" alt="DOOM-DOOM"></div>
            <div>
              <strong>${esc(reportTitle)}</strong>
              <div class="muted">Model: <span class="mono">${esc(data.model || "gemini")}</span> · Generated at <span class="mono">${esc(data.generatedAt || "")}</span></div>
            </div>
          </div>
          <div class="doom-report-actions">
            <button class="btn btn-doom btn-sm" type="button" data-download-doom-html="1">Download HTML</button>
            <button class="btn btn-secondary btn-sm" type="button" data-download-doom-md="1">Download MD</button>
            <button class="btn btn-secondary btn-sm" type="button" data-print-doom-pdf="1">Save PDF</button>
            <button class="btn btn-secondary btn-sm" type="button" data-copy-doom-report="1">Copy</button>
            <button class="btn btn-secondary btn-sm" type="button" data-close-doom-report="${esc(slotId)}">Close</button>
          </div>
        </div>
        <div class="doom-markdown">${renderedReportHtml}</div>
      </div>
    `;
    const standaloneHtml = buildStandaloneDoomReportHtml({
      title: reportTitle,
      subtitle: reportSubtitle,
      renderedBodyHtml: renderedReportHtml,
    });
    const downloadHtmlBtn = slot.querySelector("[data-download-doom-html]");
    if (downloadHtmlBtn) {
      downloadHtmlBtn.addEventListener("click", () => {
        const fname = buildDoomReportFilename(mode, rolls, "html");
        triggerBlobDownload(fname, standaloneHtml, "text/html;charset=utf-8");
        showToast(`Downloaded ${fname}`);
      });
    }
    const downloadMdBtn = slot.querySelector("[data-download-doom-md]");
    if (downloadMdBtn) {
      downloadMdBtn.addEventListener("click", () => {
        const fname = buildDoomReportFilename(mode, rolls, "md");
        const mdContent = `# ${reportTitle}\n> ${reportSubtitle}\n\n${rawReport}\n`;
        triggerBlobDownload(fname, mdContent, "text/markdown;charset=utf-8");
        showToast(`Downloaded ${fname}`);
      });
    }
    const printPdfBtn = slot.querySelector("[data-print-doom-pdf]");
    if (printPdfBtn) {
      printPdfBtn.addEventListener("click", () => {
        printHtmlDocument(standaloneHtml);
      });
    }
    const copyBtn = slot.querySelector("[data-copy-doom-report]");
    if (copyBtn) {
      copyBtn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(rawReport);
          showToast("DOOM-DOOM report copied to clipboard.");
        } catch (_) {
          showToast("Could not copy to clipboard.");
        }
      });
    }
    const closeBtn = slot.querySelector("[data-close-doom-report]");
    if (closeBtn) {
      closeBtn.addEventListener("click", () => {
        slot.classList.add("hidden");
        slot.innerHTML = "";
      });
    }
  } catch (err) {
    slot.innerHTML = `
      <div class="card doom-report-card">
        <div class="doom-report-head">
          <div class="doom-report-title">
            <div class="doom-avatar"><img class="doom-avatar-img" src="/static/doom_doom_mascot.png" alt="DOOM-DOOM"></div>
            <div><strong>DOOM-DOOM Report Unavailable</strong></div>
          </div>
          <button class="btn btn-secondary btn-sm" type="button" data-close-doom-report="${esc(slotId)}">Close</button>
        </div>
        <div class="doom-error-box">${esc(err.message)}</div>
      </div>
    `;
    const closeBtn = slot.querySelector("[data-close-doom-report]");
    if (closeBtn) {
      closeBtn.addEventListener("click", () => {
        slot.classList.add("hidden");
        slot.innerHTML = "";
      });
    }
  } finally {
    if (btn) {
      btn.disabled = mode === "compare" ? state.compareQueue.length < 2 : false;
      btn.innerHTML = DOOM_REPORT_BTN_HTML;
    }
  }
}

function appendDoomMessage(role, contentHtml) {
  const box = document.getElementById("doomMessages");
  const div = document.createElement("div");
  div.className = `doom-msg ${role === "user" ? "doom-msg-user" : "doom-msg-model"}`;
  div.innerHTML = `<div class="doom-msg-body ${role === "model" ? "doom-markdown" : ""}">${contentHtml}</div>`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
  return div;
}

async function sendDoomMessage(text) {
  const clean = (text || "").trim();
  if (!clean) return;
  const inputEl = document.getElementById("doomInput");
  const sendBtn = document.getElementById("doomSendBtn");

  appendDoomMessage("user", esc(clean));
  const pendingEl = appendDoomMessage(
    "model",
    `<span class="doom-thinking-row"><img class="doom-thinking-icon" src="/static/doom_doom_mascot.png" alt="" aria-hidden="true"><span class="muted">DOOM-DOOM is analyzing...</span></span>`
  );
  inputEl.value = "";
  inputEl.disabled = true;
  sendBtn.disabled = true;

  const ctx = getCurrentDoomContext();
  try {
    const data = await apiJson("/api/doom/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: clean,
        history: state.doomHistory,
        contextType: ctx.contextType,
        rolls: ctx.rolls,
      }),
    });
    const reply = data.reply || "";
    pendingEl.innerHTML = `<div class="doom-msg-body doom-markdown">${renderMarkdown(reply)}</div>`;
    state.doomHistory.push({ role: "user", text: clean });
    state.doomHistory.push({ role: "model", text: reply });
  } catch (err) {
    pendingEl.innerHTML = `<div class="doom-error-box">${esc(err.message)}</div>`;
  } finally {
    inputEl.disabled = false;
    sendBtn.disabled = false;
    inputEl.focus();
  }
}

function initDoom() {
  const fab = document.getElementById("doomFab");
  const drawer = document.getElementById("doomDrawer");
  const closeBtn = document.getElementById("doomCloseBtn");
  const clearBtn = document.getElementById("doomClearBtn");
  const form = document.getElementById("doomForm");

  fab.addEventListener("click", () => {
    updateDoomContextLabel();
    drawer.classList.remove("hidden");
    fab.classList.add("hidden");
    document.getElementById("doomInput").focus();
  });

  closeBtn.addEventListener("click", () => {
    drawer.classList.add("hidden");
    fab.classList.remove("hidden");
  });

  clearBtn.addEventListener("click", () => {
    state.doomHistory = [];
    document.getElementById("doomMessages").innerHTML = `
      <div class="doom-msg doom-msg-model">
        <div class="doom-msg-body">Chat cleared. Ask <strong>DOOM-DOOM</strong> any question about student data, CDC scores, or what parameters to improve.</div>
      </div>
    `;
  });

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    sendDoomMessage(document.getElementById("doomInput").value);
  });

  document.querySelectorAll("[data-doom-prompt]").forEach((chip) => {
    chip.addEventListener("click", () => {
      sendDoomMessage(chip.getAttribute("data-doom-prompt"));
    });
  });
}

init();

