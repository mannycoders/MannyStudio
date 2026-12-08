const SOURCE_TYPES = [
  ['auto', 'Auto-detect from PDF'],
  ['comic', 'Comic'],
  ['graphic novel', 'Graphic novel'],
  ['novel', 'Novel'],
  ['short story', 'Short story'],
  ['poem', 'Poem'],
  ['song lyrics', 'Song lyrics'],
  ['illustrated document', 'Illustrated document'],
  ['mixed content', 'Mixed content'],
];

const SOURCE_RIGHTS = [
  ['authored', 'User-authored original material'],
  ['licensed', 'Licensed or used with permission'],
  ['public domain', 'Public domain'],
  ['inspiration only', 'Third-party material (broad conceptual inspiration only)'],
];

const TRANSFORM_ELEMENTS = [
  ['plot', 'Story and plot'],
  ['identity', 'Character identities'],
  ['names', 'Character names'],
  ['appearance', 'Physical appearance'],
  ['clothing', 'Clothing'],
  ['personality', 'Personality'],
  ['relationships', 'Character relationships'],
  ['setting', 'Setting'],
  ['time_period', 'Time period'],
  ['environment', 'Environment'],
  ['palette', 'Color palette'],
  ['art_direction', 'Art direction'],
  ['visual_style', 'Visual style'],
  ['dialogue', 'Dialogue'],
  ['tone', 'Emotional tone'],
  ['conflict', 'Conflict'],
  ['ending', 'Ending'],
];

const TRANSFORM_CHOICES = [
  ['let ai decide', 'Let AI Decide'],
  ['reimagine', 'Reimagine'],
  ['adapt', 'Adapt'],
  ['retain', 'Retain where permitted'],
];

const sourceCache = new Map();
const transformDrafts = new Map();

function setupSourceWizard() {
  const form = byId('production-form');
  if (!form || byId('source-input-mode')) return;

  const modeLabel = element('label', 'Production input mode ');
  const modeSelect = element('select');
  modeSelect.id = 'source-input-mode';
  modeSelect.append(new Option('Create from Idea', 'idea'), new Option('Source to Cinema (PDF)', 'source'));
  modeLabel.append(modeSelect);

  const box = element('fieldset');
  box.id = 'source-wizard-fields';
  box.hidden = true;
  box.append(element('legend', 'Source PDF & Rights'));

  const fileInput = element('input');
  fileInput.type = 'file';
  fileInput.accept = 'application/pdf,.pdf';
  fileInput.id = 'source-pdf-file';

  const typeSelect = element('select');
  typeSelect.id = 'source-type-select';
  for (const [val, label] of SOURCE_TYPES) typeSelect.add(new Option(label, val));

  const firstInput = element('input');
  firstInput.type = 'number';
  firstInput.min = 1;
  firstInput.value = '1';
  firstInput.id = 'source-first-page';

  const lastInput = element('input');
  lastInput.type = 'number';
  lastInput.min = 1;
  lastInput.placeholder = 'Auto (max limit)';
  lastInput.id = 'source-last-page';

  const rightsSelect = element('select');
  rightsSelect.id = 'source-rights-select';
  for (const [val, label] of SOURCE_RIGHTS) rightsSelect.add(new Option(label, val));
  rightsSelect.value = 'authored';

  const attrInput = element('input');
  attrInput.type = 'text';
  attrInput.maxLength = 600;
  attrInput.placeholder = 'Optional source title, author, or attribution';
  attrInput.id = 'source-attribution';

  const consent = element('input');
  consent.type = 'checkbox';
  consent.id = 'source-rights-consent';

  const visualOnly = element('input');
  visualOnly.type = 'checkbox';
  visualOnly.id = 'source-visual-only';

  box.append(
    wizardField('Upload PDF', fileInput),
    wizardField('Source type', typeSelect),
    wizardField('Start page', firstInput),
    wizardField('End page (optional)', lastInput),
    wizardField('Source-use basis', rightsSelect),
    wizardField('Attribution / notes', attrInput),
    wizardField('I confirm my selected source-use basis and understand AI transformation does not grant copyright rights.', consent),
    wizardField('Visual-only film (narration optional)', visualOnly),
  );

  const anchor = byId('production-project')?.parentElement || form.firstElementChild;
  form.insertBefore(modeLabel, anchor);
  form.insertBefore(box, anchor);

  modeSelect.addEventListener('change', () => {
    const isSource = modeSelect.value === 'source';
    box.hidden = !isSource;
    if (isSource) {
      const briefToggle = byId('professional-brief');
      if (briefToggle && !briefToggle.checked) {
        briefToggle.checked = true;
        briefToggle.dispatchEvent(new Event('input', {bubbles: true}));
      }
      const dur = byId('production-duration');
      if (dur && Number(dur.value) > 120) dur.value = '60';
    }
  });
}

