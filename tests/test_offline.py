#!/usr/bin/env python3
"""Exercise the checked-in season and a disposable changed season in Chromium."""
from pathlib import Path
from tempfile import TemporaryDirectory
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import argparse
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
from urllib.parse import unquote
from playwright.sync_api import Error, sync_playwright, expect

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
p.add_argument('--chromium', default=os.environ.get('CHROMIUM_PATH'))
a = p.parse_args()
passed = []


def ok(label):
    passed.append(label)
    print('PASS:', label, flush=True)


def generate(root, *flags, check=True):
    return subprocess.run(['node', str(root/'tools/update-offline-cache.mjs'), *flags],
                          capture_output=True, text=True, check=check)


def manifest(root):
    return json.loads(re.search(r'const ASSETS = (\{.*?\});',
                                (root/'sw.js').read_text(), re.S).group(1))


def season(page):
    # Read the authored clue data, not the visible correct-answer markers or
    # the engine's reward()/maximum() functions. Scoring expectations come
    # from the public rules, independently of the implementation.
    model = page.evaluate('''()=>({hunts, passcode, finalRiddle, key,
                                  rules: document.querySelector('#rules').textContent})''')
    m = re.search(r'start each clue with (\d+) stars?\. Each miss or hint costs '
                  r'(\d+), down to (\d+) stars?\. Showing choices leaves (\d+) stars?',
                  model.pop('rules'), re.I)
    assert m, 'Update the test scoring contract if the published rules format changes'
    model['base'], model['penalty'], model['floor'], model['rescue'] = map(int, m.groups())
    assert 0 < model['floor'] <= model['rescue'] <= model['base']
    assert model['penalty'] > 0
    for mode, hunt in model['hunts'].items():
        assert len(hunt['rounds']) == len(hunt['letters'])
        for questions, letters in zip(hunt['rounds'], hunt['letters']):
            assert questions and len(questions) == len(letters), (mode, questions, letters)
            for q in questions:
                assert q['riddle'] and q['hint'] and 0 <= q['right'] < len(q['choices'])
                assert len(set(q['choices'])) == len(q['choices'])
    adult = model['hunts']['adult']
    bank = ''.join(q['answer'][q['take']].upper() for q in adult['rounds'][0])
    assert adult['letters'][0] == bank
    assert sorted(bank) == sorted(model['passcode'])
    return model


def stored(page, model, mode):
    return page.evaluate('(k)=>JSON.parse(localStorage.getItem(k))', model['key']+mode)


def snapshot(page):
    return page.evaluate('()=>Object.fromEntries(Object.entries(localStorage))')


def preserved(page, saved):
    actual = snapshot(page)
    assert all(actual.get(k) == v for k, v in saved.items()), (saved, actual)


def ready(page):
    expect(page.locator('#offline-info [role=status]')).to_have_text(
        'Ready for offline play.', timeout=30000)
    assert page.evaluate('!!navigator.serviceWorker.controller')


def assets(page, expected):
    actual = page.evaluate('''async paths=>Object.fromEntries(await Promise.all(paths.map(async path=>{
        const r=await fetch(path+'?offline-test=1');if(!r.ok)throw Error(path+': '+r.status);
        const h=await crypto.subtle.digest('SHA-256',await r.arrayBuffer());
        return [path,Array.from(new Uint8Array(h),x=>x.toString(16).padStart(2,'0')).join('')]
    })))''', list(expected))
    assert actual == expected


def question(page, q, index, count):
    expect(page.locator('#clue')).to_have_text(q['riddle'])
    expect(page.locator('#count')).to_have_text(re.compile(rf'{index+1} of {count}$'))


def bulbs(page, letters):
    assert page.locator('#bulbs .bulb.lit b').all_text_contents() == list(letters)


def title(page, *words):
    expect(page.locator('#finalTitle')).to_be_visible()
    # Allow themes to change the greeting, but not the revealed secret.
    pattern = r'\b' + r'\s+'.join(re.escape(w) for w in words) + r'\b'
    expect(page.locator('#finalTitle')).to_have_text(re.compile(pattern, re.I))


def stake(page, score, maximum, amount):
    expect(page.locator('#score')).to_contain_text(f'{score} / {maximum}')
    expect(page.locator('#score')).to_contain_text(
        f'{amount} {"star" if amount == 1 else "stars"} at stake')


def choose(page, q, wrong=False):
    index = next(i for i in range(len(q['choices'])) if i != q['right']) if wrong else q['right']
    page.locator('#choices').get_by_text(q['choices'][index], exact=True).tap()
    if wrong:
        expect(page.locator('#next')).to_be_hidden()
        expect(page.locator('#choices button.wrong')).to_have_count(1)
    else:
        expect(page.locator('#next')).to_be_visible()


