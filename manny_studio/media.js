const mediaDrafts = new Map();
const activeMediaStates = new Set(['queued', 'running', 'paused', 'awaiting_input']);

function assetUrl(id) {
  return '/api/assets/' + id + '/file';
}

function mediaButton(label, task) {
  const button = element('button', label);
  button.type = 'button';
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      await task();
      await refreshProductions();
    } catch (error) {
      byId('production-notice').textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  return button;
}

function mediaLink(label, url) {
  const link = element('a', label);
  link.href = url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  return link;
}

function assetPreview(asset) {
  if (asset.kind === 'video') {
    const video = element('video');
    video.src = assetUrl(asset.id);
    video.controls = true;
    video.preload = 'metadata';
    return video;
  }
  const image = element('img');
  image.src = assetUrl(asset.id);
  image.alt = asset.label || 'Storyboard shot ' + asset.shot;
  image.loading = 'lazy';
  return image;
}

function visualOrigin(asset) {
  if (asset.kind === 'video' && asset.provider === 'cogvideo') return 'AI-generated video · CogVideoX-Flash';
  if (asset.kind === 'video') return asset.provider === 'ffmpeg'
    ? 'Motion-based image animation' : 'Imported video clip · AI origin unverified';
  if (asset.provider === 'story_card') return 'Locally illustrated story card';
  if (asset.provider === 'cloudflare' || asset.provider === 'sd_cli') return 'AI-generated still image';
  return 'Imported image';
}

async function cloudReference(file) {
  const bitmap = await createImageBitmap(file);
  try {
    const scale = Math.min(1, 500 / Math.max(bitmap.width, bitmap.height));
    const canvas = element('canvas');
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return await new Promise((resolve, reject) => canvas.toBlob(
      blob => blob ? resolve(blob) : reject(new Error('Could not prepare the reference image.')), 'image/png',
    ));
  } finally {
    bitmap.close();
  }
}

async function uploadMedia(asset, file) {
  await api('assets/' + asset.id + '/file', putAsset(asset.kind === 'reference' ? await cloudReference(file) : file));
  byId('production-notice').textContent = 'Asset imported.';
}

function importControl(asset) {
  const input = element('input');
  input.type = 'file';
  input.accept = asset.kind === 'video' ? 'video/mp4,video/webm' :
    ['music', 'effect'].includes(asset.kind) ? 'audio/wav,audio/mpeg,audio/ogg' : 'image/png,image/jpeg,image/webp';
  input.setAttribute('aria-label', 'Import ' + asset.kind);
  input.addEventListener('change', async () => {
    const file = input.files[0];
    if (!file) return;
    input.disabled = true;
    try {
      await uploadMedia(asset, file);
      await refreshProductions();
    } catch (error) {
      byId('production-notice').textContent = error.message;
    } finally {
      input.disabled = false;
      input.value = '';
    }
  });
  return input;
}

function manualAsset(asset, open) {
  const detail = element('details');
  detail.id = 'manual-asset-' + asset.id;
  detail.open = open.has(detail.id);
  detail.append(element('summary', 'Manual ' + asset.kind + ' handoff'),
    mediaLink('Open Google Flow', 'https://labs.google/fx/tools/flow'));
  if (asset.source_id) detail.append(mediaLink('Open start frame', assetUrl(asset.source_id)));
  for (const id of JSON.parse(asset.reference_ids)) detail.append(mediaLink('Open reference ' + id, assetUrl(id)));
  detail.append(element('pre', asset.prompt), mediaButton('Copy prompt', () => navigator.clipboard.writeText(asset.prompt)),
    importControl(asset));
  return detail;
}

