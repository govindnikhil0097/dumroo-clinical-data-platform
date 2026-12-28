const $ = (id) => document.getElementById(id);
const apiStatus = $('api-status');

const funnelRows = [
  ['all_patients', 'All patients'],
  ['metformin', 'Metformin'],
  ['and_diabetes', 'Type 2 diabetes'],
  ['and_adult', 'Age 18+ at start'],
  ['and_hba1c_above_5_7_later', 'Later HbA1c > 5.7%'],
];

function countText(value) {
  if (!value) return 'Unavailable';
  if (value.suppressed) return 'Hidden';
  return Number(value.count).toLocaleString();
}

function escapeText(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
}

function setKpi(id, value, state = '') {
  const card = $(id).closest('.kpi-card');
  card.classList.remove('safe', 'flagged', 'error', 'is-loading');
  if (state) card.classList.add(state);
  $(id).textContent = value;
}

function renderFunnel(funnel) {
  const host = $('funnel-list');
  if (!funnel) {
    host.innerHTML = '<div class="loading-message">Funnel counts unavailable. Check that the API is running.</div>';
    return;
  }
  const total = funnel.all_patients && !funnel.all_patients.suppressed ? Number(funnel.all_patients.count) : 0;
  host.innerHTML = funnelRows.map(([key, label], index) => {
    const step = funnel[key];
    const count = step && !step.suppressed ? Number(step.count) : null;
    const percent = count !== null && total > 0 ? (count / total) * 100 : null;
    const width = percent === null ? 0 : Math.max(2, Math.min(100, percent));
    const percentLabel = percent === null ? 'Hidden' : `${percent.toFixed(1)}%`;
    const previous = index === 0 ? count : (funnel[funnelRows[index - 1][0]] && !funnel[funnelRows[index - 1][0]].suppressed ? Number(funnel[funnelRows[index - 1][0]].count) : null);
    const drop = step?.suppressed ? 'Suppressed' : index === 0 ? 'Starting cohort' : (previous !== null && count !== null ? `${Math.max(0, previous - count).toLocaleString()} filtered` : 'Change hidden');
    const suppressed = Boolean(step?.suppressed);
    return `<div class="funnel-step${index === funnelRows.length - 1 ? ' answer-step' : ''}${suppressed ? ' is-suppressed' : ''}"><div class="funnel-step-heading"><span class="funnel-label">${label}${index === funnelRows.length - 1 ? ' <span class="answer-marker">Research answer</span>' : ''}</span><span class="funnel-metric"><b>${escapeText(countText(step))}</b><span>${escapeText(percentLabel)}</span></span></div><div class="funnel-track"><i style="width:${width}%"></i></div><span class="funnel-drop">${escapeText(drop)}</span></div>`;
  }).join('');
}

function actionClass(action) {
  if (action === 'rejected') return 'rejected';
  if (action === 'flagged') return 'flagged';
  if (action === 'converted') return 'converted';
  if (action === 'normalized') return 'normalized';
  if (action === 'kept') return 'kept';
  return '';
}

function actionLabel(action) {
  const labels = { kept: 'Kept', rejected: 'Rejected', converted: 'Converted', normalized: 'Normalized', blanked: 'Blanked', flagged: 'Flagged' };
  return labels[action] || 'Recorded';
}

function renderAudit(audit) {
  const priority = { rejected: 0, flagged: 1, converted: 2, normalized: 3, blanked: 4, kept: 9 };
  const rows = Array.isArray(audit) ? [...audit].sort((a, b) => (priority[a.action] ?? 5) - (priority[b.action] ?? 5)) : [];
  $('audit-meta').textContent = `${rows.length.toLocaleString()} audit entries`;
  if (!rows.length) {
    $('audit-rows').innerHTML = '<tr><td colspan="4" class="empty-cell">No audit entries were reported.</td></tr>';
    return;
  }
  $('audit-rows').innerHTML = rows.map((row) => {
    const action = escapeText(actionLabel(row.action));
    return `<tr data-action="${escapeText(row.action)}"><td><span class="rule-name">${escapeText(row.rule_code)}</span><span class="rule-note">${escapeText(row.note || '')}</span></td><td>${escapeText(row.table_name)}.csv</td><td><span class="action-badge ${actionClass(row.action)}">${action}</span></td><td class="row-count">${Number(row.rows_affected || 0).toLocaleString()}</td></tr>`;
  }).join('');
}