def advance(page):
    page.locator('#next').tap()


def type_answer(page, answer):
    page.locator('#answer').fill(answer)
    page.locator('#solve button').tap()
    expect(page.locator('#next')).to_be_visible()


def play_hunts(page, ctx, server, model, expected_assets, label):
    hunts = model['hunts']
    base, penalty, floor, rescue = (model[k] for k in ('base', 'penalty', 'floor', 'rescue'))
    kids, bonus = hunts['kids']['rounds']
    kid_word, bonus_word = hunts['kids']['letters']
    page.locator('#kids').tap()
    question(page, kids[0], 0, len(kids))
    page.locator('#hint').tap()
    expect(page.locator('#message')).to_contain_text(kids[0]['hint'])
    choose(page, kids[0])
    bulbs(page, kid_word[:1])
    advance(page)
    saved = stored(page, model, 'kids')
    server.online = False
    ctx.set_offline(True)
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'kids') == saved
    if len(kids) > 1:
        assert saved['index'] == 1
        question(page, kids[1], 1, len(kids))
    assets(page, expected_assets)
    ok(label + ': offline reload restores kids progress and verifies every cached asset/query URL')
    for i, q in enumerate(kids[1:], 1):
        question(page, q, i, len(kids))
        choose(page, q)
        bulbs(page, kid_word[:i+1])
        advance(page)
    title(page, kid_word)
    assert stored(page, model, 'kids')['done']
    page.locator('#bonus').tap()
    for i, q in enumerate(bonus):
        question(page, q, i, len(bonus))
        choose(page, q)
        bulbs(page, bonus_word[:i+1])
        advance(page)
    title(page, kid_word, bonus_word)
    progress = stored(page, model, 'kids')
    assert progress['done'] and progress['level'] == 1
    ok(f'{label}: all {len(kids)} kids and {len(bonus)} bonus clues complete offline')

    page.locator('#back').tap()
    page.locator('#teen').tap()
    teens = hunts['teen']['rounds'][0]
    teen_word = hunts['teen']['letters'][0]
    maximum = base * len(teens)
    question(page, teens[0], 0, len(teens))
    stake(page, 0, maximum, base)
    page.locator('#hint').tap()
    expect(page.locator('#message')).to_contain_text(teens[0]['hint'])
    stake(page, 0, maximum, max(floor, base-penalty))
    choose(page, teens[0], wrong=True)
    first_reward = max(floor, base-2*penalty)
    stake(page, 0, maximum, first_reward)
    score = 0
    for i, q in enumerate(teens):
        question(page, q, i, len(teens))
        choose(page, q)
        score += first_reward if i == 0 else base
        assert stored(page, model, 'teen')['stars'] == score
        bulbs(page, teen_word[:i+1])
        advance(page)
    title(page, teen_word)
    assert stored(page, model, 'teen')['done']
    ok(f'{label}: {len(teens)} teen clues, hint/wrong deductions and floor; {score}/{maximum} stars')

    page.locator('#back').tap()
    page.locator('#adult').tap()
    riddles = hunts['adult']['rounds'][0]
    bank = hunts['adult']['letters'][0]
    word = model['passcode']
    maximum = base*(len(riddles)+1)
    # Exercise a published alias if one exists, and a distinct rescue clue
    # whenever possible; the fixture always supplies both.
    alias_index = next((i for i,q in enumerate(riddles) if q['aliases']), None)
    rescue_index = next((i for i in range(len(riddles)) if i != alias_index), None)
    score = 0
    for i, q in enumerate(riddles):
        question(page, q, i, len(riddles))
        stake(page, score, maximum, base)
        if i == rescue_index:
            page.locator('#hint').tap()
            expect(page.locator('#message')).to_contain_text(q['hint'])
            stake(page, score, maximum, max(floor, base-penalty))
            page.locator('#rescue').tap()
            stake(page, score, maximum, rescue)
            choose(page, q)
            score += rescue
        else:
            type_answer(page, q['aliases'][0] if i == alias_index else q['answer'])
            score += base
        expect(page.locator('#earned strong')).to_have_text(bank[i])
        bulbs(page, bank[:i+1])
        assert stored(page, model, 'adult')['stars'] == score
        advance(page)
    expect(page.locator('#count')).to_have_text('Final puzzle')
    expect(page.locator('#clue')).to_have_text(model['finalRiddle'])
    expect(page.locator('#slots span')).to_have_count(len(word))
    assert sorted(page.locator('#tiles button').all_text_contents()) == sorted(word)
    if len(word) >= 3:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[1])+'.tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').get_by_text(word[0], exact=True).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').filter(has_text=re.compile('^'+re.escape(letter)+'.tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#tiles button').get_by_text(word[1], exact=True).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').get_by_text(word[0], exact=True).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[1])+'.tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#tiles button').get_by_text(word[1], exact=True).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').filter(has_text=re.compile('^'+re.escape(letter)+'.tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').get_by_text(word[0], exact=True).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[1])+'.tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').filter(has_text=re.compile('^'+re.escape(letter)+'.tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').get_by_text(word[0], exact=True).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[1])+'.tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').get_by_text(word[0], exact=True).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').filter(has_text=re.compile('^'+re.escape(letter)+'.tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[1])+'.tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[1])+'.tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').filter(has_text=re.compile('^'+re.escape(letter)+'.tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').filter(has_text=re.compile('^'+re.escape(letter)+'.tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = word[:1]
    elif len(word) == 2:
        page.locator('#tiles button').filter(has_text=re.compile('^'+re.escape(word[0])+'.tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').filter(has_text=re.compile('^'+re.escape(letter)+'.tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').get_by_text(letter, exact=True).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
        page.locator('#undo').tap()
        prefix = ''
    else:
        prefix = ''
    saved = stored(page, model, 'adult')
    assert saved['word'] == prefix
    page.reload(wait_until='domcontentloaded')
    ready(page)
    assert stored(page, model, 'adult') == saved
    for letter in word[len(prefix):]:
        page.locator('#tiles button:enabled').filter(has_text=re.compile('^'+re.escape(letter)+'.tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
)).tap()
    title(page, word)
    bulbs(page, word)
    progress = stored(page, model, 'adult')
    assert progress['done'] and progress['stars'] == score+base
    ok(f'{label}: {len(riddles)} adult riddles, aliases/rescue, word puzzle, undo/reload; '
       f'{score+base}/{maximum} stars')
    return {m: stored(page, model, m)['stars'] for m in ('teen','adult')}


def changed_season(root, old_model):
    """Simulate an editor export in the temporary site, not the repository.

    The fixture intentionally exercises today's embedded-data/engine format.
    If the editor later moves these settings to a separate configuration file,
    adapt this writer to that format; the gameplay checks need no new answers.
    """
    index = root/'index.html'
    html = index.read_text()
    def kid(i):
        return dict(riddle=f'Fixture picture clue {i}: find the ornament.',
                    choices=['Bell', 'Fixture ornament', 'Star'],
                    icons=['bell', 'seasonal-answer', 'star'], right=1,
                    hint=f'Fixture hint {i}: look for the ornament.')
    clues = [kid(i) for i in range(1,7)]
    html, n = re.subn(r'(<script>\s*const clues\s*=\s*)\[.*?\](\s*;\s*</script>)',
                     lambda m:m[1]+json.dumps(clues)+m[2], html, count=1, flags=re.S)
    assert n == 1, 'Fixture writer needs the editor inline-clue format'
    html = re.sub(r'<title>.*?</title>', '<title>Fixture Frost Festival</title>', html, count=1, flags=re.S)
    html, n = re.subn(r'start each clue with \d+ stars?\. Each miss or hint costs '
                      r'\d+, down to \d+ stars?\. Showing choices leaves \d+ stars?',
                      'start each clue with 5 stars. Each miss or hint costs 2, down to 2 stars. '
                      'Showing choices leaves 2 stars', html, count=1, flags=re.I)
    assert n == 1
    html = re.sub(r'Choices for \d+ stars?', 'Choices for 2 stars', html)
    index.write_text(html)
    teens = [dict(riddle=f'Fixture detail {i}: which decoration glows?',
                  choices=['Snowman','Train','Lantern'], right=2,
                  hint='Fixture hint: find the light.', fact='The lantern glows.')
             for i in range(1,5)]
    riddles = []
    for answer, alias in [('Ornament','bauble'), ('Fir','evergreen'), ('Tinsel','garland'),
                          ('Snow','snowfall'), ('Ribbon','bow')]:
        riddles.append(dict(riddle=f'Fixture riddle: find {answer}.', answer=answer, take=0,
                            aliases=[alias], hint=f'Fixture hint: {answer[0]}.',
                            choices=['Wrong item',answer,'Another item'], right=1))
    (root/'hunts.js').write_text("'use strict';\nconst doubleTakes = "+json.dumps(teens)+
        ";\nconst riddles = "+json.dumps(riddles)+
        ";\nconst passcode = 'FROST';\nconst finalRiddle = 'Fixture: icy morning weather?';\n"
        "const hunts = {kids:{label:'Kids',rounds:[clues.slice(0,3),clues.slice(3)],letters:['ELF','JOY']},"
        "teen:{label:'Teens',rounds:[doubleTakes],letters:['GLOW']},"
        "adult:{label:'Adults',rounds:[riddles],letters:[riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}};\n")
    game = root/'game.js'
    js = game.read_text()
    def patch(pattern, replacement, count=1):
        nonlocal js
        js, n = re.subn(pattern, replacement, js, count=count)
        assert n, 'Fixture writer needs the editor engine format: '+pattern
    patch(r"const key\s*=\s*['\"][^'\"]+['\"];", lambda _: 'const key='+json.dumps(old_model['key']+'fixture:')+';')
    # Deliberately do not migrate incompatible progress, including legacy keys.
    patch(r"const old\s*=\s*load\([^;]+\);", 'const old=null;')
    patch(r"const maximum\s*=\s*\(\)=>[^;]+;", "const maximum=()=>5*(round().length+Number(mode==='adult'));")
    patch(r"const reward\s*=\s*\(\)=>[^;]+;", 'const reward=()=>Math.max(2,5-state.cost);')
    patch(r"state\.cost(?:\+\+|\s*\+=\s*\d+);", 'state.cost+=2;', count=0)
    patch(r"state\.cost\s*=\s*\d+;render\(\);", 'state.cost=3;render();')
    patch(r"!\s*/\^\[[A-Z]+\]\{0,\d+\}\$/\.test\(p\.word\)", '!/^[FROST]{0,5}$/.test(p.word)')
    patch(r"word\.padEnd\(\d+,", 'word.padEnd(5,')
    patch(r"state\.word\.length===\d+", 'state.word.length===5')
    patch(r"el\('finalTitle'\)\.textContent=[^;]+;",
          "el('finalTitle').textContent=kid?(bonus?'ELF JOY!':'Hi, I’m ELF!'):mode==='teen'?'GLOW!':'FROST!';")
    patch(r"\(id==='teen'\?\d+:\d+\)", "(5*(hunts[id].rounds[0].length+Number(id==='adult')))")
    js = re.sub(r'reward\(\)>\d+\?', 'reward()>2?', js)
    js = re.sub(r'Hint \(−\d+\)', 'Hint (−2)', js)
    js = re.sub(r'Pick an answer for \d+ stars?', 'Pick an answer for 2 stars', js)
    js = js.replace('S, then L','F, then R').replace('S and L','F and R')
    game.write_text(js)
    (root/'seasonal-answer.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle cx="10" cy="10" r="8" fill="red"/></svg>')


def request_update(page):
    page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();
                                try{await r.update()}catch(e){}}''')


with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root = Path(temp)/'site'
    shutil.copytree(a.root.resolve(), root, ignore=shutil.ignore_patterns(
        '.git','node_modules','_site','__pycache__'))
    old_manifest = manifest(root)
    assert generate(root,'--check').returncode == 0
    assert (root/'CNAME').read_text().strip() == 'christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest() == h
               for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:
                self.send_error(503,'Test server offline')
                return
            super().do_GET()
        def log_message(self,*unused): pass
        def end_headers(self):
            self.send_header('Cache-Control','no-store')
            super().end_headers()

    server = ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
    server.online = True
    Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch = {'headless':True,'args':['--no-sandbox']}
        if a.chromium:
            launch['executable_path'] = a.chromium
        browser = pw.chromium.launch(**launch)
        print('Browser:',browser.version,flush=True)
        ctx = browser.new_context(viewport={'width':390,'height':844},is_mobile=True,
                                  has_touch=True,device_scale_factor=2,reduced_motion='reduce',
                                  service_workers='allow')
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url)
        ready(page)
        expect(page.locator('#pick')).to_be_visible()
        original_title = page.title()
        model = season(page)
        old_cache = page.evaluate('caches.keys()')
        assert len(old_cache) == 1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        scores = play_hunts(page,ctx,server,model,old_manifest,'Checked-in season')

        page.locator('#ending .echoButton').tap()
        expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const cue=document.querySelector('#echoCue');window.__seq=[];
          new MutationObserver(()=>{const m=cue.textContent.match(/^Watch · ([1-4])$/);
          if(m)window.__seq.push(Number(m[1])-1)}).observe(cue,{childList:true,characterData:true,subtree:true})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]')
            page.locator('#echoGo').tap()
            expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq = page.evaluate('window.__seq')
            assert len(seq) == n+1,(n,seq)
            for i in seq:
                page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete')
        page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','true')
        assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap()
        expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap()
        for m, score in scores.items():
            maximum = model['base']*(len(model['hunts'][m]['rounds'][0])+int(m=='adult'))
            expect(page.locator(f'#{m} small')).to_contain_text(f'Best {score} / {maximum}')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold = browser.new_context(service_workers='allow',offline=True)
        try:
            try:
                cold.new_page().goto(url,timeout=5000)
            except Error:
                pass
            else:
                raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:
            cold.close()
        ok('First-ever offline visit without cache correctly cannot load')

        # A design-only release must preserve the whole original namespace.
        saved = snapshot(page)
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();
          r.addEventListener('updatefound',()=>{const w=r.installing;
          w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index = root/'index.html'
        index.write_text(re.sub(r'<title>.*?</title>','<title>Offline design update</title>',
                                index.read_text(),count=1,flags=re.S))
        assert generate(root,'--check',check=False).returncode != 0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        generate(root)
        new_manifest = manifest(root)
        assert 'seasonal-test.svg' in new_manifest
        corrupt = root/unquote(next(p for p in old_manifest if p.endswith('.svg')))
        original = corrupt.read_bytes()
        corrupt.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()')) == set(old_cache+['unrelated-test-cache'])
        assert page.title() == original_title
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online = False
        ctx.set_offline(True)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,model['passcode'])
        ok('Stale manifest rejected; mismatched release rejected; previous release still playable offline')
        corrupt.write_bytes(original)
        assert generate(root,'--check').returncode == 0
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        assert page.title() == original_title
        preserved(page,saved)
        second = ctx.new_page()
        second.goto(url,wait_until='domcontentloaded')
        page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text(
            'Close other open hunt tabs',timeout=15000)
        assert page.title() == original_title
        second.close()
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Offline design update',timeout=30000)
        ready(page)
        preserved(page,saved)
        names = page.evaluate('caches.keys()')
        assert len(names) == 2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('Verified design update waits, protects multiple tabs, preserves progress and unrelated cache')
        ctx.set_offline(True)
        server.online = False
        page.reload(wait_until='domcontentloaded')
        ready(page)
        expect(page).to_have_title('Offline design update')
        assets(page,new_manifest)
        preserved(page,saved)
        title(page,model['passcode'])
        ok('Design-only release reloads offline with new asset and unchanged progress')

        # A content/scoring update gets a fresh progress namespace (OFFLINE.md).
        changed_season(root,model)
        assert generate(root,'--check',check=False).returncode != 0
        generate(root)
        changed_manifest = manifest(root)
        assert changed_manifest != new_manifest and 'seasonal-answer.svg' in changed_manifest
        for path in ('index.html','hunts.js','game.js'):
            assert changed_manifest[path] != new_manifest[path]
        server.online = True
        ctx.set_offline(False)
        request_update(page)
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000)
        preserved(page,saved)
        assert page.title() == 'Offline design update'
        page.locator('#offline-info button').tap()
        expect(page).to_have_title('Fixture Frost Festival',timeout=30000)
        ready(page)
        fixture = season(page)
        assert fixture['key'] != model['key']
        assert (fixture['base'],fixture['penalty'],fixture['floor'],fixture['rescue']) == (5,2,2,2)
        assert fixture['passcode'] == 'FROST'
        assert fixture['hunts']['kids']['letters'] == ['ELF','JOY']
        assert fixture['hunts']['teen']['letters'] == ['GLOW']
        assert fixture['hunts']['kids']['rounds'][0][0]['choices'][1] == 'Fixture ornament'
        assert not stored(page,fixture,'adult')['done']
        assert stored(page,fixture,'adult')['index'] == 0
        assert stored(page,fixture,'kids') is None and stored(page,fixture,'teen') is None
        preserved(page,saved)
        new_names = page.evaluate('caches.keys()')
        assert len(new_names) == 2 and 'unrelated-test-cache' in new_names
        assert not (set(names)-{'unrelated-test-cache'}) & set(new_names)
        page.locator('#back').tap()
        expect(page.locator('#pick')).to_be_visible()
        ok('Changed clue/word/scoring release activates with fresh progress, retaining old saved data')
        fixture_scores = play_hunts(page,ctx,server,fixture,changed_manifest,'Changed sample season')
        assert fixture_scores == {'teen':17,'adult':27}
        preserved(page,saved)
        new_saved = snapshot(page)
        page.reload(wait_until='domcontentloaded')
        ready(page)
        title(page,fixture['passcode'])
        preserved(page,new_saved)
        assert not errors,errors
        ok('Changed season retains new and prior progress offline; zero uncaught page JavaScript errors')
        ctx.close()
        browser.close()
    finally:
        server.shutdown()
        server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
