function toggleFilters(){
  var p=document.getElementById('filters-panel');
  var b=document.getElementById('filters-btn');
  var open=b.getAttribute('aria-expanded')==='true';
  p.classList.toggle('collapsed');
  b.setAttribute('aria-expanded',String(!open));
}
document.getElementById('filters-btn').addEventListener('click', toggleFilters);
