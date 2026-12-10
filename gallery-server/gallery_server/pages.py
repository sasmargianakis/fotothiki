"""HTML for the clients' pages. Everything dynamic goes through esc()."""
from __future__ import annotations

from datetime import date
from html import escape
from urllib.parse import quote

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]


def esc(s) -> str:
    return escape(str(s), quote=True)


def fmt_day(d: date, weekday: bool = False) -> str:
    s = f"{d.day} {MONTHS[d.month - 1]} {d.year}"
    return f"{WEEKDAYS[d.weekday()]} {s}" if weekday else s


def fmt_range(a: date, b: date) -> str:
    """'Wednesday 3 December 2026', '28–30 November 2026', '30 November – 2 December 2026'."""
    if a >= b:
        return fmt_day(a, weekday=True)
    if a.year != b.year:
        return f"{fmt_day(a)} – {fmt_day(b)}"
    if a.month != b.month:
        return f"{a.day} {MONTHS[a.month - 1]} – {b.day} {MONTHS[b.month - 1]} {b.year}"
    return f"{a.day}–{b.day} {MONTHS[b.month - 1]} {b.year}"


def fmt_size(n: int) -> str:
    mb = n / 1_000_000
    if mb >= 1000:
        return f"{mb / 1000:.1f} GB"
    return f"{max(1, round(mb))} MB"


FAVICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E"
           "%3Crect width='32' height='32' rx='7' fill='%230f0f0f'/%3E%3Ccircle cx='16' cy='16' r='7' "
           "fill='none' stroke='%23eee' stroke-width='3'/%3E%3C/svg%3E")

DL_ICON = ('<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
           'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
           '<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/></svg>')

STYLE = """
*{box-sizing:border-box}
[hidden]{display:none!important}
html{background:#0f0f0f;-webkit-text-size-adjust:100%}
body{margin:0;background:#0f0f0f;color:#eee;font-family:-apple-system,"Helvetica Neue",Arial,sans-serif;line-height:1.45}
a{color:inherit;text-decoration:none}
.top{display:flex;justify-content:space-between;align-items:flex-start;padding:26px 40px 0}
.brand{font-weight:800;letter-spacing:.18em;font-size:15px}
.brand small{display:block;font-weight:500;letter-spacing:.02em;color:#8a8a8a;font-size:11px;margin-top:2px}
.wbtn{display:inline-flex;align-items:center;justify-content:center;gap:8px;height:40px;padding:0 18px;border-radius:20px;font-weight:600;font-size:14px;white-space:nowrap;border:0;font-family:inherit;cursor:pointer}
.wbtn.light{background:#f2f2f2;color:#111}
.wbtn.ghost{background:transparent;border:1px solid #444;color:#eee}
.intro{padding:44px 40px 0}
h1{margin:0;font-size:42px;font-weight:700;letter-spacing:-.01em;line-height:1.15;overflow-wrap:anywhere}
.when{color:#aaa;font-size:16px;margin-top:4px}
.until{color:#777;font-size:13px;margin-top:6px}
.until .s{display:none}
.grid{display:grid;grid-template-columns:repeat(5,1fr);gap:6px;margin:36px 40px 60px}
.tile{position:relative;aspect-ratio:3/2;background:#1a1a1a;border-radius:2px;overflow:hidden}
.tile .open{display:block;width:100%;height:100%}
.tile img{display:block;width:100%;height:100%;object-fit:cover}
.tile .dl{position:absolute;right:8px;bottom:8px;width:34px;height:34px;border-radius:50%;background:rgba(0,0,0,.6);color:#eee;display:none;align-items:center;justify-content:center}
@media (hover:hover){.tile .dl{display:flex;opacity:0;transition:opacity .15s}.tile:hover .dl,.tile .dl:focus{opacity:1}}
.none{padding:60px 40px;color:#888}
.fade{display:none}
.wd{display:inline}
.gone{max-width:520px;margin:0 auto;padding:22vh 28px 0;text-align:center}
.gone h1{font-size:26px;letter-spacing:0}
.gone p{color:#999;font-size:15px;margin:10px 0 0;line-height:1.5}
.gone .wbtn{margin-top:22px}
#lb{position:fixed;inset:0;background:#050505;z-index:10;touch-action:pan-y}
#lb .bar{position:absolute;left:0;right:0;top:0;height:72px;display:flex;align-items:center;justify-content:space-between;padding:0 28px 0 32px}
#lb .count{color:#aaa;font-size:15px}
#lb .acts{display:flex;align-items:center;gap:12px}
#lb .x{background:none;border:0;color:#ccc;font-size:34px;line-height:1;cursor:pointer;padding:0 6px;margin-left:8px}
#lb .stage{position:absolute;left:100px;right:100px;top:72px;bottom:24px;display:flex;align-items:center;justify-content:center}
#lb .stage img{max-width:100%;max-height:100%;object-fit:contain;display:block}
#lb .circ{position:absolute;top:50%;margin-top:-22px;width:44px;height:44px;border-radius:50%;border:0;background:rgba(255,255,255,.08);color:#ddd;font-size:26px;line-height:1;cursor:pointer}
#lb .circ.p{left:40px}#lb .circ.n{right:40px}
#lb .save{display:none}
@media (max-width:699px){
.top{padding:22px 20px 0}
.brand{font-size:13px}.brand small{display:none}
.intro{padding:26px 20px 0}
h1{font-size:30px}
.when{font-size:14px;margin-top:2px}
.wd{display:none}
.until{font-size:12px;margin-top:4px}.until .l{display:none}.until .s{display:inline}
.grid{grid-template-columns:repeat(3,1fr);gap:3px;margin:20px 0 130px}
.tile{aspect-ratio:1/1;border-radius:0}
.tile .dl{display:none!important}
.dlall{position:fixed;left:20px;right:20px;bottom:calc(34px + env(safe-area-inset-bottom,0px));height:48px;border-radius:24px;z-index:5;width:auto}
.fade{display:block;position:fixed;left:0;right:0;bottom:0;height:110px;background:linear-gradient(transparent,#0f0f0f 40%);pointer-events:none;z-index:4}
#lb .bar{height:64px;padding:0 20px}
#lb .acts .wbtn{display:none}
#lb .stage{left:0;right:0;top:64px;bottom:110px}
#lb .circ{display:none}
#lb .save{display:inline-flex;position:absolute;left:20px;right:20px;bottom:calc(34px + env(safe-area-inset-bottom,0px));height:48px;border-radius:24px}
}
"""