function renderRecentActivity(audit) {
  const rows = (Array.isArray(audit) ? [...audit] : []).sort((a, b) => {
    const priority = { rejected: 0, flagged: 1, converted: 2, normalized: 3, blanked: 4, kept: 9 };
    return (priority[a.action] ?? 5) - (priority[b.action] ?? 5);
  });
  const notable = rows.filter((row) => row.action !== 'kept');
  $('recent-meta').textContent = `${notable.length.toLocaleString()} quality ${notable.length === 1 ? 'change' : 'changes'}`;
  if (!notable.length) {
    $('recent-activity').innerHTML = '<div class="rail-empty">No flagged, rejected, or normalized rows.</div>';
    return;
  }
  $('recent-activity').innerHTML = notable.slice(0, 5).map((row) => {
    const action = escapeText(actionLabel(row.action));
    const cls = actionClass(row.action);
    return `<article class="recent-item"><span class="recent-icon ${cls}">${row.action === 'rejected' ? '!' : row.action === 'flagged' ? '!' : '✓'}</span><div class="recent-copy"><strong>${escapeText(row.rule_code)}</strong><span>${escapeText(row.table_name)} · ${actionLabel(row.action)}</span></div><b class="recent-count">${Number(row.rows_affected || 0).toLocaleString()}</b></article>`;
  }).join('');
}

const sectionLinks = [...document.querySelectorAll('.side-link')];
const observedSections = sectionLinks.map((link) => document.querySelector(link.getAttribute('href'))).filter(Boolean);
let scrollspyLockedUntil = 0;
let scrollspyFrame = 0;

function setActiveNavigation(hash) {
  const target = hash || '#dashboard';
  sectionLinks.forEach((link) => {
    const active = link.getAttribute('href') === target;
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  });
}

function updateScrollspy() {
  scrollspyFrame = 0;
  if (Date.now() < scrollspyLockedUntil || !observedSections.length) return;
  const atBottom = window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 3;
  if (atBottom) {
    setActiveNavigation('#audit');
    return;
  }
  const activationLine = Math.min(190, Math.max(105, window.innerHeight * 0.22));
  let active = observedSections[0];
  for (const section of observedSections) {
    if (section.getBoundingClientRect().top <= activationLine) active = section;
    else break;
  }
  setActiveNavigation(`#${active.id}`);
}

function queueScrollspy() {
  if (!scrollspyFrame) scrollspyFrame = window.requestAnimationFrame(updateScrollspy);
}

if ('IntersectionObserver' in window) {
  const sectionObserver = new IntersectionObserver(queueScrollspy, {
    root: null,
    rootMargin: '-12% 0px -62% 0px',
    threshold: [0, 0.01, 0.25, 0.6, 1]
  });
  observedSections.forEach((section) => sectionObserver.observe(section));
}

sectionLinks.forEach((link) => {
  link.addEventListener('click', (event) => {
    const target = document.querySelector(link.getAttribute('href'));
    if (!target) return;
    event.preventDefault();
    setActiveNavigation(link.getAttribute('href'));
    history.pushState(null, '', link.getAttribute('href'));
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    scrollspyLockedUntil = Date.now() + (reducedMotion ? 80 : 850);
    target.scrollIntoView({ behavior: reducedMotion ? 'auto' : 'smooth', block: 'start' });
    window.setTimeout(queueScrollspy, reducedMotion ? 90 : 870);
  });
});

window.addEventListener('scroll', queueScrollspy, { passive: true });
window.addEventListener('resize', queueScrollspy);
window.addEventListener('popstate', queueScrollspy);
queueScrollspy();

const sessionToggle = $('session-toggle');
const sessionPopover = $('session-popover');
function closeSessionPopover() {
  sessionPopover.hidden = true;
  sessionToggle.setAttribute('aria-expanded', 'false');
}
sessionToggle.addEventListener('click', () => {
  const opening = sessionPopover.hidden;
  sessionPopover.hidden = !opening;
  sessionToggle.setAttribute('aria-expanded', String(opening));
});
document.addEventListener('click', (event) => {
  if (!event.target.closest('.session-menu')) closeSessionPopover();
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && !sessionPopover.hidden) {
    closeSessionPopover();
    sessionToggle.focus();
  }
});
$('session-privacy-link').addEventListener('click', (event) => {
  event.preventDefault();
  closeSessionPopover();
  const privacy = $('privacy-popover');
  privacy.open = true;
  privacy.querySelector('summary').focus();
});


