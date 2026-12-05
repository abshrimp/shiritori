"""Public, authentication-free metadata. Render once from trusted deployment configuration."""
import datetime
import hashlib
import html
import json
import os
import re
from urllib.parse import urlsplit, urlencode
from xml.sax.saxutils import escape
from pathlib import Path
from app.analytics import configure_analytics

LEGAL = {"/privacy": ("privacy", "プライバシーポリシー"), "/terms": ("terms", "利用規約"), "/credits": ("credits", "辞書・出典")}

LEGAL_DESCRIPTIONS = {
    'privacy': '全人類しりとりのプライバシーポリシー。取得する情報、Cookie、投票情報の保存期間、外部サービスへの送信、アクセス解析について説明します。',
    'terms': '全人類しりとりの利用規約。ゲームのルール、投票制限、禁止事項、サービスの利用条件について定めています。',
    'credits': '全人類しりとりで使用するニコニコ大百科IME辞書、JMdict、Zen Maru Gothicの出典・ライセンスに関する情報です。',
}

NAME = '全人類しりとり'
TITLE = NAME + '｜みんなでつなぐオンラインしりとり'
DESCRIPTION = '全人類で、ひとつのしりとりをつなごう。30秒ごとにみんなの投票で次の言葉が決まる、24時間開催のオンラインしりとりゲーム。登録不要・無料で、いつでも誰でも参加できます。'
ASSETS = {
    '/favicon.ico': ('favicon.ico', 'image/x-icon'),
    '/icon.webp': ('icon.webp', 'image/webp'),
    '/icon-48.png': ('icon-48.png', 'image/png'),
    '/icon-96.png': ('icon-96.png', 'image/png'),
    '/icon-192.png': ('icon-192.png', 'image/png'),
    '/icon-512.png': ('icon-512.png', 'image/png'),
    '/apple-touch-icon.png': ('apple-touch-icon.png', 'image/png'),
    '/ogp.png': ('ogp.png', 'image/png'),
    '/ogp.webp': ('ogp.webp', 'image/webp'),
}

