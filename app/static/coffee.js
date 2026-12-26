var btn = document.getElementById('coffee-button');
var custom = document.getElementById('amount-custom');
var MAX_AMOUNT = Number(custom.max);
var label = document.getElementById('coffee-amount');
var err = document.getElementById('amount-error');

// The chosen amount, or null when the custom field does not hold a valid one.
function chosenAmount(){
  var picked = document.querySelector('input[name="amount"]:checked');
  var raw = picked && picked.value === 'custom' ? custom.value : (picked ? picked.value : '');
  var n = Number(raw);
  return (Number.isInteger(n) && n >= 1 && n <= MAX_AMOUNT) ? n : null;
}
function refresh(){
  var isCustom = document.getElementById('amount-custom-radio').checked;
  custom.hidden = !isCustom;
  var amount = chosenAmount();
  label.textContent = amount === null ? '…' : String(amount);
  err.hidden = amount !== null || !isCustom || custom.value === '';
}
document.querySelectorAll('input[name="amount"]').forEach(function(el){
  el.addEventListener('change', function(){ refresh(); if(el.value === 'custom') custom.focus(); });
});
custom.addEventListener('input', refresh);

btn.addEventListener('click', async function(){
  var amount = chosenAmount();
  if(amount === null){ err.hidden = false; custom.focus(); return; }
  var original = btn.innerHTML;
  btn.disabled = true; btn.textContent = 'Processing…';
  try{
    var res = await fetch('/stripe/create-checkout-session', {
      method: 'POST',
      headers: csrfHeaders({'Content-Type': 'application/json'}),
      body: JSON.stringify({amount: amount})
    });
    var data = await res.json();
    if(data.checkout_url) window.location.href = data.checkout_url;
    else throw new Error('No checkout URL');
  }catch(e){
    console.error(e); alert('Something went wrong. Please try again.');
    btn.disabled = false; btn.innerHTML = original;
  }
});