function selectedSourceInput() {
  const mode = byId('source-input-mode');
  if (!mode || mode.value !== 'source') return null;
  const file = byId('source-pdf-file')?.files?.[0];
  if (!file) throw new Error('Choose a PDF file for Source to Cinema.');
  if (!byId('source-rights-consent')?.checked) {
    throw new Error('Confirm the source-use basis before uploading the PDF.');
  }
  const first = Math.max(1, Number(byId('source-first-page').value) || 1);
  const rawLast = byId('source-last-page').value.trim();
  const last = rawLast ? Math.max(first, Number(rawLast)) : null;
  return {
    file,
    title: file.name || 'Source.pdf',
    sourceType: byId('source-type-select').value,
    rights: byId('source-rights-select').value,
    attribution: byId('source-attribution').value.trim(),
    first,
    last,
    visualOnly: Boolean(byId('source-visual-only')?.checked),
  };
}

async function uploadSourceInput(workflowId, source) {
  const params = new URLSearchParams({
    rights: source.rights,
    consent: 'yes',
    title: source.title,
    source_type: source.sourceType,
    first: String(source.first || 1),
    attribution: source.attribution || '',
  });
  if (source.last) params.set('last', String(source.last));
  return api(`productions/${workflowId}/source?${params.toString()}`, {
    method: 'PUT',
    headers: {'Content-Type': 'application/pdf'},
    body: source.file,
  });
}

function clearSourceWizard() {
  if (byId('source-input-mode')) byId('source-input-mode').value = 'idea';
  if (byId('source-wizard-fields')) byId('source-wizard-fields').hidden = true;
  if (byId('source-pdf-file')) byId('source-pdf-file').value = '';
  if (byId('source-attribution')) byId('source-attribution').value = '';
  if (byId('source-rights-consent')) byId('source-rights-consent').checked = false;
  if (byId('source-visual-only')) byId('source-visual-only').checked = false;
}

function renderSourceUploadPanel(run, container) {
  const panel = element('section');
  panel.className = 'panel';
  panel.append(element('h3', 'Upload Source PDF'), element('p', 'Upload a text-based, scanned, or illustrated PDF to begin multimodal analysis.'));
  const form = element('form');
  const file = element('input');
  file.type = 'file';
  file.accept = 'application/pdf,.pdf';
  file.required = true;
  const typeSel = element('select');
  for (const [v, l] of SOURCE_TYPES) typeSel.add(new Option(l, v));
  const first = element('input'); first.type = 'number'; first.min = 1; first.value = '1';
  const last = element('input'); last.type = 'number'; last.min = 1; last.placeholder = 'Auto';
  const rights = element('select');
  for (const [v, l] of SOURCE_RIGHTS) rights.add(new Option(l, v));
  const attr = element('input'); attr.maxLength = 600; attr.placeholder = 'Optional attribution';
  const consent = element('input'); consent.type = 'checkbox'; consent.required = true;
  const submit = element('button', 'Upload and analyze PDF');
  submit.className = 'primary';
  form.append(
    wizardField('PDF file', file),
    wizardField('Source type', typeSel),
    wizardField('Start page', first),
    wizardField('End page', last),
    wizardField('Source-use basis', rights),
    wizardField('Attribution', attr),
    wizardField('I confirm my source-use basis.', consent),
    submit,
  );
  form.addEventListener('submit', async event => {
    event.preventDefault();
    submit.disabled = true;
    try {
      const f = file.files[0];
      if (!f) throw new Error('Choose a PDF file.');
      await uploadSourceInput(run.id, {
        file: f,
        title: f.name,
        sourceType: typeSel.value,
        rights: rights.value,
        attribution: attr.value.trim(),
        first: Math.max(1, Number(first.value) || 1),
        last: last.value.trim() ? Number(last.value) : null,
      });
      sourceCache.delete(run.id);
      byId('production-notice').textContent = 'Source PDF uploaded and queued for analysis.';
      await refreshProductions();
    } catch (err) {
      productionError(err);
    } finally {
      submit.disabled = false;
    }
  });
  panel.append(form);
  container.replaceChildren(panel);
}

