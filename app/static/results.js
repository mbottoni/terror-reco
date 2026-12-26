// Set-level verdict. The control is hidden in the markup and revealed here,
// so it never appears where it cannot work (no JavaScript).
var _setVerdict = 0;
function renderSetFeedback(){
  var up = document.getElementById('set-up'), down = document.getElementById('set-down');
  if(!up || !down) return;
  up.setAttribute('aria-pressed', _setVerdict === 1 ? 'true' : 'false');
  down.setAttribute('aria-pressed', _setVerdict === -1 ? 'true' : 'false');
  document.getElementById('set-feedback-label').textContent =
    _setVerdict === 0 ? 'Good picks?' : 'Thanks for telling us.';
}
function sendSetFeedback(verdict){
  fetch('/api/set-feedback', {
    method: 'POST',
    headers: csrfHeaders({'Content-Type': 'application/json'}),
    body: JSON.stringify({
      mood: MOOD,
      strategy: STRATEGY,
      verdict: verdict,
      imdb_ids: MOVIES.map(function(m){ return m.imdb_id; }).filter(Boolean)
    })
  }).then(function(r){ return r.ok ? r.json() : Promise.reject(r.status); })
    .then(function(data){ _setVerdict = data.verdict; renderSetFeedback(); })
    .catch(function(){
      document.getElementById('set-feedback-label').textContent = 'Could not save that. Try again.';
    });
}
document.addEventListener('DOMContentLoaded', function(){
  var box = document.getElementById('set-feedback');
  if(!box) return;
  box.hidden = false;
  box.addEventListener('click', function(e){
    var btn = e.target.closest ? e.target.closest('button[data-verdict]') : null;
    if(btn) sendSetFeedback(Number(btn.getAttribute('data-verdict')));
  });
});

function shareResults(){
  // List the films on screen. A seed would not reproduce them: this page is
  // a random (and possibly personalised) draw, and a seeded request is a
  // different, deterministic one.
  var url = new URL('/recommend', window.location.origin);
  url.searchParams.set('mood', MOOD);
  url.searchParams.set('strategy', STRATEGY);
  url.searchParams.set('ids', MOVIES.map(function(m){ return m.imdb_id; })
                                      .filter(Boolean).join(','));
  var btn = document.getElementById('share-btn');
  var done = function(ok){
    if(!btn) return;
    var original = btn.textContent;
    btn.textContent = ok ? 'Link copied' : url.toString();
    setTimeout(function(){ btn.textContent = original; }, 2000);
  };
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(url.toString()).then(function(){ done(true); },
                                                       function(){ done(false); });
  } else {
    done(false);  // no clipboard API: show the URL so it can be copied manually
  }
}

