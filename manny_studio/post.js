const postDrafts = new Map();
const voiceVariants = ['m1', 'f2', 'm3', 'f3', 'm4', 'f4', 'm5', 'f5'];

function postOptions(label, pairs, value, change) {
  const wrapper = element('label', label + ' ');
  const select = element('select');
  for (const [title, key] of pairs) select.add(new Option(title, key));
  select.value = value;
  select.addEventListener('change', () => change(select.value));
  wrapper.append(select);
  return wrapper;
}

function jobOptions(asset) {
  return asset.options ? JSON.parse(asset.options) : {};
}

function statusLine(asset) {
  return element('p', asset.kind + ' · ' + asset.state.replaceAll('_', ' ') +
    (asset.message ? ' · ' + asset.message : ''));
}

function postDownload(label, url) {
  const link = element('a', label);
  link.href = url;
  link.download = '';
  return link;
}

function soundLibrary(run, open) {
  const library = element('details');
  library.id = 'post-audio-library-' + run.id;
  library.open = open.has(library.id);
  library.append(element('summary', 'Import licensed music or sound effects'));
  const title = element('input');
  title.placeholder = 'Track title';
  title.setAttribute('aria-label', 'Track title');
  const source = element('input');
  source.placeholder = 'Creator and attribution link';
  source.setAttribute('aria-label', 'Creator and attribution');
  const file = element('input');
  file.type = 'file';
  file.accept = 'audio/wav,audio/mpeg,audio/ogg';
  file.setAttribute('aria-label', 'Audio track');
  let kind = 'music';
  let license = 'CC0';
  library.append(postOptions('Track type', [['Music', 'music'], ['Sound effect', 'effect']], kind, value => { kind = value; }),
    postOptions('License', ['CC0', 'Public domain', 'CC BY 4.0', 'CC BY-SA 4.0'].map(value => [value, value]),
      license, value => { license = value; }), title, source, file,
    mediaButton('Import track', async () => {
      if (!file.files[0] || !title.value.trim() || !source.value.trim()) {
        throw new Error('Choose a track and enter its title and attribution.');
      }
      const uploaded = file.files[0];
      const asset = await api('productions/' + run.id + '/sound', postJson({
        kind, name: title.value, source: source.value, license,
      }));
      await uploadMedia({id: asset.id, kind}, uploaded);
    }));
  for (const asset of run.assets.filter(item => ['music', 'effect'].includes(item.kind) && item.state === 'awaiting_input')) {
    library.append(statusLine(asset), importControl(asset));
  }
  return library;
}

function voicePanel(run, draft, open) {
  const panel = element('details');
  panel.id = 'post-voices-' + run.id;
  panel.open = open.has(panel.id);
  const list = element('ul');
  const name = element('input');
  name.placeholder = 'Narrator or character name';
  name.setAttribute('aria-label', 'Speaker name');
  name.value = draft.speaker || '';
  name.addEventListener('input', () => { draft.speaker = name.value; });
  const load = async () => {
    const voices = await api('productions/' + run.id + '/voices');
    list.replaceChildren(...voices.map(voice => element('li', voice.speaker + ' · ' + voice.language +
      ' · ' + voice.variant + ' · ' + voice.rate + ' words/min')));
  };
  panel.append(element('summary', 'Project voices'), name,
    postOptions('Voice variant', voiceVariants.map(voice => [voice, voice]), draft.variant,
      value => { draft.variant = value; }),
    mediaButton('Save voice for selected language', async () => {
      await api('productions/' + run.id + '/voice', {...postJson({
        speaker: name.value, language: draft.language, variant: draft.variant,
      }), method: 'PUT'});
      await load();
      byId('production-notice').textContent = 'Project voice saved for future renders.';
    }),
    mediaButton('Show saved voices', load), list);
  return panel;
}