SCRIPT = """
(function(){
var tiles=[].slice.call(document.querySelectorAll('.tile'));
var lb=document.getElementById('lb');
if(!lb||!tiles.length)return;
var img=document.getElementById('lbimg'),cnt=document.getElementById('lbcount'),
dl=document.getElementById('lbdl'),save=document.getElementById('lbsave'),
prev=document.getElementById('lbprev'),next=document.getElementById('lbnext');
var idx=-1,saveLabel=save.textContent;
function pre(i){if(i>=0&&i<tiles.length){(new Image()).src=tiles[i].dataset.view;}}
function show(i){
 if(i<0||i>=tiles.length)return;
 idx=i;var t=tiles[i];
 img.src=t.dataset.view;
 cnt.textContent=(i+1)+' / '+tiles.length;
 dl.href=t.dataset.full;save.href=t.dataset.full;
 prev.style.visibility=i>0?'visible':'hidden';
 next.style.visibility=i<tiles.length-1?'visible':'hidden';
 lb.hidden=false;document.body.style.overflow='hidden';
 pre(i+1);pre(i-1);
}
function close(){lb.hidden=true;img.removeAttribute('src');document.body.style.overflow='';idx=-1;}
document.querySelector('.grid').addEventListener('click',function(e){
 var a=e.target.closest('a.open');if(!a)return;
 e.preventDefault();show(tiles.indexOf(a.parentNode));
});
prev.addEventListener('click',function(){show(idx-1);});
next.addEventListener('click',function(){show(idx+1);});
document.getElementById('lbclose').addEventListener('click',close);
document.addEventListener('keydown',function(e){
 if(lb.hidden)return;
 if(e.key==='ArrowLeft')show(idx-1);
 else if(e.key==='ArrowRight')show(idx+1);
 else if(e.key==='Escape')close();
});
var sx=0,sy=0;
lb.addEventListener('touchstart',function(e){sx=e.touches[0].clientX;sy=e.touches[0].clientY;},{passive:true});
lb.addEventListener('touchend',function(e){
 var t=e.changedTouches[0],dx=t.clientX-sx,dy=t.clientY-sy;
 if(Math.abs(dx)>50&&Math.abs(dx)>Math.abs(dy)*1.5){show(dx<0?idx+1:idx-1);}
},{passive:true});
function canShareFiles(){
 try{
  if(!navigator.canShare||!navigator.share)return false;
  return navigator.canShare({files:[new File([''],'x.jpg',{type:'image/jpeg'})]});
 }catch(err){return false;}
}
save.addEventListener('click',function(e){
 if(!canShareFiles())return;
 e.preventDefault();
 var t=tiles[idx],url=t.dataset.full,name=t.dataset.name;
 save.textContent='Preparing\\u2026';
 fetch(url).then(function(r){if(!r.ok)throw new Error('http');return r.blob();}).then(function(b){
  var f=new File([b],name,{type:'image/jpeg'});
  if(navigator.canShare({files:[f]}))return navigator.share({files:[f]});
  window.location.href=url;
 }).catch(function(err){
  if(err&&err.name==='AbortError')return;
  window.location.href=url;
 }).then(function(){save.textContent=saveLabel;});
});
})();
"""