function renderMedia(run, shots, open) {
  const section = element('section');
  const draft = mediaDrafts.get(run.id) || {route: 'auto', references: new Set(), name: ''};
  mediaDrafts.set(run.id, draft);
  const base = 'productions/' + run.id;
  const create = data => api(base + '/assets', postJson(data));
  const chosenReferences = () => draft.route === 'sd_cli' ? [] : [...draft.references];
  section.append(element('h4', 'Shot assets'));

  const routes = element('select');
  routes.setAttribute('aria-label', 'Image provider');
  routes.append(new Option('Automatic image route', 'auto'), new Option('Cloudflare Workers Free', 'cloudflare'),
    new Option('Local Stable Diffusion CLI', 'sd_cli'), new Option('Manual image import', 'manual_flow'));
  routes.value = draft.route;
  routes.addEventListener('change', () => { draft.route = routes.value; });
  section.append(routes, mediaButton('Queue all shot images', async () => {
    await api(base + '/images', postJson({route: draft.route, references: chosenReferences()}));
    byId('production-notice').textContent = 'Shot image jobs saved.';
  }));

  const references = element('details');
  references.id = 'media-references-' + run.id;
  references.className = 'reference-picker';
  references.open = open.has(references.id);
  references.append(element('summary', 'Character references'));
  const name = element('input');
  name.placeholder = 'Character name';
  name.maxLength = 120;
  name.value = draft.name;
  name.setAttribute('aria-label', 'Character name');
  name.addEventListener('input', () => { draft.name = name.value; });
  const picker = element('input');
  picker.type = 'file';
  picker.accept = 'image/png,image/jpeg,image/webp';
  picker.setAttribute('aria-label', 'Character reference image');
  const saveReference = mediaButton('Add reference', async () => {
    const file = picker.files[0];
    if (!file || !name.value.trim()) throw new Error('Enter a character name and choose an image.');
    const id = (await create({kind: 'reference', label: name.value.trim()})).id;
    await uploadMedia({id, kind: 'reference'}, file);
    draft.name = '';
  });
  references.append(name, picker, saveReference);
  for (const ref of run.assets.filter(asset => asset.kind === 'reference')) {
    const item = element('div');
    if (ref.state === 'completed') {
      const label = element('label', ref.label);
      const checkbox = element('input');
      checkbox.type = 'checkbox';
      checkbox.checked = draft.references.has(ref.id);
      checkbox.addEventListener('change', () => {
        if (checkbox.checked && draft.references.size >= 4) {
          checkbox.checked = false;
          byId('production-notice').textContent = 'Select up to four references.';
          return;
        }
        if (checkbox.checked) draft.references.add(ref.id);
        else draft.references.delete(ref.id);
      });
      label.prepend(checkbox);
      item.append(label, mediaLink('Preview', assetUrl(ref.id)));
    } else if (ref.state === 'awaiting_input') {
      item.append(element('span', ref.label), importControl(ref));
    }
    references.append(item);
  }
  section.append(references);

  const grid = element('div');
  grid.className = 'media-grid';
  shots.forEach((shot, index) => {
    const number = index + 1;
    const assets = run.assets.filter(asset => asset.shot === number && ['image', 'video'].includes(asset.kind));
    const image = assets.find(asset => asset.kind === 'image' && asset.state === 'completed');
    const clip = assets.find(asset => asset.kind === 'video' && asset.state === 'completed');
    const card = element('article');
    card.className = 'media-shot';
    card.append(element('h5', 'Shot ' + number), element('p', shot.action));
    if (image) card.append(element('p', visualOrigin(image)), assetPreview(image), mediaLink('Open image', assetUrl(image.id)));
    if (clip) card.append(element('p', visualOrigin(clip)), assetPreview(clip), mediaLink('Open clip', assetUrl(clip.id)));
    const completed = assets.filter(asset => asset.state === 'completed');
    if (completed.length) {
      const history = element('details');
      history.id = 'visual-history-' + run.id + '-' + number;
      history.open = open.has(history.id);
      history.append(element('summary', 'Version history (' + completed.length + ')'));
      for (const asset of completed) {
        const item = element('p');
        item.append(mediaLink(visualOrigin(asset) + ' · #' + asset.id, assetUrl(asset.id)));
        if (run.automation && (run.automation.spec.visual_mode === 'cinematic'
          ? asset.kind === 'video' && asset.provider !== 'ffmpeg'
          : run.automation.spec.visual_mode === 'ai_stills' ? asset.kind === 'image' && asset.provider !== 'story_card' : true)) {
          item.append(mediaButton('Use this version', async () => {
            await api(base + '/version/' + asset.id, postJson({}));
            byId('production-notice').textContent = 'Visual selected. The affected scene and next export will rebuild.';
          }));
        }
        history.append(item);
      }
      card.append(history);
    }
    card.append(mediaButton(image ? 'Regenerate image' : 'Queue image', () => create({
      kind: 'image', shot: number, route: draft.route, references: chosenReferences(), regenerate: true,
    })), mediaButton('Import image', () => create({
      kind: 'image', shot: number, route: 'manual_flow', references: [...draft.references], regenerate: true,
    })));
    if (image) {
      card.append(mediaButton('Render motion preview', () => create({
        kind: 'video', shot: number, route: 'ffmpeg', source_id: image.id, regenerate: true,
      })), mediaButton('Manual image-to-video', () => create({
        kind: 'video', shot: number, route: 'manual_flow', references: [...draft.references], source_id: image.id, regenerate: true,
      })), mediaButton('Free AI image-to-video', () => create({
        kind: 'video', shot: number, route: 'cogvideo', source_id: image.id, regenerate: true,
      })));
    }
    card.append(mediaButton('Manual text-to-video', () => create({
      kind: 'video', shot: number, route: 'manual_flow', references: [...draft.references], regenerate: true,
    })));
    if (!assets.some(asset => asset.kind === 'video' && activeMediaStates.has(asset.state))) {
      card.append(mediaButton('Free AI text-to-video', () => create({
        kind: 'video', shot: number, route: 'cogvideo', regenerate: true,
      })));
    }
    for (const asset of assets.filter(asset => activeMediaStates.has(asset.state) || asset.state === 'failed')) {
      card.append(element('p', asset.kind + ' · ' + asset.state.replaceAll('_', ' ') +
        (asset.message ? ' · ' + asset.message : '') +
        (asset.ready_at > Date.now() / 1000 ? ' · Retry ' + new Date(asset.ready_at * 1000).toLocaleString() : '')));
      if (asset.state === 'awaiting_input') card.append(manualAsset(asset, open));
    }
    grid.append(card);
  });
  section.append(grid);
  return section;
}