def validate_origin(value):
    if not value: return ''
    # No paths, credentials, fragments, control characters, or request-derived hostnames.
    value = value.rstrip('/')
    if not re.fullmatch(r'https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?',value):
        raise ValueError('PUBLIC_ORIGIN must be an absolute HTTP(S) origin without a path')
    u = urlsplit(value)
    if not u.hostname or any(not x or not re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?',x) for x in u.hostname.split('.')):
        raise ValueError('Invalid PUBLIC_ORIGIN hostname (use ASCII/punycode)')
    if u.port is not None and not 1 <= u.port <= 65535: raise ValueError('Invalid PUBLIC_ORIGIN port')
    return value

class SEO:
    def __init__(self, sec):
        self.origin = validate_origin(getattr(sec,'origin',''))
        flag=os.getenv('SEO_INDEXABLE','auto').strip().lower()
        if flag not in ('auto','0','1'): raise ValueError('SEO_INDEXABLE must be auto, 0 or 1')
        self.indexable = bool(self.origin.startswith('https://') and not getattr(sec,'dev',True) and flag!='0')
        if flag=='1' and not self.indexable: raise ValueError('SEO_INDEXABLE=1 requires production HTTPS PUBLIC_ORIGIN')
        date=os.getenv('LEGAL_EFFECTIVE_DATE','').strip()
        if date:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',date):raise ValueError('LEGAL_EFFECTIVE_DATE must be YYYY-MM-DD')
            d=datetime.date.fromisoformat(date);self.legal_date=f'{d.year}年{d.month}月{d.day}日'
        else:self.legal_date='本版の公開日から'
        self.verification=os.getenv('GOOGLE_SITE_VERIFICATION','').strip()
        if self.verification and not re.fullmatch(r'[A-Za-z0-9_-]{1,256}',self.verification):raise ValueError('Invalid GOOGLE_SITE_VERIFICATION token')
    def head(self):
        def meta(key,value,prop=False):return '<meta '+('property' if prop else 'name')+'="'+key+'" content="'+html.escape(value,quote=True)+'">'
        parts=[meta('description',DESCRIPTION),meta('robots','index,follow,max-image-preview:large' if self.indexable else 'noindex,follow'),
               '<link rel="icon" href="/icon-48.png" type="image/png" sizes="48x48">',
               '<link rel="icon" href="/icon-96.png" type="image/png" sizes="96x96">',
               '<link rel="apple-touch-icon" href="/apple-touch-icon.png" sizes="180x180">',
               '<link rel="manifest" href="/manifest.json">',
               meta('og:type','website',True),meta('og:locale','ja_JP',True),meta('og:site_name',NAME,True),meta('og:title',NAME,True),meta('og:description',DESCRIPTION,True),
               meta('twitter:card','summary_large_image'),meta('twitter:title',NAME),meta('twitter:description',DESCRIPTION),meta('twitter:site','@s__hrimp')]
        if self.verification:parts.append(meta('google-site-verification',self.verification))
        if self.origin:
            url=self.origin+'/'; image=self.origin+'/ogp.png'; alt='全人類しりとり。みんなで、ひとつのしりとり。青い画面で水色、ロボット、豚骨、次の文字「つ」がつながる。'
            parts += ['<link rel="canonical" href="'+html.escape(url,quote=True)+'">',meta('og:url',url,True),meta('og:image',image,True),meta('og:image:type','image/png',True),meta('og:image:width','1200',True),meta('og:image:height','630',True),meta('og:image:alt',alt,True),meta('twitter:image',image),meta('twitter:image:alt',alt)]
            graph={'@context':'https://schema.org','@graph':[{'@type':'WebSite','@id':url+'#website','url':url,'name':NAME,'inLanguage':'ja'}, {'@type':'WebApplication','@id':url+'#game','url':url,'name':NAME,'description':DESCRIPTION,'inLanguage':'ja','applicationCategory':'GameApplication','operatingSystem':'Web browser','image':image,'isPartOf':{'@id':url+'#website'}}]}
            parts.append('<script type="application/ld+json">'+json.dumps(graph,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')+'</script>')
        return '\n'.join(parts)
    def legal_content(self,directory,slug):
        return (directory/'legal'/f'{slug}.html').read_text().replace('<!-- LEGAL_DATE -->',self.legal_date)
    def render(self, raw):
        for slug in ('privacy','terms'):
            raw=raw.replace(f'<!-- LEGAL_{slug.upper()} -->'.encode(),self.legal_content(Path(__file__).resolve().parents[1]/'static',slug).encode())
        return raw.replace(b'<!-- SEO_HEAD -->',self.head().encode()).replace(b'<!-- SEO_TITLE -->',html.escape(TITLE).encode())
    def resources(self, directory):
        result={}
        def add(path,body,content_type,age):
            result[path]=(body,content_type,'"'+hashlib.sha256(body).hexdigest()+'"',age)
        for path,(file,content_type) in ASSETS.items():add(path,(directory/file).read_bytes(),content_type,86400)
        manifest={'id':'/','name':NAME,'short_name':NAME,'lang':'ja','start_url':'/','scope':'/','display':'standalone','background_color':'#4058d6','theme_color':'#4058d6','description':DESCRIPTION,'icons':[{'src':f'/icon-{n}.png','sizes':f'{n}x{n}','type':'image/png','purpose':'any'} for n in (192,512)]}
        add('/manifest.json',json.dumps(manifest,ensure_ascii=False,separators=(',',':')).encode(),'application/manifest+json',3600)
        # Crawl public HTML and images even on staging so the noindex meta can be seen.
        robots='User-agent: *\nDisallow: /api/\n'
        if self.indexable:robots+='Sitemap: '+self.origin+'/sitemap.xml\n'
        add('/robots.txt',robots.encode(),'text/plain',300)
        for path,(slug,title) in LEGAL.items():
            content=self.legal_content(directory,slug).replace('<h3>','<h2>').replace('</h3>','</h2>')
            full_title=html.escape(title+'｜'+NAME)
            canonical=f'<link rel="canonical" href="{html.escape(self.origin+path,quote=True)}">' if self.origin else ''
            robots='index,follow' if self.indexable else 'noindex,follow'
            body=f'''<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{full_title}</title><meta name="description" content="{html.escape(LEGAL_DESCRIPTIONS[slug],quote=True)}"><meta name="robots" content="{robots}">{canonical}<link rel="icon" href="/icon-48.png" sizes="48x48"><style>
:root{{color-scheme:light dark;font-family:system-ui,sans-serif;line-height:1.85}}body{{margin:0;background:#f3f5ff;color:#1b2340;cursor:default}}header{{background:#4058d6;color:white;padding:16px 24px}}header a{{color:white;text-decoration:none;font-weight:700}}main{{max-width:760px;margin:24px auto;padding:24px;box-sizing:border-box;background:white;border-radius:16px}}h1{{font-size:1.8rem;line-height:1.4}}h2,h3{{font-size:1.08rem;margin-top:2rem}}a{{color:#4058d6;overflow-wrap:anywhere}}li{{margin:.4rem 0}}footer{{text-align:center;padding:16px}}button{{font:inherit}}main{{cursor:text}}button,button *,a[href],a[href] *{{cursor:pointer}}code{{overflow-wrap:anywhere}}.legal-date{{color:#626b80;font-size:.9rem}}@media(prefers-color-scheme:dark){{body{{background:#15192b;color:#e8eaf4}}main{{background:#22283b}}a{{color:#abbaff}}.legal-date{{color:#aab3cb}}}}@media(max-width:800px){{main{{margin:12px;padding:20px}}}}
</style><!-- GA4_HEAD --></head><body><header><a href="/">全人類しりとり</a></header><main><h1>{html.escape(title)}</h1>{content}</main><footer><a href="/">ゲームへ戻る</a>　<a href="/privacy">プライバシーポリシー</a>　<a href="/terms">利用規約</a></footer></body></html>'''
            # Only privacy needs the analytics settings script; the other policy pages don't collect analytics.
            if slug!='privacy':body=body.replace('<!-- GA4_HEAD -->','')
            raw,_=configure_analytics(body.encode())
            raw=raw.replace(b'<h3>',b'<h2>').replace(b'</h3>',b'</h2>')
            add(path,raw,'text/html',300)
        # No fake lastmod timestamps, query pages, API or dictionary entries.
        urls=''.join('<url><loc>'+escape(self.origin+p)+'</loc></url>' for p in ('/',*LEGAL)) if self.indexable else ''
        xml='<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'+urls+'</urlset>\n'
        add('/sitemap.xml',xml.encode(),'application/xml',300)
        return result
