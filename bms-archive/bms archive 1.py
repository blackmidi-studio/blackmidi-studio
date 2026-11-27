#!/usr/bin/env python3
"""Black MIDI Studio - touch-first piano roll + channel rack. Python stdlib only.

  python blackmidi_studio.py                    serve the editor
  python blackmidi_studio.py project.json x.mid convert a saved project to .mid

iPhone: run on a PC/Mac on the same Wi-Fi, open the printed URL in Safari
(Share > Add to Home Screen = full screen). Or run in Pyto/Pythonista and
open http://localhost:8765.
"""
import json, os, socket, struct, sys, threading, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", 8765))
SAVE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blackmidi_project.json")


def vlq(n):
    b = [n & 0x7F]
    n >>= 7
    while n:
        b.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(b))


def chunk(tag, data):
    return tag + struct.pack(">I", len(data)) + data


def build_midi(p):
    """p = {bpm, ppq, channels:[{name,prog,vol}], notes:[[start,dur,pitch,vel,ch],...]}"""
    ppq, bpm = int(p.get("ppq", 480)), float(p.get("bpm", 120))
    chans = p.get("channels", [])
    by = {}
    for s, d, k, v, c in p["notes"]:
        by.setdefault(int(c) & 15, []).append((int(s), max(1, int(d)), int(k) & 127, max(1, min(127, int(v)))))
    meta = (b"\x00\xFF\x51\x03" + int(60000000 / bpm).to_bytes(3, "big")
            + b"\x00\xFF\x58\x04\x04\x02\x18\x08\x00\xFF\x2F\x00")
    tracks = [chunk(b"MTrk", meta)]
    for c in sorted(by):  # one track per channel -> colored lanes in visualizers
        ch = chans[c] if c < len(chans) else {}
        ev = []
        for s, d, k, v in by[c]:
            ev.append((s + d, 0, bytes((0x80 | c, k, 0))))  # offs sort before ons
            ev.append((s, 1, bytes((0x90 | c, k, v))))
        ev.sort(key=lambda e: (e[0], e[1]))
        name = f"{c + 1} {ch.get('name', '')}".strip().encode()[:60]
        out = bytearray(b"\x00\xFF\x03" + vlq(len(name)) + name)
        out += b"\x00" + bytes((0xC0 | c, int(ch.get("prog", 0)) & 127))
        out += b"\x00" + bytes((0xB0 | c, 7, int(ch.get("vol", 100)) & 127))
        t = 0
        for tick, _, data in ev:
            out += vlq(tick - t) + data
            t = tick
        out += b"\x00\xFF\x2F\x00"
        tracks.append(chunk(b"MTrk", bytes(out)))
    return chunk(b"MThd", struct.pack(">HHH", 1, len(tracks), ppq)) + b"".join(tracks)