function renderPost(run, shots, open) {
  const draft = postDrafts.get(run.id) || {
    language: run.automation?.spec.language || 'en', layout: run.automation?.spec.layout || 'horizontal',
    size: String(run.automation?.spec.final_size || 720), transition: 'fade',
    music: 'builtin', effect: '', scripts: {}, visuals: {}, variant: 'm1',
  };
  postDrafts.set(run.id, draft);
  const base = 'productions/' + run.id + '/post';
  const post = data => api(base, postJson({
    language: draft.language, layout: draft.layout, size: Number(draft.size), transition: draft.transition,
    visuals: Object.fromEntries(Object.entries(draft.visuals).filter(([, id]) => id).map(([shot, id]) => [shot, Number(id)])),
    ...data,
  }));
  const section = element('section');
  section.append(element('h4', 'Audio and edit'));
  const controls = [
    ['Language', [['English', 'en'], ['Hindi', 'hi']], 'language'],
    ['Format', [['Horizontal', 'horizontal'], ['Vertical', 'vertical'], ['Square', 'square']], 'layout'],
    ['Final resolution', [['720p', '720'], ['1080p', '1080']], 'size'],
    ['Transitions', [['Fade at cuts', 'fade'], ['Straight cuts', 'cut']], 'transition'],
  ];
  for (const [label, values, key] of controls) {
    section.append(postOptions(label, values, draft[key], value => {
      draft[key] = value;
      if (key === 'language') {
        productionCache.get(run.id).snapshot = '';
        document.activeElement.addEventListener('blur', () => refreshProductions().catch(productionError), {once:true});
      }
    }));
  }
  for (const [label, kind, builtin] of [['Music', 'music', 'Ambient bed'], ['Sound effects', 'effect', 'Signal cue']]) {
    const tracks = run.assets.filter(asset => asset.kind === kind && asset.state === 'completed');
    section.append(postOptions(label, [['None', ''], [builtin, 'builtin'],
      ...tracks.map(asset => [asset.label, String(asset.id)])], draft[kind], value => { draft[kind] = value; }));
  }
  section.append(mediaButton('Queue final MP4', () => post({
    action: 'export', music: draft.music === 'builtin' ? 'builtin' : Number(draft.music) || null,
    effect: draft.effect === 'builtin' ? 'builtin' : Number(draft.effect) || null,
  })), soundLibrary(run, open), voicePanel(run, draft, open));
  const grid = element('div');
  grid.className = 'media-grid';
  shots.forEach((shot, index) => {
    const number = index + 1;
    const card = element('article');
    card.className = 'media-shot';
    card.append(element('h5', 'Scene ' + number));
    const input = element('textarea');
    input.rows = 3;
    input.setAttribute('aria-label', 'Narration and dialogue for scene ' + number);
    const key = draft.language + number;
    const jobs = run.assets.filter(asset => asset.shot === number &&
      ['speech', 'segment'].includes(asset.kind) && jobOptions(asset).language === draft.language);
    const lastSpeech = jobs.find(asset => asset.kind === 'speech');
    const stored = lastSpeech && lastSpeech.details && JSON.parse(lastSpeech.details).cues;
    input.value = draft.scripts[key] ?? (stored ? stored.map(line => line.speaker + ' | ' + line.text).join('\n') :
      draft.language === 'en' ? shot.audio.replace(/^Narration:\s*/i, '') : '');
    input.placeholder = 'Speaker | spoken line. Leave blank to use the storyboard.';
    input.addEventListener('input', () => { draft.scripts[key] = input.value; });
    const visuals = run.assets.filter(asset => asset.shot === number && asset.state === 'completed' &&
      ['image', 'video'].includes(asset.kind));
    card.append(input, postOptions('Visual', [['Latest clip or still', ''],
      ...visuals.map(asset => [asset.kind + ' #' + asset.id, String(asset.id)])],
      draft.visuals[number] || '', value => { draft.visuals[number] = value; }),
    mediaButton(lastSpeech ? 'Regenerate speech' : 'Generate speech', async () => {
      const lines = input.value.split(/\r?\n/).filter(line => line.trim()).map(line => {
        const split = line.indexOf('|');
        return split < 0 ? {speaker: 'Narrator', text: line.trim()} :
          {speaker: line.slice(0, split).trim(), text: line.slice(split + 1).trim()};
      });
      await post({action: 'speech', shot: number, lines: lines.length ? lines : null});
    }), mediaButton('Render 540p scene preview', () => post({action: 'segment', shot: number, size: 540})));
    for (const kind of ['speech', 'segment']) {
      const latest = jobs.find(job => job.kind === kind);
      const finished = jobs.find(job => job.kind === kind && job.state === 'completed');
      if (latest) card.append(statusLine(latest));
      if (finished && kind === 'speech') {
        const audio = element('audio');
        audio.controls = true;
        audio.preload = 'none';
        audio.src = assetUrl(finished.id);
        card.append(audio);
        if (run.automation && jobOptions(finished).target_frames) {
          card.append(mediaButton('Use narration in production', async () => {
            await api('productions/' + run.id + '/version/' + finished.id, postJson({}));
            byId('production-notice').textContent = 'Narration selected. The affected scene and next export will rebuild.';
          }));
        }
      }
      if (finished && kind === 'segment') {
        const visual = run.assets.find(asset => asset.id === jobOptions(finished).visual_id);
        if (visual) card.append(element('p', visual.kind === 'image'
          ? 'Motion-based image animation · ' + visualOrigin(visual) : visualOrigin(visual)));
        card.append(assetPreview({...finished, kind: 'video'}));
      }
    }
    grid.append(card);
  });
  section.append(grid);
  const exports = run.assets.filter(asset => asset.kind === 'export');
  for (const asset of exports) {
    const detail = element('details');
    detail.id = 'post-export-' + asset.id;
    detail.open = open.has(detail.id);
    const options = jobOptions(asset);
    detail.append(element('summary', 'Export #' + asset.id + ' · ' + options.layout + ' · ' +
      options.size + ' px · ' + options.language + ' · ' + asset.state), statusLine(asset));
    if (asset.state === 'completed') {
      const preview = assetPreview({...asset, kind: 'video'});
      const track = element('track');
      track.kind = 'subtitles';
      track.srclang = options.language;
      track.label = options.language === 'hi' ? 'Hindi' : 'English';
      track.src = '/api/assets/' + asset.id + '/subtitles?format=vtt';
      track.default = true;
      preview.append(track);
      detail.append(preview, postDownload('Download MP4', assetUrl(asset.id)),
        document.createTextNode(' · '), postDownload('Download subtitles', '/api/assets/' + asset.id + '/subtitles'));
    }
    section.append(detail);
  }
  return section;
}
