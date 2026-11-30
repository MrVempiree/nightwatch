const monitorsEl = document.querySelector('#monitors');
const incidentsEl = document.querySelector('#incidents');
const emptyState = document.querySelector('#empty-state');
const incidentEmpty = document.querySelector('#incident-empty');
const lastUpdated = document.querySelector('#last-updated');
const form = document.querySelector('#monitor-form');
const formMessage = document.querySelector('#form-message');

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>'"]/g, (character) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    "'": '&#039;',
    '"': '&quot;'
  })[character]);
}

function formatLatency(value) {
  return value === null || value === undefined ? '—' : `${Math.round(value)} ms`;
}

function renderBars(checks) {
  const bars = [];
  const padded = [...checks];
  while (padded.length < 30) padded.unshift(null);
  for (const check of padded.slice(-30)) {
    if (!check) {
      bars.push('<span class="bar empty-bar" title="No check recorded"></span>');
    } else {
      const label = `${check.checked_at} · ${check.ok ? 'up' : 'down'} · ${check.status_code ?? 'no status'}`;
      bars.push(`<span class="bar ${check.ok ? '' : 'bad'}" title="${escapeHtml(label)}"></span>`);
    }
  }
  return bars.join('');
}

function renderMonitors(monitors) {
  monitorsEl.innerHTML = monitors.map((monitor) => `
    <article class="monitor-card">
      <div class="monitor-top">
        <div>
          <h3>${escapeHtml(monitor.name)}</h3>
          <div class="url">${escapeHtml(monitor.url)}</div>
        </div>
        <span class="badge ${escapeHtml(monitor.state)}">${escapeHtml(monitor.state)}</span>
      </div>
      <div class="metrics">
        <div><span>Uptime</span><strong>${monitor.uptime_percent === null || monitor.uptime_percent === undefined ? '—' : Number(monitor.uptime_percent).toFixed(2) + '%'}</strong></div>
        <div><span>Avg latency</span><strong>${formatLatency(monitor.average_latency_ms)}</strong></div>
        <div><span>Interval</span><strong>${monitor.interval_seconds}s</strong></div>
      </div>
      <div class="uptime-bars" aria-label="Recent uptime checks">${renderBars(monitor.recent_checks || [])}</div>
      <p class="muted">${monitor.latest_check ? `Latest check: ${escapeHtml(monitor.latest_check.checked_at)}` : 'No checks recorded yet.'}</p>
    </article>
  `).join('');
  emptyState.hidden = monitors.length !== 0;
}

function renderIncidents(incidents) {
  incidentsEl.innerHTML = incidents.map((incident) => `
    <article class="incident ${incident.ended_at ? 'recovered' : ''}">
      <strong>${escapeHtml(incident.monitor_name)} — ${incident.ended_at ? 'recovered' : 'incident open'}</strong>
      <span class="muted">Started ${escapeHtml(incident.started_at)}${incident.ended_at ? ` · Recovered ${escapeHtml(incident.ended_at)}` : ''} · ${incident.failure_count} failures</span>
    </article>
  `).join('');
  incidentEmpty.hidden = incidents.length !== 0;
}

function renderSummary(monitors, incidents) {
  document.querySelector('#summary-monitors').textContent = monitors.length;
  document.querySelector('#summary-up').textContent = monitors.filter((monitor) => monitor.state === 'up').length;
  document.querySelector('#summary-incidents').textContent = incidents.filter((incident) => !incident.ended_at).length;
  const withUptime = monitors.filter((monitor) => monitor.uptime_percent !== null && monitor.uptime_percent !== undefined);
  const average = withUptime.length
    ? withUptime.reduce((total, monitor) => total + Number(monitor.uptime_percent), 0) / withUptime.length
    : null;
  document.querySelector('#summary-uptime').textContent = average === null ? '—' : `${average.toFixed(2)}%`;
}

async function loadStatus() {
  const [monitorResponse, incidentResponse] = await Promise.all([
    fetch('/api/monitors'),
    fetch('/api/incidents')
  ]);
  if (!monitorResponse.ok || !incidentResponse.ok) {
    throw new Error('Unable to load Nightwatch status');
  }
  const monitorData = await monitorResponse.json();
  const incidentData = await incidentResponse.json();
  renderMonitors(monitorData.monitors);
  renderIncidents(incidentData.incidents);
  renderSummary(monitorData.monitors, incidentData.incidents);
  lastUpdated.textContent = `Updated ${new Date().toLocaleTimeString()}`;
}

document.querySelector('#refresh').addEventListener('click', () => {
  loadStatus().catch((error) => { formMessage.textContent = error.message; });
});

document.querySelector('#seed-demo').addEventListener('click', async () => {
  await fetch('/api/demo/seed', { method: 'POST' });
  await loadStatus();
});

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const data = new FormData(form);
  const payload = {
    name: data.get('name'),
    url: data.get('url'),
    interval_seconds: Number(data.get('interval_seconds')),
    failure_threshold: Number(data.get('failure_threshold'))
  };
  const response = await fetch('/api/monitors', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  });
  const result = await response.json();
  if (!response.ok) {
    formMessage.textContent = result.error || 'Unable to add monitor';
    return;
  }
  form.reset();
  form.querySelector('[name="interval_seconds"]').value = 60;
  form.querySelector('[name="failure_threshold"]').value = 3;
  formMessage.textContent = 'Monitor registered.';
  await loadStatus();
});

loadStatus().catch((error) => { formMessage.textContent = error.message; });
