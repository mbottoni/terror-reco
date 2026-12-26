function removeSaved(btn, imdbId){
  btn.disabled = true;
  fetch('/watchlist/toggle', {
    method: 'POST',
    headers: csrfHeaders({'Content-Type': 'application/json'}),
    body: JSON.stringify({imdb_id: imdbId})
  }).then(function(r){
    if(!r.ok) throw new Error(r.status);
    // Drop the card rather than reloading, so the page does not jump.
    var card = btn.closest('.card');
    if(card) card.remove();
  }).catch(function(){
    btn.disabled = false;
    btn.textContent = 'Failed';
  });
}
document.addEventListener('click', function(e){
  var btn = e.target.closest ? e.target.closest('button[data-remove]') : null;
  if(btn) removeSaved(btn, btn.getAttribute('data-remove'));
});