function renderSourceTab(run, data, container) {
  if (!data.source) {
    renderSourceUploadPanel(run, container);
    return;
  }
  const s = data.source;
  const wrap = element('div');
  wrap.className = 'story-grid';

  const info = element('section');
  info.className = 'panel';
  info.append(
    element('h3', s.title),
    element('p', `Pages ${s.first_page}–${s.last_page} of ${s.page_count} · Rights: ${s.rights}` +
      (s.detected_type ? ` · Detected type: ${s.detected_type}` : '') +
      (s.attribution ? ` · Attribution: ${s.attribution}` : '')),
    mediaLink('Download full PDF', `/api/productions/${run.id}/source/file`),
  );

  if (!s.approved) {
    const typeSel = element('select');
    for (const [v, l] of SOURCE_TYPES) typeSel.add(new Option(l, v));
    typeSel.value = s.source_type;
    const saveType = mediaButton('Update source type', async () => {
      await api(`productions/${run.id}/source/type/${encodeURIComponent(typeSel.value)}`, {method: 'PUT'});
      sourceCache.delete(run.id);
      byId('production-notice').textContent = 'Source classification updated.';
    });
    info.append(wizardField('Classification override', typeSel), saveType);
  }
  wrap.append(info);

  const previewSec = element('section');
  previewSec.className = 'panel';
  previewSec.append(element('h3', 'Page Preview'));
  const pageSel = element('select');
  for (let p = s.first_page; p <= s.last_page; p++) pageSel.add(new Option(`Page ${p}`, String(p)));
  const frame = element('iframe');
  frame.style.width = '100%';
  frame.style.height = '420px';
  frame.style.border = '1px solid var(--line)';
  frame.style.borderRadius = '8px';
  frame.title = 'PDF Page Preview';
  frame.src = `/api/productions/${run.id}/source/file?page=${s.first_page}`;
  pageSel.addEventListener('change', () => {
    frame.src = `/api/productions/${run.id}/source/file?page=${pageSel.value}`;
  });
  previewSec.append(wizardField('Inspect page', pageSel), frame);
  wrap.append(previewSec);

  const batches = element('section');
  batches.className = 'panel';
  const doneCount = data.batches.filter(b => b.state === 'completed').length;
  batches.append(element('h3', `Document Analysis (${doneCount}/${data.batches.length} batches)`));
  for (const b of data.batches) {
    const det = element('details');
    det.open = b.state !== 'completed';
    det.append(element('summary', `Pages ${b.first_page}–${b.last_page} · ${b.state.replaceAll('_', ' ')}`));
    if (b.message) det.append(element('p', b.message));
    if (b.analysis) det.append(formatted(b.analysis));
    batches.append(det);
  }
  wrap.append(batches);
  container.replaceChildren(wrap);
}

