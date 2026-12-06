"""Scheduled launch, search, vote, duplicate tab and reveal in real browsers."""
import argparse, datetime, json, os, pathlib, sqlite3, subprocess, sys, tempfile, time, urllib.request, socket
from contextlib import closing
from playwright.sync_api import sync_playwright, expect
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
from test_game import SCHEMA,row

def run(engine,executable=None):
    with tempfile.TemporaryDirectory() as temp:
        p=pathlib.Path(temp);lex=p/'lex.db';state=p/'state.sqlite3'
        with closing(sqlite3.connect(lex)) as db,db:db.executescript(SCHEMA);db.execute('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',row('j:1','りす','りす'))
        with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        base=f'http://127.0.0.1:{port}'
        start=((int(time.time())+12-5+29)//30)*30+5
        iso=datetime.datetime.fromtimestamp(start,datetime.timezone.utc).isoformat()
        env={**os.environ,'ALLOW_UNVERIFIED_VOTES':'1','SECURE_COOKIE':'0','NICO_AUTO_UPDATE':'0','HOST':'127.0.0.1','PORT':str(port),'STATE_DB':str(state),'DICTIONARY_DB':str(lex),'PUBLIC_ORIGIN':'','GAME_START_AT':iso,'ALLOWED_HOSTS':'','TRUSTED_PROXY_CIDRS':'','TURNSTILE_SITE_KEY':'','TURNSTILE_SECRET_KEY':''}
        with engine.launch(**({'executable_path':executable,'args':['--no-sandbox']} if executable else {})) as browser:
            proc=subprocess.Popen([sys.executable,'-m','app'],cwd=ROOT,env=env)
            context=None
            try:
                for _ in range(100):
                    try:
                        with urllib.request.urlopen(base+'/api/health',timeout=1):break
                    except Exception:time.sleep(.1)
                else:raise RuntimeError('Game startup failed')
                message='お知らせのテスト\n<b>HTMLではなく文字列</b>'
                def announce(value):
                    result=subprocess.run([sys.executable,'tools/admin.py','--data',str(p),'announce',value],cwd=ROOT,env=env,check=True,capture_output=True,text=True)
                    revision=json.loads(result.stdout)['revision']
                    # The CLI commits to SQLite; the scheduler publishes a cached snapshot asynchronously.
                    last=None
                    until=time.monotonic()+5
                    while time.monotonic()<until:
                        try:
                            with urllib.request.urlopen(base+'/api/state',timeout=1) as response:
                                last=json.load(response)
                            if last.get('revision',-1)>=revision and last.get('announcement')==value:return
                        except (OSError,ValueError):pass
                        time.sleep(.3)
                    raise AssertionError(f'Announcement revision {revision} not published: {last!r}')
                announce(message)
                context=browser.new_context(viewport={'width':390,'height':844},reduced_motion='reduce',color_scheme='light')
                context.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                page=context.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
                # Hold the first state response to test the initial loading UI independently of network speed.
                pending=[]
                page.route('**/api/state',lambda route:pending.append(route))
                try:
                    with page.expect_request('**/api/state',timeout=10000):
                        page.goto(base+'/',wait_until='domcontentloaded')
                except Exception as e:
                    raise AssertionError(f'Initial state request failed; JavaScript errors: {errors}') from e
                expect(page.locator('#initial-loading')).to_be_visible()
                assert page.evaluate("""() => ['.brand','.logo','#loading-status'].every(sel=>getComputedStyle(document.querySelector(sel)).cursor==='default')""")
                expect(page.locator('#play')).to_be_hidden()
                expect(page.locator('#history-trigger')).to_be_disabled()
                assert page.evaluate("""() => [...document.querySelectorAll('button,button *,a[href],a[href] *')].every(el=>getComputedStyle(el).cursor==='pointer')""")
                # The route callback is dispatched while Playwright is processing page events.
                for _ in range(80):
                    if pending:break
                    page.wait_for_timeout(25)
                assert len(pending)==1
                pending[0].continue_();page.unroute('**/api/state')
                expect(page.locator('#launch-wait')).to_be_visible(timeout=10000)
                expect(page.locator('#initial-loading')).to_be_hidden()
                notice=page.locator('#announcement-dialog')
                expect(notice).to_be_visible()
                assert page.locator('#announcement-content').text_content()==message
                expect(page.locator('#announcement-content b')).to_have_count(0)
                page.locator('#announcement-close').click()
                expect(notice).to_be_hidden()
                assert page.title().startswith('全人類しりとり')
                assert page.locator('body').evaluate("(el)=>getComputedStyle(el).backgroundColor")=='rgb(64, 88, 214)'
                expect(page.locator('meta[name="theme-color"]')).to_have_attribute('content','#4058d6')
                page.emulate_media(reduced_motion='no-preference')
                page.locator('[data-legal="privacy-policy"]').click()
                dialog=page.locator('#privacy-policy')
                expect(dialog).to_be_visible()
                assert dialog.locator('.legal-content p').first.evaluate('(el)=>getComputedStyle(el).cursor')=='text'
                assert dialog.locator('.legal-content a').first.evaluate('(el)=>getComputedStyle(el).cursor')=='pointer'
                assert dialog.evaluate("(el)=>getComputedStyle(el).animationDuration")=='0.34s'
                assert dialog.evaluate("(el)=>{el.querySelector('[data-close-legal]').click();return el.open && el.classList.contains('is-closing') && getComputedStyle(el).animationDuration==='0.16s' && getComputedStyle(el,'::backdrop').animationDuration==='0.16s'}")
                expect(dialog).to_be_hidden(timeout=2000)
                page.locator('[data-legal="terms-of-service"]').click()
                page.keyboard.press('Escape')
                expect(page.locator('#terms-of-service')).to_be_hidden(timeout=2000)
                page.emulate_media(reduced_motion='reduce')
                for width in (320,390,768,1280,2560):
                    page.set_viewport_size({'width':width,'height':844});assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'),width
                    overscroll=page.evaluate("""() => {
                        const mobile=matchMedia('(max-width:700px), (pointer:coarse)').matches;
                        const nodes=[document.documentElement,document.body,...document.querySelectorAll('.archive-scroll,.legal-content,.announcement-content,.stats-content')];
                        return {mobile,styles:nodes.map(el=>[getComputedStyle(el).overscrollBehaviorX,getComputedStyle(el).overscrollBehaviorY])};
                    }""")
                    if overscroll['mobile']:assert all(pair==['none','none'] for pair in overscroll['styles']),(width,overscroll)
                    assert page.locator('.opening-suffix').evaluate('(el)=>getComputedStyle(el).display')==('none' if width<=700 else 'inline')
                    if width<=700:expect(page.locator('#theme-toggle')).to_be_hidden()
                    else:expect(page.locator('#theme-toggle')).to_be_visible()
                    for selector in (('#share-link',) if width<=700 else ('#theme-toggle','#share-link')):
                        box=page.locator(selector).bounding_box()
                        size=40 if width<=700 else 34
                        assert abs(box['width']-size)<1 and abs(box['height']-size)<1,(width,selector,box)
                        assert box['x']>=0 and box['x']+box['width']<=width,(width,selector,box)
                # Desktop manual choice survives mobile mode, which always follows the OS.
                page.set_viewport_size({'width':1280,'height':844})
                page.emulate_media(reduced_motion='no-preference')
                assert page.locator('body').evaluate("(el)=>getComputedStyle(el).transitionDuration")=='0.26s'
                assert page.locator('.moon-icon').evaluate("(el)=>getComputedStyle(el).opacity")=='1'
                page.locator('#theme-toggle').click()
                expect(page.locator('html')).to_have_attribute('data-theme','dark')
                page.wait_for_function("() => getComputedStyle(document.body).backgroundColor==='rgb(16, 16, 16)' && getComputedStyle(document.querySelector('.moon-icon')).opacity==='0' && getComputedStyle(document.querySelector('.sun-icon')).opacity==='1'",timeout=5000)
                page.locator('#theme-toggle').click()
                page.wait_for_function("() => getComputedStyle(document.body).backgroundColor==='rgb(64, 88, 214)' && getComputedStyle(document.querySelector('.moon-icon')).opacity==='1' && getComputedStyle(document.querySelector('.sun-icon')).opacity==='0'",timeout=5000)
                page.emulate_media(reduced_motion='reduce')
                page.locator('#theme-toggle').click()
                expect(page.locator('html')).to_have_attribute('data-theme','dark')
                assert page.locator('body').evaluate("(el)=>getComputedStyle(el).transitionDuration")=='0s'
                page.set_viewport_size({'width':390,'height':844})
                expect(page.locator('#theme-toggle')).to_be_hidden()
                expect(page.locator('html')).to_have_attribute('data-theme','light')
                expect(page.locator('meta[name="theme-color"]')).to_have_attribute('content','#4058d6')
                page.emulate_media(color_scheme='dark')
                expect(page.locator('html')).to_have_attribute('data-theme','dark')
                expect(page.locator('meta[name="theme-color"]')).to_have_attribute('content','#101010')
                page.emulate_media(color_scheme='light')
                expect(page.locator('html')).to_have_attribute('data-theme','light')
                page.set_viewport_size({'width':1280,'height':844})
                expect(page.locator('html')).to_have_attribute('data-theme','dark')
                page.set_viewport_size({'width':390,'height':844})
                page.emulate_media(color_scheme='dark')
                expect(page.locator('html')).to_have_attribute('data-theme','dark')
                assert page.locator('body').evaluate("(el)=>getComputedStyle(el).backgroundColor")=='rgb(16, 16, 16)'
                expect(page.locator('meta[name="theme-color"]')).to_have_attribute('content','#101010')
                expect(page.locator('#query')).to_be_enabled(timeout=55000)
                assert page.evaluate("""() => ['.search','#query','#prefix','.field-label','.field-label svg','.archive-search','.archive-search svg','#archive-query'].every(sel=>getComputedStyle(document.querySelector(sel)).cursor==='text')""")
                assert page.evaluate("""() => ['.clock','.clock-ring','#progress','#letter','#seconds','.clock-label','.notice','.next-placeholder'].every(sel=>getComputedStyle(document.querySelector(sel)).cursor==='default')""")
                # Check actual hit targets, not only the declared cursor on elements.
                assert page.evaluate("""() => {
                    const regions=[['.search-btn','pointer'],['#submit','pointer'],['#status-switch','pointer'],['#prefix','text'],['#query','text'],['#letter','default']];
                    return regions.every(([selector,cursor])=>{
                        const el=document.querySelector(selector),r=el.getBoundingClientRect();
                        return [.25,.5,.75].every(f=>{
                            const x=r.left+r.width*f,y=r.top+r.height/2;
                            const hit=document.elementFromPoint(x,y);
                            return hit && getComputedStyle(hit).cursor===cursor;
                        });
                    });
                }""")
                page.locator('#prefix').click()
                expect(page.locator('#query')).to_be_focused()
                assert page.locator('#history-trigger').bounding_box()['height']>=40
                assert page.locator('#status-switch').bounding_box()['height']>=40
                page.set_viewport_size({'width':1280,'height':844})
                assert page.locator('#history-trigger').bounding_box()['height']==34
                assert page.locator('#status-switch').bounding_box()['height']==34
                page.set_viewport_size({'width':390,'height':844})
                expect(notice).to_be_hidden()  # SSE round transitions must not reopen it.
                page.emulate_media(reduced_motion='no-preference')
                ring=page.locator('#progress')
                assert ring.evaluate("(el)=>getComputedStyle(el).transitionDuration")=='0s'
                samples=ring.evaluate("""el => new Promise(resolve=>{
                    const values=[];
                    function sample(){
                        values.push(parseFloat(el.style.strokeDashoffset));
                        if(values.length===12)resolve(values);
                        else requestAnimationFrame(sample);
                    }
                    requestAnimationFrame(sample);
                })""")
                assert all(0<=v<=100 for v in samples),samples
                assert len(set(samples))>=6,samples
                assert samples[-1]>samples[0],samples
                page.emulate_media(reduced_motion='reduce')
                context.set_offline(True);time.sleep(.5);context.set_offline(False)
                page.reload();expect(page.locator('#query')).to_be_enabled(timeout=10000)
                expect(notice).to_be_visible()
                page.keyboard.press('Escape');expect(notice).to_be_hidden()
                announce('')
                page.emulate_media(reduced_motion='no-preference')
                def hold_request(pattern,action):
                    held=[]
                    handler=lambda route:held.append(route)
                    page.route(pattern,handler)
                    with page.expect_request(pattern,timeout=5000):action()
                    for _ in range(80):
                        if held:break
                        page.wait_for_timeout(25)
                    assert len(held)==1,(pattern,len(held))
                    return lambda:(held[0].continue_(),page.unroute(pattern,handler))
                expect(page.locator('#letter')).to_have_text('り')
                expect(page.locator('#past .word.last span')).to_have_text('しりとり')
                page.locator('#query').fill('りす')
                page.locator('#people').click()
                expect(page.locator('#stats-dialog')).to_be_visible()
                expect(page.locator('#stat-votes')).to_have_text('0')
                expect(page.locator('#stat-rate')).to_have_text('–')
                page.locator('#stats-close').click()
                expect(page.locator('#stats-dialog')).to_be_hidden()
                release=hold_request('**/api/search?*',lambda:page.locator('.search-btn').click())
                expect(page.locator('#options')).to_have_attribute('aria-busy','true')
                expect(page.locator('.candidate-loading')).to_be_visible()
                expect(page.locator('.search-btn')).to_be_disabled()
                expect(page.locator('#submit')).to_be_disabled()
                assert page.locator('.search-btn').evaluate("(el)=>getComputedStyle(el,'::after').cursor")=='pointer'
                assert page.locator('.candidate-loading').evaluate('(el)=>getComputedStyle(el).cursor')=='default'
                assert page.locator('.candidate-loading').evaluate("(el)=>getComputedStyle(el).animationName")=='feedback-in'
                page.wait_for_function("() => getComputedStyle(document.querySelector('.search-btn svg')).opacity==='0' && getComputedStyle(document.querySelector('.search-btn'),'::after').opacity==='1'",timeout=5000)
                release()
                expect(page.locator('[role=radio]')).to_have_count(1,timeout=5000)
                assert page.evaluate("""() => [...document.querySelectorAll('button,button *')].every(el=>getComputedStyle(el).cursor==='pointer')""")
                expect(page.locator('#options')).to_have_attribute('aria-busy','false')
                expect(page.locator('.candidate-loading')).to_have_count(0)
                page.wait_for_function("() => getComputedStyle(document.querySelector('.search-btn svg')).opacity==='1' && getComputedStyle(document.querySelector('.search-btn'),'::after').opacity==='0'",timeout=5000)
                release=hold_request('**/api/vote',lambda:page.locator('#submit').click())
                expect(page.locator('#submit')).to_have_attribute('aria-busy','true')
                page.wait_for_function("() => getComputedStyle(document.querySelector('#submit-label')).opacity==='0'",timeout=5000)
                assert page.locator('#submit-label').evaluate("(el)=>getComputedStyle(el).display")!='none'
                expect(page.locator('#submit')).to_have_attribute('aria-label','投票を送信中…')
                assert page.locator('#submit').evaluate("el=>getComputedStyle(el,'::before').display")=='block'
                expect(page.locator('#submit')).to_be_disabled()
                expect(page.locator('#query')).to_be_disabled()
                release()
                expect(page.locator('#submit-label')).to_contain_text('投票済み',timeout=5000)
                expect(page.locator('#submit-label')).to_be_visible()
                expect(page.locator('#submit')).to_have_attribute('aria-busy','false')
                page.wait_for_function("() => getComputedStyle(document.querySelector('#submit-label')).opacity==='1' && getComputedStyle(document.querySelector('#submit'),'::before').opacity==='0'",timeout=5000)
                second=context.new_page();second.goto(base+'/');expect(second.locator('#submit-label')).to_contain_text('投票済み',timeout=10000);expect(second.locator('#query')).to_be_disabled();expect(second.locator('#announcement-dialog')).to_be_hidden()
                expect(page.locator('#results')).to_be_visible(timeout=35000)
                expect(page.locator('#personal-result')).to_be_visible(timeout=5000)
                assert page.evaluate("getComputedStyle(document.querySelector('.rank')).borderRadius === getComputedStyle(document.querySelector('.personal-result')).borderRadius")
                page.locator('#opening').click()
                expect(page.locator('#stats-dialog')).to_be_visible()
                for key in ('votes','wins','solo','solo-wins','streak'):
                    expect(page.locator('#stat-'+key)).to_have_text('1')
                expect(page.locator('#stat-rate')).to_have_text('100%')
                expect(page.locator('#stat-match')).to_have_text('0')
                expect(page.locator('#stat-pending')).to_have_text('0')
                page.locator('#stats-close').click()
                expect(page.locator('#stats-dialog')).to_be_hidden()
                release=hold_request('**/api/history?*',lambda:page.locator('#history-trigger').click())
                expect(page.locator('#archive-count')).to_contain_text('履歴を読み込み中')
                expect(page.locator('#archive-list')).to_have_attribute('aria-busy','true')
                assert page.locator('#archive-count').evaluate("(el)=>getComputedStyle(el).animationName")=='feedback-in'
                release()
                expect(page.locator('#archive-list')).to_have_attribute('aria-busy','false')
                expect(page.locator('#archive-count')).not_to_contain_text('読み込み中')
                page.keyboard.press('Escape');expect(page.locator('#history-dialog')).to_be_hidden()
                # Simulate successive opening events with a long, paginated history.
                archive=context.new_page()
                archive.add_init_script("""window.EventSource=class extends EventTarget {
                    constructor(){super();window.testHistoryStream=this;document.documentElement.dataset.testStreamReady='true';}
                    close(){}
                };""")
                clock=int(time.time()*1000)
                initial={'revision':0,'maintenance':False,'announcement':'','cycle':1,'round':201,'attempt':201,'letter':'し','phase':'vote','deadline':clock+120000,'serverTime':clock,'voteMs':25000,'resultMs':5000,'participants':1,'voted':None,'personal':None,'ipBlocked':False,'result':None,'history':[],'turnstileSiteKey':''}
                # Check real layout resizing with multiple results, including reduced motion.
                motion_page=context.new_page()
                motion_page.add_init_script("""window.EventSource=class extends EventTarget {
                    constructor(){super();}
                    close(){}
                };
                window.candidateMotions=[];
                const animate=Element.prototype.animate;
                Element.prototype.animate=function(frames,options){
                    if(this.id==='options')window.candidateMotions.push(frames.map(frame=>parseFloat(frame.height)));
                    return animate.call(this,frames,options);
                };""")
                motion_page.route('**/api/state',lambda route:route.fulfill(json={**initial,'serverTime':int(time.time()*1000),'deadline':int(time.time()*1000)+120000}))
                search_requests=[]
                def motion_search_fixture(route):
                    search_requests.append(route.request.url)
                    route.fulfill(json={'options':[{'id':'j:'+str(i),'word':word,'reading':word} for i,word in enumerate(['しし','しま','しろ','しお'],1)],'message':''})
                motion_page.route('**/api/search?*',motion_search_fixture)
                motion_page.emulate_media(reduced_motion='no-preference')
                motion_page.goto(base+'/')
                expect(motion_page.locator('#query')).to_be_enabled(timeout=10000)
                motion_page.locator('#query').fill('し')
                motion_page.locator('.search-btn').click()
                expect(motion_page.locator('#options [role=radio]')).to_have_count(4)
                motion_page.wait_for_function("() => !document.querySelector('#options').classList.contains('is-resizing')",timeout=5000)
                heights=motion_page.evaluate("() => window.candidateMotions")
                assert any(end-start>100 for start,end in heights),heights
                # Keep the existing candidate elements mounted so color transitions can run.
                candidates=motion_page.locator('#options [role=radio]')
                motion_page.evaluate("() => {window.firstCandidate=document.querySelector('#options [role=radio]')}")
                candidates.nth(0).click()
                expect(candidates.nth(0)).to_have_attribute('aria-checked','true')
                candidates.nth(1).click()
                expect(candidates.nth(0)).to_have_attribute('aria-checked','false')
                expect(candidates.nth(1)).to_have_attribute('aria-checked','true')
                assert motion_page.evaluate("() => window.firstCandidate===document.querySelector('#options [role=radio]')")
                assert candidates.nth(1).evaluate("(el)=>getComputedStyle(el).transitionDuration.split(',')[0].trim()")=='0.14s'
                expect(motion_page.locator('#submit-label')).to_contain_text('しま')
                motion_page.emulate_media(reduced_motion='reduce')
                motion_page.evaluate("() => {window.candidateMotions=[]}")
                motion_page.locator('#query').fill('しし')
                motion_page.locator('.search-btn').click()
                expect(motion_page.locator('#options [role=radio]')).to_have_count(4)
                assert motion_page.evaluate("() => window.candidateMotions")==[]
                # Reject losing readings locally for both form submission paths.
                count=len(search_requests)
                for reading,enter in [('しん',False),('シン',True),('shin',True),('しんー',False)]:
                    motion_page.locator('#query').fill(reading)
                    if enter:motion_page.locator('#query').press('Enter')
                    else:motion_page.locator('.search-btn').click()
                    expect(motion_page.locator('#options .empty')).to_have_text('「ん」で終わっています')
                    expect(motion_page.locator('#options [role=radio]')).to_have_count(0)
                    expect(motion_page.locator('#options')).to_have_attribute('aria-busy','false')
                    expect(motion_page.locator('#submit')).to_be_disabled()
                    assert len(search_requests)==count
                motion_page.locator('#query').fill('しし')
                motion_page.locator('.search-btn').click()
                expect(motion_page.locator('#options [role=radio]')).to_have_count(4)
                assert len(search_requests)==count+1
                motion_page.close()
                latest=[200]
                def archive_fixture(route):
                    from urllib.parse import parse_qs,urlsplit
                    query=parse_qs(urlsplit(route.request.url).query)
                    before=int(query.get('before',['0'])[0]) or latest[0]+1
                    rounds=list(range(min(latest[0],before-1),0,-1))
                    items=[{'round':n,'word':'しし','reading':'しし','id':'j:1','at':clock} for n in rounds[:100]]
                    route.fulfill(json={'items':items,'total':latest[0],'next':rounds[99] if len(rounds)>100 else None})
                archive.route('**/api/state',lambda route:route.fulfill(json=initial))
                archive.route('**/api/history?*',archive_fixture)
                archive.goto(base+'/')
                expect(archive.locator('html')).to_have_attribute('data-test-stream-ready','true',timeout=10000)
                archive.locator('#history-trigger').click()
                expect(archive.locator('#archive-list li')).to_have_count(100)
                archive.locator('#archive-more').click()
                expect(archive.locator('#archive-list li')).to_have_count(200)
                scroll=archive.locator('#archive-scroll')
                scroll.evaluate('(el)=>el.scrollTop=1500')
                archive.evaluate("""() => {
                    const sc=document.querySelector('#archive-scroll');
                    const bounds=sc.getBoundingClientRect();
                    window.archiveAnchor=[...sc.querySelectorAll('li')].find(el=>el.getBoundingClientRect().top>=bounds.top);
                    window.archiveAnchorOffset=window.archiveAnchor.getBoundingClientRect().top-bounds.top;
                }""")
                def new_history(round_number,votes):
                    latest[0]=round_number
                    t=int(time.time()*1000)+round_number
                    ranks=[{'w':{'word':word,'reading':word,'id':f'j:{i}'},'n':n} for i,(word,n) in enumerate(zip(('しし','しま','しろ'),votes),1)]
                    data={**initial,'round':round_number,'attempt':round_number,'phase':'results','serverTime':t,'deadline':t+5000,'result':{'ranks':ranks,'next':'し','started':t,'participants':4,'total':sum(votes),'auto':not sum(votes)}}
                    archive.evaluate("(data)=>window.testHistoryStream.dispatchEvent(new MessageEvent('state',{data:JSON.stringify(data)}))",data)
                new_history(201,[1,1])
                expect(archive.locator('#result-sub')).to_have_text('4人中 2人が投票・同票によりランダム')
                expect(archive.locator('#archive-list li')).to_have_count(201)
                expect(archive.locator('#archive-list li').first).to_have_attribute('data-round','201')
                assert archive.evaluate("""() => {
                    const sc=document.querySelector('#archive-scroll');
                    return window.archiveAnchor.isConnected && Math.abs(window.archiveAnchor.getBoundingClientRect().top-sc.getBoundingClientRect().top-window.archiveAnchorOffset)<2;
                }""")
                scroll.evaluate('(el)=>el.scrollTop=0')
                new_history(202,[2,1,1])
                expect(archive.locator('#result-sub')).to_have_text('4人中 4人が投票')
                expect(archive.locator('#archive-list li')).to_have_count(202)
                expect(archive.locator('#archive-list li').first).to_have_attribute('data-round','202')
                assert scroll.evaluate('(el)=>el.scrollTop')==0
                new_history(203,[0])
                expect(archive.locator('#result-sub')).to_have_text('4人中 0人が投票')
                new_history(204,[1])
                expect(archive.locator('#result-sub')).to_have_text('4人中 1人が投票')
                archive.close()
                # History times always use Tokyo time; only Japanese-zone clients omit JST.
                fixed_at=int(datetime.datetime.fromisoformat('2026-12-05T15:33:30+09:00').timestamp()*1000)
                for zone,suffix in [('Asia/Tokyo',''),('UTC',' JST'),('Asia/Seoul',' JST')]:
                    tz_context=browser.new_context(timezone_id=zone,viewport={'width':390,'height':844},reduced_motion='reduce')
                    try:
                        tz_page=tz_context.new_page()
                        tz_page.add_init_script("""window.EventSource=class extends EventTarget {
                            constructor(){super();}
                            close(){}
                        };""")
                        tz_page.route('**/api/state',lambda route:route.fulfill(json={**initial,'serverTime':int(time.time()*1000),'deadline':int(time.time()*1000)+120000}))
                        tz_page.route('**/api/history?*',lambda route:route.fulfill(json={'items':[{'round':200,'word':'しし','reading':'しし','id':'j:1','at':fixed_at}],'total':1,'next':None}))
                        tz_page.goto(base+'/')
                        expect(tz_page.locator('#history-trigger')).to_be_enabled(timeout=10000)
                        tz_page.locator('#history-trigger').click()
                        expect(tz_page.locator('#archive-list .archive-time')).to_have_text('2026/12/05 15:33:30'+suffix)
                    finally:
                        tz_context.close()
                page.goto(base+'/privacy');assert 'プライバシーポリシー' in page.title();assert not errors,errors
                # Exercise connection verification with a mocked widget, never an external challenge.
                auth=context.new_page()
                state_requests=[]
                def require_admission(route):
                    state_requests.append(1)
                    t=int(time.time()*1000)
                    snapshot={**initial,'phase':'vote','result':None,'voted':None,'personal':None,'ipBlocked':False,'serverTime':t,'deadline':t+120000,'turnstileSiteKey':''}
                    if len(state_requests)==1:route.fulfill(json={'admissionRequired':True,'turnstileSiteKey':'test','preview':snapshot})
                    else:route.fulfill(json=snapshot)
                auth.route('**/api/state',require_admission)
                auth.route('**/api/admit',lambda route:route.fulfill(json={'ok':True}))
                auth.route('https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit',lambda route:route.fulfill(content_type='application/javascript',body="window.turnstile={ready(cb){cb()},render(el,o){window.finishMockAdmission=()=>o.callback('test-token');document.documentElement.dataset.testAdmissionReady='true';return 1},remove(){}};"))
                auth.goto(base+'/',wait_until='domcontentloaded')
                expect(auth.locator('html')).to_have_attribute('data-test-admission-ready','true',timeout=15000)
                expect(auth.locator('#initial-loading')).to_be_hidden()
                expect(auth.locator('#play')).to_be_visible()
                expect(auth.locator('#query')).to_be_disabled()
                expect(auth.locator('#submit')).to_be_disabled()
                expect(auth.locator('#history-trigger')).to_be_disabled()
                expect(auth.locator('#notice')).to_have_text('接続中…')
                expect(auth.locator('#admission-loading')).to_be_hidden()
                assert len(state_requests)==1
                auth.evaluate("() => window.finishMockAdmission()")
                expect(auth.locator('#query')).to_be_enabled(timeout=10000)
                expect(auth.locator('#history-trigger')).to_be_enabled()
                expect(auth.locator('#admission-box')).to_be_hidden()
                auth.close()
                # A completed vote challenge must disappear without discarding its token.
                vote_auth=context.new_page()
                vote_auth.add_init_script("""window.EventSource=class extends EventTarget {
                    constructor(){super();window.testVoteStream=this;}
                    close(){}
                };""")
                def vote_auth_state(route):
                    t=int(time.time()*1000)
                    route.fulfill(json={**initial,'turnstileSiteKey':'test','serverTime':t,'deadline':t+120000})
                vote_auth.route('**/api/state',vote_auth_state)
                vote_auth.route('https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit',lambda route:route.fulfill(content_type='application/javascript',body="""window.turnstile={
                    ready(cb){cb()},
                    render(el,o){
                        const box=document.querySelector(el);
                        const button=document.createElement('button');
                        button.textContent='Mock challenge';
                        button.onclick=()=>o.callback('test-vote-token');
                        box.append(button);
                        box.dataset.mockRender=String(Number(box.dataset.mockRender||0)+1);
                        window.expireMockVote=()=>o['expired-callback']();
                        return 1;
                    },
                    remove(){document.querySelector('#turnstile-box').replaceChildren()},
                    reset(){}
                };"""))
                vote_requests=[]
                vote_auth.route('**/api/search?*',lambda route:route.fulfill(json={'options':[{'word':'しし','reading':'しし','id':'j:1'}],'message':''}))
                def accept_mock_vote(route):
                    vote_requests.append(route.request.post_data_json)
                    t=int(time.time()*1000)
                    route.fulfill(json={**initial,'turnstileSiteKey':'test','serverTime':t,'deadline':t+120000,'voted':{'word':'しし','reading':'しし','id':'j:1'}})
                vote_auth.route('**/api/vote',accept_mock_vote)
                vote_auth.goto(base+'/')
                expect(vote_auth.locator('#query')).to_be_enabled(timeout=15000)
                vote_auth.locator('#query').fill('しし')
                vote_auth.locator('.search-btn').click()
                expect(vote_auth.locator('#options [role=radio]')).to_have_count(1)
                expect(vote_auth.locator('#submit')).to_be_disabled()
                challenge=vote_auth.locator('#turnstile-box')
                expect(challenge.get_by_role('button')).to_be_visible(timeout=15000)
                # Authentication must not resize the search card or its candidate list.
                def card_heights(p):
                    return p.evaluate("() => ['.vote-card','#options'].map(s=>document.querySelector(s).getBoundingClientRect().height)")
                for width,render_count in ((390,2),(1280,3)):
                    vote_auth.set_viewport_size({'width':width,'height':844})
                    visible_height=card_heights(vote_auth)
                    challenge.get_by_role('button').click()
                    expect(challenge).to_be_hidden()
                    expect(vote_auth.locator('#submit')).to_be_enabled()
                    assert all(abs(a-b)<1 for a,b in zip(visible_height,card_heights(vote_auth)))
                    vote_auth.evaluate("() => window.expireMockVote()")
                    expect(challenge.get_by_role('button')).to_be_visible(timeout=15000)
                    assert all(abs(a-b)<1 for a,b in zip(visible_height,card_heights(vote_auth)))
                    expect(challenge).to_have_attribute("data-mock-render",str(render_count),timeout=15000)
                    assert all(abs(a-b)<1 for a,b in zip(visible_height,card_heights(vote_auth)))
                vote_auth.set_viewport_size({'width':390,'height':844})
                expect(challenge.get_by_role('button')).to_be_visible(timeout=15000)
                expect(vote_auth.locator('#submit')).to_be_disabled()
                challenge.get_by_role('button').click()
                expect(challenge).to_be_hidden()
                # Resetting a spent token while voted must not expose a new challenge.
                def vote_auth_push(data):
                    vote_auth.evaluate("(data)=>window.testVoteStream.dispatchEvent(new MessageEvent('state',{data:JSON.stringify(data)}))",data)
                t=int(time.time()*1000)+100
                expect(vote_auth.locator('#submit')).to_be_enabled()
                vote_auth.locator('#submit').click()
                expect(vote_auth.locator('#submit-label')).to_contain_text('投票済み',timeout=10000)
                assert vote_requests and vote_requests[0]['token']=='test-vote-token'
                expect(challenge).to_be_hidden()
                t=int(time.time()*1000)+100
                vote_auth_push({**initial,'round':202,'attempt':202,'turnstileSiteKey':'test','serverTime':t,'deadline':t+120000})
                expect(challenge.get_by_role('button')).to_be_visible()
                vote_auth.close()
                # Re-authentication while the game is visible must use only the inline status.
                reconnect=context.new_page()
                reconnect.add_init_script("""window.EventSource=class extends EventTarget {
                    constructor(){super();window.testReconnectStream=this;document.documentElement.dataset.testStreamReady='true';}
                    close(){}
                };""")
                admission_needed=[False]
                def reconnect_state(route):
                    t=int(time.time()*1000)
                    snapshot={**initial,'phase':'vote','result':None,'voted':None,'personal':None,'ipBlocked':False,'serverTime':t,'deadline':t+120000}
                    route.fulfill(json={'admissionRequired':True,'turnstileSiteKey':'test','preview':snapshot} if admission_needed[0] else snapshot)
                reconnect.route('**/api/state',reconnect_state)
                reconnect.route('**/api/admit',lambda route:route.fulfill(json={'ok':True}))
                reconnect.route('**/api/search?*',lambda route:route.fulfill(json={'options':[{'word':'しし','reading':'しし','id':'j:1'}],'message':''}))
                reconnect.route('https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit',lambda route:route.fulfill(content_type='application/javascript',body="window.turnstile={ready(cb){cb()},render(el,o){window.finishMockAdmission=()=>o.callback('test-token');document.documentElement.dataset.testAdmissionReady='true';return 1},remove(){}};"))
                reconnect.goto(base+'/')
                expect(reconnect.locator('html')).to_have_attribute('data-test-stream-ready','true',timeout=10000)
                expect(reconnect.locator('#play')).to_be_visible()
                reconnect.locator('#query').fill('しし')
                reconnect.locator('.search-btn').click()
                expect(reconnect.locator('#options [role=radio]')).to_have_count(1)
                reconnect_height=card_heights(reconnect)
                admission_needed[0]=True
                reconnect.evaluate('() => window.testReconnectStream.onerror()')
                expect(reconnect.locator('html')).to_have_attribute('data-test-admission-ready','true',timeout=15000)
                expect(reconnect.locator('#notice')).to_have_text('接続中…')
                expect(reconnect.locator('#query')).to_be_disabled()
                expect(reconnect.locator('#history-trigger')).to_be_disabled()
                expect(reconnect.locator('#admission-loading')).to_be_hidden()
                expect(reconnect.locator('#initial-loading')).to_be_hidden()
                expect(reconnect.locator('#options [role=radio]')).to_have_count(1)
                expect(reconnect.locator('#query')).to_have_value('しし')
                assert all(abs(a-b)<1 for a,b in zip(reconnect_height,card_heights(reconnect)))
                admission_needed[0]=False
                reconnect.evaluate("() => window.finishMockAdmission()")
                expect(reconnect.locator('#notice')).not_to_have_text('接続中…',timeout=10000)
                expect(reconnect.locator('#options [role=radio]')).to_have_count(1)
                expect(reconnect.locator('#submit')).to_be_enabled()
                assert all(abs(a-b)<1 for a,b in zip(reconnect_height,card_heights(reconnect)))
                reconnect.close()
                # Deployment-only estimate must not be shown during an indefinite operator pause.
                maintenance=context.new_page()
                maintenance.add_init_script("window.EventSource=class extends EventTarget {close(){}}")
                deployment=[True]
                def maintenance_state(route):
                    t=int(time.time()*1000)
                    route.fulfill(json={**initial,'maintenance':True,'deploymentMaintenance':deployment[0],'phase':'paused','resumeAt':None,'announcement':'再開までお待ちください。','serverTime':t,'deadline':9007199254740991})
                maintenance.route('**/api/state',maintenance_state)
                maintenance.goto(base+'/')
                expect(maintenance.locator('#launch-title')).to_have_text('メンテナンス中')
                expect(maintenance.locator('#deployment-note')).to_have_text('1〜2分程度で再開する予定です。')
                expect(maintenance.locator('#deployment-note')).to_be_visible()
                deployment[0]=False
                maintenance.reload()
                expect(maintenance.locator('#launch-title')).to_have_text('メンテナンス中')
                expect(maintenance.locator('#deployment-note')).to_be_hidden()
                expect(maintenance.locator('#launch-note')).to_have_text('再開までお待ちください。')
                maintenance.close()
                print(engine.name,'browser flow passed',flush=True)
            finally:
                try:
                    if context is not None:context.close()
                finally:
                    proc.terminate()
                    try:proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=5)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--browser',choices=['chromium','firefox','webkit']);p.add_argument('--executable');args=p.parse_args()
    with sync_playwright() as pw:
        for name in ([args.browser] if args.browser else ['chromium','firefox','webkit']):run(getattr(pw,name),args.executable)