// Film text comes from TMDB/OMDb, not from this codebase: titles and cast
// names contain quotes, ampersands and angle brackets, and every one of the
// fragments below used to be built by concatenating them straight into
// innerHTML. That renders wrong today and is an injection path the moment any
// of this text becomes user-influenced.
function esc(v){
  return String(v == null ? '' : v)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
}
// Only ever put http(s) or same-origin URLs in src/href: a poster_url of
// "javascript:..." would otherwise become a live script.
function safeUrl(u){
  u = String(u == null ? '' : u);
  return (/^https?:\/\//i.test(u) || u.charAt(0) === '/') ? u : '';
}
// IMDb ids are the only film field interpolated into markup we generate; they
// have a fixed shape, so verifying it is cheaper than escaping it.
function isImdbId(v){ return /^tt\d+$/.test(String(v == null ? '' : v)); }

// The films and the visitor's state, sent by the server as JSON.
var PAGE = JSON.parse(document.getElementById('page-data').textContent);
var MOVIES = PAGE.movies;
var IS_LOGGED_IN = PAGE.logged_in;
var SAVED_IDS = new Set(PAGE.saved);
var SEEN_IDS = new Set(PAGE.seen);
var MOOD = PAGE.mood;
var REGIONS = PAGE.regions;
var WATCH_REGION = PAGE.watch_region;
var STRATEGY = PAGE.strategy;
// Identifies this result set for anonymous usage measurement; null when the
// set is not being measured (a shared link).
var RESULT_KEY = PAGE.result_key;

// Fire-and-forget: measurement must never get in the way of the page.
// keepalive lets the request finish when the click also navigates away.
function logInteraction(imdbId, kind){
  if(!RESULT_KEY || !imdbId) return;
  try{
    fetch('/api/interaction', {
      method: 'POST', keepalive: true,
      headers: csrfHeaders({'Content-Type': 'application/json'}),
      body: JSON.stringify({result_key: RESULT_KEY, imdb_id: imdbId, kind: kind})
    }).catch(function(){});
  }catch(e){}
}

// Track feedback state client-side (seeded from server for logged-in users)
var feedbackState = PAGE.feedback;
var _currentIdx = null;

function filmById(imdbId){
  for(var i=0; i<MOVIES.length; i++){ if(MOVIES[i].imdb_id === imdbId) return MOVIES[i]; }
  return {};
}

// The controls on a film's card, found by walking the grid: the id is
// compared as a value and never spliced into a selector.
function cardActions(imdbId){
  var all = document.querySelectorAll('.card-actions');
  for(var i=0; i<all.length; i++){ if(all[i].getAttribute('data-id') === imdbId) return all[i]; }
  return null;
}

function press(btn, on){
  if(!btn) return;
  btn.classList.toggle('active', on);
  btn.setAttribute('aria-pressed', on ? 'true' : 'false');
}

// A film can be saved from its card or from the dialog; both show it.
function showSaved(imdbId){
  var saved = SAVED_IDS.has(imdbId), box = cardActions(imdbId);
  if(box) press(box.querySelector('button.card-save'), saved);
  var btn = document.getElementById('save-btn');
  if(btn && MOVIES[_currentIdx] && MOVIES[_currentIdx].imdb_id === imdbId){
    btn.textContent = saved ? 'Saved \u2713' : 'Save to watchlist';
  }
}

// "Seen it", from a card or from the dialog. The film stays on this page;
// it is left out of the searches that follow.
function showSeen(imdbId){
  var seen = SEEN_IDS.has(imdbId), box = cardActions(imdbId);
  if(box) press(box.querySelector('.card-seen'), seen);
  var btn = document.getElementById('seen-btn');
  if(btn && MOVIES[_currentIdx] && MOVIES[_currentIdx].imdb_id === imdbId){
    btn.textContent = seen ? 'Seen \u2713' : 'Seen it';
  }
}

function toggleSeen(imdbId){
  fetch('/api/seen', {
    method: 'POST',
    headers: csrfHeaders({'Content-Type': 'application/json'}),
    body: JSON.stringify({imdb_id: imdbId})
  }).then(function(r){ return r.ok ? r.json() : Promise.reject(r.status); })
    .then(function(data){
      if(data.seen) SEEN_IDS.add(imdbId); else SEEN_IDS.delete(imdbId);
      showSeen(imdbId);
    })
    .catch(function(){});
}

function toggleSaved(imdbId){
  var btn = document.getElementById('save-btn');
  if(btn) btn.disabled = true;
  var m = filmById(imdbId);
  fetch('/watchlist/toggle', {
    method: 'POST',
    headers: csrfHeaders({'Content-Type': 'application/json'}),
    body: JSON.stringify({imdb_id: imdbId, title: m.title, poster_url: m.poster_url})
  }).then(function(r){ return r.ok ? r.json() : Promise.reject(r.status); })
    .then(function(data){
      if(data.saved){ SAVED_IDS.add(imdbId); logInteraction(imdbId, 'save'); }
      else { SAVED_IDS.delete(imdbId); }
      if(btn) btn.disabled = false;
      showSaved(imdbId);
    })
    .catch(function(){ if(btn){ btn.disabled = false; btn.textContent = 'Try again'; } });
}

// Where to watch. Built with DOM nodes, never innerHTML: provider names come
// from a third-party data source. A film with no data shows no section.
// The region is a guess from the browser's language until the visitor picks
// one here; the server then remembers it for the session.
function providersHeading(imdbId){
  var heading = document.createElement('h3');
  heading.className = 'similar-heading';
  var label = document.createElement('label');
  label.htmlFor = 'region-select';
  label.textContent = 'Where to watch in ';
  heading.appendChild(label);
  var select = document.createElement('select');
  select.id = 'region-select';
  select.className = 'region-select';
  REGIONS.forEach(function(code){
    var option = document.createElement('option');
    option.value = code; option.textContent = code;
    option.selected = code === WATCH_REGION;
    select.appendChild(option);
  });
  select.addEventListener('change', function(){
    WATCH_REGION = select.value;
    renderProviders(imdbId, true);
  });
  heading.appendChild(select);
  return heading;
}

function renderProviders(imdbId, chosen){
  var box = document.getElementById('modal-providers');
  if(!box) return;
  box.textContent = '';
  if(!imdbId) return;
  // Sent only once the visitor has chosen: sending the guess would make the
  // server remember a guess as a choice.
  fetch('/api/providers/' + encodeURIComponent(imdbId) + (chosen ? '?region=' + encodeURIComponent(WATCH_REGION) : ''))
    .then(function(r){
      if(r.ok) return r.json();
      // Nothing listed there: say so and keep the control on screen, since
      // the region may be the thing that is wrong.
      if(r.status === 404) return {region: WATCH_REGION, none: true};
      return Promise.reject(r.status);
    })
    .then(function(data){
      if(_currentIdx === null || (MOVIES[_currentIdx] || {}).imdb_id !== imdbId) return;
      WATCH_REGION = data.region;
      box.appendChild(providersHeading(imdbId));
      if(data.none){
        var nothing = document.createElement('p');
        nothing.className = 'provider-note';
        nothing.textContent = 'Nothing is listed for this film there.';
        box.appendChild(nothing);
        return;
      }
      [['Stream', data.stream], ['Rent', data.rent], ['Buy', data.buy]].forEach(function(row){
        if(!row[1] || !row[1].length) return;
        var line = document.createElement('p');
        line.className = 'provider-row';
        var label = document.createElement('span');
        label.className = 'provider-kind';
        label.textContent = row[0];
        line.appendChild(label);
        row[1].forEach(function(name){
          var chip = document.createElement('span');
          chip.className = 'provider-chip';
          chip.textContent = name;
          line.appendChild(chip);
        });
        box.appendChild(line);
      });
      // Availability changes weekly and this is a snapshot, so say when it
      // was taken. TMDB requires the JustWatch credit wherever this is shown.
      var note = document.createElement('p');
      note.className = 'provider-note';
      note.textContent = 'As of ' + data.as_of + '. Data by JustWatch, via TMDB. ';
      if(data.link && /^https:\/\/www\.themoviedb\.org\//.test(data.link)){
        var more = document.createElement('a');
        more.href = data.link; more.target = '_blank'; more.rel = 'noopener';
        more.textContent = 'Check current availability';
        note.appendChild(more);
      }
      box.appendChild(note);
    })
    .catch(function(){ box.textContent = ''; });
}

function renderSimilar(imdbId){
  var box = document.getElementById('modal-similar');
  if(!box) return;
  box.innerHTML = '';
  if(!imdbId) return;
  box.innerHTML = '<h3 class="similar-heading">More like this</h3>' +
                  '<p class="similar-loading">Finding similar films...</p>';
  fetch('/api/similar/' + encodeURIComponent(imdbId) + '?limit=6')
    .then(function(r){ return r.ok ? r.json() : Promise.reject(r.status); })
    .then(function(data){
      // Built with DOM nodes rather than innerHTML: this is a live HTTP
      // response being injected into the page.
      box.innerHTML = '';
      var heading = document.createElement('h3');
      heading.className = 'similar-heading';
      heading.textContent = 'More like this';
      var row = document.createElement('div');
      row.className = 'similar-row';
      (data.results || []).forEach(function(f){
        // Reuse the search flow rather than inventing a second detail route.
        var link = document.createElement('a');
        link.className = 'similar-item';
        link.href = '/recommend?mood=' + encodeURIComponent(f.title || '') +
                    '&strategy=semantic';
        // Following a "more like this" link is interest in the film it hangs off.
        link.addEventListener('click', function(){ logInteraction(imdbId, 'similar_click'); });
        var url = safeUrl(f.poster_url);
        if(url){
          var img = document.createElement('img');
          // Thumbnails are about 100px wide; w185 is plenty.
          img.src = url.replace(/^(https:\/\/image\.tmdb\.org\/t\/p\/)w\d+\//, '$1w185/');
          img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
          link.appendChild(img);
        } else {
          var ph = document.createElement('span');
          ph.className = 'similar-no-poster';
          ph.textContent = '\uD83C\uDFAC';
          link.appendChild(ph);
        }
        var name = document.createElement('span');
        name.className = 'similar-title';
        name.textContent = f.title || '';
        link.appendChild(name);
        row.appendChild(link);
      });
      box.appendChild(heading);
      box.appendChild(row);
    })
    .catch(function(){ box.innerHTML = ''; });
}

var _lastFocus = null;

function modalIsOpen(){
  return document.getElementById('movie-modal').classList.contains('open');
}

function modalFocusables(){
  var dialog = document.getElementById('modal-dialog');
  var nodes = dialog.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select, textarea, [tabindex]:not([tabindex="-1"])');
  return Array.prototype.filter.call(nodes, function(el){
    return el.offsetWidth > 0 || el.offsetHeight > 0 || el === document.activeElement;
  });
}

function openDetail(idx){
  var m = MOVIES[idx];
  if(!m) return;
  // Remember where focus came from, but only on the first open: "more like
  // this" re-opens the modal from inside itself.
  if(!modalIsOpen()) _lastFocus = document.activeElement;
  _currentIdx = idx;
  logInteraction(m.imdb_id, 'open');
  renderProviders(m.imdb_id);
  renderSimilar(m.imdb_id);

  var modal = document.getElementById('movie-modal');
  var poster = document.getElementById('modal-poster');
  var noPoster = document.getElementById('modal-no-poster');

  // The title links to the film's own page, which can be shared and opened
  // without this dialog. Built as a node: the title is third-party text.
  var titleEl = document.getElementById('modal-title');
  titleEl.textContent = '';
  if(isImdbId(m.imdb_id)){
    var titleLink = document.createElement('a');
    titleLink.href = '/film/' + m.imdb_id;
    titleLink.textContent = m.title;
    titleEl.appendChild(titleLink);
  } else {
    titleEl.textContent = m.title;
  }

  if(safeUrl(m.poster_url) && m.poster_url !== 'N/A'){
    poster.src = safeUrl(m.poster_url);
    poster.alt = m.title;
    poster.style.display = 'block';
    noPoster.style.display = 'none';
  } else {
    poster.style.display = 'none';
    noPoster.style.display = 'flex';
  }

  var badges = '';
  if(m.vote_average) badges += '<span class="modal-badge rating-badge">&#9733; '+esc(m.vote_average)+'</span>';
  if(m.year) badges += '<span class="modal-badge">'+esc(m.year)+'</span>';
  if(m.runtime) badges += '<span class="modal-badge">'+esc(m.runtime)+'</span>';
  if(m.rated) badges += '<span class="modal-badge rated-badge">'+esc(m.rated)+'</span>';
  document.getElementById('modal-badges').innerHTML = badges;

  var meta = '';
  function metaRow(label, value){
    return '<div class="modal-meta-item"><span class="meta-label">'+esc(label)+
           '</span><span class="meta-value">'+esc(value)+'</span></div>';
  }
  if(m.director) meta += metaRow('Director', m.director);
  if(m.actors) meta += metaRow('Cast', m.actors);
  if(m.writer) meta += metaRow('Writer', m.writer);
  if(m.genre) meta += metaRow('Genre', m.genre);
  if(m.language) meta += metaRow('Language', m.language);
  if(m.country) meta += metaRow('Country', m.country);
  if(m.awards) meta += metaRow('Awards', m.awards);
  document.getElementById('modal-meta').innerHTML = meta;

  document.getElementById('modal-plot').textContent = m.overview || 'No plot available.';

  // Feedback buttons
  renderFeedback(m.imdb_id);

  // Actions (IMDb link). The id is validated rather than escaped: it goes into
  // both an href and an event handler, and anything that is not `tt<digits>`
  // is not an IMDb id at all.
  var actions = '';
  if(isImdbId(m.imdb_id)){
    actions += '<a href="https://www.imdb.com/title/'+m.imdb_id+'/" target="_blank" rel="noopener" class="btn btn-imdb" id="modal-imdb-link">';
    actions += '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M4.25 5.5a.75.75 0 0 0-.75.75v8.5c0 .414.336.75.75.75h8.5a.75.75 0 0 0 .75-.75v-4a.75.75 0 0 1 1.5 0v4A2.25 2.25 0 0 1 12.75 17h-8.5A2.25 2.25 0 0 1 2 14.75v-8.5A2.25 2.25 0 0 1 4.25 4h5a.75.75 0 0 1 0 1.5h-5Z" clip-rule="evenodd"/><path fill-rule="evenodd" d="M6.194 12.753a.75.75 0 0 0 1.06.053L16.5 4.44v2.81a.75.75 0 0 0 1.5 0v-4.5a.75.75 0 0 0-.75-.75h-4.5a.75.75 0 0 0 0 1.5h2.553l-9.056 8.194a.75.75 0 0 0-.053 1.06Z" clip-rule="evenodd"/></svg>';
    actions += 'View on IMDb</a>';
  }
  if(IS_LOGGED_IN && isImdbId(m.imdb_id)){
    var saved = SAVED_IDS.has(m.imdb_id);
    actions += '<button type="button" class="share-btn" id="save-btn">' +
               (saved ? 'Saved \u2713' : 'Save to watchlist') + '</button>';
    actions += '<button type="button" class="share-btn" id="seen-btn">' +
               (SEEN_IDS.has(m.imdb_id) ? 'Seen \u2713' : 'Seen it') + '</button>';
  }
  document.getElementById('modal-actions').innerHTML = actions;
  // Bound as a listener rather than an inline onclick, so the id never has to
  // survive a round-trip through a quoted attribute.
  var imdbLink = document.getElementById('modal-imdb-link');
  if(imdbLink) imdbLink.addEventListener('click', function(){ logInteraction(m.imdb_id, 'imdb_click'); });
  var saveBtn = document.getElementById('save-btn');
  if(saveBtn) saveBtn.addEventListener('click', function(){ toggleSaved(m.imdb_id); });
  var seenBtn = document.getElementById('seen-btn');
  if(seenBtn) seenBtn.addEventListener('click', function(){ toggleSeen(m.imdb_id); });

  modal.classList.add('open');
  document.body.style.overflow = 'hidden';
  // Move focus into the dialog so keyboard and screen-reader users land in it.
  // The container, not the close button: the button has `transition: all`,
  // so its inherited visibility is still "hidden" on this tick and focus()
  // on it silently does nothing.
  document.getElementById('modal-dialog').focus();
}

function renderFeedback(imdbId){
  var el = document.getElementById('modal-feedback');
  if(!IS_LOGGED_IN || !imdbId){
    el.innerHTML = IS_LOGGED_IN ? '' : '<p class="feedback-hint">Sign in to rate movies</p>';
    return;
  }
  var current = feedbackState[imdbId] || 0;
  el.innerHTML =
    '<span class="feedback-label">Rate this recommendation</span>' +
    '<div class="feedback-btns">' +
      '<button class="fb-btn fb-like'+(current===1?' active':'')+'" data-rating="1" title="Like">' +
        '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 20 20" fill="currentColor"><path d="M1 8.25a1.25 1.25 0 1 1 2.5 0v7.5a1.25 1.25 0 1 1-2.5 0v-7.5ZM11 3c-.91 0-1.72.54-2.08 1.34L7.13 8H5.5a.5.5 0 0 0-.5.5v7a.5.5 0 0 0 .5.5h8.83a1.5 1.5 0 0 0 1.46-1.16l1.2-5A1.5 1.5 0 0 0 15.53 8H12V4.5A1.5 1.5 0 0 0 10.5 3H11Z"/></svg>' +
      '</button>' +
      '<button class="fb-btn fb-dislike'+(current===-1?' active':'')+'" data-rating="-1" title="Dislike">' +
        '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 20 20" fill="currentColor"><path d="M19 11.75a1.25 1.25 0 1 1-2.5 0v-7.5a1.25 1.25 0 0 1 2.5 0v7.5ZM9 17c.91 0 1.72-.54 2.08-1.34L12.87 12h1.63a.5.5 0 0 0 .5-.5v-7a.5.5 0 0 0-.5-.5H5.67a1.5 1.5 0 0 0-1.46 1.16l-1.2 5A1.5 1.5 0 0 0 4.47 12H8v3.5A1.5 1.5 0 0 0 9.5 17H9Z"/></svg>' +
      '</button>' +
    '</div>';
  // Same reasoning as the save button: the id stays in a closure instead of
  // being spliced into an onclick attribute.
  el.querySelectorAll('.fb-btn').forEach(function(btn){
    btn.addEventListener('click', function(){
      sendFeedback(imdbId, Number(btn.getAttribute('data-rating')));
    });
  });
}

function sendFeedback(imdbId, rating){
  var m = filmById(imdbId);
  fetch('/api/feedback', {
    method: 'POST',
    headers: csrfHeaders({'Content-Type': 'application/json'}),
    body: JSON.stringify({
      imdb_id: imdbId,
      title: m.title || '',
      rating: rating,
      mood: MOOD,
      strategy: STRATEGY
    })
  })
  .then(function(r){ return r.json(); })
  .then(function(data){
    feedbackState[imdbId] = data.rating;
    // The dialog's buttons, if it is open on this film; then the card's.
    if(modalIsOpen() && MOVIES[_currentIdx] && MOVIES[_currentIdx].imdb_id === imdbId) renderFeedback(imdbId);
    showRating(imdbId, data.rating);
  })
  .catch(function(err){ console.error('Feedback error:', err); });
}

function showRating(imdbId, rating){
  var box = cardActions(imdbId);
  if(!box) return;
  press(box.querySelector('.card-like'), rating === 1);
  press(box.querySelector('.card-dislike'), rating === -1);
}

// On load, show what this visitor already saved and rated, and wire the
// cards' controls: one listener on the grid, each film's id read from its
// own data attribute.
document.addEventListener('DOMContentLoaded', function(){
  for(var id in feedbackState){
    if(feedbackState[id] !== 0) showRating(id, feedbackState[id]);
  }
  SAVED_IDS.forEach(showSaved);
  SEEN_IDS.forEach(showSeen);
  var share = document.getElementById('share-btn');
  if(share) share.addEventListener('click', shareResults);
  document.getElementById('movie-modal').addEventListener('click', closeDetail);
  document.getElementById('modal-close').addEventListener('click', function(){ closeDetail(); });
  var grid = document.querySelector('.grid');
  if(grid) grid.addEventListener('click', function(e){
    var open = e.target.closest ? e.target.closest('button.card-open') : null;
    if(open){ openDetail(Number(open.getAttribute('data-index'))); return; }
    var btn = e.target.closest ? e.target.closest('button.card-act') : null;
    if(!btn) return;
    var imdbId = btn.parentNode.getAttribute('data-id');
    if(!isImdbId(imdbId)) return;
    if(btn.classList.contains('card-save')) toggleSaved(imdbId);
    else if(btn.classList.contains('card-seen')) toggleSeen(imdbId);
    else sendFeedback(imdbId, Number(btn.getAttribute('data-rating')));
  });
});

function closeDetail(e){
  if(e && e.target !== document.getElementById('movie-modal')) return;
  if(!modalIsOpen()) return;
  document.getElementById('movie-modal').classList.remove('open');
  document.body.style.overflow = '';
  // Hand focus back to the card that opened the dialog.
  if(_lastFocus && document.body.contains(_lastFocus)) _lastFocus.focus();
  _lastFocus = null;
}

document.addEventListener('keydown', function(e){
  if(!modalIsOpen()) return;
  if(e.key === 'Escape'){ closeDetail(); return; }
  if(e.key !== 'Tab') return;
  // Keep Tab inside the dialog while it is open.
  var items = modalFocusables();
  if(!items.length){ e.preventDefault(); return; }
  var first = items[0], last = items[items.length - 1];
  var dialog = document.getElementById('modal-dialog');
  if(e.shiftKey && (document.activeElement === first || document.activeElement === dialog)){
    e.preventDefault(); last.focus();
  } else if(!e.shiftKey && document.activeElement === last){
    e.preventDefault(); first.focus();
  } else if(!dialog.contains(document.activeElement)){
    e.preventDefault(); first.focus();
  }
});
