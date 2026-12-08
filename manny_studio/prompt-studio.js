const briefGroups = [
  ['project', 'Project details', ['description', 'objective', 'target_audience', 'target_platform']],
  ['story', 'Story and direction', ['genre', 'story_concept', 'narrative_style', 'tone_and_emotional_progression',
    'opening_hook', 'desired_ending', 'mandatory_elements', 'elements_to_avoid']],
  ['scene', 'Default scene', ['location', 'time_period', 'environment', 'time_of_day', 'weather', 'lighting',
    'atmosphere', 'background_elements', 'props']],
  ['characters', 'Characters', ['names', 'physical_appearance', 'clothing_and_accessories', 'personality',
    'relationships', 'voice_characteristics', 'existing_characters']],
  ['cinematography', 'Cinematography', ['camera_framing', 'camera_movement', 'lens_and_depth_of_field',
    'color_palette', 'lighting_style', 'cinematic_pacing', 'transitions', 'visual_references']],
  ['audio', 'Audio and output', ['narration_style', 'narrator_voice', 'dialogue', 'background_music', 'sound_effects', 'subtitles']],
];

function studioLink(label, hash) {
  const link = element('a',label);
  link.href = '#' + hash;
  return link;
}

function storedBrief(key) {
  try { return JSON.parse(localStorage.getItem(key) || '{}'); } catch { return {}; }
}

function wizardField(label, input) {
  const field = element('label', label + ' ');
  field.append(input);
  return field;
}

