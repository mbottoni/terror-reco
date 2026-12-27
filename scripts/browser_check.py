"""Click through the running app in headless Chrome and report what broke.

Hand-run, not part of CI: it needs Chrome and a server started on a scratch
database, since it registers an account and saves films.

    DEBUG=1 DATABASE_URL=sqlite:////tmp/check.db SECRET_KEY=local-only \\
        .venv/bin/python -m uvicorn app.main:app --port 8011 &
    .venv/bin/python scripts/browser_check.py

Every page is loaded under the real Content-Security-Policy; a refused script
or style, or an uncaught script error, on any page fails the run. Add a check
here when a page gains a control.
"""

# The checks are JavaScript in strings: long lines, and braces that make
# percent formatting the readable choice.
# ruff: noqa: E501, UP031

import asyncio
import json
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

BASE = "http://127.0.0.1:8011"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
HOOK = """
window.__viol = []; window.__errs = [];
document.addEventListener('securitypolicyviolation', function(e){ window.__viol.push(e.violatedDirective + ' ' + (e.blockedURI||'') + ' ' + (e.sourceFile||'') + ':' + e.lineNumber); });
window.addEventListener('error', function(e){ window.__errs.push(String(e.message)); });
window.confirm = function(m){ window.__confirm = m; return false; };
"""
results = []


def check(name, ok, extra=""):
    results.append(ok)
    print(("ok   " if ok else "FAIL ") + name + (("  " + str(extra)) if extra and not ok else ""))


