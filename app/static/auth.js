// The sign-in and registration pages: show/hide password, and the checks
// each form runs before it is sent.
function togglePw(id,btn){
  var inp=document.getElementById(id);
  var show=inp.type==='password';
  inp.type=show?'text':'password';
  btn.setAttribute('aria-label',show?'Hide password':'Show password');
  btn.style.color=show?'#9c9caa':'#555566';
}
document.querySelectorAll('.pw-toggle').forEach(function(btn){
  btn.addEventListener('click', function(){ togglePw(btn.getAttribute('data-target'), btn); });
});

if(document.getElementById('login-form')){
  document.getElementById('login-form').addEventListener('submit',function(e){
    var ok=true;
    var eg=document.getElementById('email-group');
    var pg=document.getElementById('pw-group');
    var email=document.getElementById('email');
    var pw=document.getElementById('password');

    eg.classList.remove('has-error');
    pg.classList.remove('has-error');

    if(!email.value||!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value)){
      eg.classList.add('has-error');ok=false;
    }
    if(!pw.value){
      pg.classList.add('has-error');ok=false;
    }

    if(!ok){e.preventDefault();return}

    var btn=document.getElementById('submit-btn');
    btn.classList.add('btn-loading');
  });
}

if(document.getElementById('register-form')){
  // Password strength meter
  var pwInput=document.getElementById('password');
  var bar=document.getElementById('pw-bar');
  var label=document.getElementById('pw-label');

  pwInput.addEventListener('input',function(){
    var v=pwInput.value;
    var score=0;
    if(v.length>=8) score++;
    if(v.length>=12) score++;
    if(/[A-Z]/.test(v)&&/[a-z]/.test(v)) score++;
    if(/\d/.test(v)) score++;
    if(/[^A-Za-z0-9]/.test(v)) score++;

    bar.className='pw-strength-bar';
    label.className='pw-strength-label';

    if(v.length===0){
      bar.style.width='0';
      label.innerHTML='&nbsp;';
    } else if(score<=1){
      bar.classList.add('weak');label.classList.add('weak');
      label.textContent='Weak';
    } else if(score<=3){
      bar.classList.add('medium');label.classList.add('medium');
      label.textContent='Fair';
    } else {
      bar.classList.add('strong');label.classList.add('strong');
      label.textContent='Strong';
    }
  });

  // Form validation
  document.getElementById('register-form').addEventListener('submit',function(e){
    var ok=true;
    var eg=document.getElementById('email-group');
    var pg=document.getElementById('pw-group');
    var cg=document.getElementById('cpw-group');
    var email=document.getElementById('email');
    var pw=document.getElementById('password');
    var cpw=document.getElementById('confirm_password');

    eg.classList.remove('has-error');
    pg.classList.remove('has-error');
    cg.classList.remove('has-error');

    if(!email.value||!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value)){
      eg.classList.add('has-error');ok=false;
    }
    if(!pw.value||pw.value.length<8){
      pg.classList.add('has-error');ok=false;
    }
    if(pw.value!==cpw.value){
      cg.classList.add('has-error');ok=false;
    }

    if(!ok){e.preventDefault();return}

    var btn=document.getElementById('submit-btn');
    btn.classList.add('btn-loading');
  });
}
