'use strict';

const $ = selector => document.querySelector(selector);
const main = $('#main');
const modal = $('#modal');
const modalContent = $('#modal-content');
const dismiss = $('#dismiss');
const live = $('#live');
const isAdmin = location.pathname === '/admin';
const isPresentation = location.pathname === '/anzeige';
const lotNumber = location.pathname.match(/^\/baum\/([0-9]+)\/?$/)?.[1];
const lotReference = new URLSearchParams(location.search).get('ref') ?? history.state?.auctionLotId;
const maxPhotos = 8;
const maxPhotoBytes = 8_000_000;
const plannedLots = 5;
const auctionZone = 'Europe/Berlin';

const money = new Intl.NumberFormat('de-DE', { style: 'currency', currency: 'EUR' });
const shortTime = new Intl.DateTimeFormat('de-DE', { hour: '2-digit', minute: '2-digit' });
const dateTime = new Intl.DateTimeFormat('de-DE', { dateStyle: 'short', timeStyle: 'short' });
const auctionDateTime = new Intl.DateTimeFormat('de-DE', {
  dateStyle: 'long', timeStyle: 'short', timeZone: auctionZone,
});
const auctionDateParts = new Intl.DateTimeFormat('en-GB', {
  timeZone: auctionZone, year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const euro = cents => money.format(cents / 100);
const inputEuro = cents => (cents / 100).toFixed(2).replace('.', ',');
const escape = value => String(value ?? '').replace(/[&<>"']/g, character => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[character]));
const requestId = () => globalThis.crypto?.randomUUID?.() ??
  Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('');

const paths = {
  arrow: 'M5 12h14M13 6l6 6-6 6',
  back: 'M19 12H5m6-6-6 6 6 6',
  check: 'm5 12.5 4.5 4.5L19 7.5',
  down: 'm7 10 5 5 5-5',
  expand: 'M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5',
  plus: 'M12 5.5v13M5.5 12h13',
  pin: 'M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 1 1 14 0Zm-5 0a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z',
  tree: 'M12 3 6.5 10H9l-5 7h16l-5-7h2.5L12 3Zm0 14v4',
  search: 'M17 11a6 6 0 1 1-12 0 6 6 0 0 1 12 0Zm-1.5 4.5 4 4',
  qr: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h2v2h-2zM18 14h2v2h-2zM14 18h2v2h-2zM18 18h2v2h-2z',
  download: 'M12 4v11m-4-4 4 4 4-4M5 16v4h14v-4',
};
function icon(name) {
  return `<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]}"/></svg>`;
}

let data;
let publicData;
let reading;
let saving = false;
let view = '';
let signature = '';
let lotId;
let search = '';
let selectedId;
let mobileDetail = false;
let bidLot;
let bidIsAnalog = false;
let returnFocus;
let toastTimer;
let online;
let retryTimer;
let refreshRequested = false;
let streamReady = false;
let streamWatchdog;
let scanner;

if (isAdmin) {
  document.title = 'Auktionsleitung · Baumauktion';
  document.body.classList.add('admin');
  $('#catalog-link').hidden = false;
  $('#catalog-link').insertAdjacentHTML('beforeend', icon('arrow'));
}
if (isPresentation) {
  document.title = 'Live-Anzeige · Baumauktion';
  document.body.classList.add('presentation');
  if (document.fullscreenEnabled) {
    $('.header-end').insertAdjacentHTML('beforeend', '<button id="fullscreen" class="button button--secondary" type="button">Vollbild</button>');
    const fullscreen = $('#fullscreen');
    fullscreen.onclick = async () => {
      try {
        if (document.fullscreenElement) await document.exitFullscreen();
        else await document.documentElement.requestFullscreen();
      } catch {
        toast('Vollbild ist im Browser gerade nicht verfügbar.', true);
      }
    };
    document.addEventListener('fullscreenchange', () => {
      fullscreen.textContent = document.fullscreenElement ? 'Vollbild beenden' : 'Vollbild';
    });
  }
}

async function api(url, payload) {
  const options = { cache: 'no-store' };
  if (payload !== undefined) {
    options.method = 'POST';
    options.headers = { 'Content-Type': 'application/json', 'X-Auction-Request': '1' };
    options.body = JSON.stringify(payload);
  }
  const response = await fetch(url, options);
  if (!response.ok) {
    if (response.status === 401) {
      if (isAdmin) location.replace('/admin');
      if (isPresentation) location.replace('/admin?weiter=anzeige');
    }
    let message = `Anfrage fehlgeschlagen (${response.status}).`;
    try {
      const error = await response.json();
      if (typeof error.detail === 'string') message = error.detail;
    } catch { /* The response can come from the proxy. */ }
    throw new Error(message);
  }
  return response.json();
}

function state(lot) {
  if (lot.status === 'demo') return ['closed', 'Demo'];
  if (lot.status === 'draft') return ['closed', 'Entwurf'];
  if (lot.status === 'closed') return ['closed', 'Beendet'];
  if (lot.paused) return ['paused', 'Online pausiert'];
  return ['open', 'Offen'];
}
function badge(lot) {
  const [tone, label] = state(lot);
  return `<span class="status status--${tone}">${label}</span>`;
}
function priceLabel(lot) {
  if (lot.status === 'demo') return 'Beispiel-Startpreis';
  if (lot.highest === null) return 'Startpreis';
  return lot.status === 'closed' ? 'Zuschlag' : 'Höchstgebot';
}
function price(lot) {
  return euro(lot.highest ?? lot.start);
}
function displayNumber(number) {
  return String(number).padStart(2, '0');
}
function lotPath(lot) {
  return `/baum/${lot.lot_number}`;
}
function lotLink(lot) {
  return `${lotPath(lot)}?ref=${lot.id}`;
}
function lotRequest(number, ref) {
  const query = new URLSearchParams({ include_demo: 'true', lot_number: number });
  if (ref != null) query.set('ref', ref);
  return '/api/trees?' + query;
}
function resolveDetailAddress(view) {
  const lot = view.trees.find(item => item.id === view.selected_lot);
  if (!lot) return;
  lotId = lot.id;
  const address = new URL(location.href);
  if (address.pathname !== lotPath(lot) || address.searchParams.has('ref')) {
    address.pathname = lotPath(lot);
    address.searchParams.delete('ref');
    history.replaceState({ ...history.state, auctionLotId: lot.id }, '', address);
  }
}
function photoUrl(lotId, photo = 0) {
  return photo ? `/photo/${lotId}/${photo}` : `/photo/${lotId}`;
}
function lotImage(lot, eager = false) {
  return lot.photo
    ? `<img src="${photoUrl(lot.id, lot.photos[0])}" alt="${escape(lot.title)}" ${eager ? 'fetchpriority="high"' : 'loading="lazy"'}>`
    : `<div class="lot-placeholder" role="img" aria-label="Kein Foto vorhanden">${icon('tree')}</div>`;
}
function lotLocation(lot) {
  return lot.location ? `<p class="lot-location">${icon('pin')}<span>${escape(lot.location)}</span></p>` : '';
}
function notice(element, message, error = false) {
  element.textContent = message;
  element.className = error ? 'notice notice--error' : 'notice notice--success';
  element.hidden = false;
}
function toast(message, error = false) {
  let element = $('#toast');
  if (!element) {
    element = document.createElement('div');
    element.id = 'toast';
    element.setAttribute('role', 'status');
    document.body.append(element);
  }
  clearTimeout(toastTimer);
  notice(element, message, error);
  toastTimer = setTimeout(() => { element.hidden = true; }, 5000);
}
function showModal(title, content, opener = document.activeElement) {
  if (!modal.open) returnFocus = opener;
  scanner?.abort();
  scanner = undefined;
  modalContent.innerHTML = `<h2 id="modal-title">${escape(title)}</h2>${content}`;
  modal.classList.remove('printing', 'printing--flyers', 'modal--photos');
  if (!modal.open) modal.showModal();
  modal.scrollTop = 0;
}
function showEmpty(title, description, action = '') {
  return `<div class="empty"><span class="empty-icon">${icon('tree')}</span>
    <h3>${title}</h3><p>${description}</p>${action}</div>`;
}
function visibleLots() {
  const query = search.trim().toLocaleLowerCase('de');
  return data.trees.filter(lot => {
    const text = `${lot.title} Los ${lot.lot_number} ${displayNumber(lot.lot_number)} ${lot.location ?? ''}`;
    return text.toLocaleLowerCase('de').includes(query);
  });
}
function deadlineText() {
  if (!data.closes_at) return '';
  const date = auctionDateTime.format(new Date(data.closes_at));
  return `${data.closed_at ? 'Auktion beendet' : 'Gebote bis'} · ${date} Uhr`;
}
function showDeadlineText(element) {
  const text = deadlineText();
  element.hidden = !text;
  if (element.textContent !== text) element.textContent = text;
}
function countLabel(count) {
  return `${count} ${count === 1 ? 'Los' : 'Lose'}`;
}
function sourceLabel(source) {
  return source === 'analog' ? 'Vor Ort' : 'Online';
}
function setView(name, html) {
  if (view === name) return;
  view = name;
  main.innerHTML = html;
}

function renderCatalog() {
  setView('catalog', `
    <section class="hero" aria-labelledby="catalog-title">
      <div class="hero-body">
        <h1 id="catalog-title"><span>Fünf</span> Weihnachts&shy;bäume</h1>
        <p>Wir versteigern jeden Baum als eigenes Los. Wähle deinen Favoriten und biete direkt mit dem Handy.</p>
        <a class="button button--primary" href="#lose">Zu den Losen ${icon('down')}</a>
      </div>
      <img class="hero-photo" src="/assets/auction-hero.webp" alt="" width="2172" height="724" fetchpriority="high">
    </section>
    <section id="lose" class="catalog" aria-labelledby="lots-heading">
      <div class="section-head">
        <div><h2 id="lots-heading">Die Lose</h2><p id="public-count" class="muted" role="status"></p></div>
        <p id="catalog-deadline" class="deadline-note" role="status" hidden></p>
      </div>
      <p class="notice notice--warning" id="public-paused" hidden>Online-Gebote sind vorübergehend pausiert. Gebote vor Ort sind weiterhin möglich.</p>
      <div id="catalog-grid" class="catalog-grid"></div>
    </section>`);
  renderCatalogLots();
}

function renderCatalogLots() {
  const lots = data.trees;
  const total = data.trees.length;
  const count = $('#public-count');
  const label = total < plannedLots ? `${total} von ${plannedLots} Losen veröffentlicht`
    : `${countLabel(total)} veröffentlicht`;
  if (count.textContent !== label) count.textContent = label;
  showDeadlineText($('#catalog-deadline'));
  $('#public-paused').hidden = !data.paused || Boolean(data.closed_at);
  const grid = $('#catalog-grid');
  const focused = document.activeElement?.closest('[data-lot-link]')?.dataset.lotLink;
  grid.innerHTML = lots.map(lot => `
    <a class="lot-card" data-lot-link="${lot.id}" href="${lotLink(lot)}">
      <div class="lot-media">${lotImage(lot)}</div>
      <div class="lot-body">
        <div class="lot-meta"><span class="lot-number">Los ${displayNumber(lot.lot_number)}</span>${badge(lot)}</div>
        <h3>${escape(lot.title)}</h3>
        ${lotLocation(lot)}
        <p class="lot-desc">${escape(lot.description)}</p>
        <div class="lot-footer">
          <div><span class="price-label">${priceLabel(lot)}</span><strong>${price(lot)}</strong></div>
          <span class="lot-arrow" aria-hidden="true">${icon('arrow')}</span>
        </div>
      </div>
    </a>`).join('') || showEmpty('Noch keine Bäume eingestellt', 'Sobald Lose verfügbar sind, findest du sie hier.');
  if (focused) grid.querySelector(`[data-lot-link="${focused}"]`)?.focus({ preventScroll: true });
}

let presentationRoster;
let featureRoster;
let displayedPrices = new Map();
let highlightedLots = new Set();
let highlightTimer;

function updatePresentationClock() {
  const clock = $('#presentation-time');
  if (!clock || !data) return;
  if (data.closed_at) {
    clock.textContent = 'Auktion beendet';
  } else if (data.closes_at) {
    const remaining = Math.max(0, Math.ceil((Date.parse(data.closes_at) - Date.now()) / 1000));
    const seconds = String(remaining % 60).padStart(2, '0');
    const minutes = String(Math.floor(remaining / 60) % 60).padStart(2, '0');
    const hours = Math.floor(remaining / 3600);
    clock.textContent = remaining ? `Endet in ${hours ? hours + ':' : ''}${minutes}:${seconds}` : 'Auktion endet';
  } else {
    clock.textContent = data.paused ? 'Online-Gebote pausiert' : 'Auktion läuft';
  }
}

function updatePresentationHighlights() {
  for (const card of main.querySelectorAll('.presentation-lot, .presentation-feature[data-lot]')) {
    const highlighted = highlightedLots.has(Number(card.dataset.lot));
    card.classList.toggle('presentation-lot--highlighted', highlighted);
    card.querySelector('.presentation-new').hidden = !highlighted;
  }
}

function renderPresentation() {
  setView('presentation', `
    <section aria-labelledby="presentation-title">
      <div class="presentation-heading">
        <h1 id="presentation-title">Aktuelle Gebote</h1>
        <p id="presentation-time"></p>
      </div>
      <div class="presentation-layout">
        <article class="presentation-feature" id="presentation-feature" hidden></article>
        <section class="presentation-overview" aria-labelledby="presentation-overview-title">
          <h2 id="presentation-overview-title">Alle Lose</h2>
          <div id="presentation-lots"></div>
        </section>
      </div>
    </section>`);
  const grid = $('#presentation-lots');
  const roster = JSON.stringify(data.trees.map(lot => [lot.id, lot.lot_number, lot.title, lot.photos]));
  if (roster !== presentationRoster || (!grid.childElementCount && data.trees.length)) {
    presentationRoster = roster;
    grid.innerHTML = data.trees.map(lot => `
      <article class="presentation-lot" data-lot="${lot.id}">
        <div class="presentation-thumb">${lotImage(lot, true)}</div>
        <div class="presentation-name"><span>Los ${displayNumber(lot.lot_number)}</span><h3>${escape(lot.title)}</h3></div>
        <div class="presentation-price"><span></span><strong></strong></div>
        <span class="presentation-new presentation-new--row" role="img" aria-label="Neues Höchstgebot" hidden></span>
      </article>`).join('') || '<p class="presentation-empty">Noch keine Lose eingestellt.</p>';
  }
  const raised = data.trees.filter(lot => {
    const previous = displayedPrices.get(lot.id);
    return lot.status === 'open' && previous !== undefined && lot.highest !== null &&
      (previous === null || lot.highest > previous);
  });
  if (data.closed_at || raised.length) {
    highlightedLots = new Set(raised.map(lot => lot.id));
    clearTimeout(highlightTimer);
    highlightTimer = setTimeout(() => {
      highlightedLots.clear();
      updatePresentationHighlights();
    }, 10000);
  }
  const featured = data.trees.find(lot => lot.id === data.featured_lot)
    ?? data.trees.find(lot => lot.status === 'open') ?? data.trees[0];
  const focus = $('#presentation-feature');
  focus.hidden = !featured;
  if (featured) {
    focus.dataset.lot = featured.id;
    const snapshot = JSON.stringify([featured.id, featured.lot_number, featured.title, featured.photos]);
    if (snapshot !== featureRoster || !focus.childElementCount) {
      featureRoster = snapshot;
      focus.innerHTML = `
        <div aria-hidden="true" class="presentation-feature-media">${lotImage(featured, true)}</div>
        <div class="presentation-feature-content">
          <div class="presentation-feature-meta"><span>Los ${displayNumber(featured.lot_number)}</span><span class="presentation-new" hidden>Neues Höchstgebot</span></div>
          <h2>${escape(featured.title)}</h2>
          <div class="presentation-price"><span></span><strong></strong></div>
        </div>`;
    }
  }
  $('#presentation-overview-title').hidden = !data.trees.length;
  $('#presentation-title').textContent = data.closed_at ? 'Zuschläge' : 'Aktuelle Gebote';
  displayedPrices = new Map(data.trees.map(lot => [lot.id, lot.highest]));
  for (const lot of data.trees) {
    const card = grid.querySelector(`[data-lot="${lot.id}"]`);
    updatePresentationPrice(card, lot);
  }
  if (featured) updatePresentationPrice(focus, featured);
  updatePresentationHighlights();
  updatePresentationClock();
}

function updatePresentationPrice(card, lot) {
  const noAward = lot.status === 'closed' && lot.highest === null;
  const panel = card.querySelector('.presentation-price');
  panel.classList.toggle('presentation-price--wide', (lot.highest ?? lot.start) >= 1_000_000);
  panel.querySelector('span').textContent = noAward ? 'Ohne Zuschlag' : priceLabel(lot);
  panel.querySelector('strong').textContent = noAward ? '–' : price(lot);
}

function renderDetail() {
  const lot = data.trees.find(item => item.id === lotId);
  if (!lot) {
    setView('missing', `<div class="missing"><h1>Baum nicht gefunden</h1>
      <a class="button button--secondary" href="/">${icon('back')} Zum Katalog</a></div>`);
    return;
  }
  if (lot.status === 'draft') {
    setView('draft', `<div class="missing">
      <p class="lot-number" id="draft-number"></p><h1 id="draft-title"></h1>
      <p class="muted">Dieses Los wird vorbereitet. Hier erscheinen die Informationen, sobald es freigegeben ist.</p>
      <a class="button button--secondary" href="/">${icon('back')} Zum Katalog</a>
    </div>`);
    $('#draft-number').textContent = `Los ${displayNumber(lot.lot_number)}`;
    $('#draft-title').textContent = lot.title;
    document.title = `${lot.title} · Baumauktion`;
    return;
  }
  setView('detail', `
    <a href="/" class="back-link">${icon('back')} Alle Weihnachtsbäume</a>
    <div class="detail-grid">
      <div id="detail-media"></div>
      <section class="detail-info" aria-labelledby="detail-title">
        <div class="lot-meta"><span class="lot-number" id="detail-number"></span><span id="detail-status"></span></div>
        <h1 id="detail-title"></h1>
        <div id="detail-location"></div>
        <p class="detail-description muted" id="detail-description"></p>
        <div class="price-panel">
          <span class="price-label" id="detail-label"></span>
          <strong class="big-price" id="detail-price"></strong>
          <p class="muted" id="detail-minimum"></p>
          <button type="button" class="button button--primary detail-bid" data-action="bid">Gebot abgeben ${icon('arrow')}</button>
        </div>
        <p class="deadline-note detail-deadline" id="detail-deadline" role="status" hidden></p>
        <p class="detail-note">Der Zuschlag erfolgt durch die Auktionsleitung. Bezahlt wird vor Ort.</p>
      </section>
    </div>
    <div class="mobile-bid" id="mobile-bid" hidden>
      <div><span class="price-label">Mindestgebot</span><strong id="mobile-minimum"></strong></div>
      <button type="button" class="button button--primary" data-action="bid">Bieten ${icon('arrow')}</button>
    </div>`);
  document.title = `${lot.title} · Baumauktion`;
  const media = $('#detail-media');
  const gallerySignature = JSON.stringify([lot.title, lot.photos]);
  if (media.dataset.gallery !== gallerySignature) {
    renderGallery(media, lot);
    media.dataset.gallery = gallerySignature;
  }
  $('#detail-number').textContent = `Los ${displayNumber(lot.lot_number)}`;
  $('#detail-title').textContent = lot.title;
  $('#detail-location').innerHTML = lotLocation(lot);
  $('#detail-description').textContent = lot.description;
  $('#detail-description').hidden = !lot.description;
  $('#detail-status').innerHTML = badge(lot);
  $('#detail-label').textContent = priceLabel(lot);
  $('#detail-price').textContent = price(lot);
  const demo = lot.status === 'demo';
  const closed = lot.status === 'closed';
  const bidding = lot.status === 'open' && !lot.paused;
  $('#detail-minimum').textContent = demo ? 'Dieses Demo-Los dient zur Ansicht.' : closed
    ? (lot.highest === null ? 'Ohne Zuschlag beendet.' : 'Der Zuschlag wurde erteilt.')
    : lot.paused ? 'Online-Gebote sind vorübergehend pausiert.' : `Nächstes Mindestgebot ${euro(lot.minimum)}`;
  const paymentNote = $('.detail-note');
  paymentNote.hidden = demo;
  paymentNote.textContent = data.closes_at
    ? 'Zum Auktionsende zählt das höchste gültige Gebot. Bezahlt wird vor Ort.'
    : 'Der Zuschlag erfolgt durch die Auktionsleitung. Bezahlt wird vor Ort.';
  showDeadlineText($('#detail-deadline'));
  if (demo) $('#detail-deadline').hidden = true;
  $('.detail-bid').hidden = !bidding;
  $('#mobile-bid').hidden = !bidding;
  $('#mobile-minimum').textContent = euro(lot.minimum);
}

function renderGallery(media, lot) {
  if (!lot.photos.length) {
    media.innerHTML = `<div class="detail-media">${lotImage(lot, true)}</div>`;
    return;
  }
  const photos = lot.photos;
  media.innerHTML = `<section class="gallery" aria-label="Bildergalerie">
    ${galleryStage(lot)}
    ${photos.length > 1 ? `<div class="gallery-thumbs">
      ${photos.map((photo, index) => `<button type="button" aria-label="Bild ${index + 1} anzeigen" data-index="${index}">
        <img src="${photoUrl(lot.id, photo)}" alt="" loading="lazy">
      </button>`).join('')}
    </div>` : ''}</section>`;
  const gallery = media.querySelector('.gallery');
  bindGallery(gallery);
  gallery.querySelectorAll('.gallery-open').forEach((button, index) => {
    button.onclick = () => showGalleryPhoto(lot, index, button);
  });
}
function galleryStage(lot, { expanded = false, start = 0 } = {}) {
  const photos = lot.photos;
  const multiple = photos.length > 1;
  return `<div class="gallery-stage">
    <div class="gallery-track" ${multiple ? 'tabindex="0" role="group" aria-label="Bilder durchblättern"' : ''}>
      ${photos.map((photo, index) => {
        const label = photos.length === 1 ? lot.title : `${lot.title} · Bild ${index + 1}`;
        const image = `<img src="${photoUrl(lot.id, photo)}" alt="${escape(label)}"
          ${index === start ? 'fetchpriority="high"' : 'loading="lazy"'} draggable="false">`;
        return expanded ? `<div class="gallery-slide photo-frame">${image}</div>`
          : `<button class="detail-media gallery-slide gallery-open" type="button" aria-haspopup="dialog"
              aria-label="${multiple ? `Bild ${index + 1} vergrößern` : 'Foto vergrößern'}">
              ${image}<span class="gallery-expand">${icon('expand')}</span>
            </button>`;
      }).join('')}
    </div>
    ${multiple ? `<button class="icon-button gallery-prev" type="button" aria-label="Vorheriges Bild">${icon('back')}</button>
    <button class="icon-button gallery-next" type="button" aria-label="Nächstes Bild">${icon('arrow')}</button>
    <span class="gallery-count" role="status"></span>` : ''}
  </div>`;
}
function showGalleryPhoto(lot, index, opener) {
  showModal(lot.title, `<section class="gallery" aria-label="Fotos in Großansicht">
    ${galleryStage(lot, { expanded: true, start: index })}</section>`, opener);
  modal.classList.add('modal--photos');
  const gallery = modalContent.querySelector('.gallery');
  bindGallery(gallery, index);
  if (lot.photos.length > 1) gallery.querySelector('.gallery-track').focus({ preventScroll: true });
}
function bindGallery(gallery, start = 0) {
  const track = gallery.querySelector('.gallery-track');
  const length = track.children.length;
  if (length < 2) return;
  const openers = Array.from(track.querySelectorAll('.gallery-open'));
  const thumbs = Array.from(gallery.querySelectorAll('[data-index]'));
  const prev = gallery.querySelector('.gallery-prev');
  const next = gallery.querySelector('.gallery-next');
  const count = gallery.querySelector('.gallery-count');
  let active = -1;
  function update(position) {
    if (position === active) return;
    active = position;
    openers.forEach((opener, index) => { opener.tabIndex = index === active ? 0 : -1; });
    thumbs.forEach((thumb, index) => {
      if (index === active) thumb.setAttribute('aria-current', 'true');
      else thumb.removeAttribute('aria-current');
    });
    prev.disabled = active === 0;
    next.disabled = active === length - 1;
    count.textContent = `${active + 1} / ${length}`;
  }
  function select(index) {
    const position = Math.max(0, Math.min(length - 1, index));
    const focused = document.activeElement;
    track.scrollTo({ left: position * track.clientWidth, behavior: 'instant' });
    update(position);
    if (openers.includes(focused)) openers[position].focus({ preventScroll: true });
    if ((focused === prev && prev.disabled) || (focused === next && next.disabled)) {
      track.focus({ preventScroll: true });
    }
  }
  prev.onclick = () => select(active - 1);
  next.onclick = () => select(active + 1);
  thumbs.forEach((button, index) => { button.onclick = () => select(index); });
  gallery.addEventListener('keydown', event => {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    select(active + (event.key === 'ArrowRight' ? 1 : -1));
  });
  track.addEventListener('scroll', () => {
    const position = Math.round(track.scrollLeft / track.clientWidth);
    if (position >= 0 && position < length) update(position);
  }, { passive: true });
  select(start);
}

function renderAdmin() {
  setView('admin', `
    <section class="desk-heading" aria-labelledby="desk-title">
      <div><h1 id="desk-title">Auktionsleitung</h1><p class="muted" id="admin-summary"></p></div>
      <div class="desk-heading-actions">
        <button class="button button--primary" type="button" data-action="scan" id="scan-tree">${icon('qr')} QR scannen</button>
        <button class="button button--secondary" type="button" data-action="new" id="create-lot">${icon('plus')} Los anlegen</button>
        <button class="button button--secondary" type="button" data-action="prepare" id="prepare-lots">5 Lose vorbereiten</button>
        <button class="button button--secondary" type="button" data-action="flyers" id="show-flyers" hidden>${icon('qr')} Baum-Flyer</button>
      </div>
    </section>
    <div class="desk-deadline">
      <div><strong>Gemeinsames Auktionsende</strong><p id="admin-deadline" class="muted" role="status"></p></div>
      <button class="button button--secondary" type="button" data-action="deadline" id="edit-deadline"></button>
    </div>
    <section class="desk-tools" aria-label="Auktion verwalten">
      <div class="desk-current">
        <span id="admin-bidding" class="status"></span>
        <button class="text-button underlined" type="button" data-action="pause" id="pause-button"></button>
      </div>
      <div class="desk-utilities">
        <button class="button button--secondary" type="button" data-action="demo" id="create-demo">Demo-Los anlegen</button>
        <a class="button button--secondary" id="view-demo" hidden>Demo ansehen ${icon('arrow')}</a>
        <button class="button button--secondary" type="button" data-action="qr" data-id="0">${icon('qr')} Katalog-QR</button>
        <a class="button button--secondary" href="/api/admin/export" id="early-export">${icon('download')} Zuschläge CSV</a>
        <button class="button button--secondary" type="button" data-action="audit">Protokoll</button>
        <button class="button button--secondary" type="button" data-action="trash" id="open-trash">Papierkorb</button>
        <button class="text-button underlined" type="button" data-action="trash-prepared" id="trash-prepared" hidden>Vorbereitung zurücknehmen</button>
        <a class="button button--secondary" href="/anzeige" target="_blank" rel="noopener">Live-Anzeige</a>
        <button class="text-button underlined" type="button" data-action="logout">Abmelden</button>
      </div>
    </section>
    <section class="results" id="auction-results" aria-labelledby="results-title" hidden>
      <div class="section-head">
        <h2 id="results-title">Zuschlagsliste</h2>
        <a class="button button--secondary" href="/api/admin/export">${icon('download')} CSV herunterladen</a>
      </div>
      <div id="winner-list"></div>
    </section>
    <section class="desk" id="desk" aria-label="Lose verwalten">
      <aside class="desk-list" aria-labelledby="desk-list-title">
        <h2 id="desk-list-title">Lose <span id="admin-count"></span></h2>
        <label class="search">${icon('search')}<input id="lot-search" type="search" aria-label="Los suchen" placeholder="Los suchen" autocomplete="off"></label>
        <div id="admin-list"></div>
      </aside>
      <div class="desk-detail" id="desk-detail"></div>
    </section>`);
  const closedLots = data.trees.filter(lot => lot.status === 'closed');
  const total = closedLots.reduce((sum, lot) => sum + (lot.highest ?? 0), 0);
  const openCount = data.trees.filter(lot => lot.status === 'open').length;
  const draftCount = data.trees.filter(lot => lot.status === 'draft').length;
  const demo = data.trees.find(lot => lot.status === 'demo');
  $('#admin-summary').innerHTML = `<strong>${openCount}</strong> offen <span aria-hidden="true">·</span>
    <strong>${closedLots.length}</strong> beendet <span aria-hidden="true">·</span>
    ${draftCount ? `<strong>${draftCount}</strong> Entwürfe <span aria-hidden="true">·</span>` : ''}
    <strong>${euro(total)}</strong> Zuschläge`;
  $('#create-demo').hidden = Boolean(demo);
  $('#view-demo').hidden = !demo;
  if (demo) $('#view-demo').href = lotLink(demo);
  const finished = Boolean(data.closed_at);
  const deadline = $('#admin-deadline');
  const endText = deadlineText() || 'Noch keine Endzeit festgelegt';
  if (deadline.textContent !== endText) deadline.textContent = endText;
  const deadlineButton = $('#edit-deadline');
  deadlineButton.textContent = finished ? 'Auktion wieder starten' : data.closes_at ? 'Auktionsende ändern' : 'Auktionsende festlegen';
  deadlineButton.classList.toggle('button--primary', finished);
  deadlineButton.classList.toggle('button--secondary', !finished);
  $('#create-lot').hidden = finished;
  $('#prepare-lots').hidden = Boolean(data.prepared_lots.length);
  $('#show-flyers').hidden = !data.prepared_lots.length;
  $('#trash-prepared').hidden = !data.prepared_lots.length;
  $('#open-trash').textContent = data.trash.length ? `Papierkorb (${data.trash.length})` : 'Papierkorb';
  $('#early-export').hidden = finished;
  const bidding = $('#admin-bidding');
  bidding.className = `status status--${finished ? 'closed' : data.paused ? 'paused' : 'open'}`;
  bidding.textContent = finished ? 'Auktion beendet' : data.paused ? 'Online-Gebote pausiert' : 'Online-Gebote offen';
  $('#pause-button').hidden = finished;
  $('#pause-button').textContent = data.paused ? 'Freigeben' : 'Pausieren';
  renderWinners(closedLots);
  renderAdminLots();
}

function renderTeam() {
  setView('team', `
    <section class="team-board" aria-labelledby="team-title">
      <div class="team-heading">
        <div><h1 id="team-title">Vor-Ort-Gebote</h1><p id="team-summary" class="muted" role="status"></p></div>
        <div class="team-actions">
          <button class="button button--primary" type="button" data-action="scan" id="scan-tree">${icon('qr')} QR scannen</button>
          <a class="button button--secondary" href="/anzeige" target="_blank" rel="noopener">Live-Anzeige</a>
          <button class="text-button underlined" type="button" data-action="logout">Abmelden</button>
        </div>
      </div>
      <div class="team-lots" id="team-lots"></div>
    </section>`);
  const openCount = data.trees.filter(lot => lot.status === 'open').length;
  const summary = data.closed_at ? 'Auktion beendet' : openCount === 1 ? '1 offenes Los' : `${openCount} offene Lose`;
  if ($('#team-summary').textContent !== summary) $('#team-summary').textContent = summary;
  const list = $('#team-lots');
  const roster = JSON.stringify(data.trees);
  if (list.dataset.roster === roster) return;
  list.dataset.roster = roster;
  const focused = list.contains(document.activeElement) ? document.activeElement.dataset.id : undefined;
  list.innerHTML = data.trees.map(lot => `
    <article class="team-lot">
      <div class="team-lot-header">
        <div class="team-photo">${lotImage(lot)}</div>
        <div><p class="team-lot-label">Los ${displayNumber(lot.lot_number)}${lot.status === 'closed' ? ' · Beendet' : ''}</p>
        <h2>${escape(lot.title)}</h2>${lotLocation(lot)}</div>
      </div>
      <div class="team-lot-bottom">
        <div class="team-price"><span>${lot.status === 'closed' && lot.highest === null ? 'Ohne Zuschlag' : priceLabel(lot)}</span>
          <strong>${lot.status === 'closed' && lot.highest === null ? '–' : price(lot)}</strong></div>
        ${lot.status === 'open' ? `<button class="button button--secondary team-bid" type="button" data-action="manual" data-id="${lot.id}"
          aria-label="Bieten · Vor-Ort-Gebot für Los ${displayNumber(lot.lot_number)}">Bieten ${icon('arrow')}</button>` : ''}
      </div>
    </article>`).join('') || '<p class="team-empty">Es sind noch keine Lose eingestellt.</p>';
  if (focused) (list.querySelector(`[data-id="${focused}"]`) ?? $('#scan-tree')).focus({ preventScroll: true });
}

function contactLink(bid) {
  if (bid.email) {
    return `<a href="mailto:${encodeURIComponent(bid.email).replace('%40', '@')}">${escape(bid.email)}</a>`;
  }
  return `<a href="tel:${escape(bid.phone)}">${escape(bid.phone)}</a>`;
}
function renderWinners(closedLots) {
  $('#auction-results').hidden = !data.closed_at;
  if (!data.closed_at) return;
  const awards = closedLots.filter(lot => lot.winner);
  $('#winner-list').innerHTML = awards.length
    ? `<ul class="winner-list">${awards.map(lot => `
      <li class="winner-row">
        <div><small>Los ${displayNumber(lot.lot_number)}</small><strong>${escape(lot.title)}</strong></div>
        <div><strong>${escape(lot.winner.name)}</strong>${contactLink(lot.winner)}</div>
        <strong class="winner-amount">${euro(lot.winner.amount)}</strong>
      </li>`).join('')}</ul>`
    : '<p class="muted">Es gab keine gültigen Gebote.</p>';
}
function renderAdminLots() {
  const lots = visibleLots();
  const previous = selectedId;
  selectedId = lots.find(lot => lot.id === selectedId)?.id ?? lots[0]?.id;
  if (selectedId !== previous) mobileDetail = false;
  $('#desk').classList.toggle('desk--selected', mobileDetail);
  $('#admin-count').textContent = lots.length;
  const list = $('#admin-list');
  const focused = list.contains(document.activeElement) ? document.activeElement.dataset : {};
  list.innerHTML = lots.map(lot => `
    <div class="desk-lot-row">
      <button class="desk-lot" type="button" aria-pressed="${lot.id === selectedId}" data-action="select" data-id="${lot.id}">
        <span class="desk-thumb">${lotImage(lot)}</span>
        <span class="desk-lot-name"><small>Los ${displayNumber(lot.lot_number)} · ${state(lot)[1]}</small>
          <strong>${escape(lot.title)}</strong><span class="desk-lot-price">${price(lot)}</span></span>
      </button>
      ${lot.status === 'open' ? `<button class="button button--secondary desk-lot-quick" type="button"
        data-action="manual" data-id="${lot.id}" aria-label="Bieten · Vor-Ort-Gebot für Los ${displayNumber(lot.lot_number)}">Bieten</button>` : ''}
    </div>`).join('') || `<p class="list-empty">${data.trees.length ? 'Keine passenden Lose.' : 'Noch keine Lose.'}</p>`;
  if (focused.id) {
    const replacement = list.querySelector(`[data-action="${focused.action}"][data-id="${focused.id}"]`)
      ?? list.querySelector(`[data-action="select"][data-id="${focused.id}"]`);
    (replacement ?? $('#lot-search')).focus({ preventScroll: true });
  }
  renderAdminLot(lots.find(lot => lot.id === selectedId));
}
function renderAdminLot(lot) {
  const panel = $('#desk-detail');
  const focused = panel.contains(document.activeElement) ? document.activeElement.dataset : {};
  if (!lot) {
    panel.innerHTML = data.trees.length
      ? showEmpty('Kein Los ausgewählt', 'Passe die Suche an.')
      : showEmpty('Das erste Los anlegen', 'Erfasse Name, Startpreis und optional ein Foto.',
          data.closed_at ? '' : `<button class="button button--secondary" type="button" data-action="new">${icon('plus')} Los anlegen</button>`);
    return;
  }
  const closed = lot.status === 'closed';
  const demo = lot.status === 'demo';
  const draft = lot.status === 'draft';
  const bids = lot.bids;
  panel.innerHTML = `
    <button class="back-link desk-back" type="button" data-action="back">${icon('back')} Zur Losliste</button>
    <div class="desk-lot-head">
      <div><div class="lot-meta"><span class="lot-number">Los ${displayNumber(lot.lot_number)}</span>${badge(lot)}</div>
      <h2>${escape(lot.title)}</h2></div>
      <div class="lot-actions">
        <button class="button button--secondary" type="button" data-action="edit" data-id="${lot.id}">Bearbeiten</button>
        <button class="button button--secondary" type="button" data-action="qr" data-id="${lot.id}">${icon('qr')} QR-Code</button>
        <button class="button button--secondary button--delete" type="button" data-action="trash-tree" data-id="${lot.id}">Löschen</button>
      </div>
    </div>
    ${lotLocation(lot)}
    ${lot.description ? `<p class="desk-description muted">${escape(lot.description)}</p>` : ''}
    <div class="desk-price">
      <div><span class="price-label">${priceLabel(lot)}</span><strong class="big-price">${price(lot)}</strong></div>
      <div class="desk-winner">${lot.winner
        ? `<span class="price-label">${closed ? 'Käufer' : 'Führendes Gebot'}</span><strong>${escape(lot.winner.name)}</strong>
          ${contactLink(lot.winner)}`
        : `<span class="muted">${draft ? 'Für die Veröffentlichung vorbereiten' : demo ? 'Zur Vorführung' : 'Noch kein Gebot'}</span>`}</div>
    </div>
    <div class="desk-actions">${lotActions(lot)}</div>
    <section class="history" aria-label="Gebotshistorie" ${demo || draft ? 'hidden' : ''}>
      <h3>Gebotshistorie <span>${bids.length}</span></h3>
      ${bids.length ? `<ul class="bids">${bids.map(bid => bidRow(bid, lot)).join('')}</ul>`
        : '<p class="muted history-empty">Online-Gebote und Gebote vor Ort erscheinen hier.</p>'}
    </section>`;
  if (focused.action) {
    const buttons = panel.querySelectorAll('[data-action]');
    Array.from(buttons).find(button => button.dataset.action === focused.action && button.dataset.id === focused.id)
      ?.focus({ preventScroll: true });
  }
}
function lotActions(lot) {
  if (lot.status === 'demo' || lot.status === 'draft') {
    const publish = data.closed_at ? '' : `<button class="button button--primary" type="button" data-action="publish" data-id="${lot.id}">Als Live-Los veröffentlichen</button>`;
    const label = lot.status === 'demo' ? 'Demo ansehen' : 'QR-Ziel ansehen';
    return `${publish}<a class="button button--secondary" href="${lotLink(lot)}">${label} ${icon('arrow')}</a>`;
  }
  if (lot.status === 'closed') {
    return data.closes_at ? '' : `<button class="button button--secondary" type="button" data-action="open" data-id="${lot.id}">Wieder öffnen</button>`;
  }
  const close = data.closes_at ? '' : `<button class="button button--secondary" type="button" data-action="close" data-id="${lot.id}">${lot.winner ? 'Zuschlag erteilen' : 'Los beenden'}</button>`;
  return `<button class="button button--primary" type="button" data-action="manual" data-id="${lot.id}">${icon('plus')} Gebot vor Ort</button>
    <button class="button button--secondary" type="button" data-action="scan">${icon('qr')} QR scannen</button>${close}`;
}

async function scanTree(value, active) {
  let url;
  try {
    url = new URL(value);
  } catch {
    return 'Das ist kein Baum-QR-Code dieser Auktion.';
  }
  const match = url.pathname.match(/^\/baum\/([1-9]\d*)\/?$/);
  if (url.username || url.password || !match ||
      (url.origin !== location.origin && !data.public_origins.includes(url.origin))) {
    return 'Das ist kein Baum-QR-Code dieser Auktion.';
  }
  let link;
  try {
    link = await api(lotRequest(match[1], url.searchParams.get('ref')));
  } catch {
    return 'Der QR-Code konnte gerade nicht geprüft werden.';
  }
  if (!active()) return '';
  const linked = link.trees.find(item => item.id === link.selected_lot);
  if (!linked) return 'Dieses Los gibt es in der Auktion nicht.';
  if (linked.status !== 'open') return linked.status === 'closed'
    ? 'Dieses Los ist beendet. Dafür werden keine Gebote angenommen.'
    : 'Dieses Los ist noch nicht zum Bieten freigegeben.';
  let lot = data.trees.find(item => item.id === linked.id);
  if (!lot || lot.status !== 'open') {
    await refresh();
    if (!active()) return '';
    lot = data.trees.find(item => item.id === linked.id);
    if (!lot || lot.status !== 'open') return 'Dieses Los ist gerade nicht zum Bieten verfügbar.';
  }
  if (data.role === 'admin') {
    search = '';
    $('#lot-search').value = '';
    selectedId = lot.id;
    mobileDetail = true;
    renderAdminLots();
  }
  showBid(lot, true);
  return '';
}

async function showQrScanner(opener) {
  showModal('Baum-QR scannen', `
    <div id="qr-reader">
      <div class="qr-preview" hidden><video muted playsinline aria-label="Kameravorschau"></video></div>
      <p class="modal-description" role="status">Kamera wird geöffnet …</p>
      <div class="qr-controls">
        <button type="button" class="button button--primary" id="qr-camera" hidden>Kamera öffnen</button>
        <button type="button" class="button button--secondary" id="qr-choose-photo" disabled>Foto auswählen</button>
        <input type="file" id="qr-photo" accept="image/*" hidden>
      </div>
    </div>`, opener);
  const controller = new AbortController();
  scanner = controller;
  try {
    const { startQrScanner } = await import('/assets/admin-qr.js');
    if (controller.signal.aborted || !modal.open) return;
    $('#qr-choose-photo').disabled = false;
    startQrScanner($('#qr-reader'), controller.signal, scanTree);
  } catch {
    if (!controller.signal.aborted && modal.open) {
      $('#qr-reader [role="status"]').textContent = 'Der QR-Scanner ist gerade nicht verfügbar. Öffne das Los über die Losliste.';
    }
  }
}

function bidRow(bid, lot) {
  const leading = lot.winner?.id === bid.id;
  return `<li class="bid-row">
    <div class="bid-person"><strong>${escape(bid.name)}</strong><small>${sourceLabel(bid.source)} · ${shortTime.format(new Date(bid.created))} · #${bid.id}</small></div>
    <div class="bid-amount"><strong>${euro(bid.amount)}</strong>
      ${bid.void ? '<small class="status status--closed">Storniert</small>'
        : leading ? `<small class="status status--open">${lot.status === 'closed' ? 'Zuschlag' : 'Führend'}</small>` : ''}</div>
    ${bid.void ? `<p class="void-reason muted">${escape(bid.reason)}</p>`
      : lot.status === 'open' ? `<button class="text-button underlined bid-correct" type="button" data-action="void" data-id="${bid.id}" data-lot="${lot.id}">Korrigieren</button>` : ''}
  </li>`;
}

function formMessage() {
  return '<p data-message role="status" hidden></p>';
}
function setSaving(value) {
  saving = value;
  dismiss.disabled = value;
}
function bindForm(form, submit) {
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = form.querySelector('[type=submit]');
    if (saving || button.disabled) return;
    const message = form.querySelector('[data-message]');
    const fields = new FormData(form);
    button.disabled = true;
    message.hidden = true;
    setSaving(true);
    updateBidDialog();
    try {
      await submit(fields);
    } catch (error) {
      notice(message, error.message, true);
    } finally {
      button.disabled = false;
      setSaving(false);
      updateBidDialog();
      if (reading) await reading;
      refresh();
    }
  });
}
function bindConfirmation(url, payload, success) {
  bindForm($('#confirm-form'), async () => {
    await api(url, payload);
    modal.close();
    toast(success);
  });
}
function confirmAction(title, text, label, url, payload, success, danger = false) {
  showModal(title, `<p class="modal-description">${escape(text)}</p>
    <form id="confirm-form">${formMessage()}<div class="form-actions">
    <button class="button button--secondary" type="button" id="cancel-action">Abbrechen</button>
    <button class="button button--${danger ? 'danger' : 'primary'}" type="submit">${label}</button></div></form>`);
  $('#cancel-action').onclick = () => { if (!saving) modal.close(); };
  bindConfirmation(url, payload, success);
}
function inputLabel(text, input) {
  return `<label class="field"><span>${text}</span>${input}</label>`;
}
function auctionDateFields(instant) {
  const fields = Object.fromEntries(auctionDateParts.formatToParts(instant).map(part => [part.type, part.value]));
  return { date: `${fields.year}-${fields.month}-${fields.day}`, time: `${fields.hour}:${fields.minute}` };
}
function editDeadline() {
  const restart = Boolean(data.closed_at);
  const current = auctionDateFields(new Date());
  const today = current.date;
  let value = { date: today, time: '18:30' };
  if (!restart && data.closes_at) value = auctionDateFields(new Date(data.closes_at));
  if (restart && current.time >= value.time) value = auctionDateFields(new Date(Date.now() + 30 * 60_000));
  const title = restart ? 'Auktion wieder starten' : 'Gemeinsames Auktionsende';
  const description = restart
    ? 'Die gemeinsam beendeten Lose werden wieder geöffnet. Bisherige Gebote bleiben erhalten und Online-Gebote werden freigegeben.'
    : 'Zur gewählten deutschen Ortszeit enden alle offenen Lose und die Zuschlagsliste wird erstellt.';
  showModal(title, `<p class="modal-description">${description}</p>
    <form class="stack-form" id="deadline-form">
      ${inputLabel('Datum', `<input type="date" name="date" min="${today}" value="${value.date}" required>`)}
      ${inputLabel('Uhrzeit (deutsche Zeit)', `<input type="time" name="time" value="${value.time}" required>`)}
      ${formMessage()}
      <button class="button button--primary form-submit" type="submit">${restart ? title : 'Auktionsende speichern'}</button>
    </form>`);
  bindForm($('#deadline-form'), async fields => {
    await api('/api/admin/deadline', { ...Object.fromEntries(fields), restart });
    modal.close();
    toast(restart ? 'Auktion wieder gestartet.' : 'Auktionsende gespeichert.');
  });
}
function consentLabel(text, required = true) {
  return `<label class="consent"><input type="checkbox" name="consent" ${required ? 'required' : ''}>
    <span>${escape(text)}</span></label>`;
}
function contactFields(bid = {}, analog = false) {
  const emailSelected = Boolean(bid.email);
  return `<div class="contact-fields">
    <fieldset class="contact-choice">
      <legend>Kontaktweg</legend>
      <div class="contact-options">
        <label><input type="radio" name="contact_method" value="phone" ${emailSelected ? '' : 'checked'}> Telefon</label>
        <label><input type="radio" name="contact_method" value="email" ${emailSelected ? 'checked' : ''}> E-Mail</label>
      </div>
    </fieldset>
    <div ${emailSelected ? 'hidden' : ''}>
      ${inputLabel('Telefonnummer', `<input type="tel" name="phone" autocomplete="${analog ? 'off' : 'tel'}" maxlength="40" value="${escape(bid.phone)}" ${emailSelected ? 'disabled' : 'required'}>`)}
    </div>
    <div ${emailSelected ? '' : 'hidden'}>
      ${inputLabel('E-Mail-Adresse', `<input type="email" name="email" autocomplete="${analog ? 'off' : 'email'}" maxlength="254" value="${escape(bid.email)}" ${emailSelected ? 'required' : 'disabled'}>`)}
    </div>
  </div>`;
}
function syncContactFields(form, locked = false) {
  const selected = form.elements.contact_method.value;
  for (const method of ['phone', 'email']) {
    const field = form.elements[method];
    field.required = method === selected;
    field.disabled = locked || !field.required;
    field.closest('.field').parentElement.hidden = !field.required;
  }
}
function listRecentBidders(form, savedBid) {
  const picker = $('#recent-bidder');
  const bids = data.role === 'team' ? [...data.onsite_contacts]
    : data.trees.flatMap(lot => lot.bids).filter(bid => bid.source === 'analog' && !bid.void);
  if (savedBid) bids.push(savedBid);
  bids.sort((a, b) => b.id - a.id);
  const contacts = new Map();
  for (const bid of bids) {
    const contact = bid.email || bid.phone.replace(/\D/g, '');
    const key = JSON.stringify([bid.name.toLocaleLowerCase('de'), contact]);
    if (!contacts.has(key)) contacts.set(key, bid);
  }
  const choices = Array.from(contacts.values());
  picker.closest('.field').hidden = choices.length === 0;
  picker.replaceChildren(new Option('Bietende Person auswählen', ''),
    ...choices.map((bid, index) => {
      const label = bid.email || `…${bid.phone.replace(/\D/g, '').slice(-4)}`;
      return new Option(`${bid.name} · ${label}`, index);
    }));
  picker.onchange = () => {
    if (picker.value === '' || saving) return;
    const bid = choices[Number(picker.value)];
    form.elements.name.value = bid.name;
    form.elements.phone.value = bid.phone;
    form.elements.email.value = bid.email;
    form.elements.contact_method.value = bid.email ? 'email' : 'phone';
    syncContactFields(form);
    form.elements.consent.checked = false;
  };
}
function showBid(lot, analog = false, opener) {
  showModal(analog ? 'Gebot vor Ort erfassen' : 'Gebot abgeben',
    `<p class="modal-description" id="bid-lot-label"></p>
      <form class="stack-form bid-form" id="bid-form">
        ${analog ? '<p id="manual-saved" role="status" tabindex="-1" hidden></p>' : ''}
        <p id="bid-availability" class="notice notice--warning" hidden></p>
        <div class="bid-amount-box">
          ${inputLabel('Gebot in Euro', `<input name="amount" inputmode="decimal" value="${inputEuro(lot.minimum)}" aria-describedby="bid-minimum" required>`)}
          <p id="bid-minimum" role="status"></p>
          <div class="bid-quick" role="group" aria-label="Gebot anpassen">
            <button type="button" class="button button--secondary" data-bid-add="0" aria-label="Mindestgebot übernehmen">Mindestgebot</button>
            <button type="button" class="button button--secondary" data-bid-add="500">+5 €</button>
            <button type="button" class="button button--secondary" data-bid-add="1000">+10 €</button>
            <button type="button" class="button button--secondary" data-bid-add="2000">+20 €</button>
          </div>
        </div>
        ${analog ? inputLabel('Bereits vor Ort geboten', '<select id="recent-bidder" autocomplete="off"></select>') : ''}
        <div class="bid-contact">
          ${inputLabel('Vor- und Nachname', `<input name="name" autocomplete="${analog ? 'off' : 'name'}" maxlength="100" required>`)}
          ${contactFields({}, analog)}
        </div>
        ${consentLabel(analog
          ? 'Die bietende Person hat das Gebot verbindlich abgegeben und zahlt bei Zuschlag.'
          : publicData.terms)}
        ${formMessage()}
        <button class="button button--primary form-submit" type="submit">${analog ? 'Gebot speichern' : 'Verbindlich bieten'}</button>
      </form>`, opener);
  bidLot = lot.id;
  bidIsAnalog = analog;
  const form = $('#bid-form');
  let idempotencyKey = requestId();
  let previous;
  if (analog) listRecentBidders(form);
  form.addEventListener('input', event => {
    if (event.target.name === 'contact_method') syncContactFields(form);
    if (analog && ['name', 'contact_method', 'phone', 'email'].includes(event.target.name)) {
      $('#recent-bidder').value = '';
      form.elements.consent.checked = false;
    }
  });
  form.querySelector('.bid-quick').onclick = event => {
    const button = event.target.closest('[data-bid-add]');
    if (!button || saving) return;
    const current = data.trees.find(item => item.id === lot.id);
    if (!current) return;
    const field = form.elements.amount;
    const increment = Number(button.dataset.bidAdd);
    const entered = Math.round(Number(field.value.trim().replace(',', '.')) * 100);
    const base = increment && Number.isSafeInteger(entered) ? Math.max(entered, current.minimum) : current.minimum;
    field.value = inputEuro(base + increment);
    if (document.activeElement === field) field.blur();
  };
  updateBidDialog();
  bindForm(form, async fields => {
    if (analog) $('#manual-saved').hidden = true;
    fields.delete('contact_method');
    const payload = Object.fromEntries(fields);
    payload.consent = fields.has('consent');
    const current = JSON.stringify(payload);
    if (previous && previous !== current) idempotencyKey = requestId();
    previous = current;
    payload.request_id = idempotencyKey;
    const path = analog ? '/api/admin/bid/' : '/api/bid/';
    const result = await api(path + lot.id, payload);
    if (analog) {
      await reading;
      await refresh();
      const current = data.trees.find(item => item.id === lot.id);
      const minimum = online || result.void ? current.minimum : Math.max(current.minimum, result.amount + 100);
      const name = payload.name.trim();
      form.reset();
      form.elements.amount.value = inputEuro(minimum);
      idempotencyKey = requestId();
      previous = undefined;
      listRecentBidders(form, !online && !result.void ? {
        id: result.id, name, phone: (payload.phone ?? '').trim(), email: (payload.email ?? '').trim(),
      } : undefined);
      const message = $('#manual-saved');
      notice(message, result.void ? 'Dieses Gebot wurde inzwischen storniert.'
        : `Gebot #${result.id} gespeichert · ${euro(result.amount)} · ${name}`, result.void);
      modal.scrollTop = 0;
      message.focus({ preventScroll: true });
      return;
    }
    bidLot = undefined;
    const message = result.void ? 'Dieses Gebot wurde inzwischen storniert.'
      : 'Andere können dich bis zum Zuschlag noch überbieten.';
    showModal(result.void ? 'Gebot storniert' : 'Gebot angenommen',
      `<div class="receipt">${icon(result.void ? 'tree' : 'check')}<strong>${euro(result.amount)}</strong>
      <span>Gebotsnummer #${result.id}</span></div><p class="modal-description receipt-note">${message}</p>
      <button class="button button--primary form-submit" id="finish-bid" type="button">Fertig</button>`);
    $('#finish-bid').onclick = () => modal.close();
    $('#finish-bid').focus();
  });
}
function updateBidDialog() {
  if (!bidLot || !modal.open) return;
  const lot = data.trees.find(item => item.id === bidLot);
  const form = $('#bid-form');
  if (!form) return;
  const closed = lot?.status !== 'open';
  const blocked = closed || (lot.paused && !bidIsAnalog);
  if (lot) {
    $('#bid-lot-label').textContent = `Los ${displayNumber(lot.lot_number)} · ${lot.title}`;
    const minimum = $('#bid-minimum');
    const minimumText = `Mindestens ${euro(lot.minimum)}`;
    if (minimum.textContent !== minimumText) minimum.textContent = minimumText;
    form.elements.amount.placeholder = inputEuro(lot.minimum);
  }
  $('#bid-availability').hidden = !blocked;
  $('#bid-availability').textContent = !lot ? 'Dieses Los ist nicht verfügbar.'
    : closed ? 'Dieses Los ist beendet.' : 'Online-Gebote sind pausiert.';
  form.querySelector('[type=submit]').disabled = saving || blocked;
  form.querySelectorAll('input, select, [data-bid-add]').forEach(control => { control.disabled = saving || blocked; });
  syncContactFields(form, saving || blocked);
}

function readPhoto(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error('Das Foto konnte nicht gelesen werden.'));
    reader.readAsDataURL(file);
  });
}
async function preparePhoto(file) {
  const transferLimit = 850_000;
  if (file.size > maxPhotoBytes) throw new Error('Das Foto darf höchstens 8 MB groß sein.');
  if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
    throw new Error('Bitte lade ein JPG-, PNG- oder WebP-Foto hoch.');
  }
  if (file.size <= transferLimit) return readPhoto(file);

  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    const canvas = document.createElement('canvas');
    for (const edge of [1600, 1200, 800]) {
      const ratio = Math.min(1, edge / Math.max(image.naturalWidth, image.naturalHeight));
      canvas.width = Math.max(1, Math.round(image.naturalWidth * ratio));
      canvas.height = Math.max(1, Math.round(image.naturalHeight * ratio));
      const context = canvas.getContext('2d', { alpha: false });
      context.fillStyle = '#fff';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      const photo = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', .8));
      if (photo && photo.size <= transferLimit) return readPhoto(photo);
    }
    throw new Error('Das Foto konnte nicht verkleinert werden.');
  } finally {
    URL.revokeObjectURL(url);
  }
}
function photoEditor(form, lot) {
  const previous = lot?.photos ?? [];
  const items = previous.map((id, index) => ({ id, url: photoUrl(lot.id, id), name: `Bild ${index + 1}` }));
  const list = form.querySelector('#photo-list');
  const field = form.elements.photos;
  const message = form.querySelector('#photo-message');
  const save = form.querySelector('[type=submit]');

  function render() {
    list.innerHTML = items.map((item, index) => `<li class="photo-editor-item">
      <img src="${item.url}" alt="">
      <div><strong>${escape(item.name)}</strong>
        ${index === 0 ? '<small class="status status--open">Hauptbild</small>'
          : `<button type="button" class="text-button underlined" data-cover="${index}">Als Hauptbild</button>`}
      </div>
      <button type="button" class="icon-button" data-remove="${index}" aria-label="${escape(item.name)} entfernen">×</button>
    </li>`).join('');
  }
  render();
  list.onclick = event => {
    const cover = event.target.closest('[data-cover]');
    const remove = event.target.closest('[data-remove]');
    if (cover) items.unshift(...items.splice(Number(cover.dataset.cover), 1));
    else if (remove) items.splice(Number(remove.dataset.remove), 1);
    else return;
    render();
    (list.querySelector('[data-cover], [data-remove]') ?? field).focus();
  };
  field.onchange = async () => {
    const files = Array.from(field.files);
    field.value = '';
    if (!files.length) return;
    if (files.length + items.length > maxPhotos) {
      notice(message, `Bis zu ${maxPhotos} Fotos pro Los sind möglich.`, true);
      return;
    }
    field.disabled = true;
    save.disabled = true;
    notice(message, 'Fotos werden vorbereitet …');
    try {
      const prepared = [];
      for (const file of files) {
        const url = await preparePhoto(file);
        prepared.push({ url, data: url, name: file.name });
      }
      items.push(...prepared);
      render();
      message.hidden = true;
    } catch (error) {
      notice(message, error.message || 'Die Fotos konnten nicht gelesen werden.', true);
    } finally {
      field.disabled = false;
      save.disabled = false;
    }
  };
  return () => ({ previous_gallery: previous, gallery: items.map(item => item.id ?? item.data) });
}
function editLot(lot) {
  const hasBids = lot?.bids.length > 0;
  showModal(lot ? 'Los bearbeiten' : 'Los anlegen', `
    <form class="stack-form" id="edit-form">
      ${inputLabel('Name des Baums', `<input name="title" maxlength="100" required value="${escape(lot?.title)}">`)}
      ${inputLabel('Standort (optional)', `<input name="location" maxlength="120" placeholder="z. B. Aula oder Raum 104" value="${escape(lot?.location)}">`)}
      ${inputLabel('Beschreibung', `<textarea name="description" rows="3" maxlength="1000">${escape(lot?.description)}</textarea>`)}
      ${inputLabel('Startpreis in Euro', `<input name="start" inputmode="decimal" required value="${lot ? inputEuro(lot.start) : '10,00'}"
        ${hasBids ? 'readonly aria-describedby="price-help"' : ''}>`)}
      ${hasBids ? '<p class="field-help" id="price-help">Der Startpreis ist nach dem ersten Gebot festgelegt.</p>' : ''}
      ${inputLabel('Fotos hinzufügen',
        '<input type="file" name="photos" multiple accept="image/jpeg,image/png,image/webp" aria-describedby="photo-help">')}
      <p class="field-help" id="photo-help">Bis zu 8 Fotos, je 8 MB. Das Hauptbild erscheint zuerst.</p>
      <p id="photo-message" role="status" hidden></p>
      <ul class="photo-editor" id="photo-list"></ul>
      ${formMessage()}
      <button class="button button--primary form-submit" type="submit">Los speichern</button>
    </form>`);
  const form = $('#edit-form');
  const getGallery = photoEditor(form, lot);
  bindForm(form, async fields => {
    const payload = Object.fromEntries(fields);
    delete payload.photos;
    Object.assign(payload, getGallery());
    if (lot) payload.id = lot.id;
    const result = await api('/api/admin/tree', payload);
    if (!lot) {
      search = '';
      $('#lot-search').value = '';
      selectedId = result.id;
    }
    modal.close();
    toast(lot ? 'Los gespeichert.' : `Los ${displayNumber(result.lot_number)} angelegt.`);
  });
}
function correctBid(lot, bid) {
  showModal(`Gebot #${bid.id} korrigieren`, `<p class="modal-description">${escape(lot.title)} · ${escape(bid.name)} · ${euro(bid.amount)}</p>
    <form class="stack-form" id="correction-form">
      ${inputLabel('Grund für die Stornierung', '<input name="reason" maxlength="300" required>')}
      <label class="consent"><input type="checkbox" id="replace-bid"><span>Durch ein neues verbindliches Gebot ersetzen</span></label>
      <fieldset id="replacement" class="stack-form replacement" hidden disabled>
        <legend>Ersatzgebot vor Ort</legend>
        ${inputLabel('Neuer Betrag in Euro', `<input name="amount" inputmode="decimal" value="${inputEuro(bid.amount)}" required>`)}
        ${inputLabel('Name', `<input name="name" maxlength="100" value="${escape(bid.name)}" required>`)}
        ${contactFields(bid, true)}
        ${consentLabel('Die bietende Person hat das korrigierte Gebot verbindlich bestätigt.')}
      </fieldset>
      ${formMessage()}
      <button class="button button--danger form-submit" type="submit">Korrektur speichern</button>
    </form>`);
  const toggle = $('#replace-bid');
  const replacement = $('#replacement');
  toggle.onchange = () => {
    replacement.hidden = !toggle.checked;
    replacement.disabled = !toggle.checked;
  };
  const form = $('#correction-form');
  form.addEventListener('input', event => {
    if (event.target.name === 'contact_method') syncContactFields(form);
  });
  const id = requestId();
  bindForm(form, async fields => {
    fields.delete('contact_method');
    const { reason, consent, ...replacementBid } = Object.fromEntries(fields);
    const payload = { reason };
    if (toggle.checked) payload.replacement = { ...replacementBid, consent: Boolean(consent), request_id: id };
    await api('/api/admin/void/' + bid.id, payload);
    modal.close();
    toast(toggle.checked ? 'Gebot korrigiert.' : 'Gebot storniert.');
  });
}
function showQr(lot) {
  if (lot) return showFlyers([lot]);
  const url = (data.public_url || location.origin) + '/';
  showModal('Katalog-QR',
    `<div class="qr-print"><p>Weihnachtsbaumauktion</p>
    <img class="qr" src="/qr/0" alt="QR-Code zum Katalog">
    <p class="qr-url">${escape(url)}</p></div>
    <div class="form-actions"><a class="button button--secondary" href="/">Ansehen</a>
    <button class="button button--primary" type="button" id="print-qr">Drucken / PDF</button></div>`);
  modal.classList.add('printing');
  $('#print-qr').onclick = () => window.print();
}
function showFlyers(lots, opener) {
  const base = data.public_url || location.origin;
  showModal(lots.length === 1 ? `Baum-Flyer · Los ${displayNumber(lots[0].lot_number)}` : 'Baum-Flyer', `
    <div class="form-actions flyer-controls">
      ${lots.length === 1 ? `<a class="button button--secondary" href="${lotLink(lots[0])}">QR-Ziel ansehen</a>` : ''}
      <button class="button button--primary" type="button" id="print-flyers" disabled>Drucken / PDF</button>
    </div>
    <p data-flyer-status class="muted" role="status" hidden></p>
    <div class="flyer-list">${lots.map(lot => `
      <article class="flyer-sheet">
        <header><span>${icon('tree')} Weihnachtsbaumauktion</span><strong>Los ${displayNumber(lot.lot_number)}</strong></header>
        <h3>${escape(lot.title)}</h3>
        <div class="flyer-code">
          <img src="/qr/${lot.id}" alt="QR-Code für Los ${displayNumber(lot.lot_number)}">
          <p>Baum ansehen und bieten</p>
          <span>${escape(base)}${lotPath(lot)}</span>
          <a class="back-link flyer-download" href="/qr/${lot.id}" download="baum-los-${displayNumber(lot.lot_number)}-qr.png">QR-PNG herunterladen</a>
        </div>
      </article>`).join('')}
    </div>`, opener);
  modal.classList.add('printing', 'printing--flyers');
  const button = $('#print-flyers');
  const status = $('[data-flyer-status]');
  button.onclick = () => window.print();
  Promise.all(Array.from(modalContent.querySelectorAll('.flyer-sheet img'), image => image.decode())).then(() => {
    button.disabled = false;
  }).catch(() => {
    status.textContent = 'Ein QR-Code konnte nicht geladen werden. Öffne die Flyer erneut.';
    status.hidden = false;
  });
}

