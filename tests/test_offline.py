#!/usr/bin/env python3
"""Test a disposable local copy, with a real Chromium service worker."""
from pathlib import Path
from tempfile import TemporaryDirectory
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import argparse, functools, hashlib, json, os, re, shutil, subprocess
from urllib.parse import unquote
from playwright.sync_api import sync_playwright, expect
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1]);p.add_argument('--chromium',default=os.environ.get('CHROMIUM_PATH'))
a=p.parse_args();passed=[]
def ok(label):
    passed.append(label);print('PASS:',label,flush=True)
def generate(root,*flags,check=True):
    return subprocess.run(['node',str(root/'tools/update-offline-cache.mjs'),*flags],capture_output=True,text=True,check=check)
def manifest(root):
    return json.loads(re.search(r'const ASSETS = (\{.*?\});',(root/'sw.js').read_text(),re.S).group(1))
def stored(page,mode):
    return page.evaluate('(m)=>JSON.parse(localStorage.getItem("secret-name-winter-26-v3:"+m))',mode)
def choose(page,answer):
    page.locator('#choices').get_by_text(answer,exact=True).click();expect(page.locator('#next')).to_be_visible();page.locator('#next').click()
def ready(page):
    expect(page.locator('#offline-info [role=status]')).to_have_text('Ready for offline play.',timeout=30000)
    assert page.evaluate('!!navigator.serviceWorker.controller')
def assets(page,expected):
    actual=page.evaluate('''async paths=>Object.fromEntries(await Promise.all(paths.map(async path=>{const r=await fetch(path+'?offline-test=1');if(!r.ok)throw Error(path+': '+r.status);const h=await crypto.subtle.digest('SHA-256',await r.arrayBuffer());return [path,Array.from(new Uint8Array(h),x=>x.toString(16).padStart(2,'0')).join('')]})))''',list(expected))
    assert actual==expected
