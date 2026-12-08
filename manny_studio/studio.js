const studioViews = [
  ['overview','◫','Overview'], ['productions','▤','Productions'], ['assets','▧','Assets'],
  ['queue','≡','Queue'], ['exports','▷','Exports'], ['admin','⚙','Admin'], ['health','◇','Health'],
];
const onAdmin = location.pathname === '/admin';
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
  mark.setAttribute('aria-hidden','true');
  const system = ['admin','health'].includes(key);
  link.href = (system === onAdmin ? '' : (system ? '/admin' : '/')) + '#' + key;
  link.dataset.view = key;
  link.append(mark, document.createTextNode(label));
  studioNav.append(link);
}
function studioNavigate() {
  const fallback = onAdmin ? 'admin' : 'overview';
  const requested = location.hash.slice(1);
  const allowed = onAdmin ? ['admin','health'] : ['overview','productions','assets','queue','exports'];
  const remembered = localStorage.getItem('studio-view');
  const productionDetail = !onAdmin && requested.startsWith('production-');
  const active = productionDetail ? 'productions' : allowed.includes(requested) ? requested
    : (!requested && allowed.includes(remembered) ? remembered : fallback);
  localStorage.setItem('studio-view',active);
  document.querySelectorAll('[data-pane]').forEach(pane => { pane.hidden = pane.dataset.pane !== active; });
  studioNav.querySelectorAll('a').forEach(link => {
    if (link.dataset.view === active) link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  });
  if (productionDetail) {
    requestAnimationFrame(() => document.getElementById(requested)?.scrollIntoView());
  }
}
addEventListener('hashchange',studioNavigate);
studioNavigate();

function studioHealth(online) {
  const status = document.querySelector('.system-status');
  status.textContent = online ? 'System online' : 'Reconnecting';
  status.toggleAttribute('data-offline', !online);
}

function providerState(row) {
  if (row.state === 'available') {
    if (row.generated || row.name === 'ollama') return 'Verified';
    return row.name === 'cogvideo' ? 'Configured · free price checked' : 'Configured · connection checked';
  }
  return ({
    unchecked: 'Configured', unconfigured: 'Not configured', quota: 'Quota exhausted',
    access: 'Restricted', manual: 'Manual only', planned: 'Placeholder', unavailable: 'Unavailable',
    'retry due': 'Retry due',
  })[row.state] || row.state;
}

function studioPoll(run, milliseconds) {
  async function next() {
    try { if (!document.hidden) await run(); }
    finally { setTimeout(next,milliseconds); }
  }
  setTimeout(next,milliseconds);
}
