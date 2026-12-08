const studioViews = [
  ['overview', '◫', 'Overview'],
  ['admin', '⚙', 'Admin Console'],
  ['health', '◇', 'System Health'],
];
const onAdmin = location.pathname === '/admin';
const studioShell = document.querySelector('.studio-shell');
const studioNav = document.querySelector('.studio-nav nav');

for (const [key, icon, label] of studioViews) {
  if (key === 'overview' || key === 'admin') {
    const group = document.createElement('small');
    group.textContent = key === 'overview' ? 'Workspace' : 'System';
    studioNav.append(group);
  }
  const link = document.createElement('a');
  const mark = document.createElement('span');
  mark.textContent = icon;
  mark.setAttribute('aria-hidden', 'true');
  const text = document.createElement('span');
  text.className = 'nav-label';
  text.textContent = label;
  const system = ['admin', 'health'].includes(key);
  link.href = (system === onAdmin ? '' : (system ? '/admin' : '/')) + '#' + key;
  link.dataset.view = key;
  link.append(mark, text);
  studioNav.append(link);
}

const navToggle = document.querySelector('.nav-toggle');
if (navToggle && studioShell) {
  const applyCollapsed = collapsed => {
    studioShell.classList.toggle('nav-collapsed', collapsed);
    navToggle.setAttribute('aria-expanded', String(!collapsed));
  };
  applyCollapsed(localStorage.getItem('studio-nav-collapsed') === '1');
  navToggle.addEventListener('click', () => {
    const next = !studioShell.classList.contains('nav-collapsed');
    localStorage.setItem('studio-nav-collapsed', next ? '1' : '0');
    applyCollapsed(next);
  });
}

function parseStudioHash() {
  const raw = location.hash.slice(1);
  if (raw.startsWith('production-')) {
    const id = Number(raw.slice('production-'.length));
    if (id) return {view: 'project', projectId: id, tab: 'workflow'};
  }
  if (raw.startsWith('project-')) {
    const [head, tab] = raw.slice('project-'.length).split('/');
    const id = Number(head);
    const validTabs = ['workflow', 'source', 'direction', 'story', 'prompts', 'assets', 'queue', 'exports', 'settings'];
    if (id) {
      return {
        view: 'project',
        projectId: id,
        tab: validTabs.includes(tab) ? tab : (localStorage.getItem('studio-project-tab-' + id) || 'workflow'),
      };
    }
  }
  return {view: raw || (onAdmin ? 'admin' : 'overview'), projectId: null, tab: 'workflow'};
}

function studioNavigate() {
  const parsed = parseStudioHash();
  const allowed = onAdmin ? ['admin', 'health'] : ['overview', 'project'];
  let active = allowed.includes(parsed.view) ? parsed.view : (onAdmin ? 'admin' : 'overview');
  if (!onAdmin && !location.hash) {
    const remembered = localStorage.getItem('studio-view');
    if (remembered && remembered.startsWith('project-')) {
      location.hash = remembered;
      return;
    }
  }
  if (active === 'project' && parsed.projectId) {
    localStorage.setItem('studio-view', `project-${parsed.projectId}/${parsed.tab}`);
    localStorage.setItem('studio-project-tab-' + parsed.projectId, parsed.tab);
  } else {
    localStorage.setItem('studio-view', active);
  }
  document.querySelectorAll('[data-pane]').forEach(pane => {
    pane.hidden = pane.dataset.pane !== active;
  });
  studioNav.querySelectorAll('a').forEach(link => {
    const isCurrent = link.dataset.view === (active === 'project' ? 'overview' : active);
    if (isCurrent) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  window.dispatchEvent(new CustomEvent('studio:navigate', {detail: parsed}));
}

addEventListener('hashchange', studioNavigate);
studioNavigate();

function studioHealth(online, detail = '') {
  const status = document.querySelector('.system-status');
  if (!status) return;
  status.textContent = online ? (detail || 'System online') : 'Reconnecting';
  status.toggleAttribute('data-offline', !online);
}

function providerState(row) {
  if (row.name === 'cogvideo') return 'Disabled (India unavailable)';
  if (row.state === 'available') {
    if (row.generated || row.name === 'ollama') return 'Verified';
    return 'Configured · connection checked';
  }
  return ({
    unchecked: 'Configured', unconfigured: 'Not configured', quota: 'Quota exhausted',
    access: 'Restricted', manual: 'Manual only', planned: 'Placeholder', unavailable: 'Unavailable',
    'retry due': 'Retry due',
  })[row.state] || row.state;
}

function studioPoll(run, milliseconds) {
  const interval = () => typeof milliseconds === 'function' ? milliseconds() : milliseconds;
  async function next() {
    try { if (!document.hidden) await run(); }
    finally { setTimeout(next, interval()); }
  }
  setTimeout(next, interval());
}