function setupCreativeWizard() {
  const wizard = byId('creative-wizard');
  const form = byId('production-form');
  const title = byId('production-name');
  const topic = byId('production-topic');
  const duration = byId('production-duration');
  const loaded = storedBrief('studio-creative-draft');
  title.value = loaded.title || '';
  topic.value = loaded.topic || '';
  if (loaded.duration) duration.value = loaded.duration;
  const enabled = element('input');
  enabled.type = 'checkbox';
  enabled.checked = loaded.enabled ?? true;
  enabled.id = 'professional-brief';
  wizard.append(wizardField('Use the cinematic creative brief', enabled));
  const content = element('div');
  wizard.append(content);
  const presets = element('select');
  presets.setAttribute('aria-label','Creative presets');
  const toolbar = element('div');
  toolbar.className = 'toolbar';
  const updatePresets = () => {
    presets.replaceChildren(new Option('Creative presets', ''),
      ...Object.keys(storedBrief('studio-creative-presets')).map(name => new Option(name,name)));
  };
  updatePresets();
  const savePreset = element('button','Save as preset');
  savePreset.type = 'button';
  toolbar.append(presets,savePreset);
  content.append(toolbar);
  const pages = [];
  const next = element('button','Next');
  const back = element('button','Back');
  next.type = back.type = 'button';
  const status = element('span');
  const fields = [];
  const presetOptions = ['mode','language','layout','size','style'];
  for (const name of presetOptions) {
    if (loaded.options?.[name]) byId('production-' + name).value = loaded.options[name];
  }
  for (const [group, label, names] of briefGroups) {
    const page = element('fieldset');
    page.append(element('legend',label),element('p','Leave a field blank to let AI decide.'));
    for (const name of names) {
      const input = element('textarea');
      input.rows = name === 'description' || group === 'characters' ? 2 : 1;
      input.maxLength = 1400;
      input.placeholder = 'Let AI decide';
      input.value = loaded.sections?.[group]?.[name] || '';
      fields.push({group,name,input});
      page.append(wizardField(name.replaceAll('_',' '),input));
    }
    content.append(page);
    pages.push(page);
  }
  const characterFiles = element('input');
  characterFiles.type = 'file';
  characterFiles.multiple = true;
  characterFiles.accept = 'image/png,image/jpeg,image/webp';
  characterFiles.id = 'wizard-reference-files';
  pages[3].append(wizardField('Character or visual references (use the character name as the filename)',characterFiles));
  const target = element('select');
  target.id = 'wizard-target';
  target.append(new Option('Google Flow','flow'),new Option('Gemini / Veo','gemini'));
  target.value = loaded.target || 'flow';
  const fps = element('select');
  fps.id = 'wizard-fps';
  for (const rate of [24,25,30]) fps.add(new Option(rate + ' fps',rate));
  fps.value = String(loaded.fps || 24);
  const refs = element('input');
  refs.id = 'wizard-reference-generation';
  refs.type = 'checkbox';
  refs.checked = loaded.references ?? true;
  pages.at(-1).append(wizardField('Prompt target',target),wizardField('Export frame rate',fps),
    wizardField('Generate reference images with Cloudflare Workers Free',refs));
  const review = element('fieldset');
  const summary = element('div');
  const consent = element('input');
  consent.type = 'checkbox';
  consent.id = 'wizard-approval';
  review.append(element('legend','Review and approve'),summary,
    wizardField('I approve this creative brief and want Manny Studio to start pre-production.',consent));
  content.append(review);
  pages.push(review);
  const navigation = element('div');
  navigation.className = 'toolbar';
  navigation.append(back,status,next);
  content.append(navigation);
  let step = 0;
  const draft = () => {
    const sections = {};
    for (const {group,name,input} of fields) {
      if (input.value.trim()) (sections[group] ||= {})[name] = input.value.trim();
    }
    return {enabled:enabled.checked,title:title.value,topic:topic.value,duration:duration.value,
      options:Object.fromEntries(presetOptions.map(name=>[name,byId('production-' + name).value])),
      target:target.value,fps:Number(fps.value),references:refs.checked,sections};
  };
  const render = () => {
    content.hidden = !enabled.checked;
    const submit = form.querySelector('[type=submit]');
    submit.hidden = enabled.checked && step !== pages.length-1;
    submit.textContent = enabled.checked ? 'Approve brief and start' : 'Create production';
    pages.forEach((page,index) => { page.hidden = index !== step; });
    back.disabled = step === 0;
    next.hidden = step === pages.length-1;
    status.textContent = (step+1) + ' / ' + pages.length;
    if (step === pages.length-1) {
      const values = draft();
      summary.replaceChildren(element('h3', values.title || values.topic || 'Untitled production'),
        element('p', values.topic), element('p', values.duration + ' seconds · ' + values.fps + ' fps · ' +
          target.selectedOptions[0].text + ' · ' + byId('production-size').value + 'p · ' + byId('production-layout').value),
        element('p', values.references ? 'Cloudflare reference generation enabled.' : 'Use uploaded references only.'),
        ...[...characterFiles.files].map(file=>element('p','Reference file: ' + file.name)),
        formatted(values.sections));
    }
  };
  next.onclick = () => { step = Math.min(step+1,pages.length-1); render(); };
  back.onclick = () => { step = Math.max(0,step-1); render(); };
  savePreset.onclick = () => {
    const name = window.prompt('Preset name');
    if (!name?.trim()) return;
    const {sections,target,fps,references,duration,options} = draft();
    localStorage.setItem('studio-creative-presets',JSON.stringify({...storedBrief('studio-creative-presets'),
      [name.trim()]:{sections,target,fps,references,duration,options}}));
    updatePresets();
  };
  presets.onchange = () => {
    const preset = storedBrief('studio-creative-presets')[presets.value];
    if (!preset) return;
    for (const {group,name,input} of fields) input.value = preset.sections[group]?.[name] || '';
    target.value = preset.target; fps.value = preset.fps; refs.checked = preset.references;
    duration.value = preset.duration;
    for (const name of presetOptions) {
      if (preset.options?.[name]) byId('production-' + name).value = preset.options[name];
    }
    consent.checked = false;
    localStorage.setItem('studio-creative-draft',JSON.stringify(draft()));
    render();
  };
  form.addEventListener('input',event => {
    if (event.target !== consent) consent.checked = false;
    localStorage.setItem('studio-creative-draft',JSON.stringify(draft()));
    if (event.target !== consent) render();
  });
  wizard.readBrief = () => {
    if (!enabled.checked) return null;
    if (!consent.checked || step !== pages.length-1) throw new Error('Review and approve the creative brief first.');
    const {target,fps,references,sections} = draft();
    return {approved:true,target,fps,references,sections};
  };
  wizard.clearDraft = () => {
    localStorage.removeItem('studio-creative-draft');
    consent.checked = false;
    characterFiles.value = '';
    for (const {input} of fields) input.value = '';
    step = 0;
    render();
  };
  render();
}