with TemporaryDirectory(prefix='christmas-offline-') as temp:
    root=Path(temp)/'site';shutil.copytree(a.root.resolve(),root,ignore=shutil.ignore_patterns('.git','node_modules','_site','__pycache__'))
    old_manifest=manifest(root);assert generate(root,'--check').returncode==0
    assert (root/'CNAME').read_text().strip()=='christmas.cruisinwithclint.com'
    assert all(hashlib.sha256((root/unquote(path)).read_bytes()).hexdigest()==h for path,h in old_manifest.items())
    ok(f'Manifest current; {len(old_manifest)} asset paths; QR domain unchanged')
    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if not self.server.online:self.send_error(503,'Test server offline');return
            super().do_GET()
        def log_message(self,*unused):pass
        def end_headers(self):self.send_header('Cache-Control','no-store');super().end_headers()
    server=ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)));server.online=True
    Thread(target=server.serve_forever,daemon=True).start();url=f'http://127.0.0.1:{server.server_port}/'
    try:
      with sync_playwright() as pw:
        launch={'headless':True,'args':['--no-sandbox']}
        if a.chromium:launch['executable_path']=a.chromium
        browser=pw.chromium.launch(**launch);print('Browser:',browser.version,flush=True)
        ctx=browser.new_context(viewport={'width':390,'height':844},is_mobile=True,has_touch=True,device_scale_factor=2,reduced_motion='reduce',service_workers='allow')
        page=ctx.new_page();page.set_default_timeout(5000);errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(url);ready(page);expect(page.locator('#pick')).to_be_visible();old_cache=page.evaluate('caches.keys()');assert len(old_cache)==1
        page.evaluate('caches.open("unrelated-test-cache")')
        ok('Initial online visit installs worker and shows offline-ready indicator')
        page.locator('#kids').tap();page.locator('#hint').tap();expect(page.locator('#message')).to_contain_text('Look way up');choose(page,'Blue')
        server.online=False;ctx.set_offline(True);page.reload(wait_until='domcontentloaded');ready(page)
        expect(page.locator('#count')).to_have_text('Clue 2 of 6');assert stored(page,'kids')['index']==1;assets(page,old_manifest)
        ok('Offline reload restores #kids progress; every manifest asset byte and query URL verified offline')
        for answer in ['Duck','Dog','25','Ship','Fish']:choose(page,answer)
        expect(page.locator('#finalTitle')).to_have_text('Hi, I’m Jingle!');assert stored(page,'kids')['done']
        page.locator('#bonus').tap()
        for answer in ['Rocking horse','Pink','Star','Yellow','Reindeer']:choose(page,answer)
        expect(page.locator('#finalTitle')).to_have_text('Jingle Bells!');assert stored(page,'kids')['done'] and stored(page,'kids')['level']==1
        ok('Kids: all 6 original and 5 bonus clues complete offline')
        page.locator('#back').tap();page.locator('#teen').tap();page.locator('#hint').tap();expect(page.locator('#score')).to_contain_text('2 stars at stake')
        page.locator('#choices').get_by_text('Antlers & scarf',exact=True).tap();expect(page.locator('#score')).to_contain_text('1 star at stake')
        for answer in ['Shades & hands','A bird & a tree','Green & green','23','A top hat','Green & pink','Skull & bow','6']:choose(page,answer)
        expect(page.locator('#finalTitle')).to_have_text('Snowball!');assert stored(page,'teen')['stars']==22
        ok('Teen: 8 clues, hint and wrong-answer deductions; 22/24 stars offline')
        page.locator('#back').tap();page.locator('#adult').tap();page.locator('#answer').fill('shades');page.locator('#solve button').tap();page.locator('#next').tap()
        page.locator('#hint').tap();page.locator('#rescue').tap();choose(page,'Cookies')
        for answer in ['Snowflake','Little Debbie','espanol','H']:
            page.locator('#answer').fill(answer);page.locator('#solve button').tap();expect(page.locator('#next')).to_be_visible();page.locator('#next').tap()
        expect(page.locator('#count')).to_have_text('Final puzzle');page.locator('#tiles').get_by_text('S',exact=True).tap();page.locator('#tiles').get_by_text('L',exact=True).tap();page.locator('#undo').tap()
        page.reload(wait_until='domcontentloaded');ready(page);assert stored(page,'adult')['word']=='S'
        for letter in 'LEIGH':page.locator('#tiles').get_by_text(letter,exact=True).tap()
        expect(page.locator('#finalTitle')).to_have_text('Sleigh!');assert stored(page,'adult')['stars']==19
        ok('Adult: 6 riddles, aliases, hint/rescue, word puzzle, undo and reload; 19/21 stars offline')
        page.locator('#ending .echoButton').tap();expect(page.locator('#echo')).to_be_visible()
        page.evaluate('''()=>{const pads=[...document.querySelectorAll('.pads button')];window.__seq=[];new MutationObserver(()=>{const i=pads.findIndex(p=>p.classList.contains('on'));if(i>=0&&window.__seq.at(-1)!==i)window.__seq.push(i)}).observe(document.querySelector('.pads'),{subtree:true,attributes:true,attributeFilter:['class']})}''')
        for n in range(1,6):
            page.evaluate('window.__seq=[]');page.locator('#echoGo').tap();expect(page.locator('#echoCue')).to_contain_text('Your turn!',timeout=10000)
            seq=page.evaluate('window.__seq');assert len(seq)==n+1,(n,seq)
            for i in seq:page.locator('.pads button').nth(i).tap()
        expect(page.locator('#echoLevel')).to_have_text('All five rounds complete');page.locator('#echo form button').first.tap()
        ok('Yeti Says: all five musical memory rounds completed offline')
        page.locator('#audio').tap();expect(page.locator('#audio')).to_have_attribute('aria-pressed','true');assert page.evaluate('!!ctx && ["running","suspended"].includes(ctx.state)')
        page.locator('#audio').tap();expect(page.locator('#audio')).to_have_attribute('aria-pressed','false')
        page.locator('#back').tap();expect(page.locator('#teen small')).to_contain_text('Best 22');expect(page.locator('#adult small')).to_contain_text('Best 19')
        page.goto(url+'index.html?qr=test#adult',wait_until='domcontentloaded');ready(page);expect(page.locator('#finalTitle')).to_have_text('Sleigh!')
        ok('Offline Web Audio toggle, stored best scores, direct /index.html?query#adult navigation')
        cold=browser.new_context(service_workers='allow',offline=True)
        try:
            try:cold.new_page().goto(url,timeout=5000)
            except Exception:pass
            else:raise AssertionError('Uncached first offline visit unexpectedly loaded')
        finally:cold.close()
        ok('First-ever offline visit without cache correctly cannot load')
        saved={m:stored(page,m) for m in ('kids','teen','adult')}
        page.evaluate('''async()=>{window.__updates=[];const r=await navigator.serviceWorker.getRegistration();r.addEventListener('updatefound',()=>{const w=r.installing;w.addEventListener('statechange',()=>window.__updates.push(w.state))})}''')
        index=root/'index.html';index.write_text(index.read_text().replace('<title>The Yeti’s Secret Name','<title>Updated Christmas Hunt'),encoding='utf-8')
        assert generate(root,'--check',check=False).returncode!=0
        (root/'seasonal-test.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>');generate(root);new_manifest=manifest(root);assert 'seasonal-test.svg' in new_manifest
        red=root/'red.svg';original=red.read_bytes();red.write_bytes(original+b'\n<!-- stale CDN body -->')
        server.online=True;ctx.set_offline(False);page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();try{await r.update()}catch(e){}}''')
        page.wait_for_function('window.__updates.includes("redundant")',timeout=30000)
        assert set(page.evaluate('caches.keys()'))==set(old_cache+['unrelated-test-cache']);assert page.title().startswith('The Yeti')
        assert page.evaluate('navigator.serviceWorker.getRegistration().then(r=>!r.waiting)')
        server.online=False;ctx.set_offline(True);page.reload(wait_until='domcontentloaded');ready(page);expect(page.locator('#finalTitle')).to_have_text('Sleigh!')
        ok('Stale manifest rejected; mismatched seasonal release rejected; previous release still playable offline')
        red.write_bytes(original);assert generate(root,'--check').returncode==0
        server.online=True;ctx.set_offline(False);page.evaluate('''async()=>{const r=await navigator.serviceWorker.getRegistration();try{await r.update()}catch(e){}}''')
        expect(page.locator('#offline-info button')).to_be_visible(timeout=30000);assert page.title().startswith('The Yeti');assert {m:stored(page,m) for m in saved}==saved
        second=ctx.new_page();second.goto(url,wait_until='domcontentloaded');page.locator('#offline-info button').tap()
        expect(page.locator('#offline-info [role=status]')).to_contain_text('Close other open hunt tabs',timeout=15000);assert page.title().startswith('The Yeti')
        second.close();page.locator('#offline-info button').tap();expect(page).to_have_title(re.compile('^Updated Christmas Hunt'),timeout=30000);ready(page)
        assert {m:stored(page,m) for m in saved}==saved;names=page.evaluate('caches.keys()');assert len(names)==2 and 'unrelated-test-cache' in names and old_cache[0] not in names
        ok('New verified release waits; multiple tabs protected; approved update keeps progress and deletes only obsolete hunt cache')
        ctx.set_offline(True);server.online=False;page.reload(wait_until='domcontentloaded');ready(page);expect(page).to_have_title(re.compile('^Updated Christmas Hunt'));assets(page,new_manifest)
        assert {m:stored(page,m) for m in saved}==saved;assert not errors,errors
        ok('Updated season reloads offline with new asset; zero uncaught page JavaScript errors')
        ctx.close();browser.close()
    finally:server.shutdown();server.server_close()
print(f'\n{len(passed)} test groups passed.',flush=True)
