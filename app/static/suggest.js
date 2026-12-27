// Film titles under a search box (an input with data-suggest). Choosing one
// searches for films like it by id, so nothing has to guess whether "It" or
// "Smile" was meant as a film. Typing and pressing Enter searches the words,
// as before; without this script the box is a plain text search.
(function(){
  var MAX = 7, titles = null, loading = false, waiting = [], serial = 0;

  // Lowercase, unaccented, no punctuation, no leading article.
  function plain(text){
    return String(text).normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
      .replace(/['\u2019]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
  }
  function load(then){
    if(titles){ then(); return; }
    // Whoever asks while the list is on its way is answered when it lands:
    // the first keystrokes usually arrive before it does.
    waiting.push(then);
    if(loading) return;
    loading = true;
    fetch('/api/titles').then(function(r){ return r.ok ? r.json() : Promise.reject(r.status); })
      .then(function(data){
        titles = data.titles.map(function(t){
          var key = plain(t[1]);
          return {id: t[0], title: t[1], year: t[2], key: key, bare: key.replace(/^(the|a|an) /, '')};
        });
        waiting.splice(0).forEach(function(run){ run(); });
      })
      .catch(function(){ loading = false; waiting = []; });  // no suggestions; the box still searches
  }
  // Titles that start with what was typed, then titles with a word that
  // does. The list arrives best known first, and that order is kept.
  function matches(typed){
    var q = plain(typed), starts = [], inside = [];
    if(q.length < 2) return [];
    for(var i = 0; i < titles.length && starts.length < MAX; i++){
      var t = titles[i];
      if(t.key.indexOf(q) === 0 || t.bare.indexOf(q) === 0) starts.push(t);
      else if(inside.length < MAX && (' ' + t.key).indexOf(' ' + q) > 0) inside.push(t);
    }
    return starts.concat(inside).slice(0, MAX);
  }

  function attach(input){
    var form = input.form, id = 'suggest-' + (++serial), shown = [], active = -1;
    var list = document.createElement('ul');
    list.className = 'suggest-list'; list.id = id; list.hidden = true;
    list.setAttribute('role', 'listbox'); list.setAttribute('aria-label', 'Films');
    input.parentNode.classList.add('suggest-anchor');
    input.parentNode.appendChild(list);
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-controls', id);
    input.setAttribute('aria-expanded', 'false');

    function close(){
      list.hidden = true; shown = []; active = -1;
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
    }
    function mark(index){
      active = index;
      Array.prototype.forEach.call(list.children, function(li, i){
        li.setAttribute('aria-selected', i === active ? 'true' : 'false');
      });
      if(active >= 0) input.setAttribute('aria-activedescendant', list.children[active].id);
      else input.removeAttribute('aria-activedescendant');
    }
    function choose(film){
      var like = form.querySelector('input[name="like"]');
      if(!like){
        like = document.createElement('input');
        like.type = 'hidden'; like.name = 'like';
        form.appendChild(like);
      }
      like.value = film.id;
      var via = document.createElement('input');
      via.type = 'hidden'; via.name = 'via'; via.value = 'suggest';
      form.appendChild(via);
      // What was typed was the title, not a mood to add to the film.
      input.value = '';
      close();
      form.submit();
    }
    function render(){
      shown = titles ? matches(input.value) : [];
      list.textContent = '';
      if(!shown.length){ close(); return; }
      shown.forEach(function(film, i){
        var li = document.createElement('li');
        li.id = id + '-' + i; li.className = 'suggest-item';
        li.setAttribute('role', 'option'); li.setAttribute('aria-selected', 'false');
        var name = document.createElement('span');
        name.textContent = film.title;
        var year = document.createElement('span');
        year.className = 'suggest-year'; year.textContent = film.year;
        li.appendChild(name); li.appendChild(year);
        // mousedown, not click: the input's blur would close the list first.
        li.addEventListener('mousedown', function(e){ e.preventDefault(); choose(film); });
        list.appendChild(li);
      });
      list.hidden = false; active = -1;
      input.setAttribute('aria-expanded', 'true');
    }

    input.addEventListener('focus', function(){ load(function(){}); });
    input.addEventListener('input', function(){ load(render); });
    input.addEventListener('blur', close);
    input.addEventListener('keydown', function(e){
      if(list.hidden) return;
      if(e.key === 'ArrowDown'){ e.preventDefault(); mark(active + 1 >= shown.length ? 0 : active + 1); }
      else if(e.key === 'ArrowUp'){ e.preventDefault(); mark(active <= 0 ? shown.length - 1 : active - 1); }
      else if(e.key === 'Enter' && active >= 0){ e.preventDefault(); choose(shown[active]); }
      else if(e.key === 'Escape'){ e.stopPropagation(); close(); }
    });
  }

  Array.prototype.forEach.call(document.querySelectorAll('input[data-suggest]'), attach);
})();
