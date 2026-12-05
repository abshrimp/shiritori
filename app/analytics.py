"""Optional GA4, rendered once before compression and CSP hashing."""
import os
import re

HEAD = '''<script>
(()=>{
 const id="__GA_ID__", key="shiritori-analytics-consent";
 function readChoice(){try{return localStorage.getItem(key)==='denied'?'denied':'granted';}catch{return 'denied';}}
 let choice=readChoice(), loaded=false;
 window['ga-disable-'+id]=choice!=='granted';
 function track(name){if(loaded&&choice==='granted'&&['word_search','vote_success'].includes(name))window.gtag('event',name);}
 window.shiritoriAnalytics=track;
 function start(){
  if(loaded||choice!=='granted')return;
  loaded=true;window['ga-disable-'+id]=false;
  window.dataLayer=window.dataLayer||[];window.gtag=function(){window.dataLayer.push(arguments);};
  window.gtag('consent','default',{analytics_storage:'granted',ad_storage:'denied',ad_user_data:'denied',ad_personalization:'denied'});
  window.gtag('js',new Date());
  window.gtag('config',id,{send_page_view:false,allow_google_signals:false,allow_ad_personalization_signals:false,page_location:location.origin+location.pathname,page_referrer:''});
  window.gtag('event','page_view',{page_location:location.origin+location.pathname,page_referrer:''});
  const tag=document.createElement('script');tag.async=true;tag.src='https://www.googletagmanager.com/gtag/js?id='+encodeURIComponent(id);document.head.append(tag);
 }
 function render(){const status=document.getElementById('analytics-status');if(status)status.textContent=choice==='granted'?'有効':'無効';}
 function setChoice(value,persist=true){
  if(value!=='granted'&&value!=='denied')return;
  if(persist){try{localStorage.setItem(key,value);}catch{}}
  choice=value;window['ga-disable-'+id]=value!=='granted';
  if(value==='granted'){if(loaded)window.gtag('consent','update',{analytics_storage:'granted'});else start();}
  else if(loaded)window.gtag('consent','update',{analytics_storage:'denied'});
  render();
 }
 window.addEventListener('storage',e=>{if(e.key===key||e.key===null)setChoice(readChoice(),false);});
 document.addEventListener('DOMContentLoaded',()=>{for(const b of document.querySelectorAll('[data-analytics-choice]'))b.addEventListener('click',()=>setChoice(b.dataset.analyticsChoice));render();start();},{once:true});
})();
</script>'''
PRIVACY = '''<h3>アクセス解析（Google Analytics 4）</h3><p>拒否されるまでGA4でアクセス数、端末・ブラウザ情報、利用イベント等を測定します。Google LLCは通信に伴うIP、URL、解析用Cookie等を処理する場合があります。検索語句・投票した単語・投票制限用識別子・生のIPはイベント項目として送信しません。Googleシグナルと広告パーソナライズは無効です。保持期間はGA4の設定に従います。<a href="https://policies.google.com/privacy" target="_blank" rel="noopener noreferrer">Googleのプライバシーポリシー</a></p><p>アクセス解析：<strong id="analytics-status">確認中</strong> <button type="button" data-analytics-choice="granted" style="padding:4px 8px;border-radius:6px">有効にする</button> <button type="button" data-analytics-choice="denied" style="padding:4px 8px;border-radius:6px">無効にする</button></p><p>設定はいつでも変更でき、拒否後の計測は停止します。設定はブラウザに保存されます。既存の収集情報・Cookieは自動削除されません。Cookieはブラウザで削除できます。</p>'''

def configure_analytics(raw):
    measurement_id=os.getenv('GA_MEASUREMENT_ID','').strip()
    if measurement_id and not re.fullmatch(r'G-[A-Z0-9]{4,32}',measurement_id):
        raise ValueError('GA_MEASUREMENT_ID must be a GA4 measurement ID (G-...)')
    enabled=bool(measurement_id)
    for key,content in [('HEAD',HEAD.replace('__GA_ID__',measurement_id)),('PRIVACY',PRIVACY)]:
        raw=raw.replace(('<!-- GA4_'+key+' -->').encode(),content.encode() if enabled else b'')
    return raw,enabled
