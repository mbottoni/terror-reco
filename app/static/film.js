// Saving and rating, through the same endpoints the results page uses. The
// film's fields are read from data attributes, never spliced into script.
(function(){
  var box = document.getElementById('film-feedback');
  var film = {imdb_id: box.dataset.id, title: box.dataset.title, poster_url: box.dataset.poster};
  function post(url, body){
    return fetch(url, {
      method: 'POST',
      headers: csrfHeaders({'Content-Type': 'application/json'}),
      body: JSON.stringify(body)
    }).then(function(r){ return r.ok ? r.json() : Promise.reject(r.status); });
  }
  box.querySelectorAll('.fb-btn').forEach(function(btn){
    btn.addEventListener('click', function(){
      post('/api/feedback', {imdb_id: film.imdb_id, title: film.title,
                             rating: Number(btn.dataset.rating), mood: '', strategy: 'film-page'})
        .then(function(data){
          box.querySelectorAll('.fb-btn').forEach(function(b){
            var on = Number(b.dataset.rating) === data.rating;
            b.classList.toggle('active', on);
            b.setAttribute('aria-pressed', on ? 'true' : 'false');
          });
        }).catch(function(){});
    });
  });
  var seen = document.getElementById('film-seen');
  seen.addEventListener('click', function(){
    post('/api/seen', {imdb_id: film.imdb_id}).then(function(data){
      seen.textContent = data.seen ? 'Seen \u2713' : 'Seen it';
      seen.setAttribute('aria-pressed', data.seen ? 'true' : 'false');
    }).catch(function(){});
  });
  var save = document.getElementById('film-save');
  save.addEventListener('click', function(){
    save.disabled = true;
    post('/watchlist/toggle', film).then(function(data){
      save.textContent = data.saved ? 'Saved \u2713' : 'Save to watchlist';
      save.setAttribute('aria-pressed', data.saved ? 'true' : 'false');
    }).catch(function(){ save.textContent = 'Try again'; })
      .then(function(){ save.disabled = false; });
  });
})();
