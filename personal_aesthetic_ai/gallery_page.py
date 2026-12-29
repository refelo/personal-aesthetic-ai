"""离线图册页面。"""

import base64
import hashlib
import re
from html import escape


def render(data, images, fields):
    rows = {r["number"]: r for r in data["items"]}
    script_hash = base64.b64encode(hashlib.sha256(JS.encode()).digest()).decode()

    def prose(text):
        def link(match):
            n = match[1]
            return f'<a href="#p{n}">#{n}</a>' if len(n) < 10 and int(n) in rows else match[0]

        return re.sub(r"#([1-9][0-9]*)", link, escape(text))

    def card(n):
        row = rows[n]
        key = hashlib.sha256((data["gallery_id"] + row["asset_id"]).encode()).hexdigest()
        detail = "".join(
            f"<p><b>{label}</b>{prose(row[k])}</p>" for k, label in fields.items() if row.get(k)
        )
        return f"""<figure id="p{n}" data-key="{key}">
<div class="row"><strong>#{n}</strong><button class="fav">☆ 收藏</button>
<button class="done">已拍</button></div>
<button class="open" aria-label="放大第 {n} 张"><img loading="lazy" src="{images[n]}" alt="参考图 {n}"></button>
<figcaption class="detail">{detail}</figcaption></figure>"""

    groups = []
    for i, group in enumerate(data["sections"], 1):
        cards = "".join(card(n) for n in group["items"])
        groups.append(f"""<section><h2><small>{i:02}</small>{escape(group["title"]) or "参考"}</h2>
<p>{prose(group["note"])}</p><div class="grid">{cards}</div></section>""")
    facts = "".join(f"<p><b>{escape(f['label'])}</b>{prose(f['value'])}</p>" for f in data["facts"])
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'sha256-{script_hash}'; base-uri 'none'; form-action 'none'">
<title>{escape(data["title"])}</title><style>{CSS}</style></head>
<body data-id="{escape(data["gallery_id"])}"><header><small>Personal Aesthetic AI　/　参考图册</small>
<h1>{escape(data["title"])}</h1><p>{prose(data["intro"])}</p>{facts}</header>
<div class="bar"><div class="row"><input type="search" aria-label="搜索" placeholder="搜 #编号、分组或说明">
<button id="stars" aria-pressed="false">只看收藏</button><button id="todo" aria-pressed="false">待拍</button>
<output aria-live="polite"></output></div></div>
<main><p id="empty" hidden>没有符合条件的参考图。<button id="reset">清除筛选</button></p>
{"".join(groups)}<p>{prose(data["notes"])}</p></main>
<footer>收藏和已拍保存在当前浏览器。<span id="status" role="status"></span></footer>
<dialog aria-label="查看大图"><div class="stage"><div class="canvas"><img alt="放大参考"></div></div>
<div id="caption"></div><nav class="row"><button id="prev">上一张</button><button id="next">下一张</button>
<button id="zoom">放大</button><button id="rotate">旋转</button><button id="close" autofocus>关闭</button></nav></dialog>
<script>{JS}</script></body></html>"""


CSS = """
*{box-sizing:border-box}body{margin:0;background:#f7f5ef;color:#242e2b;font:16px/1.6 system-ui,sans-serif;overflow-wrap:anywhere}
header,main,footer,.bar>div{max-width:1280px;margin:auto;padding:16px clamp(14px,4vw,48px)}
header{padding-top:24px}small,footer,output{font-size:14px;color:#506760}h1{font-size:clamp(30px,5vw,56px);margin:.12em 0}
h2{margin:0 0 8px}h2 small{margin-right:14px}p{margin:6px 0;white-space:pre-wrap}p:empty,[hidden]{display:none!important}
b{color:#49655e;margin-right:.8em;font-size:14px}a{color:#175e52}section{margin:10px 0 44px}
.row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.bar{position:sticky;top:0;z-index:1;background:#f7f5eff7;border-block:1px solid #dddcd3}
.bar>div{padding-block:10px}input,button{font:inherit;background:white;color:inherit;border:1px solid #cdd4ce;border-radius:9px;padding:8px 12px;min-height:44px}
input{min-width:0;flex:1}button{cursor:pointer}button:hover{border-color:#386a55}button[aria-pressed=true]{background:#255c4c;color:white}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:18px;margin-top:18px}
figure{margin:0;border-radius:12px;background:white;overflow:hidden;border:1px solid #e5e3da;scroll-margin-top:135px}
.open{display:block;width:100%;border:0;border-radius:0;padding:0;background:#eae8e1;cursor:zoom-in}
.open img{display:block;width:100%;height:clamp(260px,36vw,440px);object-fit:contain}
.grid .row{padding:9px 14px}figure .detail:not(:empty){padding:8px 14px}strong{margin-right:auto;font-size:20px}
dialog{width:98vw;height:96vh;height:96dvh;background:#171917;color:white;border:0;padding:10px}
dialog[open]{display:grid;grid-template-rows:1fr auto auto;grid-template-columns:minmax(0,1fr);gap:8px}dialog::backdrop{background:#000e}
.stage{min-height:0;overflow:auto}.canvas{position:relative;overflow:hidden;width:100%;height:100%}
.stage img{position:absolute;left:50%;top:50%;object-fit:contain}
#caption{max-height:21vh;overflow:auto}dialog b{color:#b5d6c9}nav{justify-content:center}nav button{background:#333935;padding:7px}
@media(max-width:560px){input{flex-basis:100%}output{margin-left:auto}.open img{height:min(100vw,52vh)}nav.row{gap:4px;font-size:14px}nav button{padding:4px;min-width:44px}header,main{padding-block:10px}}
@media print{.bar,.fav,.done,dialog{display:none!important}figure{break-inside:avoid}}
"""

JS = """
const $=s=>document.querySelector(s), cards=[...document.querySelectorAll('figure')];
const store='personal-aesthetic-ai:'+document.body.dataset.id, search=$('input'), viewer=$('dialog');
let saved={};
function warn(){$('#status').textContent='当前只能临时记录，关闭页面后可能丢失。'}
try{saved=JSON.parse(localStorage.getItem(store)||'{}')||{}}catch{warn()}
const active=b=>b.getAttribute('aria-pressed')==='true';
const labels={fav:['☆ 收藏','★ 已收藏'],done:['已拍','✓ 已拍']};
const states={};
for(const name of Object.keys(labels)){
  const set=states[name]=new Set(Array.isArray(saved[name])?saved[name]:[]);
  for(const card of cards){
    const b=card.querySelector('.'+name), key=card.dataset.key;
    function paint(){
      b.setAttribute('aria-pressed',set.has(key));
      b.textContent=labels[name][Number(set.has(key))];
    }
    paint();
    b.onclick=()=>{
      if(set.has(key))set.delete(key);else set.add(key);
      paint();
      try{localStorage.setItem(store,JSON.stringify({fav:[...states.fav],done:[...states.done]}))}catch{warn()}
      apply();
    };
  }
}
function apply(){
  const q=search.value.trim().toLowerCase();
  let count=0;
  for(const c of cards){
    const group=c.closest('section'), key=c.dataset.key;
    const text=[group.querySelector('h2'),group.querySelector('p'),c.querySelector('.detail')]
      .map(el=>el.textContent).join(' ').toLowerCase();
    const match=/^#?[0-9]+$/.test(q)?c.id.slice(1)===q.replace('#',''):text.includes(q);
    c.hidden=!match||(active($('#stars'))&&!states.fav.has(key))||(active($('#todo'))&&states.done.has(key));
    if(!c.hidden)count++;
  }
  for(const s of document.querySelectorAll('section'))s.hidden=!s.querySelector('figure:not([hidden])');
  $('output').textContent=count+' / '+cards.length;
  $('#empty').hidden=count!==0;
}
search.oninput=apply;
$('#reset').onclick=()=>{
  search.value='';
  for(const b of [$('#stars'),$('#todo')])b.setAttribute('aria-pressed',false);
  apply();
};
for(const b of [$('#stars'),$('#todo')])b.onclick=()=>{b.setAttribute('aria-pressed',!active(b));apply()};
const stage=$('.stage'), large=$('.stage img'), caption=$('#caption');
let current, angle, zoom;
function fit(){
  if(!viewer.open)return;
  const swap=angle%180!==0;
  const canvas=$('.canvas');
  canvas.style.width=canvas.style.height=zoom?'200%':'100%';
  $('#zoom').textContent=zoom?'还原':'放大';
  large.style.width=(swap?canvas.clientHeight:canvas.clientWidth)+'px';
  large.style.height=(swap?canvas.clientWidth:canvas.clientHeight)+'px';
  large.style.transform=`translate(-50%,-50%) rotate(${angle}deg)`;
  stage.scrollLeft=(canvas.clientWidth-stage.clientWidth)/2;
  stage.scrollTop=(canvas.clientHeight-stage.clientHeight)/2;
}
function show(card){
  current=card;angle=0;zoom=false;large.src=card.querySelector('img').src;
  caption.replaceChildren(card.querySelector('strong').cloneNode(true),card.querySelector('.detail').cloneNode(true));
  caption.scrollTop=0;
  if(!viewer.open)viewer.showModal();
  fit();
}
function step(d){
  for(let i=1;i<=cards.length;i++){
    const card=cards[(cards.indexOf(current)+i*d+cards.length)%cards.length];
    if(!card.hidden){show(card);break}
  }
}
for(const card of cards)card.querySelector('.open').onclick=()=>show(card);
document.onclick=e=>{
  const a=e.target.closest('a');
  if(a){e.preventDefault();show(document.getElementById(a.hash.slice(1)))}
};
$('#prev').onclick=()=>step(-1);$('#next').onclick=()=>step(1);
$('#close').onclick=()=>viewer.close();
$('#zoom').onclick=()=>{zoom=!zoom;fit()};
$('#rotate').onclick=()=>{angle=(angle+90)%360;fit()};
window.onresize=fit;
viewer.onkeydown=e=>{
  if(e.key==='ArrowLeft')step(-1);
  if(e.key==='ArrowRight')step(1);
};
apply();
"""