function renderDirectionTab(run, data, container) {
  if (!data.source) {
    container.replaceChildren(element('p', 'Upload a source PDF in the Source tab first.'));
    return;
  }
  const s = data.source;
  const allAnalyzed = data.batches.length > 0 && data.batches.every(b => b.state === 'completed');
  const wrap = element('div');
  wrap.className = 'story-grid';

  if (!allAnalyzed) {
    wrap.append(element('p', 'Source page analysis is still in progress. Creative transformation controls unlock once all selected pages are analyzed.'));
    container.replaceChildren(wrap);
    return;
  }

  const draft = transformDrafts.get(run.id) || {
    choices: {...(s.preferences?.choices || {})},
    instructions: s.preferences?.instructions || '',
    regenerate_element: '',
  };
  transformDrafts.set(run.id, draft);

  const transSec = element('section');
  transSec.className = 'panel';
  transSec.append(
    element('h3', 'Creative Transformation Studio'),
    element('p', s.rights === 'inspiration only'
      ? 'Third-party inspiration mode: retaining protected elements is disabled. Develop an original reimagining.'
      : 'Configure how each creative element should be transformed from the source.'),
  );

  const grid = element('div');
  grid.className = 'admin-grid';
  for (const [key, label] of TRANSFORM_ELEMENTS) {
    const sel = element('select');
    sel.disabled = Boolean(s.approved);
    for (const [val, optLabel] of TRANSFORM_CHOICES) {
      if (s.rights === 'inspiration only' && val === 'retain') continue;
      sel.add(new Option(optLabel, val));
    }
    const current = draft.choices[key] || (s.rights === 'inspiration only' ? 'reimagine' : 'let ai decide');
    sel.value = current;
    sel.addEventListener('change', () => { draft.choices[key] = sel.value; });
    grid.append(wizardField(label, sel));
  }
  transSec.append(grid);

  const inst = element('textarea');
  inst.rows = 3;
  inst.maxLength = 2400;
  inst.disabled = Boolean(s.approved);
  inst.placeholder = 'Optional transformation instructions (e.g., convert fantasy into grounded sci-fi, change era, replace protagonist)...';
  inst.value = draft.instructions;
  inst.addEventListener('input', () => { draft.instructions = inst.value; });
  transSec.append(wizardField('Additional transformation instructions', inst));

  if (!s.approved) {
    const regenSel = element('select');
    regenSel.add(new Option('Full treatment', ''));
    for (const [key, label] of TRANSFORM_ELEMENTS) regenSel.add(new Option(`Regenerate only: ${label}`, key));
    regenSel.value = draft.regenerate_element || '';
    regenSel.addEventListener('change', () => { draft.regenerate_element = regenSel.value; });
    transSec.append(
      wizardField('Scope', regenSel),
      mediaButton(s.proposal ? 'Regenerate / Refine Treatment' : 'Generate Treatment', async () => {
        await api(`productions/${run.id}/source/transform`, postJson({
          choices: draft.choices,
          instructions: draft.instructions,
          regenerate_element: draft.regenerate_element,
        }, 'PUT'));
        sourceCache.delete(run.id);
        byId('production-notice').textContent = 'Treatment generation queued.';
      }),
    );
  }
  wrap.append(transSec);

  const appSec = element('section');
  appSec.className = 'panel';
  appSec.append(element('h3', 'Creative Approval Checkpoint'));
  if (data.treatment) {
    appSec.append(badge(`Treatment: ${data.treatment.state.replaceAll('_', ' ')}`, data.treatment.state === 'completed' ? 'good' : 'warn'));
    if (data.treatment.message) appSec.append(element('p', data.treatment.message));
  }
  if (s.proposal) {
    appSec.append(element('p', `Proposal version v${s.proposal_version}` + (s.approved ? ' (Approved)' : ' (Awaiting approval)')));
    appSec.append(formatted(s.proposal));
    if (!s.approved && data.treatment?.state === 'completed') {
      appSec.append(mediaButton('Approve Creative Direction & Start Pre-production', async () => {
        await api(`productions/${run.id}/source/approve/${s.proposal_version}`, postJson(s.proposal, 'PUT'));
        sourceCache.delete(run.id);
        byId('production-notice').textContent = 'Creative direction approved! Pre-production agents queued.';
      }));
    }
  } else {
    appSec.append(element('p', 'Waiting for the initial treatment proposal.'));
  }
  if (data.versions?.length > 1) {
    const hist = element('details');
    hist.append(element('summary', `Treatment version history (${data.versions.length})`));
    for (const v of data.versions) {
      const sub = element('details');
      sub.append(element('summary', `Version ${v.version}: ${v.treatment.title}`), formatted(v.treatment));
      hist.append(sub);
    }
    appSec.append(hist);
  }
  wrap.append(appSec);
  container.replaceChildren(wrap);
}

function buildSourceWorkspace(run, activeTab) {
  const container = element('div');
  const cached = sourceCache.get(run.id);
  if (cached) {
    if (activeTab === 'source') renderSourceTab(run, cached, container);
    else renderDirectionTab(run, cached, container);
  } else {
    container.append(element('p', 'Loading Source to Cinema details…'));
  }
  api(`productions/${run.id}/source`).then(data => {
    const snap = JSON.stringify(data);
    if (JSON.stringify(sourceCache.get(run.id)) !== snap && !busy(container)) {
      sourceCache.set(run.id, data);
      if (activeTab === 'source') renderSourceTab(run, data, container);
      else renderDirectionTab(run, data, container);
    }
  }).catch(err => {
    if (!cached) container.replaceChildren(element('p', err.message));
  });
  return container;
}