function showPreparedFlyers() {
  const lots = data.prepared_lots.map(id => data.trees.find(lot => lot.id === id)).filter(Boolean);
  if (lots.length) showFlyers(lots, $('#show-flyers'));
}

async function prepareLots(button) {
  button.disabled = true;
  try {
    await api('/api/admin/prepare-lots', {});
    await reading;
    await refresh();
    showPreparedFlyers();
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
}
function showAudit() {
  showModal('Aktionsprotokoll', data.audit.length
    ? `<ul class="audit">${data.audit.map(entry => `<li><strong>${escape(entry.action)}</strong>
      <span>${dateTime.format(new Date(entry.created))}${entry.lot_number ? ' · Los ' + displayNumber(entry.lot_number) : ''}</span>
      ${entry.detail ? `<p>${escape(entry.detail)}</p>` : ''}</li>`).join('')}</ul>`
    : '<p class="modal-description">Es sind noch keine Aktionen erfasst.</p>');
}

async function addDemo(button) {
  if (button.disabled) return;
  button.disabled = true;
  try {
    const result = await api('/api/admin/demo', {});
    await reading;
    await refresh();
    $('#view-demo').focus();
    toast(result.restored ? 'Demo-Los wiederhergestellt.' : 'Demo-Los mit drei Fotos angelegt.');
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function showTrash() {
  const trash = data.trash;
  const singles = trash.filter(lot => !lot.batch);
  const groups = new Map();
  for (const lot of trash) {
    if (lot.batch) {
      if (!groups.has(lot.batch)) groups.set(lot.batch, []);
      groups.get(lot.batch).push(lot);
    }
  }
  const list = lots => `<ul class="trash-list">${lots.map(lot => `
    <li><div><small>Los ${displayNumber(lot.lot_number)} · ${dateTime.format(new Date(lot.removed_at))}</small>
      <strong>${escape(lot.title)}</strong></div>
      <div class="trash-actions">
        <button class="button button--secondary" type="button" data-restore="${lot.id}"
          aria-label="Los ${displayNumber(lot.lot_number)} wiederherstellen">Wiederherstellen</button>
        <button class="button button--secondary button--delete" type="button" data-purge-lot="${lot.id}"
          aria-label="Los ${displayNumber(lot.lot_number)} endgültig löschen">Endgültig löschen</button>
      </div></li>`).join('')}</ul>`;
  showModal('Papierkorb', `
    <p id="trash-message" role="status" hidden></p>
    <div id="trash-contents">
      ${trash.length ? '<div class="trash-toolbar"><button type="button" class="button button--secondary button--delete" data-empty-trash>Papierkorb leeren</button></div>' : ''}
      ${singles.length ? list(singles) : ''}
      ${Array.from(groups, ([batch, lots]) => `<section class="trash-group">
        <div class="trash-group-title"><h3>Vorbereitete Lose (${lots.length})</h3>
          <button type="button" class="button button--secondary" data-restore-batch="${escape(batch)}">Gruppe wiederherstellen</button></div>
        ${list(lots)}</section>`).join('')}
      ${trash.length ? '' : '<p class="modal-description">Der Papierkorb ist leer.</p>'}
    </div>`);
  const contents = $('#trash-contents');
  contents.onclick = async event => {
    const button = event.target.closest('button');
    if (!button || contents.dataset.saving) return;
    if ('emptyTrash' in button.dataset) {
      confirmTrashPurge(trash, true);
      return;
    }
    if (button.dataset.purgeLot) {
      confirmTrashPurge(trash.filter(lot => lot.id === Number(button.dataset.purgeLot)), false);
      return;
    }
    contents.dataset.saving = 'true';
    const batch = button.dataset.restoreBatch;
    const controls = contents.querySelectorAll('button');
    controls.forEach(control => { control.disabled = true; });
    try {
      const result = await (batch
        ? api('/api/admin/prepare-lots/restore', { batch })
        : api('/api/admin/tree/' + button.dataset.restore + '/restore', {}));
      await reading;
      await refresh();
      if (!modal.open || !button.isConnected) return;
      showTrash();
      notice($('#trash-message'), result.restored === 1 ? 'Los wiederhergestellt.' : `${result.restored} Lose wiederhergestellt.`);
      ($('#trash-contents button') ?? dismiss).focus({ preventScroll: true });
    } catch (error) {
      if (modal.open && button.isConnected) notice($('#trash-message'), error.message, true);
    } finally {
      delete contents.dataset.saving;
      controls.forEach(control => { control.disabled = false; });
    }
  };
}

function confirmTrashPurge(lots, emptying) {
  if (!lots.length) return;
  const title = emptying ? 'Papierkorb leeren?' : 'Los endgültig löschen?';
  const subject = lots.length === 1 ? `„${lots[0].title}“ wird` : `${lots.length} Lose werden`;
  showModal(title, `
    <p class="modal-description">${escape(subject)} samt Fotos und Geboten endgültig gelöscht. Dadurch werden die übrigen Lose neu nummeriert.</p>
    <form class="stack-form" id="purge-form">
      ${formMessage()}
      <div class="form-actions">
        <button class="button button--secondary" type="button" id="cancel-purge">Zurück</button>
        <button class="button button--danger" type="submit">Endgültig löschen</button>
      </div>
    </form>`);
  const cancel = $('#cancel-purge');
  cancel.onclick = () => { if (!saving) showTrash(); };
  cancel.focus({ preventScroll: true });
  bindForm($('#purge-form'), async () => {
    const result = await api('/api/admin/trash/purge', { ids: lots.map(lot => lot.id) });
    await reading;
    await refresh();
    showTrash();
    notice($('#trash-message'), result.deleted === 1 ? 'Los endgültig gelöscht.' : `${result.deleted} Lose endgültig gelöscht.`);
    ($('#trash-contents button') ?? dismiss).focus({ preventScroll: true });
  });
}

async function adminAction(button) {
  const id = Number(button.dataset.id);
  const lot = data.trees.find(item => item.id === id);
  switch (button.dataset.action) {
    case 'select':
      selectedId = id;
      mobileDetail = true;
      renderAdminLots();
      if (getComputedStyle($('.desk-back')).display !== 'none') {
        $('.desk-back').focus({ preventScroll: true });
        $('#desk').scrollIntoView({ block: 'start' });
      }
      break;
    case 'back':
      mobileDetail = false;
      renderAdminLots();
      $('#admin-list').querySelector(`[data-id="${selectedId}"]`)?.focus({ preventScroll: true });
      break;
    case 'new':
    case 'edit':
      editLot(lot);
      break;
    case 'deadline':
      editDeadline();
      break;
    case 'demo':
      addDemo(button);
      break;
    case 'prepare':
      prepareLots(button);
      break;
    case 'flyers':
      showPreparedFlyers();
      break;
    case 'trash':
      showTrash();
      break;
    case 'trash-prepared':
      confirmAction('Vorbereitung zurücknehmen?',
        `${data.prepared_lots.length} vorbereitete Lose werden in den Papierkorb verschoben. Dort kannst du sie mit Fotos und Geboten wiederherstellen.`,
        'In den Papierkorb', '/api/admin/prepare-lots/trash', { ids: data.prepared_lots }, 'Vorbereitung zurückgenommen.', true);
      break;
    case 'trash-tree':
      confirmAction('Los löschen?',
        `„${lot.title}“ wird aus der Auktion entfernt. Im Papierkorb kannst du das Los mit Fotos und Geboten wiederherstellen.`,
        'In den Papierkorb', '/api/admin/tree/' + id + '/trash', {}, 'Los in den Papierkorb verschoben.', true);
      break;
    case 'publish': {
      const online = data.paused ? 'Online-Gebote bleiben pausiert, bis du sie freigibst.' : 'Gäste können sofort bieten.';
      confirmAction('Als Live-Los veröffentlichen?',
        `„${lot.title}“ erscheint mit ${euro(lot.start)} Startpreis im öffentlichen Katalog. Prüfe Beschreibung und Fotos vor der Freigabe. ${online}`,
        'Live veröffentlichen', '/api/admin/status/' + id, { action: 'publish' }, 'Los veröffentlicht.');
      break;
    }
    case 'qr':
      showQr(lot);
      break;
    case 'scan':
      showQrScanner(button);
      break;
    case 'logout':
      button.disabled = true;
      try {
        await api('/api/admin/logout', {});
        location.replace('/admin');
      } catch (error) {
        button.disabled = false;
        toast(error.message, true);
      }
      break;
    case 'audit':
      showAudit();
      break;
    case 'manual':
      if (lot?.status === 'open') showBid(lot, true, button);
      break;
    case 'void': {
      const current = data.trees.find(item => item.id === Number(button.dataset.lot));
      const bid = current.bids.find(item => item.id === id);
      correctBid(current, bid);
      break;
    }
    case 'pause': {
      const paused = !data.paused;
      confirmAction(paused ? 'Online-Gebote pausieren?' : 'Online-Gebote freigeben?',
        paused ? 'Gebote vor Ort können weiter erfasst werden.' : 'Gäste können wieder mit dem Handy bieten.',
        paused ? 'Pausieren' : 'Freigeben', '/api/admin/pause', { paused },
        paused ? 'Online-Gebote pausiert.' : 'Online-Gebote freigegeben.');
      break;
    }
    case 'close': {
      const winner = lot.winner;
      confirmAction(winner ? 'Zuschlag erteilen?' : 'Los ohne Gebot beenden?',
        winner ? `${winner.name} erhält den Zuschlag für ${lot.title} über ${euro(winner.amount)}.` : lot.title,
        winner ? 'Zuschlag erteilen' : 'Los beenden', '/api/admin/status/' + id,
        { action: 'closed', expected_winner: winner?.id ?? null }, winner ? 'Zuschlag erteilt.' : 'Los beendet.');
      break;
    }
    case 'open':
      confirmAction('Los wieder öffnen?', 'Kläre einen bereits erteilten Zuschlag, bevor du das Los erneut öffnest.',
        'Wieder öffnen', '/api/admin/status/' + id, { action: 'open' }, 'Los wieder geöffnet.');
      break;
    default:
      break;
  }
}
main.addEventListener('click', event => {
  const button = event.target.closest('[data-action]');
  if (!button || !data) return;
  if (isAdmin) adminAction(button);
  else if (button.dataset.action === 'bid') {
    const lot = data.trees.find(item => item.id === lotId);
    if (lot?.status === 'open' && !lot.paused) showBid(lot, false, button);
  }
});
main.addEventListener('input', event => {
  if (event.target.id !== 'lot-search') return;
  search = event.target.value;
  renderAdminLots();
});

$('#privacy').onclick = () => {
  const details = publicData;
  if (!details) return;
  showModal('Datenschutz & Teilnahme', `<div class="privacy-copy">
    <p>Verantwortlich: ${escape(details.organizer)}<br>Kontakt: ${escape(details.contact)}</p>
    <p>Wir verarbeiten Namen, wahlweise Telefonnummer oder E-Mail-Adresse, Gebot, Zeit und Verbindlichkeitsbestätigung zur Durchführung der Auktion, Kontaktaufnahme und Abwicklung eines Zuschlags (Art. 6 Abs. 1 lit. b DSGVO). Zur Missbrauchsabwehr wird die IP kurzzeitig verarbeitet (Art. 6 Abs. 1 lit. f DSGVO). Empfänger sind die Auktionsleitung und ggf. Hosting-Dienstleister. Daten werden nach Abwicklung gelöscht, soweit keine Aufbewahrungspflichten entgegenstehen.</p>
    <p>Betroffene können Auskunft, Berichtigung, Löschung, Einschränkung und ggf. Datenübertragbarkeit verlangen und sich bei einer Datenschutzaufsicht beschweren. Soweit die Verarbeitung auf berechtigtem Interesse beruht, besteht ein Widerspruchsrecht.</p>
    <p>${escape(details.terms)} ${data?.closes_at ? 'Zum Auktionsende zählt das höchste gültige Gebot.' : 'Der Zuschlag wird von der Leitung erteilt.'} Die Mindeststeigerung beträgt 1 €. Bezahlt wird vor Ort. Fehlerhafte Gebote können vor Auktionsende nachvollziehbar storniert werden.</p>
    </div>`);
};
dismiss.onclick = () => { if (!saving) modal.close(); };
modal.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
modal.addEventListener('close', () => {
  scanner?.abort();
  scanner = undefined;
  bidLot = undefined;
  modal.classList.remove('printing', 'printing--flyers', 'modal--photos');
  if (returnFocus?.isConnected) {
    returnFocus.focus({ preventScroll: true });
  } else if (returnFocus?.classList.contains('team-bid')) {
    const replacement = $('#team-lots')?.querySelector(`[data-id="${returnFocus.dataset.id}"]`);
    (replacement ?? $('#scan-tree'))?.focus({ preventScroll: true });
  } else if (returnFocus?.dataset.action === 'manual') {
    const fromList = returnFocus.classList.contains('desk-lot-quick');
    const wrapper = fromList ? $('#admin-list') : $('#desk-detail');
    const id = returnFocus.dataset.id;
    const replacement = wrapper?.querySelector(`[data-action="manual"][data-id="${id}"]`)
      ?? wrapper?.querySelector(`[data-action="${fromList ? 'select' : 'edit'}"][data-id="${id}"]`);
    (replacement ?? $('#lot-search'))?.focus({ preventScroll: true });
  } else if (returnFocus?.dataset.action === 'scan') {
    ($('#desk-detail [data-action="scan"]') ?? $('#scan-tree'))?.focus({ preventScroll: true });
  } else if (returnFocus?.dataset.action === 'trash-tree') {
    $('#open-trash')?.focus({ preventScroll: true });
  }
  refresh();
});

function connectionStatus(connected) {
  online = connected;
  live.dataset.status = connected ? 'connected' : 'offline';
  const label = connected ? (streamReady ? 'Live verbunden' : 'Automatisch aktualisiert') : 'Verbindung unterbrochen';
  if (live.textContent !== label) live.textContent = label;
}
async function loadView() {
  try {
    let next;
    if (isAdmin) {
      if (!publicData) publicData = await api('/api/trees');
      next = await api('/api/admin');
    } else if (isPresentation) {
      next = await api('/api/presentation');
    } else {
      next = await api(lotNumber ? lotRequest(lotNumber, lotReference ?? lotId) : '/api/trees');
      if (lotNumber) resolveDetailAddress(next);
      publicData = next;
    }
    $('#privacy').disabled = false;
    const nextSignature = JSON.stringify(next);
    if (nextSignature !== signature) {
      if (isAdmin && data && data.role !== next.role && modal.open) modal.close();
      data = next;
      signature = nextSignature;
      if (isAdmin) {
        const team = data.role === 'team';
        document.body.classList.toggle('team', team);
        document.title = team ? 'Vor-Ort-Gebote · Baumauktion' : 'Auktionsleitung · Baumauktion';
        $('#catalog-link').hidden = team;
        if (team) renderTeam();
        else renderAdmin();
      }
      else if (isPresentation) renderPresentation();
      else if (lotNumber) renderDetail();
      else renderCatalog();
    }
    updateBidDialog();
    connectionStatus(true);
  } catch {
    connectionStatus(false);
    if (!data) {
      setView('error', `<div class="missing"><h1>Verbindung fehlgeschlagen</h1>
        <p class="muted">Die Auktion versucht es gleich erneut.</p></div>`);
    }
  }
}
function refresh() {
  if (reading) {
    refreshRequested = true;
    return reading;
  }
  clearTimeout(retryTimer);
  reading = loadView().finally(() => {
    reading = undefined;
    if (refreshRequested) {
      refreshRequested = false;
      refresh();
    } else if (!streamReady || !online) {
      retryTimer = setTimeout(refresh, 1800 + Math.random() * 400);
    }
  });
  return reading;
}
function receiveStreamSignal() {
  streamReady = true;
  clearTimeout(streamWatchdog);
  streamWatchdog = setTimeout(usePolling, 18000);
  if (online) connectionStatus(true);
}
function usePolling() {
  const wasReady = streamReady;
  clearTimeout(streamWatchdog);
  streamReady = false;
  if (online) connectionStatus(true);
  if (wasReady) refresh();
}
if ('EventSource' in window) {
  const events = new EventSource('/api/events');
  events.addEventListener('update', () => {
    receiveStreamSignal();
    refresh();
  });
  events.addEventListener('heartbeat', receiveStreamSignal);
  events.addEventListener('error', usePolling);
}
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) refresh();
});
window.addEventListener('pagehide', () => scanner?.abort());
window.addEventListener('pageshow', event => {
  if (event.persisted && scanner?.signal.aborted) modal.close();
});
if (isPresentation) setInterval(updatePresentationClock, 1000);
refresh();