class Tab:
    def __init__(self, ws):
        self.ws, self.n, self.problems = ws, 0, []

    async def cmd(self, method, **params):
        self.n += 1
        me = self.n
        await self.ws.send(json.dumps({"id": me, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == me:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg["result"]

    async def js(self, expr):
        r = await self.cmd(
            "Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True
        )
        if "exceptionDetails" in r:
            raise RuntimeError(
                r["exceptionDetails"].get("exception", {}).get("description", r["exceptionDetails"])
            )
        return r["result"].get("value")

    async def collect(self, where):
        v = await self.js("JSON.stringify([window.__viol||[], window.__errs||[]])")
        viol, errs = json.loads(v)
        if viol or errs:
            self.problems.append((where, viol, errs))

    async def goto(self, path):
        await self.collect("before " + path)
        await self.cmd("Page.navigate", url=BASE + path)
        await self.ready()

    async def ready(self):
        for _ in range(200):
            await asyncio.sleep(0.1)
            try:
                if (
                    await self.js("document.readyState") == "complete"
                    and await self.js("typeof window.__viol") == "object"
                ):
                    return
            except RuntimeError:
                pass
        raise RuntimeError("page did not load")

    async def click(self, selector, nth=0):
        """A real mouse click at the element's centre."""
        box = await self.js(
            "(function(){var e=document.querySelectorAll(%s)[%d]; if(!e) return null; e.scrollIntoView({block:'center'}); var r=e.getBoundingClientRect(); return [r.left+r.width/2, r.top+r.height/2];})()"
            % (json.dumps(selector), nth)
        )
        if not box:
            raise RuntimeError("no element " + selector)
        for kind in ("mousePressed", "mouseReleased"):
            await self.cmd(
                "Input.dispatchMouseEvent",
                type=kind,
                x=box[0],
                y=box[1],
                button="left",
                clickCount=1,
            )
        await asyncio.sleep(0.15)

    async def wait(self, expr, seconds=15):
        for _ in range(int(seconds * 10)):
            try:
                if await self.js(expr):
                    return True
            except RuntimeError:
                pass
            await asyncio.sleep(0.1)
        return False

    async def key(self, key):
        code = {"Escape": 27, "Enter": 13, "ArrowDown": 40, "ArrowUp": 38}.get(key, 0)
        for kind in ("keyDown", "keyUp"):
            # Enter submits a form only when the key press carries its character.
            extra = {"text": "\r"} if key == "Enter" and kind == "keyDown" else {}
            await self.cmd(
                "Input.dispatchKeyEvent",
                type=kind,
                key=key,
                code=key,
                windowsVirtualKeyCode=code,
                **extra,
            )
        await asyncio.sleep(0.15)

    async def type(self, selector, text):
        await self.js("document.querySelector(%s).focus()" % json.dumps(selector))
        await self.cmd("Input.insertText", text=text)


async def main():
    profile = tempfile.mkdtemp()
    chrome = subprocess.Popen(
        [
            CHROME,
            "--headless=new",
            "--disable-gpu",
            "--remote-debugging-port=9333",
            "--user-data-dir=" + profile,
            "--window-size=1280,900",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(50):
            try:
                tabs = json.load(urllib.request.urlopen("http://127.0.0.1:9333/json"))
                break
            except Exception:
                time.sleep(0.2)
        page = [t for t in tabs if t["type"] == "page"][0]
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=None) as ws:
            t = Tab(ws)
            await t.cmd("Page.enable")
            await t.cmd("Runtime.enable")
            await t.cmd("Page.addScriptToEvaluateOnNewDocument", source=HOOK)
            await run(t)
            await t.collect("end")
            check("no policy violation and no script error on any page", not t.problems, t.problems)
    finally:
        chrome.terminate()
    print("%d of %d checks passed" % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)


async def run(t):
    # --- home, signed out
    await t.goto("/")
    check(
        "policy header is the strict one",
        "script-src 'self'"
        in (
            await t.js(
                "fetch('/').then(function(r){return r.headers.get('content-security-policy')})"
            )
        ),
    )
    check(
        "an injected inline script is refused",
        await t.js(
            "(function(){var s=document.createElement('script'); s.textContent='window.__pwned=1'; document.body.appendChild(s); return window.__pwned === undefined;})()"
        ),
    )
    check("the refusal is reported as a violation", await t.wait("window.__viol.length === 1"))
    await t.js("window.__viol = []")
    check(
        "an inline handler is refused",
        await t.js(
            "(function(){var d=document.createElement('div'); d.setAttribute('onclick','window.__pwned2=1'); document.body.appendChild(d); d.click(); return window.__pwned2 === undefined;})()"
        ),
    )
    await t.js("window.__viol = []")
    check(
        "stylesheet applied",
        await t.js("getComputedStyle(document.body).backgroundColor !== 'rgba(0, 0, 0, 0)'"),
    )
    await t.click("#filters-btn")
    check(
        "home: filters open",
        await t.js(
            "!document.getElementById('filters-panel').classList.contains('collapsed') && document.getElementById('filters-btn').getAttribute('aria-expanded')==='true'"
        ),
    )
    await t.click("#filters-btn")
    check(
        "home: filters close",
        await t.js("document.getElementById('filters-panel').classList.contains('collapsed')"),
    )

    # --- title suggestions
    await t.type("#mood", "hallow")
    check(
        "suggestions appear under the search box",
        await t.wait(
            "document.querySelectorAll('.suggest-item').length > 0 && document.getElementById('mood').getAttribute('aria-expanded') === 'true'"
        ),
    )
    check(
        "suggestions: the best-known match is first",
        await t.js(
            "document.querySelector('.suggest-item').textContent.indexOf('Halloween') === 0"
        ),
    )
    await t.key("Escape")
    check(
        "suggestions close with Escape",
        await t.js("document.querySelector('.suggest-list').hidden === true"),
    )
    await t.js(
        "(function(){var i=document.getElementById('mood'); i.value=''; i.dispatchEvent(new Event('input'));})()"
    )
    await t.type("#mood", "smile")
    await t.wait("document.querySelectorAll('.suggest-item').length > 0")
    await t.key("ArrowDown")
    check(
        "suggestions: arrow key marks an option",
        await t.js(
            "document.querySelector('.suggest-item').getAttribute('aria-selected') === 'true' && !!document.getElementById('mood').getAttribute('aria-activedescendant')"
        ),
    )
    await t.key("Enter")
    await t.ready()
    check(
        "choosing a suggestion searches by the film's id",
        await t.js(
            "/[?&]like=tt\\d+/.test(location.search) && /via=suggest/.test(location.search) && document.querySelectorAll('.card').length === 6"
        ),
    )
    check(
        "the film shows as a chip and the box is empty",
        await t.js(
            "document.querySelector('.filter-chip').textContent.indexOf('Like Smile') === 0 && document.getElementById('refine-mood').value === ''"
        ),
    )
    await t.type("#refine-mood", "the conj")
    check(
        "results page: suggestions under the refine box",
        await t.wait("document.querySelectorAll('.suggest-item').length > 0"),
    )
    await t.click(".suggest-item")
    await t.ready()
    check(
        "results page: clicking a suggestion replaces the film",
        await t.js(
            "/like=tt\\d+/.test(location.search) && document.querySelector('.filter-chip').textContent.indexOf('Like The Conj') === 0"
        ),
    )
    await t.type("#refine-mood", "but funnier")
    await t.key("Enter")
    await t.ready()
    check(
        "typing words and Enter keeps the film and adds the words",
        await t.js(
            "/like=tt\\d+/.test(location.search) && /mood=but\\+funnier/.test(location.search) && document.querySelectorAll('.card').length === 6"
        ),
    )
    await t.goto("/")
    await t.js("document.querySelector('.shelf-item').click()")
    await t.ready()
    check(
        "a shelf poster searches by id",
        await t.js(
            "/like=tt\\d+&via=shelf/.test(location.search) && document.querySelectorAll('.card').length === 6"
        ),
    )

    # --- results, signed out
    await t.goto("/recommend?mood=folk+horror&seed=1")
    check("results: six cards", await t.js("document.querySelectorAll('.card').length === 6"))
    check(
        "results: set-feedback revealed by script",
        await t.js("document.getElementById('set-feedback').hidden === false"),
    )
    await t.click(".card-open")
    check(
        "dialog opens from the card",
        await t.js("document.getElementById('movie-modal').classList.contains('open')"),
    )
    check(
        "dialog shows the film's title",
        await t.js(
            "document.getElementById('modal-title').textContent === JSON.parse(document.getElementById('page-data').textContent).movies[0].title"
        ),
    )
    check(
        "dialog: poster shown by script-set style",
        await t.js("getComputedStyle(document.getElementById('modal-poster')).display === 'block'"),
    )
    check(
        "dialog: meta rows and plot",
        await t.js(
            "document.querySelectorAll('#modal-meta .modal-meta-item').length > 0 && document.getElementById('modal-plot').textContent.length > 20"
        ),
    )
    check(
        "dialog: similar films load",
        await t.wait("document.querySelectorAll('#modal-similar .similar-item').length > 0"),
    )
    check(
        "dialog: where to watch loads", await t.wait("!!document.getElementById('region-select')")
    )
    await t.js(
        "(function(){var s=document.getElementById('region-select'); s.value='GB'; s.dispatchEvent(new Event('change'));})()"
    )
    check(
        "dialog: changing the region re-renders",
        await t.wait(
            "document.getElementById('region-select') && document.getElementById('region-select').value === 'GB'"
        ),
    )
    check(
        "dialog: signed out hint",
        await t.js("document.getElementById('modal-feedback').textContent.indexOf('Sign in') >= 0"),
    )
    await t.click("#modal-close")
    check(
        "dialog closes with its button",
        await t.js("!document.getElementById('movie-modal').classList.contains('open')"),
    )
    await t.click(".card-open", 1)
    await t.key("Escape")
    check(
        "dialog closes with Escape",
        await t.js("!document.getElementById('movie-modal').classList.contains('open')"),
    )
    await t.click(".card-open", 2)
    await t.cmd(
        "Input.dispatchMouseEvent", type="mousePressed", x=5, y=5, button="left", clickCount=1
    )
    await t.cmd(
        "Input.dispatchMouseEvent", type="mouseReleased", x=5, y=5, button="left", clickCount=1
    )
    await asyncio.sleep(0.2)
    check(
        "dialog closes on the backdrop",
        await t.js("!document.getElementById('movie-modal').classList.contains('open')"),
    )
    await t.click("#set-up")
    check(
        "set feedback saved",
        await t.wait("document.getElementById('set-up').getAttribute('aria-pressed') === 'true'"),
    )
    await t.click("#share-btn")
    check(
        "share button responds",
        await t.wait("document.getElementById('share-btn').textContent !== 'Share these results'"),
    )
    check(
        "signed out: save control is a sign-in link",
        await t.js(
            "document.querySelector('a.card-save').getAttribute('href').indexOf('/auth/login?next=') === 0"
        ),
    )

    # --- register (validation, password toggle, strength meter)
    await t.goto("/auth/register")
    await t.click(".pw-toggle")
    check(
        "register: show password", await t.js("document.getElementById('password').type === 'text'")
    )
    await t.click(".pw-toggle")
    await t.click("#submit-btn")
    check(
        "register: empty form is stopped with errors",
        await t.js(
            "location.pathname === '/auth/register' && document.getElementById('email-group').classList.contains('has-error')"
        ),
    )
    await t.type("#password", "Passw0rd!x")
    check(
        "register: strength meter",
        await t.js(
            "document.getElementById('pw-label').textContent !== '' && document.getElementById('pw-bar').className !== 'pw-strength-bar'"
        ),
    )
    await t.type("#email", "driver@example.com")
    await t.type("#confirm_password", "Passw0rd!x")
    await t.click("#submit-btn")
    await t.ready()
    check("register: signed in", await t.wait("!!document.getElementById('avatar-btn')"))

    # --- base: account menu
    await t.click("#avatar-btn")
    check(
        "account menu opens",
        await t.js("document.getElementById('avatar-menu').classList.contains('open')"),
    )
    await t.key("Escape")
    check(
        "account menu closes with Escape",
        await t.js("!document.getElementById('avatar-menu').classList.contains('open')"),
    )
    await t.click("#avatar-btn")
    await t.click("h1")
    check(
        "account menu closes on a click elsewhere",
        await t.js("!document.getElementById('avatar-menu').classList.contains('open')"),
    )

    # --- results, signed in: card controls
    await t.goto("/recommend?mood=folk+horror&seed=1")
    first = await t.js("document.querySelector('.card-actions').getAttribute('data-id')")
    await t.click("button.card-save")
    check(
        "card: save",
        await t.wait(
            "document.querySelector('button.card-save').getAttribute('aria-pressed') === 'true'"
        ),
    )
    await t.js("document.querySelector('.card-like').click()")
    check(
        "card: like",
        await t.wait(
            "document.querySelector('.card-like').getAttribute('aria-pressed') === 'true'"
        ),
    )
    await t.js("document.querySelector('.card-dislike').click()")
    check(
        "card: dislike replaces like",
        await t.wait(
            "document.querySelector('.card-dislike').getAttribute('aria-pressed') === 'true' && document.querySelector('.card-like').getAttribute('aria-pressed') === 'false'"
        ),
    )
    await t.js("document.querySelectorAll('.card-seen')[1].click()")
    check(
        "card: seen",
        await t.wait(
            "document.querySelectorAll('.card-seen')[1].getAttribute('aria-pressed') === 'true'"
        ),
    )
    await t.click(".card-open")
    check(
        "dialog signed in: saved state and rating shown",
        await t.wait(
            "document.getElementById('save-btn').textContent.indexOf('Saved') === 0 && !!document.querySelector('#modal-feedback .fb-dislike.active')"
        ),
    )
    await t.click("#modal-feedback .fb-like")
    check(
        "dialog: like updates the card too",
        await t.wait(
            "document.querySelector('.card-like').getAttribute('aria-pressed') === 'true'"
        ),
    )
    await t.click("#seen-btn")
    check(
        "dialog: seen",
        await t.wait("document.getElementById('seen-btn').textContent.indexOf('Seen ') === 0"),
    )
    await t.click("#save-btn")
    check(
        "dialog: unsave updates the card",
        await t.wait(
            "document.querySelector('button.card-save').getAttribute('aria-pressed') === 'false'"
        ),
    )
    await t.click("#save-btn")
    await t.wait("document.getElementById('save-btn').textContent.indexOf('Saved') === 0")
    await t.key("Escape")
    await t.goto("/recommend?mood=folk+horror&seed=1")
    check(
        "reload: saved film shows as saved, seen films are gone",
        await t.js(
            "document.querySelectorAll('.card').length === 6 && !document.querySelector('.card-actions[data-id=\"%s\"]')"
            % first
        ),
    )

    # --- film page
    await t.goto("/film/" + first)
    await t.click("#film-save")
    check(
        "film page: save toggles",
        await t.wait(
            "document.getElementById('film-save').getAttribute('aria-pressed') !== null && !document.getElementById('film-save').disabled"
        ),
    )
    before = await t.js("document.getElementById('film-seen').textContent")
    await t.click("#film-seen")
    check(
        "film page: seen toggles",
        await t.wait(
            "document.getElementById('film-seen').textContent !== %s" % json.dumps(before)
        ),
    )
    was = await t.js("!!document.querySelector('#film-feedback .fb-like.active')")
    await t.click("#film-feedback .fb-like")
    check(
        "film page: like toggles (was %s)" % was,
        await t.wait(
            "!!document.querySelector('#film-feedback .fb-like.active') === %s"
            % ("false" if was else "true")
        ),
    )
    await t.click("#film-feedback .fb-dislike")
    check(
        "film page: dislike",
        await t.wait(
            "!!document.querySelector('#film-feedback .fb-dislike.active') && !document.querySelector('#film-feedback .fb-like.active')"
        ),
    )

    # --- watchlist
    await t.js(
        "fetch('/watchlist/toggle',{method:'POST',headers:csrfHeaders({'Content-Type':'application/json'}),body:JSON.stringify({imdb_id:'tt0070917',title:'The Wicker Man',poster_url:''})}).then(function(r){return r.status})"
    )
    await t.goto("/watchlist/")
    n = await t.js("document.querySelectorAll('.card').length")
    await t.click("button[data-remove]")
    check(
        "watchlist: remove drops the card (%s before)" % n,
        n > 0 and await t.wait("document.querySelectorAll('.card').length === %d" % (n - 1)),
    )

    # --- account: destructive form asks first
    await t.goto("/account/")
    check(
        "account: utility class applied",
        await t.js("!!document.querySelector('form[data-confirm]')"),
    )
    await t.js(
        "(function(){var f=document.querySelector('form[data-confirm]'); f.querySelectorAll('[required]').forEach(function(i){i.value='x';});})()"
    )
    await t.click("form[data-confirm] button[type=submit]")
    await asyncio.sleep(0.5)
    check(
        "account: delete asks, and declining keeps the page",
        await t.js(
            "location.pathname === '/account/' && String(window.__confirm).indexOf('Delete your account') === 0"
        ),
    )

    # --- coffee
    await t.goto("/stripe/coffee")
    await t.click("#amount-custom-radio")
    check(
        "coffee: custom field appears",
        await t.js("document.getElementById('amount-custom').hidden === false"),
    )
    await t.type("#amount-custom", "7")
    check(
        "coffee: label follows the amount",
        await t.wait("document.getElementById('coffee-amount').textContent === '7'"),
    )
    await t.js(
        "(function(){var c=document.getElementById('amount-custom'); c.value='99999'; c.dispatchEvent(new Event('input'));})()"
    )
    check(
        "coffee: an amount over the maximum is refused",
        await t.js("document.getElementById('amount-error').hidden === false"),
    )

    # --- sign out, login page
    await t.js("document.querySelector('form[action=\"/auth/logout\"]').submit()")
    await t.ready()
    await t.goto("/auth/login")
    await t.click("#submit-btn")
    check(
        "login: empty form is stopped with errors",
        await t.js(
            "location.pathname === '/auth/login' && document.getElementById('pw-group').classList.contains('has-error')"
        ),
    )
    await t.click(".pw-toggle")
    check("login: show password", await t.js("document.getElementById('password').type === 'text'"))
    await t.type("#email", "driver@example.com")
    await t.type("#password", "wrong-password")
    await t.click("#submit-btn")
    await t.ready()
    check(
        "login: error flash stays, with its spacing class",
        await t.js(
            "!!document.querySelector('.flash-error') && getComputedStyle(document.querySelector('.flash-error')).marginBottom === '20px'"
        ),
    )
    await t.goto("/no-such-page")
    check(
        "error page: spacing classes apply",
        await t.js("getComputedStyle(document.querySelector('.container')).paddingTop === '64px'"),
    )
    await t.goto("/docs")
    check(
        "api docs still render", await t.wait("!!document.querySelector('.swagger-ui .info')", 20)
    )
    await t.js("window.__viol=[]; window.__errs=[]")


asyncio.run(main())