async function loadDashboard() {
  try {
    const [healthResponse, dashboardResponse, summaryResponse] = await Promise.all([
      fetch('/health'), fetch('/dashboard-data'), fetch('/summary')
    ]);
    if (![healthResponse, dashboardResponse, summaryResponse].every((response) => response.ok)) throw new Error('A dashboard endpoint returned an error');
    const [health, dashboard, summary] = await Promise.all([
      healthResponse.json(), dashboardResponse.json(), summaryResponse.json()
    ]);
    if (health.status !== 'ok') throw new Error('The API is not healthy');
    apiStatus.className = 'api-state';
    apiStatus.innerHTML = '<i></i><span>API live</span>';

    const answer = dashboard.research_answer;
    setKpi('research-answer', countText(answer), answer?.suppressed ? 'flagged' : '');
    $('answer-note').textContent = answer?.suppressed ? (answer.reason || 'Hidden by the privacy threshold') : 'Eligible count; privacy threshold passed';

    const adultCohort = dashboard.funnel?.and_adult;
    setKpi('adult-cohort', countText(adultCohort), adultCohort?.suppressed ? 'flagged' : '');
    renderFunnel(dashboard.funnel);

    const cleanRows = dashboard.clean_rows || {};
    const rowTotal = Object.values(cleanRows).reduce((sum, value) => sum + (Number(value) || 0), 0);
    setKpi('clean-rows', rowTotal.toLocaleString());
    $('clean-breakdown').textContent = `${Number(cleanRows.patients || 0).toLocaleString()} patients · ${Number(cleanRows.conditions || 0).toLocaleString()} cond. · ${Number(cleanRows.medications || 0).toLocaleString()} meds · ${Number(cleanRows.observations || 0).toLocaleString()} obs.`;

    const leaks = Number(dashboard.leaks);
    setKpi('leak-count', Number.isFinite(leaks) ? leaks.toLocaleString() : 'Unavailable', leaks === 0 ? 'safe' : (Number.isFinite(leaks) && leaks > 0 ? 'error' : ''));
    $('leak-icon').className = `kpi-icon ${leaks === 0 ? 'green-icon' : (Number.isFinite(leaks) && leaks > 0 ? 'coral-icon' : 'blue-icon')}`;
    const checked = Number(dashboard.ids_checked);
    $('leak-note').textContent = `${Number.isFinite(checked) ? checked.toLocaleString() : '—'} IDs checked · ${Number.isFinite(leaks) ? leaks.toLocaleString() : '—'} leaked`;
    $('privacy-canary').textContent = $('leak-note').textContent;

    renderAudit(summary.audit);
    renderRecentActivity(summary.audit);
    const result = $('query-result');
    result.className = 'query-result';
    result.innerHTML = '<span class="result-icon">i</span><span>Ready. Results are aggregate only; groups under 10 are hidden.</span>';
  } catch (error) {
    apiStatus.className = 'api-state offline';
    apiStatus.innerHTML = '<i></i><span>API offline</span>';
    setKpi('research-answer', 'Unavailable', 'error');
    setKpi('adult-cohort', 'Unavailable', 'error');
    setKpi('clean-rows', 'Unavailable', 'error');
    setKpi('leak-count', 'Unavailable', 'error');
    $('leak-icon').className = 'kpi-icon coral-icon';
    $('answer-note').textContent = 'No report is available from the local API';
    $('clean-breakdown').textContent = 'Start the local launcher to load counts';
    $('leak-note').textContent = 'Canary status unavailable';
    $('privacy-canary').textContent = 'Canary status unavailable';
    renderFunnel(null);
    $('audit-meta').textContent = 'Audit unavailable';
    $('recent-meta').textContent = 'Audit unavailable';
    $('recent-activity').innerHTML = '<div class="rail-empty">API offline. Activity is unavailable.</div>';
    $('audit-rows').innerHTML = '<tr><td colspan="4" class="empty-cell">API offline. Audit entries are unavailable.</td></tr>';
    const result = $('query-result');
    result.className = 'query-result error';
    result.innerHTML = '<span class="result-icon">!</span><span>API offline. Start the local launcher and refresh this page.</span>';
  }
}