def _head(title: str, site: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
        '<meta name="robots" content="noindex,nofollow">'
        '<meta name="referrer" content="no-referrer">'
        '<meta name="color-scheme" content="dark">'
        f'<title>{esc(title)}</title><link rel="icon" href="{FAVICON}">'
        f"<style>{STYLE}</style></head>"
    )


def _brand(site_name: str, tagline: str) -> str:
    small = f"<small>{esc(tagline)}</small>" if tagline else ""
    return f'<div class="brand">{esc(site_name.upper())}{small}</div>'


def gone_page(site_name: str, tagline: str, contact_email: str) -> str:
    if contact_email:
        text = ("Trip galleries are kept for a month. If you still need them, write to us "
                "and we will send a new link.")
        button = f'<a class="wbtn ghost" href="mailto:{esc(contact_email)}">Email us</a>'
    else:
        text = ("Trip galleries are kept for a month. If you still need them, "
                "please get in touch with us.")
        button = ""
    return (
        _head(f"{site_name}", site_name)
        + f'<body><div class="top">{_brand(site_name, tagline)}</div>'
        '<div class="gone"><h1>These photos are no longer here</h1>'
        f"<p>{esc(text)}</p>{button}</div></body></html>"
    )


def gallery_page(*, site_name: str, tagline: str, gallery: dict, photos: list[dict],
                 total_full_bytes: int, expires: date, date_from: date, date_to: date) -> str:
    slug = gallery["slug"]
    base = f"/g/{slug}"
    n = len(photos)
    when = fmt_range(date_from, date_to)
    if date_from >= date_to:
        # phones drop the weekday to save room
        when_html = (f'<span class="wd">{esc(WEEKDAYS[date_from.weekday()])} </span>'
                     f"{esc(fmt_day(date_from))}")
    else:
        when_html = esc(when)
    count = f"{n} photo" + ("" if n == 1 else "s")
    until = fmt_day(expires)
    btn = ""
    if n:
        btn = (f'<a class="wbtn light dlall" href="{base}/all.zip">{DL_ICON}'
               f"Download all · {esc(fmt_size(total_full_bytes))}</a>")
    tiles = []
    for p in photos:
        q = quote(p["name"], safe="")
        tiles.append(
            f'<div class="tile" data-name="{esc(p["name"])}" data-view="{base}/view/{q}" '
            f'data-full="{base}/full/{q}">'
            f'<a class="open" href="{base}/view/{q}">'
            f'<img src="{base}/thumb/{q}" width="640" height="427" loading="lazy" alt=""></a>'
            f'<a class="dl" href="{base}/full/{q}" aria-label="Download {esc(p["name"])}">{DL_ICON}</a>'
            "</div>")
    if n:
        body_main = f'<div class="grid">{"".join(tiles)}</div><div class="fade"></div>'
    else:
        body_main = '<div class="none">There are no photos here yet.</div>'
    lightbox = (
        '<div id="lb" hidden><div class="bar"><div class="count" id="lbcount"></div>'
        '<div class="acts">'
        f'<a class="wbtn ghost" id="lbdl" download href="#">{DL_ICON}Download</a>'
        '<button class="x" id="lbclose" type="button" aria-label="Close">&times;</button></div></div>'
        '<button class="circ p" id="lbprev" type="button" aria-label="Previous">&#8249;</button>'
        '<div class="stage"><img id="lbimg" alt=""></div>'
        '<button class="circ n" id="lbnext" type="button" aria-label="Next">&#8250;</button>'
        f'<a class="wbtn light save" id="lbsave" download href="#">Save to Photos</a></div>'
    ) if n else ""
    return (
        _head(f"{gallery['title']} · {site_name}", site_name)
        + f'<body><div class="top">{_brand(site_name, tagline)}{btn}</div>'
        f'<div class="intro"><h1>{esc(gallery["title"])}</h1>'
        f'<div class="when">{when_html} · {esc(count)}</div>'
        f'<div class="until"><span class="l">These photos are here until {esc(until)}. '
        f'Download the ones you want to keep.</span>'
        f'<span class="s">Here until {esc(until)}.</span></div></div>'
        f"{body_main}{lightbox}<script>{SCRIPT}</script></body></html>"
    )