function approvedCreativeBrief() { return byId('creative-wizard').readBrief(); }
function clearCreativeDraft() { byId('creative-wizard').clearDraft(); }

async function uploadWizardReferences(id) {
  for (const file of byId('wizard-reference-files').files) {
    try {
      const image = await cloudReference(file);
      const asset = await api('productions/' + id + '/assets', postJson({
        kind:'reference', route:'manual_flow', label:file.name.replace(/\.[^.]+$/, '').slice(0,120),
      }));
      await api('assets/' + asset.id + '/file', putAsset(image));
    } catch (error) {
      return 'Production queued. A reference could not be imported. Upload it from Assets. ' + error.message;
    }
  }
  return '';
}

const promptDrafts = new Map();
const bibleDrafts = new Map();
let currentPromptPanel;

function buildPromptStudio(run) {
  const panel = element('section');
  panel.append(element('p','Loading the production bible and shot list…'));
  currentPromptPanel = {panel,id:run.id,files:new Map()};
  queueMicrotask(refreshPromptStudio);
  return panel;
}

function editorDraft(workflow,shot) {
  const key = workflow + '/' + shot.id;
  return [key,promptDrafts.get(key) || {prompt:shot.prompt,direction:shot.direction || ''}];
}

async function refreshPromptStudio() {
  const state = currentPromptPanel;
  if (!state?.panel.isConnected || state.loading || busy(state.panel) || state.files.size) return;
  state.loading = true;
  try {
    const data = await api('productions/' + state.id + '/prompt-studio');
    if (!state.panel.isConnected || busy(state.panel) || state.files.size) return;
    const snapshot = JSON.stringify(data);
    if (snapshot !== state.snapshot) {
      drawPromptStudio(state,data);
      state.snapshot = snapshot;
    }
  } catch (error) {
    if (!state.snapshot) state.panel.replaceChildren(element('p',error.message));
  } finally {
    state.loading = false;
  }
}