async function runQuery() {
  const params = new URLSearchParams();
  for (const [key, value] of new FormData($('query-form'))) {
    if (String(value).trim() !== '') params.set(key, String(value).trim());
  }
  const result = $('query-result');
  if (!params.size) {
    result.className = 'query-result error';
    result.className = 'query-result invalid';
    result.innerHTML = '<span class="result-icon">!</span><span>Invalid query: add at least one filter before running.</span>';
    return;
  }
  result.className = 'query-result loading';
  result.innerHTML = '<span class="result-icon">…</span><span>Running aggregate query…</span>';
  try {
    const response = await fetch(`/query/count?${params.toString()}`);
    const payload = await response.json();
    if (!response.ok) {
      result.className = 'query-result error';
      result.innerHTML = `<span class="result-icon">!</span><span>Invalid query (HTTP ${response.status}): ${escapeText(payload.detail || 'Check the filter values and try again.')}</span>`;
      return;
    }
    if (payload.suppressed) {
      result.className = 'query-result suppressed';
      result.innerHTML = `<span class="result-icon">⌑</span><span>Suppressed: ${escapeText(payload.reason || 'Count below minimum privacy threshold (k=10)')}</span>`;
    } else {
      result.className = 'query-result success';
      result.innerHTML = `<span class="result-icon">✓</span><span><strong>${Number(payload.count).toLocaleString()}</strong> patients match these filters. Aggregate only.</span>`;
    }
  } catch (error) {
    result.className = 'query-result error';
    result.innerHTML = `<span class="result-icon">!</span><span>API offline: ${escapeText(error.message)}</span>`;
  }
}

$('query-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  await runQuery();
});

$('query-form').addEventListener('reset', () => {
  const result = $('query-result');
  result.className = 'query-result';
  result.innerHTML = '<span class="result-icon">i</span><span>Ready. Results are aggregate only; groups under 10 are hidden.</span>';
});

document.querySelectorAll('.example-button').forEach((button) => {
  button.addEventListener('click', async () => {
    const form = $('query-form');
    form.reset();
    if (button.dataset.query === 'metformin') form.elements.medication.value = 'metformin';
    if (button.dataset.query === 'single') form.elements.condition_code.value = '999';
    await runQuery();
  });
});

document.querySelectorAll('.side-link').forEach((link) => {
  link.addEventListener('click', () => setActiveNavigation(link.getAttribute('href')));
});
window.addEventListener('hashchange', () => setActiveNavigation(window.location.hash));
setActiveNavigation(window.location.hash);

const sidebarToggle = $('sidebar-toggle');
sidebarToggle.addEventListener('click', () => {
  if (window.matchMedia('(max-width: 680px)').matches) return;
  const collapsed = $('app-shell').classList.toggle('nav-collapsed');
  sidebarToggle.setAttribute('aria-expanded', String(!collapsed));
});

$('audit-search').addEventListener('input', (event) => {
  const query = event.currentTarget.value.trim().toLocaleLowerCase();
  const body = $('audit-rows');
  const rows = [...body.querySelectorAll('tr[data-action]')];
  const filter = document.querySelector('.filter-pill.active')?.dataset.filter || 'all';
  let visible = 0;
  for (const row of rows) {
    const match = row.textContent.toLocaleLowerCase().includes(query) && (filter === 'all' || row.dataset.action === filter);
    row.hidden = !match;
    if (match) visible += 1;
  }
  let empty = body.querySelector('.search-empty');
  if (query && visible === 0) {
    if (!empty) {
      empty = document.createElement('tr');
      empty.className = 'search-empty';
      empty.innerHTML = '<td colspan="4" class="empty-cell">No audit entries match your search.</td>';
      body.appendChild(empty);
    }
  } else if (empty) {
    empty.remove();
  }
});


document.querySelectorAll('.filter-pill').forEach((button) => {
  button.addEventListener('click', () => {
    document.querySelectorAll('.filter-pill').forEach((pill) => {
      const active = pill === button;
      pill.classList.toggle('active', active);
      pill.setAttribute('aria-pressed', String(active));
    });
    const filter = button.dataset.filter;
    document.querySelectorAll('#audit-rows tr[data-action]').forEach((row) => {
      const searchMatch = row.textContent.toLocaleLowerCase().includes($('audit-search').value.trim().toLocaleLowerCase());
      row.hidden = !searchMatch || (filter !== 'all' && row.dataset.action !== filter);
    });
  });
});

loadDashboard();
