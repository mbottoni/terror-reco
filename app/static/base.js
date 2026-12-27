// Loaded on every page, deferred, before the page's own script.
// Headers for a state-changing fetch(): adds the session's CSRF token.
function csrfHeaders(headers){
  headers = headers || {};
  var meta = document.querySelector('meta[name="csrf-token"]');
  if(meta) headers['X-CSRF-Token'] = meta.content;
  return headers;
}
function toggleAvatar(){
  var m=document.getElementById('avatar-menu'), b=document.getElementById('avatar-btn');
  if(!m||!b) return;
  b.setAttribute('aria-expanded', String(m.classList.toggle('open')));
}
function closeAvatar(){
  var m=document.getElementById('avatar-menu'), b=document.getElementById('avatar-btn');
  if(m && m.classList.contains('open')){ m.classList.remove('open'); b.setAttribute('aria-expanded','false'); }
}
document.addEventListener('click', function(e){
  if(e.target.closest && e.target.closest('#avatar-btn')){ toggleAvatar(); return; }
  var wrap=document.querySelector('.avatar-wrap');
  if(wrap && !wrap.contains(e.target)) closeAvatar();
});
document.addEventListener('keydown', function(e){ if(e.key==='Escape') closeAvatar(); });
(function(){
  var f=document.getElementById('flash-msg');
  if(!f)return;
  // Error flashes stay visible — only auto-hide success messages
  if(f.getAttribute('data-type')==='error')return;
  setTimeout(function(){f.style.opacity='0';f.style.transform='translateY(-8px)';setTimeout(function(){f.remove()},400)},5000);
})();
// A form that destroys something asks first: <form data-confirm="...">.
document.addEventListener('submit', function(e){
  var ask = e.target.getAttribute && e.target.getAttribute('data-confirm');
  if(ask && !window.confirm(ask)) e.preventDefault();
});