function drawPromptStudio(state,data) {
  const {panel,id,files} = state;
  const open = new Set([...panel.querySelectorAll('details[open]')].map(el=>el.id));
  const base = 'productions/' + id;
  const studio = base + '/prompt-studio';
  const ready = data.ready ? data.shots.filter(shot=>shot.prompt).length : 0;
  const done = shot => shot.clips.some(clip=>clip.state === 'completed');
  const imported = data.shots.filter(done);
  const sum = imported.reduce((total,shot)=>total+shot.duration,0);
  const nativeTotal = imported.reduce((total,shot)=>{
    const clip = shot.clips.find(item=>item.id===shot.selected) || shot.clips.find(item=>item.state==='completed');
    return total + (JSON.parse(clip?.details || '{}').duration || 0);
  },0);
  const refs = data.shots.filter(shot=>shot.references.length).length;
  const header = element('div');
  header.className = 'section-head';
  header.append(element('h2','Prompt Studio'),postDownload('Download production brief','/api/' + studio + '?download=true'));
  const progress = element('p',ready + '/' + data.shots.length + ' prompts ready · ' + refs + ' shots with references · ' +
    imported.length + ' clips imported · ' + (data.shots.length-imported.length) + ' remaining · ' +
    sum.toFixed(2) + '/' + data.duration + ' seconds covered · ' + nativeTotal.toFixed(2) + 's native footage');
  const bible = element('details');
  bible.id = 'studio-bible-' + id;
  bible.open = open.has(bible.id);
  bible.append(element('summary','Approved production bible v' + data.version),formatted(data.bible));
  const revision = element('details');
  revision.id = 'studio-bible-edit-' + id;
  revision.open = open.has(revision.id);
  const bibleFields = [];
  for (const [group,label,names] of briefGroups) {
    const part = element('details');
    part.append(element('summary',label));
    for (const name of names) {
      const input = element('textarea');
      input.rows = 1; input.maxLength = 1400;
      const draftKey = id + '/' + group + '/' + name;
      input.value = bibleDrafts.get(draftKey) ?? data.bible.sections[group]?.[name] ?? '';
      input.oninput = () => bibleDrafts.set(draftKey,input.value);
      bibleFields.push({group,name,input});
      part.append(wizardField(name.replaceAll('_',' '),input));
    }
    revision.append(part);
  }
  revision.prepend(element('summary','Revise the approved brief'));
  revision.append(element('p','A new version updates prompt context. Review affected shots and regenerate only when needed. Existing clips are retained.'),
    mediaButton('Approve new bible version',async()=>{
      const sections = {};
      for (const {group,name,input} of bibleFields) {
        if (input.value.trim()) (sections[group] ||= {})[name] = input.value.trim();
      }
      await api(studio + '/bible',postJson({approved:true,sections},'PUT'));
      for (const {group,name} of bibleFields) bibleDrafts.delete(id + '/' + group + '/' + name);
      await refreshPromptStudio();
    }));
  bible.append(revision);
  const sources = element('details');
  sources.id = 'studio-sources-' + id;
  sources.open = open.has(sources.id);
  sources.append(element('summary','Research sources and coverage'),element('p',
    'Catalog records are source evidence. Story, direction, and suggested visuals are creative decisions.'),formatted(data.research));
  const library = element('details');
  library.id = 'studio-references-' + id;
  library.open = open.has(library.id);
  library.append(element('summary','Character and environment references'),element('p',
    'Attach references when your generator supports them. The generated clip may vary.'));
  for (const reference of data.references) {
    const row = element('p');
    row.append(mediaLink(reference.label,assetUrl(reference.id)));
    if (reference.workflow_id === id && reference.provider === 'cloudflare') {
      row.append(mediaButton('Regenerate reference', ()=>
        api(studio + '/reference/' + reference.id,postJson({}))));
    }
    const older = (data.reference_history || []).filter(asset=>asset.label===reference.label&&asset.id!==reference.id);
    for (const version of older) row.append(document.createTextNode(' '),mediaLink('Version #' + version.id,assetUrl(version.id)));
    library.append(row);
  }
  const notices = data.warnings.map(warning=>element('p',warning));
  if (!data.ready) notices.unshift(element('p','Prompts are drafts until the storyboard review is approved.'));
  const rows = element('div');
  rows.className = 'overview-list';
  const next = data.shots.find(shot=>!done(shot));
  const jump = next && studioLink('Next shot without a clip','studio-shot-' + next.id);
  if (jump) jump.onclick = event => { event.preventDefault(); byId('studio-shot-' + next.id)?.scrollIntoView({block:'start'}); };
  const batch = mediaButton('Import selected clips',async()=>{
    if (!files.size) throw new Error('Choose a clip file for at least one shot.');
    for (const [shot,file] of [...files]) {
      const item = data.shots.find(entry=>entry.id===shot);
      try {
        const pending = item.clips.find(clip=>clip.state==='awaiting_input');
        const asset = pending || {kind:'video',id:(await api(base + '/assets',postJson({
          kind:'video',shot,route:'manual_flow',regenerate:true,
        }))).id};
        await uploadMedia(asset,file);
        files.delete(shot);
        byId('studio-file-' + shot).value = '';
        if (item.selected && item.selected !== asset.id) {
          try { await api(base + '/version/' + asset.id,postJson({})); }
          catch (error) { throw new Error('Clip saved. Select it from version history when ready. ' + error.message); }
        }
      } catch (error) { throw new Error('Shot ' + shot + ': ' + error.message); }
    }
    await refreshPromptStudio();
  });
  for (const shot of data.shots) {
    const card = element('article');
    card.className = 'media-shot';
    card.id = 'studio-shot-' + shot.id;
    card.append(element('h3',shot.scene + ' · ' + (shot.purpose || shot.action)),
      element('p',shot.start_at.toFixed(2) + '–' + shot.end_at.toFixed(2) + 's · ' + shot.duration.toFixed(2) +
        's edited · Request at least ' + shot.requested_duration + 's from your generator'),
      element('p',done(shot) ? 'Clip imported' : 'Waiting for cinematic clip'),
      element('p',shot.audio));
    for (const ref of shot.references) {
      const preview = element('img');
      preview.src = assetUrl(ref.id);
      preview.loading = 'lazy';
      preview.alt = ref.label || 'Shot reference';
      preview.className = 'prompt-reference';
      card.append(preview,postDownload('Download ' + (ref.label || 'reference'),assetUrl(ref.id)));
    }
    const full = element('details');
    full.id = 'full-prompt-' + shot.id;
    full.open = open.has(full.id);
    full.append(element('summary','Full cinematic prompt'),element('pre',shot.prompt || 'Prompt pending.'));
    card.append(full);
    if (shot.prompt) {
      card.append(mediaButton('Copy prompt',()=>navigator.clipboard.writeText(shot.prompt)),
        mediaLink('Open Gemini','https://gemini.google.com/'),mediaLink('Open Google Flow','https://labs.google/fx/tools/flow'));
      const [key,draft] = editorDraft(id,shot);
      const edit = element('details');
      edit.id = 'prompt-edit-' + shot.id;
      edit.open = open.has(edit.id);
      const prompt = element('textarea'); prompt.value = draft.prompt; prompt.rows = 5; prompt.maxLength = 9500;
      const direction = element('textarea'); direction.value = draft.direction; direction.maxLength = 1000;
      prompt.oninput = () => { draft.prompt = prompt.value; promptDrafts.set(key,draft); };
      direction.oninput = () => { draft.direction = direction.value; promptDrafts.set(key,draft); };
      const save = async regenerate => {
        await api(studio + '/' + shot.id,postJson({prompt:prompt.value,direction:direction.value,regenerate},'PUT'));
        promptDrafts.delete(key);
        await refreshPromptStudio();
      };
      edit.append(element('summary','Edit prompt or override direction'),wizardField('Prompt',prompt),
        wizardField('Direction for this shot only',direction),mediaButton('Save prompt',()=>save(false)),
        mediaButton('Regenerate prompt with Gemini',()=>save(true)));
      if (shot.prompt_state) edit.append(element('p','Regeneration: ' + shot.prompt_state.replaceAll('_',' ')));
      card.append(edit);
    }
    if (data.ready) {
      const file = element('input');
      file.type = 'file'; file.accept = 'video/mp4,video/webm'; file.id = 'studio-file-' + shot.id;
      file.onchange = () => { if (file.files[0]) files.set(shot.id,file.files[0]); else files.delete(shot.id); };
      card.append(wizardField('Clip file for shot ' + shot.id,file));
      card.append(mediaButton('Regenerate shot reference',async()=>{
        await api(base + '/assets',postJson({kind:'image',shot:shot.id,route:'cloudflare',
          references:shot.references.filter(ref=>ref.kind==='reference'&&ref.provider==='manual import').slice(0,4).map(ref=>ref.id),
          regenerate:true,label:'Shot start frame'}));
        await refreshPromptStudio();
      }));
    }
    const clips = shot.clips.filter(clip=>clip.state === 'completed');
    if (clips.length) {
      const selected = clips.find(clip=>clip.id===shot.selected) || clips[0];
      card.append(assetPreview(selected));
      card.append(mediaButton('Copy Gemini review checklist',()=>navigator.clipboard.writeText(
        'Review the attached video clip. Check identity, wardrobe, setting, continuity, plausible motion, audio and visible artifacts. ' +
        'Report what is visible, flag uncertainty, and suggest specific corrections. Expected shot: ' +
        shot.action + '. Expected edited duration: ' + shot.duration.toFixed(2) + ' seconds.'
      )));
      const history = element('details');
      history.id = 'studio-history-' + shot.id;
      history.open = open.has(history.id);
      history.append(element('summary','Clip version history'));
      for (const clip of clips) {
        const details = JSON.parse(clip.details || '{}');
        history.append(mediaLink('Open version #' + clip.id,assetUrl(clip.id)));
        if (details.width) history.append(element('p',details.width + ' × ' + details.height + ' native · ' +
          details.duration.toFixed(2) + 's ' + (details.warning || '')));
        if (clip.id !== shot.selected) history.append(mediaButton('Use this version',()=>
          api(base + '/version/' + clip.id,postJson({})).then(refreshPromptStudio)));
      }
      card.append(history);
    }
    rows.append(card);
  }
  panel.replaceChildren(header,progress,bible,sources,library,...notices,...(jump ? [jump] : []),...(data.ready ? [batch] : []),rows);
}

studioPoll(refreshPromptStudio,4000);