class H(BaseHTTPRequestHandler):
    def _send(self, code, body=b"", ctype="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/load":
            if os.path.exists(SAVE):
                with open(SAVE, "rb") as f:
                    return self._send(200, f.read(), "application/json")
            return self._send(404, b"no project")
        self._send(200, PAGE.encode(), "text/html; charset=utf-8")

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        try:
            if self.path == "/export":
                self._send(200, build_midi(json.loads(raw)), "application/octet-stream")
            elif self.path == "/save":
                with open(SAVE, "wb") as f:
                    f.write(raw)
                self._send(200, b"ok")
            else:
                self._send(404)
        except Exception as e:
            self._send(400, str(e).encode())

    def log_message(self, *a):
        pass


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


PAGE = r"""<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name=apple-mobile-web-app-capable content=yes><meta name=apple-mobile-web-app-status-bar-style content=black-translucent>
<title>Black MIDI Studio</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;height:100%;background:#14161b;color:#d8dbe2;font:13px -apple-system,system-ui,sans-serif;overscroll-behavior:none;-webkit-user-select:none;user-select:none;touch-action:none}
body{display:flex;flex-direction:column;height:100dvh;padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)}
.row{display:flex;gap:4px;padding:3px 4px;align-items:center;background:#1e2128;flex:none}
button,select{font:inherit;color:inherit;background:#2c313b;border:0;border-radius:8px;height:40px;min-width:36px;padding:0 3px;touch-action:manipulation}
.row button{flex:1}
.row .t{flex:none;width:42px;font-size:17px}
button.on{background:#ff9800;color:#111}
input{-webkit-user-select:text;user-select:text;font:inherit}
input[type=number]{width:60px;height:40px;background:#2c313b;color:inherit;border:0;border-radius:8px;text-align:center}
#chips{display:flex;gap:4px;overflow-x:auto;padding:3px 4px;flex:none;background:#1a1d23;touch-action:pan-x}
.chip{flex:none;width:38px;height:38px;border-radius:8px;background:var(--c);color:#111;font-weight:700;opacity:.55}
.chip.on{opacity:1;outline:2px solid #fff;outline-offset:-2px}
.chip.m{filter:grayscale(1);opacity:.25}
#wrap{flex:1;min-height:0;position:relative}
#roll{position:absolute;inset:0;width:100%;height:100%;display:block}
#vlane{height:64px;width:100%;flex:none;display:block;border-top:1px solid #333}
.sheet{position:fixed;left:0;right:0;bottom:0;max-height:78dvh;overflow:auto;background:#1e2128;border-radius:16px 16px 0 0;padding:8px 8px calc(10px + env(safe-area-inset-bottom));box-shadow:0 -8px 30px #000a;touch-action:pan-y;z-index:5}
.hide{display:none}
.hd{display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;font-size:15px}
.rr{display:flex;align-items:center;gap:6px;height:42px;border-bottom:1px solid #2a2e37}
.rr.on{background:#2b303b}
.led{width:24px;height:24px;border-radius:50%;flex:none}
.nm{width:74px;font-weight:600;white-space:nowrap}
.rr input[type=number]{width:52px;height:32px;border-radius:6px}
.rr input[type=range]{flex:1;min-width:0}
.rr button{height:32px;width:32px;flex:none}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.grid button{height:46px}
#toast{position:fixed;top:calc(60px + env(safe-area-inset-top));left:50%;transform:translateX(-50%);background:#000d;padding:6px 12px;border-radius:12px;z-index:9;pointer-events:none}
</style></head><body>
<div class=row>
<button id=bPlay>&#9654;</button><button id=bStop>&#9632;</button>
<input id=bpm type=number inputmode=numeric value=120>
<button id=bUndo>&#8630;</button><button id=bRedo>&#8631;</button><button id=bRack>Rack</button><button id=bMenu>&#8943;</button>
</div>
<div id=chips></div>
<div id=wrap><canvas id=roll></canvas></div>
<canvas id=vlane></canvas>
<div class=row>
<button class="t on" data-t=draw title=Draw>&#9998;</button><button class=t data-t=sel title=Select>&#11034;</button><button class=t data-t=pan title=Pan>&#9995;</button><button class=t data-t=del title=Erase>&#9003;</button>
<select id=snap><option value=480>1/4<option value=240>1/8<option value=120 selected>1/16<option value=60>1/32<option value=30>1/64<option value=15>1/128<option value=1>Off</select>
<input id=vsl type=range min=1 max=127 value=100 style="flex:1;min-width:0"><b id=vv style="width:26px;text-align:right">100</b>
</div>
<div class=row style="font-size:12px">
<button data-e=copy>Copy</button><button data-e=cut>Cut</button><button data-e=paste>Paste</button><button data-e=dup>Dup</button><button data-e=del>Del</button><button data-e=u>&#9650;</button><button data-e=d>&#9660;</button><button data-e=c>&rarr;Ch</button>
</div>
<div id=rk class="sheet hide"><div class=hd><b>Channel Rack</b><button id=rkx>&#10005;</button></div><div id=rl></div></div>
<div id=menu class="sheet hide"><div class=grid>
<button data-m=exp>Export .mid</button><button data-m=save>Save project</button><button data-m=load>Load project</button>
<button data-m=img>Image to notes</button><button data-m=all>Select all</button><button data-m=clr>Clear all</button>
<button data-m=o1>Octave up</button><button data-m=o2>Octave down</button><button data-m=fh>Flip time</button>
<button data-m=fv>Flip pitch</button><button data-m=gh>Ghost other channels</button><button data-m=x>Close</button></div>
<input type=file id=img accept="image/*" hidden></div>
<div id=toast hidden></div>
<script>
const PPQ=480,KEYW=34,RULER=22,BK=[0,1,0,1,0,0,1,0,1,0,1,0];
const COLORS=['#ff5252','#ff9800','#ffd740','#9ccc65','#26a69a','#29b6f6','#5c6bc0','#ab47bc','#ec407a','#8d6e63','#ffee58','#66bb6a','#26c6da','#42a5f5','#7e57c2','#bdbdbd'];
const PAL=COLORS.map(h=>[1,3,5].map(i=>parseInt(h.substr(i,2),16)));
const $=s=>document.querySelector(s),clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
const mkch=()=>Array.from({length:16},(_,i)=>({name:i==9?'Drums':'Channel',prog:0,vol:100,mute:0,solo:0}));
let S={bpm:120,notes:[],ch:mkch()};
try{const j=JSON.parse(localStorage.bm);if(j.notes&&j.ch)S=j}catch(e){}
let ox=0,rh=16,px=.15,oy=(127-84)*16,cur=0,T='draw',vel=100,ach=0,ghost=0,sel=new Set(),clip=[],hist=[],redo=[],act=null,g2=null;
let W=1,H=1,VH=64,dpr=1,dq=0,ac,playing=0,t0=0,startTick=0,pos=0,idx=0,sorted=[],endT=0,svT;
const cv=$('#roll'),g=cv.getContext('2d'),vc=$('#vlane'),vg=vc.getContext('2d');
const snapT=()=>+$('#snap').value,sn=t=>{const s=snapT();return Math.max(0,Math.floor(t/s)*s)};
const tx=x=>(x-KEYW+ox)/px,ty=y=>127-Math.floor((y-RULER+oy)/rh);
const eff=i=>{const c=S.ch[i];return !c.mute&&(!S.ch.some(x=>x.solo)||c.solo)};
const usable=n=>!ghost||n[4]==ach,clampY=y=>clamp(y,0,Math.max(0,128*rh-(H-RULER))),selA=()=>[...sel];
const mn=(l,i)=>l.reduce((a,n)=>Math.min(a,n[i]),1e12);
function toast(m){const t=$('#toast');t.textContent=m;t.hidden=false;clearTimeout(toast.t);toast.t=setTimeout(()=>t.hidden=true,1500)}
function autosave(){clearTimeout(svT);svT=setTimeout(()=>{try{localStorage.bm=JSON.stringify(S)}catch(e){}},1500)}
function size(){const r=$('#wrap').getBoundingClientRect();W=r.width;H=r.height;dpr=window.devicePixelRatio||1;cv.width=W*dpr;cv.height=H*dpr;vc.width=W*dpr;vc.height=VH*dpr;oy=clampY(oy);draw()}
function draw(){if(!dq){dq=1;requestAnimationFrame(()=>{dq=0;render()})}autosave()}
function render(){
 g.setTransform(dpr,0,0,dpr,0,0);g.fillStyle='#14161b';g.fillRect(0,0,W,H);
 const r0=Math.max(0,Math.floor(oy/rh)),r1=Math.min(127,Math.ceil((oy+H-RULER)/rh));
 for(let r=r0;r<=r1;r++){const y=RULER+r*rh-oy,p=127-r;g.fillStyle=BK[p%12]?'#181b21':'#20242b';g.fillRect(KEYW,y,W-KEYW,rh);g.fillStyle=p%12==0?'#3d4350':'#292d36';g.fillRect(KEYW,y+rh-1,W-KEYW,1)}
 let s=snapT();while(s*px<7)s*=2;
 const t1=(ox+W-KEYW)/px;
 for(let t=Math.floor(ox/px/s)*s;t<=t1;t+=s){const x=KEYW+t*px-ox;g.fillStyle=t%(4*PPQ)==0?'#5d6574':t%PPQ==0?'#3d4350':'#292d36';g.fillRect(x,RULER,1,H-RULER)}
 const nh=Math.max(rh-1,1.5);
 for(const n of S.notes){
  const x=KEYW+n[0]*px-ox,w=Math.max(n[1]*px,1.5);if(x>W||x+w<KEYW)continue;
  const y=RULER+(127-n[2])*rh-oy;if(y>H||y+rh<RULER)continue;
  g.globalAlpha=ghost&&n[4]!=ach?.15:.4+.6*n[3]/127;g.fillStyle=COLORS[n[4]];g.fillRect(x,y,w,nh);
  if(sel.size&&sel.has(n)){g.globalAlpha=1;g.strokeStyle='#fff';g.lineWidth=1.5;g.strokeRect(x,y,w,nh)}
 }
 g.globalAlpha=1;
 g.fillStyle='#1e2128';g.fillRect(0,0,W,RULER);
 g.fillStyle='#9aa0ad';g.font='10px -apple-system,sans-serif';g.textBaseline='middle';
 let bs=4*PPQ;while(bs*px<34)bs*=2;
 for(let t=Math.floor(ox/px/bs)*bs;t<=t1;t+=bs){const x=KEYW+t*px-ox;g.fillRect(x,RULER-6,1,6);g.fillText(t/(4*PPQ)+1,x+3,RULER/2)}
 for(let r=r0;r<=r1;r++){const p=127-r,y=RULER+r*rh-oy;g.fillStyle='#e9e9ee';g.fillRect(0,y,KEYW-1,rh-1);
  if(BK[p%12]){g.fillStyle='#22252b';g.fillRect(0,y,KEYW*.62,rh-1)}
  else if(p%12==0&&rh>=9){g.fillStyle='#444';g.fillText('C'+Math.floor(p/12),KEYW-20,y+rh/2)}}
 g.fillStyle='#1e2128';g.fillRect(0,0,KEYW,RULER);
 const cx=KEYW+cur*px-ox;if(cx>=KEYW){g.fillStyle='#4fc3f7';g.fillRect(cx,0,2,H)}
 if(playing){const x=KEYW+pos*px-ox;if(x>=KEYW){g.fillStyle='#fff';g.fillRect(x,0,2,H)}}
 if(act&&act.k=='box'){g.strokeStyle='#fff';g.lineWidth=1;g.setLineDash([4,3]);g.strokeRect(act.x,act.y,act.x2-act.x,act.y2-act.y);g.setLineDash([])}
 vg.setTransform(dpr,0,0,dpr,0,0);vg.fillStyle='#181b20';vg.fillRect(0,0,W,VH);vg.fillStyle='#9aa0ad';vg.font='10px -apple-system,sans-serif';vg.fillText('VEL',4,12);
 for(const n of S.notes){const x=KEYW+n[0]*px-ox;if(x<KEYW||x>W||!usable(n))continue;const h=n[3]/127*(VH-8);
  vg.globalAlpha=sel.size&&!sel.has(n)?.35:.9;vg.fillStyle=COLORS[n[4]];vg.fillRect(x,VH-h,1.5,h);vg.fillRect(x-2,VH-h-2,5.5,4)}
 vg.globalAlpha=1;
}
/* history */
function push(){hist.push(S.notes.map(n=>n.slice()));if(hist.length>(S.notes.length>2e5?4:30))hist.shift();redo=[]}
function undo(){if(!hist.length)return;redo.push(S.notes);S.notes=hist.pop();sel.clear();draw()}
function redoF(){if(!redo.length)return;hist.push(S.notes);S.notes=redo.pop();sel.clear();draw()}
/* edit actions */
function copy(){if(!sel.size)return toast('Select notes first');clip=selA().map(n=>n.slice());toast(clip.length+' copied')}
function delSel(){if(!sel.size)return;push();S.notes=S.notes.filter(n=>!sel.has(n));sel.clear();draw()}
function cut(){copy();delSel()}
function paste(){if(!clip.length)return toast('Clipboard empty');push();const m=mn(clip,0);sel.clear();for(const n of clip){const c=n.slice();c[0]=n[0]-m+cur;S.notes.push(c);sel.add(c)}draw()}
function dup(){if(!sel.size)return;push();const l=selA(),s=snapT(),a=mn(l,0),b=l.reduce((q,n)=>Math.max(q,n[0]+n[1]),0),L=Math.ceil((b-a)/s)*s;sel.clear();for(const n of l){const c=n.slice();c[0]+=L;S.notes.push(c);sel.add(c)}draw()}
function tr(d){if(!sel.size)return;push();sel.forEach(n=>n[2]=clamp(n[2]+d,0,127));draw()}
function toCh(){if(!sel.size)return;push();sel.forEach(n=>n[4]=ach);draw();toast('Moved to channel '+(ach+1))}
function fh(){if(!sel.size)return;push();const l=selA(),a=mn(l,0),b=l.reduce((q,n)=>Math.max(q,n[0]+n[1]),0);l.forEach(n=>n[0]=a+b-n[0]-n[1]);draw()}
function fv(){if(!sel.size)return;push();const l=selA(),a=mn(l,2),b=l.reduce((q,n)=>Math.max(q,n[2]),0);l.forEach(n=>n[2]=a+b-n[2]);draw()}
/* piano roll gestures */
function hit(x,y){const t=tx(x),p=ty(y);for(let i=S.notes.length-1;i>=0;i--){const n=S.notes[i];if(n[2]==p&&t>=n[0]-3/px&&t<=n[0]+Math.max(n[1],8/px)&&usable(n))return n}return null}
function erase(p,q){const d=Math.hypot(p.x-q.x,p.y-q.y),k=Math.max(1,Math.ceil(d/6));for(let i=0;i<=k;i++){const n=hit(q.x+(p.x-q.x)*i/k,q.y+(p.y-q.y)*i/k);if(n){S.notes.splice(S.notes.indexOf(n),1);sel.delete(n);act.changed=1}}draw()}
function pDown(p){
 if(p.y<RULER){act={k:'cur'};cur=sn(tx(p.x));draw();return}
 if(p.x<KEYW){act={k:'key',q:ty(p.y)};beep(act.q,vel,ach);return}
 if(T=='pan'){act={k:'pan',x:p.x,y:p.y,ox,oy};return}
 if(T=='del'){push();act={k:'del',h:1};erase(p,p);return}
 const n=hit(p.x,p.y);
 if(n){
  if(!sel.has(n)){sel.clear();sel.add(n)}
  push();const edge=(n[0]+n[1]-tx(p.x))*px<14&&n[1]*px>24;
  act={k:edge?'rsz':'mv',h:1,sx:p.x,sy:p.y,l:selA(),o:selA().map(m=>m.slice()),dp:0};
 }else if(T=='sel'){sel.clear();act={k:'box',x:p.x,y:p.y,x2:p.x,y2:p.y}}
 else{const pp=ty(p.y);if(pp<0||pp>127)return;push();const s=snapT(),m=[sn(tx(p.x)),s,pp,vel,ach];S.notes.push(m);sel.clear();sel.add(m);beep(pp,vel,ach);
  act={k:'rsz',h:1,changed:1,sx:p.x,sy:p.y,l:[m],o:[m.slice()],dp:0}}
 draw();
}
function pMove(p){const a=act;if(!a)return;
 if(a.k=='cur'){cur=sn(tx(p.x));draw()}
 else if(a.k=='key'){const q=ty(p.y);if(q!=a.q&&q>=0&&q<128){a.q=q;beep(q,vel,ach)}}
 else if(a.k=='pan'){ox=Math.max(0,a.ox-(p.x-a.x));oy=clampY(a.oy-(p.y-a.y));draw()}
 else if(a.k=='box'){a.x2=p.x;a.y2=p.y;draw()}
 else if(a.k=='del'){erase(p,a.last||p);a.last=p}
 else{const s=snapT(),dt=Math.round((p.x-a.sx)/px/s)*s;
  if(a.k=='mv'){const dp=-Math.round((p.y-a.sy)/rh);a.l.forEach((n,i)=>{n[0]=Math.max(0,a.o[i][0]+dt);n[2]=clamp(a.o[i][2]+dp,0,127)});if(dp!=a.dp)beep(a.l[0][2],a.l[0][3],a.l[0][4]);a.dp=dp;a.changed=a.changed||dt||dp}
  else{a.l.forEach((n,i)=>{n[1]=Math.max(s,a.o[i][1]+dt)});a.changed=a.changed||dt}
  draw()}}
function pUp(){const a=act;act=null;if(!a)return;
 if(a.k=='box'){const t1=tx(Math.min(a.x,a.x2)),t2=tx(Math.max(a.x,a.x2)),pHi=ty(Math.min(a.y,a.y2)),pLo=ty(Math.max(a.y,a.y2));
  sel=new Set(S.notes.filter(n=>usable(n)&&n[0]+n[1]>=t1&&n[0]<=t2&&n[2]<=pHi&&n[2]>=pLo))}
 else if(a.h&&!a.changed)hist.pop();
 draw()}
function cancelAct(){if(act&&act.h){if(hist.length)undo();redo=[]}act=null;draw()}
function g2start(){const[a,b]=[...P.values()];g2={dx:Math.abs(a.x-b.x),dy:Math.abs(a.y-b.y),mx:(a.x+b.x)/2,my:(a.y+b.y)/2}}
function g2move(){if(!g2)return;const[a,b]=[...P.values()],dx=Math.abs(a.x-b.x),dy=Math.abs(a.y-b.y),mx=(a.x+b.x)/2,my=(a.y+b.y)/2;
 const tP=(g2.mx-KEYW+ox)/px,rP=(g2.my-RULER+oy)/rh;
 if(g2.dx>30&&dx>30)px=clamp(px*dx/g2.dx,.004,4);
 if(g2.dy>30&&dy>30)rh=clamp(rh*dy/g2.dy,3,48);
 ox=Math.max(0,tP*px-(mx-KEYW));oy=clampY(rP*rh-(my-RULER));g2={dx,dy,mx,my};draw()}
const P=new Map(),pt=e=>{const r=cv.getBoundingClientRect();return{x:e.clientX-r.left,y:e.clientY-r.top}};
cv.onpointerdown=e=>{cv.setPointerCapture(e.pointerId);P.set(e.pointerId,pt(e));if(P.size==2){cancelAct();g2start()}else if(P.size==1)pDown(P.get(e.pointerId))};
cv.onpointermove=e=>{if(!P.has(e.pointerId))return;const p=pt(e);P.set(e.pointerId,p);if(P.size==2)g2move();else if(P.size==1&&act)pMove(p)};
cv.onpointerup=cv.onpointercancel=e=>{P.delete(e.pointerId);if(!P.size){pUp();g2=null}};
cv.oncontextmenu=e=>e.preventDefault();
cv.addEventListener('wheel',e=>{e.preventDefault();if(e.ctrlKey||e.metaKey)px=clamp(px*(e.deltaY<0?1.12:.89),.004,4);else if(e.shiftKey)ox=Math.max(0,ox+e.deltaY);else{ox=Math.max(0,ox+e.deltaX);oy=clampY(oy+e.deltaY)}draw()},{passive:false});
document.addEventListener('gesturestart',e=>e.preventDefault());
/* velocity lane */
let vl=null;
function setV(e){const x=e.offsetX,v=clamp(Math.round((VH-e.offsetY)/(VH-8)*127),1,127),lo=Math.min(vl.x,x)-5,hi=Math.max(vl.x,x)+5;vl.x=x;
 for(const n of (sel.size?selA():S.notes)){if(!usable(n))continue;const nx=KEYW+n[0]*px-ox;if(nx>=lo&&nx<=hi)n[3]=v}draw()}
vc.onpointerdown=e=>{vc.setPointerCapture(e.pointerId);push();vl={x:e.offsetX};setV(e)};
vc.onpointermove=e=>{if(vl)setV(e)};vc.onpointerup=vc.onpointercancel=()=>{vl=null};
$('#vsl').onpointerdown=()=>{if(sel.size)push()};
$('#vsl').oninput=e=>{vel=+e.target.value;$('#vv').textContent=vel;if(sel.size)sel.forEach(n=>n[3]=vel);draw()};
/* audio */
function tone(p,v,c,t,d){const o=ac.createOscillator(),gn=ac.createGain(),tt=Math.max(t,ac.currentTime);
 o.type=c==9?'square':'triangle';o.frequency.value=440*2**((p-69)/12);
 gn.gain.setValueAtTime(Math.max(v/127*.15*S.ch[c].vol/127,1e-4),tt);gn.gain.exponentialRampToValueAtTime(1e-4,tt+d);
 o.connect(gn);gn.connect(ac.destination);o.start(tt);o.stop(tt+d+.02)}
const beep=(p,v,c)=>{if(ac)tone(p,v,c,ac.currentTime,.18)};
['touchend','click','pointerup'].forEach(k=>document.addEventListener(k,()=>{ac=ac||new(window.AudioContext||window.webkitAudioContext)();if(ac.state!='running')ac.resume()},{passive:true}));
function play(){ac=ac||new(window.AudioContext||window.webkitAudioContext)();ac.resume();
 sorted=S.notes.filter(n=>eff(n[4])).sort((a,b)=>a[0]-b[0]);if(!sorted.length)return toast('No notes to play');
 startTick=cur;idx=0;while(idx<sorted.length&&sorted[idx][0]<startTick)idx++;endT=sorted.reduce((a,n)=>Math.max(a,n[0]+n[1]),0);
 t0=ac.currentTime+.05;pos=cur;playing=1;$('#bPlay').innerHTML='&#10074;&#10074;';loop()}
function stop(){playing=0;$('#bPlay').innerHTML='&#9654;';draw()}
function loop(){if(!playing)return;const tps=S.bpm*PPQ/60;pos=startTick+(ac.currentTime-t0)*tps;const lim=pos+.2*tps;let c=0;
 while(idx<sorted.length&&sorted[idx][0]<lim){const n=sorted[idx++];if(c++<40)tone(n[2],n[3],n[4],t0+(n[0]-startTick)/tps,clamp(n[1]/tps,.06,1.5))}
 const x=KEYW+pos*px-ox;if(x>W-30||x<KEYW)ox=Math.max(0,pos*px-30);
 if(pos>endT+PPQ/2){stop();return}
 draw();requestAnimationFrame(loop)}
/* channel chips + rack */
function chips(){$('#chips').innerHTML=S.ch.map((c,i)=>`<button class="chip${i==ach?' on':''}${eff(i)?'':' m'}" style="--c:${COLORS[i]}" data-i=${i}>${i+1}</button>`).join('')}
$('#chips').onclick=e=>{const b=e.target.closest('.chip');if(!b)return;const i=+b.dataset.i;if(i==ach&&sel.size)toCh();ach=i;chips();renderRack();draw()};
function renderRack(){$('#rl').innerHTML=S.ch.map((c,i)=>`<div class="rr${i==ach?' on':''}" data-i=${i}><b class=led data-a=m style="background:${c.mute?'#3a3e48':COLORS[i]}"></b><span class=nm data-a=s style="color:${COLORS[i]}">${i+1} ${c.name}</span><input type=number min=0 max=127 value="${c.prog}" data-a=p><input type=range min=0 max=127 value="${c.vol}" data-a=v><button data-a=o class="${c.solo?'on':''}">S</button></div>`).join('')}
$('#rl').onclick=e=>{const t=e.target,row=t.closest('.rr');if(!row)return;const i=+row.dataset.i,a=t.dataset.a;
 if(a=='m')S.ch[i].mute^=1;else if(a=='o')S.ch[i].solo^=1;else if(a=='s')ach=i;else return;chips();renderRack();draw()};
$('#rl').oninput=e=>{const t=e.target,row=t.closest('.rr');if(row)S.ch[+row.dataset.i][t.dataset.a=='p'?'prog':'vol']=+t.value;autosave()};
$('#rkx').onclick=()=>$('#rk').classList.add('hide');
/* file ops */
async function exp(){toast('Building MIDI...');const notes=S.notes.filter(n=>eff(n[4]));
 try{const r=await fetch('/export',{method:'POST',body:JSON.stringify({bpm:S.bpm,ppq:PPQ,channels:S.ch,notes})});if(!r.ok)throw new Error(await r.text());
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([await r.arrayBuffer()],{type:'application/octet-stream'}));a.download='blackmidi.mid';a.click();toast(notes.length+' notes exported')}
 catch(e){alert('Export failed: '+e.message)}}
async function saveP(){try{await fetch('/save',{method:'POST',body:JSON.stringify(S)});toast('Saved')}catch(e){toast('Save failed')}}
async function loadP(){try{const r=await fetch('/load');if(!r.ok)return toast('No saved project');S=await r.json();sel.clear();hist=[];redo=[];$('#bpm').value=S.bpm;chips();renderRack();draw();toast('Loaded')}catch(e){toast('Load failed')}}
$('#img').onchange=async e=>{const f=e.target.files[0];e.target.value='';if(!f)return;
 const cols=clamp(+prompt('Image width in note columns',96)||96,8,512),im=await createImageBitmap(f),h=clamp(Math.round(cols*im.height/im.width),1,128);
 const cn=document.createElement('canvas');cn.width=cols;cn.height=h;const c=cn.getContext('2d');c.drawImage(im,0,0,cols,h);const d=c.getImageData(0,0,cols,h).data;
 push();sel.clear();const s=snapT(),p0=Math.round((128-h)/2);
 for(let y=0;y<h;y++)for(let x=0;x<cols;x++){const i=(y*cols+x)*4,r=d[i],gr=d[i+1],b=d[i+2],l=(.3*r+.59*gr+.11*b)/255;if(d[i+3]<128||l<.2)continue;
  let best=0,bd=1e9;PAL.forEach((k,j)=>{const q=(k[0]-r)**2+(k[1]-gr)**2+(k[2]-b)**2;if(q<bd){bd=q;best=j}});
  const n=[cur+x*s,s,127-p0-y,Math.round(30+97*l),best];S.notes.push(n);sel.add(n)}
 draw();toast(sel.size+' notes from image')};
/* wiring */
const M={exp,save:saveP,load:loadP,img:()=>$('#img').click(),all:()=>{sel=new Set(S.notes.filter(usable));draw()},
 clr:()=>{if(confirm('Delete ALL notes?')){push();S.notes=[];sel.clear();draw()}},o1:()=>tr(12),o2:()=>tr(-12),fh,fv,
 gh:()=>{ghost^=1;toast(ghost?'Only active channel is editable':'All channels editable');draw()}};
$('#menu').onclick=e=>{const m=e.target.dataset.m;if(!m)return;if(M[m])M[m]();if(m!='gh')$('#menu').classList.add('hide')};
const E={copy,cut,paste,dup,del:delSel,u:()=>tr(1),d:()=>tr(-1),c:toCh};
document.querySelectorAll('[data-e]').forEach(b=>b.onclick=()=>E[b.dataset.e]());
document.querySelectorAll('[data-t]').forEach(b=>b.onclick=()=>{T=b.dataset.t;document.querySelectorAll('[data-t]').forEach(x=>x.classList.toggle('on',x==b))});
$('#bPlay').onclick=()=>playing?stop():play();
$('#bStop').onclick=()=>{if(playing)stop();else{cur=0;ox=0;draw()}};
$('#bUndo').onclick=undo;$('#bRedo').onclick=redoF;
$('#bRack').onclick=()=>{$('#menu').classList.add('hide');$('#rk').classList.toggle('hide');renderRack()};
$('#bMenu').onclick=()=>{$('#rk').classList.add('hide');$('#menu').classList.toggle('hide')};
$('#bpm').onchange=e=>{S.bpm=clamp(+e.target.value||120,20,999);e.target.value=S.bpm};
$('#snap').onchange=draw;
$('#bpm').value=S.bpm;chips();renderRack();new ResizeObserver(size).observe($('#wrap'));size();
</script></body></html>"""


if __name__ == "__main__":
    if len(sys.argv) == 3:
        with open(sys.argv[1]) as f:
            proj = json.load(f)
        with open(sys.argv[2], "wb") as f:
            f.write(build_midi({**proj, "ppq": 480}))
        sys.exit("wrote " + sys.argv[2])
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    print(f"Black MIDI Studio\n  this device         : http://localhost:{PORT}\n"
          f"  iPhone (same Wi-Fi) : http://{lan_ip()}:{PORT}\nCtrl+C to stop.")

    def _open():
        try:
            webbrowser.open(f"http://localhost:{PORT}")
        except Exception:
            pass

    threading.Timer(0.6, _open).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
