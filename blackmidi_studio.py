#!/usr/bin/env python3
"""Black MIDI Studio - touch-first piano roll + channel rack. Python stdlib only.

  python blackmidi_studio.py                    serve the editor
  python blackmidi_studio.py project.json x.mid convert a saved project to .mid

iPhone: run on a PC/Mac on the same Wi-Fi, open the printed URL in Safari
(Share > Add to Home Screen = full screen). Or run in Pyto/Pythonista and
open http://localhost:8765.
"""
import json, os, socket, struct, sys, threading, webbrowser
from array import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", 8765))
SAVE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blackmidi_project.json")
FONT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blackmidi_font.sf2")


def vlq(n):
    b = [n & 0x7F]
    n >>= 7
    while n:
        b.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(b))


def chunk(tag, data):
    return tag + struct.pack(">I", len(data)) + data


def tempo_events(pts, step):
    """[[tick,bpm,kind 0 hold/1 line/2 bezier,x1,dy1,x2,dy2]] -> ([(tick, usec)], step used)."""
    pts = sorted(pts, key=lambda q: q[0])
    est = sum((b[0] - a[0]) / step for a, b in zip(pts, pts[1:]) if a[2] in (1, 2))
    if est > 200000:  # keep the file small: coarsen sampling
        step = int(step * est / 200000) + 1
    out, last = [], None

    def put(t, b):
        nonlocal last
        us = max(1, min(0xFFFFFF, round(6e7 / max(b, 1e-3))))
        if out and out[-1][0] == t:
            out[-1] = (t, us)
        elif us != last:
            out.append((t, us))
        last = us

    def bez(y0, h, y1, s):
        lo, hi, u = 0.0, 1.0, s
        for _ in range(30):
            u = (lo + hi) / 2
            m = 1 - u
            if 3 * m * m * u * h[0] + 3 * m * u * u * h[2] + u ** 3 < s:
                lo = u
            else:
                hi = u
        m = 1 - u
        return m ** 3 * y0 + 3 * m * m * u * h[1] + 3 * m * u * u * h[3] + u ** 3 * y1

    for i, a in enumerate(pts):
        t0, b0, k = int(a[0]), float(a[1]), (a[2] if len(a) > 2 else 0)
        put(0 if i == 0 else t0, b0)
        if k in (1, 2) and i + 1 < len(pts) and pts[i + 1][0] > t0:
            b = pts[i + 1]
            t1, b1 = int(b[0]), float(b[1])
            g = lambda j, d: a[j] if len(a) > j and a[j] is not None else d
            h = [g(3, .5), b0 + g(4, 0), g(5, .5), b1 + g(6, 0)]
            t = t0 + step
            while t < t1:
                s = (t - t0) / (t1 - t0)
                put(t, b0 + (b1 - b0) * s if k == 1 else bez(b0, h, b1, s))
                t += step
    return out, step


def _ev(out, dt, a, b, c):
    if dt < 128:
        out.extend((dt, a, b, c))
    else:
        out += vlq(dt) + bytes((a, b, c))


def build_midi(p, info=None):
    """p = {bpm, ppq, channels:[{name,prog,vol}], notes:[[start,dur,pitch,vel,ch],...]}"""
    ppq, bpm = int(p.get("ppq", 480)), float(p.get("bpm", 120))
    chans = p.get("channels", [])
    arr = p.get("arr")  # flat int32 [start, dur, pitch, vel, ch] * N
    if arr is None:
        arr = array("i")
        for s, d, k, v, c in p.get("notes", []):
            arr.extend((int(s), int(d), int(k), int(v), int(c)))
    idx = {}
    for i in range(0, len(arr), 5):
        idx.setdefault(arr[i + 4] & 15, array("I")).append(i)
    tm, step = tempo_events(p.get("tempo") or [], int(p.get("tstep", 15)) or 15)
    if info is not None:
        info.update(te=len(tm), step=step)
    ev0 = [(tk, b"\xFF\x51\x03" + us.to_bytes(3, "big")) for tk, us in tm] or [(0, b"\xFF\x51\x03" + int(60000000 / bpm).to_bytes(3, "big"))]
    for tk, nu, de in p.get("ts") or [[0, 4, 4]]:
        ev0.append((int(tk), bytes((0xFF, 0x58, 4, max(1, min(255, int(nu))), max(1, int(de)).bit_length() - 1, 24, 8))))
    meta, t = bytearray(), 0
    for tick, data in sorted(ev0, key=lambda e: e[0]):
        meta += vlq(tick - t) + data
        t = tick
    meta += b"\x00\xFF\x2F\x00"
    tracks = [chunk(b"MTrk", bytes(meta))]
    for c in sorted(idx):  # one track per channel -> colored lanes in visualizers
        ch = chans[c] if c < len(chans) else {}
        ix = sorted(idx[c], key=arr.__getitem__)
        offs = sorted((arr[i] + max(1, arr[i + 1])) << 14 | (arr[i + 2] & 127) << 7 for i in ix)
        no = len(offs)
        name = f"{c + 1} {ch.get('name', '')}".strip().encode()[:60]
        out = bytearray(b"\x00\xFF\x03" + vlq(len(name)) + name)
        out += b"\x00" + bytes((0xC0 | c, int(ch.get("prog", 0)) & 127))
        out += b"\x00" + bytes((0xB0 | c, 7, int(ch.get("vol", 100)) & 127))
        t = j = 0
        for i in ix:  # merge sorted note-ons with sorted note-offs (offs first on ties)
            s = arr[i]
            while j < no and offs[j] >> 14 <= s:
                e = offs[j]
                j += 1
                _ev(out, (e >> 14) - t, 0x80 | c, (e >> 7) & 127, 0)
                t = e >> 14
            _ev(out, s - t, 0x90 | c, arr[i + 2] & 127, max(1, min(127, arr[i + 3])))
            t = s
        for e in offs[j:]:
            _ev(out, (e >> 14) - t, 0x80 | c, (e >> 7) & 127, 0)
            t = e >> 14
        out += b"\x00\xFF\x2F\x00"
        tracks.append(chunk(b"MTrk", bytes(out)))
    return chunk(b"MThd", struct.pack(">HHH", 1, len(tracks), ppq)) + b"".join(tracks)


def _vl(d, i):
    v = 0
    while True:
        b = d[i]
        i += 1
        v = v << 7 | b & 127
        if b < 128:
            return v, i


def parse_midi(d):
    """SMF bytes -> {bpm, ts, ch, notes}; ticks rescaled to 480 PPQ, first tempo only."""
    if d[:4] != b"MThd":
        raise ValueError("not a MIDI file")
    ntr, ppq = struct.unpack(">HH", d[10:14])
    k, f, bpm = 480 / ppq, 14, None
    keys, ts, tm = [], [], {}
    ch = [{"prog": 0, "vol": 100} for _ in range(16)]
    for _ in range(ntr):
        if d[f:f + 4] != b"MTrk":
            break
        end = f + 8 + struct.unpack(">I", d[f + 4:f + 8])[0]
        i, t, run, on = f + 8, 0, 0, {}
        f = end
        while i < end:
            v, i = _vl(d, i)
            t += v
            b = d[i]
            if b == 0xFF:
                ty = d[i + 1]
                n, i = _vl(d, i + 2)
                m = d[i:i + n]
                i += n
                if ty == 0x51 and n == 3:
                    tm[round(t * k)] = 6e7 / int.from_bytes(m, "big")
                elif ty == 0x58 and n >= 2:
                    ts.append((round(t * k), m[0], 1 << m[1]))
                continue
            if b in (0xF0, 0xF7):
                n, i = _vl(d, i + 1)
                i += n
                continue
            if b & 128:
                run = b
                i += 1
            c, hi, a = run & 15, run >> 4, d[i]
            i += 1
            x = 0
            if hi not in (12, 13):
                x = d[i]
                i += 1
            if hi == 9 and x:
                on.setdefault((c, a), []).append((t, x))
            elif hi in (8, 9):
                st = on.get((c, a))
                if st:
                    s0, vv = st.pop(0)
                    keys.append((((round(s0 * k) << 26 | min(max(1, round((t - s0) * k)), 67108863)) << 7 | a) << 7 | vv) << 4 | c)
            elif hi == 12:
                ch[c]["prog"] = a
            elif hi == 11 and a == 7:
                ch[c]["vol"] = x
    ts = sorted([list(x) for x in set(ts)])
    if not ts or ts[0][0]:
        ts.insert(0, [0, 4, 4])
    tp = sorted(tm.items())
    return {"bpm": round(tp[0][1], 3) if tp else 120,
            "tempo": [[a, round(b, 3), 0] for a, b in tp] if len(tp) > 1 else [],
            "ts": ts, "ch": ch, "keys": keys}


class H(BaseHTTPRequestHandler):
    def _send(self, code, body=b"", ctype="text/plain", extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/sf2":
            if os.path.exists(FONT):
                with open(FONT, "rb") as f:
                    return self._send(200, f.read(), "application/octet-stream")
            return self._send(404, b"none")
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
                info = {}
                ml = struct.unpack(">I", raw[:4])[0]
                pr = json.loads(raw[4:4 + ml])
                pr["arr"] = array("i")
                pr["arr"].frombytes(raw[4 + ml:])
                body = build_midi(pr, info)
                self._send(200, body, "application/octet-stream",
                           (("X-Tempo-Events", str(info.get("te", 0))), ("X-Tempo-Step", str(info.get("step", 0)))))
            elif self.path == "/sf2":
                with open(FONT, "wb") as f:
                    f.write(raw)
                self._send(200, b"ok")
            elif self.path == "/import":
                r = parse_midi(raw)
                ks = r.pop("keys")
                ks.sort()  # packed ints sort by start tick
                a = array("i")
                for q in ks:
                    a.extend((q >> 44, (q >> 18) & 67108863, (q >> 11) & 127, (q >> 4) & 127, q & 15))
                del ks
                meta = json.dumps(r).encode()
                meta += b" " * (-len(meta) % 4)
                self._send(200, struct.pack(">I", len(meta)) + meta + a.tobytes(), "application/octet-stream")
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
.row .t{flex:none;width:38px;font-size:17px}
button.on{background:#ff9800;color:#111}
input{-webkit-user-select:text;user-select:text;font:inherit}
input[type=number]{width:60px;height:40px;background:#2c313b;color:inherit;border:0;border-radius:8px;text-align:center}
#chips{display:flex;gap:4px;overflow-x:auto;padding:3px 4px;flex:none;background:#1a1d23;touch-action:pan-x}
.chip{flex:none;width:38px;height:38px;border-radius:8px;background:var(--c);color:#111;font-weight:700;opacity:.55}
.chip.on{opacity:1;outline:2px solid #fff;outline-offset:-2px}
.chip.m{filter:grayscale(1);opacity:.25}.chip{position:relative}.chip.lk::after{content:"\1F512";position:absolute;top:0;right:1px;font-size:9px}
#wrap{flex:1;min-height:0;position:relative}
#roll{position:absolute;inset:0;width:100%;height:100%;display:block}
#vw{height:64px;flex:none;position:relative;border-top:1px solid #333}#vlane{position:absolute;inset:0;width:100%;height:100%;display:block}#vx{position:absolute;right:6px;top:4px;width:34px;height:26px;opacity:.85}.xv #wrap{display:none}.xv #vw{flex:1;height:auto}#zb{position:absolute;right:14px;bottom:16px;display:grid;grid-template-columns:1fr 1fr;gap:4px;z-index:2}#zb button{width:38px;height:34px;opacity:.85;font-size:12px}.rr select{height:32px;width:58px;flex:none}#tt{display:none}.tm:not(.stm) #tt{display:flex}.tm #r2,.tm #vw{display:none}#st,#rot{display:none}.stm #st,.stm #rot{display:flex}.stm #r2{display:none}.tm #sL,.ay #sL{display:none}#st input{width:56px;height:40px;flex:none}#st b{flex:none;color:#9aa0ad}#snap{width:76px;font-size:12px;padding:0 2px}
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
<div id=wrap><canvas id=roll></canvas><div id=zb><button data-z=xi>X+</button><button data-z=xo>X-</button><button data-z=yi>Y+</button><button data-z=yo>Y-</button></div></div>
<div id=vw><canvas id=vlane></canvas><button id=vx>&#10530;</button></div>
<div class=row>
<button class="t on" data-t=draw title=Draw>&#9998;</button><button class=t data-t=sel title=Select>&#11034;</button><button class=t data-t=pan title=Pan>&#9995;</button><button class=t data-t=del title=Erase>&#9003;</button><button class=t data-t=str title=Transform>&#10529;</button>
<select id=snap><optgroup label="Straight (1/n of a whole note)"><option value=480>1/4 480t<option value=240>1/8 240t<option value=120 selected>1/16 120t<option value=60>1/32 60t<option value=30>1/64 30t<option value=15>1/128 15t<option value=1>None 1/480</optgroup><optgroup label="Triplets"><option value=640>1/3 640t<option value=320>1/6 320t<option value=160>1/12 160t<option value=80>1/24 80t<option value=40>1/48 40t<option value=20>1/96 20t<option value=10>1/192 10t</optgroup><optgroup label="Quintuplets"><option value=384>1/5 384t<option value=192>1/10 192t<option value=96>1/20 96t<option value=48>1/40 48t<option value=24>1/80 24t<option value=12>1/160 12t<option value=6>1/320 6t</optgroup><optgroup label="Septuplets"><option value=274.285714>1/7 274t<option value=137.142857>1/14 137t<option value=68.571429>1/28 69t<option value=34.285714>1/56 34t<option value=17.142857>1/112 17t<option value=8.571429>1/224 9t</optgroup><optgroup label="Hypertuplets"><option value=213.333333>1/9 213t<option value=174.545455>1/11 175t<option value=147.692308>1/13 148t<option value=128>1/15 128t<option value=112.941176>1/17 113t<option value=101.052632>1/19 101t</optgroup></select>
<input id=vsl type=range min=1 max=127 value=100 style="flex:1;min-width:0"><b id=vv style="width:26px;text-align:right">100</b>
</div>
<div class=row id=r2 style="font-size:12px">
<button data-e=copy>Copy</button><button data-e=cut>Cut</button><button data-e=paste>Paste</button><button data-e=dup>Dup</button><button data-e=del>Del</button><button data-e=u>&#9650;</button><button data-e=d>&#9660;</button><button data-e=c>&rarr;Ch</button>
</div>
<div class=row id=tt style="font-size:12px"><button data-k=0>Jump</button><button data-k=1>Linear</button><button data-k=2>Curve</button><button id=tdel title="Delete selected tempo points">Delete</button><button id=tall title="Select all tempo points">All</button><button id=tclr title="Delete all tempo points">Clear</button><button id=tfit>Fit</button></div>
<div class=row id=st style="font-size:12px;overflow-x:auto"><button id=sAx title="Scale along time (X) or pitch/tempo (Y)">X axis</button><button id=sK>Linear</button><input id=sR type=number inputmode=decimal value=8 style="width:40px;display:none"><b id=sSl>S</b><input id=sS type=number inputmode=decimal><b id=sEl>E</b><input id=sE type=number inputmode=decimal><button id=sL style="flex:none;width:68px">Len: scale</button><button id=sA>Apply</button></div>
<div class=row id=rot style="font-size:12px"><button id=rCCW title="Rotate selection 90 degrees counterclockwise">&#8634; 90&deg;</button><button id=rCW title="Rotate selection 90 degrees clockwise">90&deg; &#8635;</button><span style="font-size:11px;color:#9aa0ad;flex:none">Semitone =</span><input id=rN type=number inputmode=numeric value=1 min=1 style="width:44px" title="Numerator"><b style="flex:none">/</b><select id=rD style="width:64px" title="Rhythm divisor"></select></div>
<div id=rk class="sheet hide"><div class=hd><b>Channel Rack</b><button id=rkx>&#10005;</button></div><div id=rl></div></div>
<div id=menu class="sheet hide"><div class=grid>
<button data-m=exp>Export MIDI</button><button data-m=save>Save project</button><button data-m=load>Load project</button>
<button data-m=img>Image to notes</button><button data-m=all>Select all</button><button data-m=clr>Clear all</button>
<button data-m=o1>Octave up</button><button data-m=o2>Octave down</button><button data-m=fh>Flip time</button>
<button data-m=fv>Flip pitch</button><button data-m=gh>Ghost other channels</button><button data-m=ex>Exclude channels from selection</button><button data-m=mi>Import MIDI</button><button data-m=jx>Export project</button><button data-m=ji>Import project</button><button data-m=sm>Load audio sample</button><button data-m=ts>Time signature at playhead</button><button data-m=kp>Paste keeps channels</button><button data-m=vox>Preview voice limit</button><button data-m=split>Split notes</button><button data-m=sf>Load SoundFont</button><button data-m=x>Close</button></div>
<input type=file id=img accept="image/*" hidden><input type=file id=fj accept=".bms,.json,application/octet-stream,application/json" hidden><input type=file id=fm accept=".mid,.midi,audio/midi" hidden><input type=file id=fa accept="audio/*" hidden><input type=file id=fs accept=".sf2" hidden></div>
<div id=exs class="sheet hide"><div class=hd><b>Exclude channels</b><button id=exx>&#10005;</button></div><div id=exl style="display:flex;flex-wrap:wrap;gap:6px"></div><div class=grid style="margin-top:8px"><button id=exn>None</button><button id=exi>Invert</button></div><div style="font-size:11px;color:#9aa0ad;margin-top:6px">Excluded channels can't be selected or edited, but they still play.</div></div>
<div id=toast hidden></div>
<script>
const PPQ=480,KEYW=34,RULER=22,BK=[0,1,0,1,0,0,1,0,1,0,1,0];
const COLORS=['#ff5252','#ff9800','#ffd740','#9ccc65','#26a69a','#29b6f6','#5c6bc0','#ab47bc','#ec407a','#8d6e63','#ffee58','#66bb6a','#26c6da','#42a5f5','#7e57c2','#bdbdbd'];
const PAL=COLORS.map(h=>[1,3,5].map(i=>parseInt(h.substr(i,2),16)));
const $=s=>document.querySelector(s),clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
const mkch=()=>Array.from({length:16},(_,i)=>({name:i==9?'Drums':'Channel',prog:0,vol:100,mute:0,solo:0}));
let S={bpm:120,notes:[],ch:mkch()};
try{const j=JSON.parse(localStorage.bm);if(j.notes&&j.ch)S=j}catch(e){}
let ox=0,rh=16,px=.15,oy=(127-84)*16,cur=0,T='draw',vel=100,ach=0,ghost=0,sel=new Set(),clip=[],hist=[],redo=[],act=null,g2=null,keep=0,ME=0;
let W=1,H=1,VH=64,dpr=1,dq=0,ac,playing=0,t0=0,startTick=0,pos=0,idx=0,sorted=[],endT=0,svT;
const cv=$('#roll'),g=cv.getContext('2d'),vc=$('#vlane'),vg=vc.getContext('2d');
const snapT=()=>+$('#snap').value,snapI=()=>Math.max(1,Math.round(snapT())),sn=t=>{const s=snapT();return Math.max(0,Math.round(Math.floor(t/s)*s))};
const tx=x=>(x-KEYW+ox)/px,ty=y=>127-Math.floor((y-RULER+oy)/rh);
const eff=i=>{const c=S.ch[i];return !c.mute&&(!S.ch.some(x=>x.solo)||c.solo)};
const LK=()=>S.lock||(S.lock=Array(16).fill(0)),usable=n=>(!ghost||n[4]==ach)&&!LK()[n[4]],clampY=y=>clamp(y,0,Math.max(0,128*rh-(H-RULER))),selA=()=>[...sel];
const mn=(l,i)=>l.reduce((a,n)=>Math.min(a,n[i]),1e12);
function toast(m){const t=$('#toast');t.textContent=m;t.hidden=false;clearTimeout(toast.t);toast.t=setTimeout(()=>t.hidden=true,1500)}
function autosave(){clearTimeout(svT);svT=setTimeout(()=>{if(S.notes.length<150000)try{localStorage.bm=JSON.stringify(S)}catch(e){}},1500)}
function size(){const r=$('#wrap').getBoundingClientRect();const q=$('#vw').getBoundingClientRect();W=q.width||r.width;H=r.height;VH=q.height;dpr=window.devicePixelRatio||1;cv.width=W*dpr;cv.height=H*dpr;vc.width=W*dpr;vc.height=VH*dpr;oy=clampY(oy);draw()}
function draw(){if(!dq){dq=1;requestAnimationFrame(()=>{dq=0;render()})}autosave()}
function render(){if(TMODE)return renderTempo();if(IXDirty&&!act)reindex();
 g.setTransform(dpr,0,0,dpr,0,0);g.fillStyle='#14161b';g.fillRect(0,0,W,H);
 const r0=Math.max(0,Math.floor(oy/rh)),r1=Math.min(127,Math.ceil((oy+H-RULER)/rh));
 for(let r=r0;r<=r1;r++){const y=RULER+r*rh-oy,p=127-r;g.fillStyle=BK[p%12]?'#181b21':'#20242b';g.fillRect(KEYW,y,W-KEYW,rh);g.fillStyle=p%12==0?'#3d4350':'#292d36';g.fillRect(KEYW,y+rh-1,W-KEYW,1)}
 let s=snapT();while(s*px<7)s*=2;
 const t1=(ox+W-KEYW)/px;
 for(let t=Math.floor(ox/px/s)*s;t<=t1;t+=s){const x=KEYW+t*px-ox;g.fillStyle=t%PPQ==0?'#3d4350':'#292d36';g.fillRect(x,RULER,1,H-RULER)}
 for(const b of barsIn(ox/px,t1)){g.fillStyle='#5d6574';g.fillRect(KEYW+b[0]*px-ox,RULER,1,H-RULER)}
 const nh=Math.max(rh-1,1.5);let mE=0;
 const VL=visList(ox/px,t1),st=Math.max(1,Math.floor(VL.length/250000));
 for(let ii=0;ii<VL.length;ii+=st){const n=VL[ii];const x=KEYW+n[0]*px-ox,w=Math.max(n[1]*px,1.5);if(x>W||x+w<KEYW)continue;
  const y=RULER+(127-n[2])*rh-oy;if(y>H||y+rh<RULER)continue;
  g.globalAlpha=ghost&&n[4]!=ach?.15:.4+.6*n[3]/127;g.fillStyle=COLORS[n[4]];g.fillRect(x,y,w,nh);
  if(sel.size&&sel.has(n)){g.globalAlpha=1;g.strokeStyle='#fff';g.lineWidth=1.5;g.strokeRect(x,y,w,nh)}
 }
 g.globalAlpha=1;
 if(T=='str'&&sel.size)drawStr();ME=Math.max(ME,mE);g.fillStyle='#1e2128';g.fillRect(0,0,W,RULER);
 g.fillStyle='#9aa0ad';g.font='10px -apple-system,sans-serif';g.textBaseline='middle';
 let lx=-99;
 for(const b of barsIn(ox/px,t1)){const x=KEYW+b[0]*px-ox,c=b[4];g.fillStyle=c?'#ffb74d':'#9aa0ad';g.fillRect(x,RULER-6,1,6);if(c||x-lx>=34){g.fillText(b[1]+(c?' '+b[2]+'/'+b[3]:''),x+3,RULER/2);lx=x}}
 for(let r=r0;r<=r1;r++){const p=127-r,y=RULER+r*rh-oy;g.fillStyle='#e9e9ee';g.fillRect(0,y,KEYW-1,rh-1);
  if(BK[p%12]){g.fillStyle='#22252b';g.fillRect(0,y,KEYW*.62,rh-1)}
  else if(p%12==0&&rh>=9){g.fillStyle='#444';g.fillText('C'+Math.floor(p/12),KEYW-20,y+rh/2)}}
 g.fillStyle='#1e2128';g.fillRect(0,0,KEYW,RULER);
 const cx=KEYW+cur*px-ox;if(cx>=KEYW){g.fillStyle='#4fc3f7';g.fillRect(cx,0,2,H)}
 if(playing){const x=KEYW+pos*px-ox;if(x>=KEYW){g.fillStyle='#fff';g.fillRect(x,0,2,H)}}
 if(act&&act.k=='box'){g.strokeStyle='#fff';g.lineWidth=1;g.setLineDash([4,3]);g.strokeRect(act.x,act.y,act.x2-act.x,act.y2-act.y);g.setLineDash([])}
 {const q=sb();g.fillStyle='#ffffff14';g.fillRect(KEYW,H-9,q.vw,6);g.fillRect(W-9,RULER,6,q.vh);g.fillStyle='#ffffff77';g.fillRect(KEYW+q.x,H-9,q.L,6);g.fillRect(W-9,RULER+q.y,6,q.LY)}
 vg.setTransform(dpr,0,0,dpr,0,0);vg.fillStyle='#181b20';vg.fillRect(0,0,W,VH);vg.fillStyle='#9aa0ad';vg.font='10px -apple-system,sans-serif';vg.fillText('VEL',4,12);
 for(let ii=0;ii<VL.length;ii+=st){const n=VL[ii];const x=KEYW+n[0]*px-ox;if(x<KEYW||x>W||!usable(n))continue;const h=n[3]/127*(VH-8);
  vg.globalAlpha=sel.size&&!sel.has(n)?.35:.9;vg.fillStyle=COLORS[n[4]];vg.fillRect(x,VH-h,1.5,h);vg.fillRect(x-2,VH-h-2,5.5,4)}
 vg.globalAlpha=1;
}
/* history */
const pk=a=>{const r=new Int32Array(a.length*5);let j=0;for(const n of a){r[j++]=n[0];r[j++]=n[1];r[j++]=n[2];r[j++]=n[3];r[j++]=n[4]}return r};
const unpk=r=>{const a=new Array(r.length/5);for(let i=0,j=0;i<a.length;i++,j+=5)a[i]=[r[j],r[j+1],r[j+2],r[j+3],r[j+4]];return a};
function push(){IXDirty=1;hist.push(pk(S.notes));if(hist.length>(S.notes.length>3e6?1:S.notes.length>1e6?2:S.notes.length>2e5?6:40))hist.shift();redo=[]}
function undo(){if(!hist.length)return;IXDirty=1;redo.push(pk(S.notes));S.notes=unpk(hist.pop());sel.clear();draw()}
function redoF(){if(!redo.length)return;IXDirty=1;hist.push(pk(S.notes));S.notes=unpk(redo.pop());sel.clear();draw()}
/* edit actions */
function copy(){if(!sel.size)return toast('Select notes first');clip=selA().map(n=>n.slice());toast(clip.length+' copied')}
function delSel(){if(!sel.size)return;push();S.notes=S.notes.filter(n=>!sel.has(n));sel.clear();draw()}
function cut(){copy();delSel()}
function paste(){if(!clip.length)return toast('Clipboard empty');if(!keep&&LK()[ach])return toast('Channel locked');push();const m=mn(clip,0);sel.clear();for(const n of clip){const c=n.slice();c[0]=n[0]-m+cur;if(!keep)c[4]=ach;if(LK()[c[4]])continue;S.notes.push(c);sel.add(c)}draw()}
function dup(){if(!sel.size)return;push();const l=selA(),s=snapT(),a=mn(l,0),b=l.reduce((q,n)=>Math.max(q,n[0]+n[1]),0),L=Math.round(Math.ceil((b-a)/s)*s);sel.clear();for(const n of l){const c=n.slice();c[0]+=L;S.notes.push(c);sel.add(c)}draw()}
function tr(d){if(!sel.size)return;push();sel.forEach(n=>n[2]=clamp(n[2]+d,0,127));draw()}
function toCh(){if(!sel.size)return;if(LK()[ach])return toast('Channel locked');push();sel.forEach(n=>n[4]=ach);draw();toast('Moved to channel '+(ach+1))}
function fh(){if(!sel.size)return;push();const l=selA(),a=mn(l,0),b=l.reduce((q,n)=>Math.max(q,n[0]+n[1]),0);l.forEach(n=>n[0]=a+b-n[0]-n[1]);draw()}
function fv(){if(!sel.size)return;push();const l=selA(),a=mn(l,2),b=l.reduce((q,n)=>Math.max(q,n[2]),0);l.forEach(n=>n[2]=a+b-n[2]);draw()}
/* piano roll gestures */
function hit(x,y){const t=tx(x),p=ty(y);let r=null;vis(t-8/px,t+3/px,n=>{if(n[2]==p&&t>=n[0]-3/px&&t<=n[0]+Math.max(n[1],8/px)&&usable(n))r=n});return r}
function erase(p,q){const d=Math.hypot(p.x-q.x,p.y-q.y),k=Math.max(1,Math.ceil(d/6));for(let i=0;i<=k;i++){const n=hit(q.x+(p.x-q.x)*i/k,q.y+(p.y-q.y)*i/k);if(n){S.notes.splice(S.notes.indexOf(n),1);sel.delete(n);act.changed=1}}draw()}
function sb(){const vw=Math.max(1,W-KEYW),vh=Math.max(1,H-RULER),tt=Math.max(ME+3840,7680)*px,th=128*rh,mx=Math.max(1,tt-vw),my=Math.max(1,th-vh),L=clamp(vw*vw/tt,28,vw),LY=clamp(vh*vh/th,28,vh);
 return{vw,vh,mx,my,L,LY,x:Math.min(1,ox/mx)*(vw-L),y:Math.min(1,oy/my)*(vh-LY)}}
function sbMove(p,k){const q=sb();if(k=='sx')ox=clamp((p.x-KEYW-q.L/2)/Math.max(1,q.vw-q.L)*q.mx,0,q.mx);else oy=clampY((p.y-RULER-q.LY/2)/Math.max(1,q.vh-q.LY)*q.my);draw()}
function pDown(p){if(TMODE)return tDown(p);if(p.y>H-18&&p.x>KEYW){act={k:'sx'};sbMove(p,'sx');return}if(p.x>W-18&&p.y>RULER){act={k:'sy'};sbMove(p,'sy');return}
 if(p.y<RULER){act={k:'cur'};cur=sn(tx(p.x));draw();return}
 if(p.x<KEYW){act={k:'key',q:ty(p.y)};beep(act.q,vel,ach);return}
 if(T=='pan'){act={k:'pan',x:p.x,y:p.y,ox,oy};return}
 if(T=='del'){push();act={k:'del',h:1};erase(p,p);return}
 if(xfDown(p))return;
 const n=hit(p.x,p.y);
 if(n){
  if(!sel.has(n)){sel.clear();sel.add(n)}
  push();const edge=(n[0]+n[1]-tx(p.x))*px<14&&n[1]*px>24;
  act={k:edge?'rsz':'mv',h:1,sx:p.x,sy:p.y,l:selA(),o:selA().map(m=>m.slice()),dp:0};
 }else if(T=='sel'||T=='str'){sel.clear();act={k:'box',x:p.x,y:p.y,x2:p.x,y2:p.y}}
 else{const pp=ty(p.y);if(pp<0||pp>127)return;if(LK()[ach])return toast('Channel locked');push();const m=[sn(tx(p.x)),snapI(),pp,vel,ach];S.notes.push(m);sel.clear();sel.add(m);beep(pp,vel,ach);
  act={k:'rsz',h:1,changed:1,sx:p.x,sy:p.y,l:[m],o:[m.slice()],dp:0}}
 draw();
}
function pMove(p){const a=act;if(!a)return;
 if(a.k=='sx'||a.k=='sy')sbMove(p,a.k);
 else if(a.k=='tp'||a.k=='th')tMove(p);
 else if(a.k=='str'){const s=a.a;
  if(a.ax=='y'){const v=yV(p.y);if(a.side)s.ne=v;else s.ns=v;if(Math.abs(s.ne-s.ns)<1e-3)s.ne+=.001;strApply(s);a.changed=1;strSync();draw()}
  else{const t=sn(tx(p.x));if(a.side)s.ne=t;else s.ns=t;if(s.ne==s.ns){if(a.side)s.ne++;else s.ns++}strApply(s);a.changed=1;strSync();draw()}}
 else if(a.k=='cur'){cur=sn(tx(p.x));draw()}
 else if(a.k=='key'){const q=ty(p.y);if(q!=a.q&&q>=0&&q<128){a.q=q;beep(q,vel,ach)}}
 else if(a.k=='pan'){ox=Math.max(0,a.ox-(p.x-a.x));oy=clampY(a.oy-(p.y-a.y));draw()}
 else if(a.k=='box'||a.k=='tbox'){a.x2=p.x;a.y2=p.y;draw()}
 else if(a.k=='del'){erase(p,a.last||p);a.last=p}
 else{const s=snapT(),dt=Math.round((p.x-a.sx)/px/s)*s;
  if(a.k=='mv'){const dp=-Math.round((p.y-a.sy)/rh);a.l.forEach((n,i)=>{n[0]=Math.max(0,Math.round(a.o[i][0]+dt));n[2]=clamp(a.o[i][2]+dp,0,127)});if(dp!=a.dp)beep(a.l[0][2],a.l[0][3],a.l[0][4]);a.dp=dp;a.changed=a.changed||dt||dp}
  else{a.l.forEach((n,i)=>{n[1]=Math.max(snapI(),Math.round(a.o[i][1]+dt))});a.changed=a.changed||dt}
  draw()}}
function pUp(){const a=act;act=null;if(!a)return;if(a.k=='tp'&&!a.moved)thist.pop();setTimeout(strSync,0);
 if(a.k=='tbox'){const x1=Math.min(a.x,a.x2),x2=Math.max(a.x,a.x2),y1=Math.min(a.y,a.y2),y2=Math.max(a.y,a.y2),t1=tx(x1),t2=tx(x2),b1=by(y2),b2=by(y1);
  const Z=TP();tset=new Set(Z.filter(q=>q[0]>=t1&&q[0]<=t2&&q[1]>=b1&&q[1]<=b2));tref=Z.find(q=>tset.has(q))||null;tsel=Z.indexOf(tref);syncB()}
 else if(a.k=='box'){const t1=tx(Math.min(a.x,a.x2)),t2=tx(Math.max(a.x,a.x2)),pHi=ty(Math.min(a.y,a.y2)),pLo=ty(Math.max(a.y,a.y2));
  {const out=[];vis(t1,t2,n=>{if(usable(n)&&n[2]<=pHi&&n[2]>=pLo)out.push(n)});sel=new Set(out)}}
 else if(a.h&&!a.changed)hist.pop();
 draw()}
function cancelAct(){if(act&&act.fresh)tUndo();if(act&&act.h){if(hist.length)undo();redo=[]}act=null;draw()}
function g2start(){const[a,b]=[...P.values()];g2={dx:Math.abs(a.x-b.x),dy:Math.abs(a.y-b.y),mx:(a.x+b.x)/2,my:(a.y+b.y)/2}}
function g2move(){if(!g2)return;const[a,b]=[...P.values()],dx=Math.abs(a.x-b.x),dy=Math.abs(a.y-b.y),mx=(a.x+b.x)/2,my=(a.y+b.y)/2;
 const tP=(g2.mx-KEYW+ox)/px,rP=(g2.my-RULER+oy)/rh;
 if(0)px=clamp(px*dx/g2.dx,.004,4);
 if(0)rh=clamp(rh*dy/g2.dy,3,48);
 ox=Math.max(0,tP*px-(mx-KEYW));oy=clampY(rP*rh-(my-RULER));if(TMODE){const d=(my-g2.my)/Math.max(1,H-RULER)*(tv.hi-tv.lo);tv={lo:tv.lo+d,hi:tv.hi+d}}g2={dx,dy,mx,my};draw()}
const P=new Map(),pt=e=>{const r=cv.getBoundingClientRect();return{x:e.clientX-r.left,y:e.clientY-r.top}};
cv.onpointerdown=e=>{cv.setPointerCapture(e.pointerId);P.set(e.pointerId,pt(e));if(P.size==2){cancelAct();g2start()}else if(P.size==1)pDown(P.get(e.pointerId))};
cv.onpointermove=e=>{if(!P.has(e.pointerId))return;const p=pt(e);P.set(e.pointerId,p);if(P.size==2)g2move();else if(P.size==1&&act)pMove(p)};
cv.onpointerup=cv.onpointercancel=e=>{P.delete(e.pointerId);if(!P.size){pUp();g2=null}};
cv.oncontextmenu=e=>e.preventDefault();
cv.addEventListener('wheel',e=>{e.preventDefault();if(e.ctrlKey||e.metaKey)px=clamp(px*(e.deltaY<0?1.12:.89),.004,4);else if(e.shiftKey)ox=Math.max(0,ox+e.deltaY);else{ox=Math.max(0,ox+e.deltaX);oy=clampY(oy+e.deltaY)}draw()},{passive:false});
document.addEventListener('gesturestart',e=>e.preventDefault());
const smp=[null,null,null],V=[],TS=()=>S.ts||(S.ts=[[0,4,4]]);let VOICES=1e9,splitK=1,STR={k:0,R:8,scale:1},SF=null;const sfBuf=new Map();
function voice(n,t,d){if(VOICES>=1e9){tone(n[2],n[3],n[4],t,d);return}const now=ac.currentTime;for(let i=V.length-1;i>=0;i--)if(V[i].e<now)V.splice(i,1);
 if(V.length>=VOICES){let q=0;for(let i=1;i<V.length;i++)if(V[i].v<V[q].v)q=i;if(V[q].v>=n[3])return;try{V[q].o.stop(now+.01)}catch(e){}V.splice(q,1)}
 V.push({e:t+d,v:n[3],o:tone(n[2],n[3],n[4],t,d)})}
function* barsIn(t1,t2){const a=TS();let n=1;
 for(let i=0;i<a.length;i++){const L=a[i][1]*1920/a[i][2],e=i+1<a.length?a[i+1][0]:1e12;let t=a[i][0];
  if(e<=t1){n+=Math.ceil((e-t)/L);continue}
  if(t<t1){const k=Math.floor((t1-t)/L);t+=k*L;n+=k}
  for(;t<e&&t<=t2;t+=L,n++)yield[t,n,a[i][1],a[i][2],t==a[i][0]]}}
let tset=new Set(),tref=null,TMODE=0,tsel=-1,tdet=15,tdef=1,tv={lo:60,hi:180},base=0,TA=null,TD=1,thist=[],tredo=[];
const TP=()=>S.tempo||(S.tempo=[]),rb=b=>clamp(Math.round(b*10)/10,1,999);
const ty2=b=>RULER+(tv.hi-b)/(tv.hi-tv.lo)*Math.max(1,H-RULER),by=y=>tv.hi-(y-RULER)/Math.max(1,H-RULER)*(tv.hi-tv.lo);
const hd=(a,b)=>[a[3]==null?.5:a[3],a[1]+(a[4]||0),a[5]==null?.5:a[5],b[1]+(a[6]||0)];
function bz(y0,h,y1,s){let lo=0,hi=1,u=s;for(let k=0;k<24;k++){u=(lo+hi)/2;const m=1-u;if(3*m*m*u*h[0]+3*m*u*u*h[2]+u*u*u<s)lo=u;else hi=u}
 const m=1-u;return m*m*m*y0+3*m*m*u*h[1]+3*m*u*u*h[3]+u*u*u*y1}
function bpmAt(t){const Z=TP();if(!Z.length)return S.bpm;let lo=0,hi=Z.length-1,i=-1;
 while(lo<=hi){const m=(lo+hi)>>1;if(Z[m][0]<=t){i=m;lo=m+1}else hi=m-1}
 if(i<0)return Z[0][1];const a=Z[i],b=Z[i+1];if(!b||a[2]==0)return a[1];
 const s=(t-a[0])/(b[0]-a[0]);return a[2]==1?a[1]+(b[1]-a[1])*s:bz(a[1],hd(a,b),b[1],s)}
function buildT(e){TD=Math.max(1,Math.ceil(e/150000));const n=Math.ceil(e/TD)+2;TA=new Float64Array(n);let pv=60/(bpmAt(0)*PPQ);
 for(let i=1;i<n;i++){const c=60/(bpmAt(i*TD)*PPQ);TA[i]=TA[i-1]+(pv+c)/2*TD;pv=c}}
const secAt=t=>{if(!TA)return t*60/(S.bpm*PPQ);const f=Math.max(0,t)/TD,i=Math.min(TA.length-2,Math.floor(f));return TA[i]+(TA[i+1]-TA[i])*(f-i)};
const tickAt=s=>{if(!TA)return s*S.bpm*PPQ/60;let lo=0,hi=TA.length-1;while(lo<hi){const m=(lo+hi+1)>>1;if(TA[m]<=s)lo=m;else hi=m-1}
 return lo>=TA.length-1?lo*TD:(lo+(s-TA[lo])/(TA[lo+1]-TA[lo]))*TD};
function tpush(){thist.push(JSON.stringify(TP()));if(thist.length>60)thist.shift();tredo=[]}
function tUndo(){if(!thist.length)return;tredo.push(JSON.stringify(TP()));S.tempo=JSON.parse(thist.pop());tset=new Set();tref=null;tsel=-1;draw()}
function tRedo(){if(!tredo.length)return;thist.push(JSON.stringify(TP()));S.tempo=JSON.parse(tredo.pop());tset=new Set();tref=null;tsel=-1;draw()}
function fitT(){let lo=1e9,hi=0;for(const q of TP()){lo=Math.min(lo,q[1]);hi=Math.max(hi,q[1])}const m=Math.max(30,(hi-lo)*.3);tv={lo:Math.max(1,lo-m),hi:hi+m}}
function tmode(on){TMODE=on?1:0;document.body.classList.toggle('tm',!!on);document.body.classList.remove('xv');act=null;tsel=-1;tset=new Set();tref=null;
 if(on){const Z=TP();if(!Z.length)Z.push([0,S.bpm,1]);fitT()}else if(TP().length){S.bpm=TP()[0][1];$('#bpm').value=S.bpm}
 chips();renderRack();size()}
function syncB(){if(tsel>=0&&TP()[tsel])$('#bpm').value=TP()[tsel][1]}
function markK(){const q=TP()[tsel],k=q?q[2]:tdef;document.querySelectorAll('[data-k]').forEach(b=>b.classList.toggle('on',+b.dataset.k==k))}
function tHit(p){const Z=TP();let best=-1,bd=676;for(let i=0;i<Z.length;i++){const x=KEYW+Z[i][0]*px-ox;if(x<-30||x>W+30)continue;const dx=x-p.x,dy=ty2(Z[i][1])-p.y,d=dx*dx+dy*dy;if(d<=bd){bd=d;best=i}}return best}
function hHit(p){const Z=TP(),a=Z[tsel],b=Z[tsel+1];if(!a||!b||a[2]!=2)return 0;const h=hd(a,b),w=b[0]-a[0];
 for(let k=0;k<2;k++){const x=KEYW+(a[0]+h[k*2]*w)*px-ox,y=ty2(h[k*2+1]);if((x-p.x)**2+(y-p.y)**2<576)return k+1}return 0}
function tDown(p){
 if(p.y<RULER){act={k:'cur'};cur=sn(tx(p.x));draw();return}
 if(p.y>H-18&&p.x>KEYW){act={k:'sx'};sbMove(p,'sx');return}
 if(p.x<KEYW)return;
 if(xfDown(p))return;
 const hh=hHit(p);if(hh){tpush();act={k:'th',hi:hh};return}
 const Z=TP(),i=tHit(p);
 if(i>=0){const hit1=Z[i];
  if(!((T=='sel'||T=='str')&&tset.has(hit1)))tset=new Set([hit1]);
  tref=hit1;tsel=i;tpush();syncB();
  act={k:'tp',moved:0,sx:p.x,sy:p.y,l:[...tset],o:[...tset].map(r=>r.slice())};draw();return}
 if(T=='sel'||T=='str'){tset=new Set();tref=null;tsel=-1;act={k:'tbox',x:p.x,y:p.y,x2:p.x,y2:p.y};draw();return}
 const t=sn(tx(p.x));tpush();let j=Z.findIndex(q=>q[0]>t);if(j<0)j=Z.length;const np=[t,rb(by(p.y)),tdef];Z.splice(j,0,np);tset=new Set([np]);tref=np;tsel=j;
 act={k:'tp',moved:1,fresh:1,sx:p.x,sy:p.y,l:[np],o:[np.slice()]};syncB();draw()}
function tMove(p){const a=act,Z=TP();
 if(a.k=='tp'){if(!a.moved&&Math.hypot(p.x-a.sx,p.y-a.sy)<6)return;a.moved=1;
  const s=snapT(),dt=Math.round((p.x-a.sx)/px/s)*s,db=by(p.y)-by(a.sy);
  a.l.forEach((q,i)=>{const o=a.o[i];q[0]=Math.max(0,Math.round(o[0]+dt));q[1]=rb(o[1]+db)});
  tsortKeep();syncB()}
 else{const A=Z[tsel],B=Z[tsel+1];if(!A||!B)return;const x=clamp((tx(p.x)-A[0])/Math.max(1,B[0]-A[0]),0,1),y=by(p.y);
  if(A.length<7){const h=hd(A,B);A[3]=h[0];A[4]=h[1]-A[1];A[5]=h[2];A[6]=h[3]-B[1]}
  if(a.hi==1){A[3]=x;A[4]=y-A[1]}else{A[5]=x;A[6]=y-B[1]}}
 draw()}
function renderTempo(){markK();
 g.setTransform(dpr,0,0,dpr,0,0);g.fillStyle='#14161b';g.fillRect(0,0,W,H);
 const hh=Math.max(1,H-RULER),Z=TP(),t1=(ox+W-KEYW)/px;
 g.font='10px -apple-system,sans-serif';g.textBaseline='middle';g.textAlign='left';
 const st=[1,2,5,10,20,25,50,100,200,500].find(s=>hh/(tv.hi-tv.lo)*s>=30)||500;
 for(let b=Math.ceil(tv.lo/st)*st;b<=tv.hi;b+=st){const y=ty2(b);g.fillStyle='#292d36';g.fillRect(KEYW,y,W-KEYW,1);g.fillStyle='#9aa0ad';g.fillText(b,3,y)}
 let s=snapT();while(s*px<7)s*=2;
 for(let t=Math.floor(ox/px/s)*s;t<=t1;t+=s){g.fillStyle=t%PPQ==0?'#3d4350':'#242830';g.fillRect(KEYW+t*px-ox,RULER,1,hh)}
 for(const b of barsIn(ox/px,t1)){g.fillStyle='#5d6574';g.fillRect(KEYW+b[0]*px-ox,RULER,1,hh)}
 g.strokeStyle='#ffb74d';g.lineWidth=2;g.beginPath();
 for(let x=KEYW;x<=W;x+=2){const y=ty2(bpmAt(tx(x)));x==KEYW?g.moveTo(x,y):g.lineTo(x,y)}g.stroke();
 const A=Z[tsel],B=Z[tsel+1];
 if(A&&B&&A[2]==2){const h=hd(A,B),w=B[0]-A[0];g.strokeStyle='#8a8f9a';g.lineWidth=1;g.setLineDash([3,3]);
  for(let k=0;k<2;k++){const e=k?B:A,x=KEYW+(A[0]+h[k*2]*w)*px-ox,y=ty2(h[k*2+1]);g.beginPath();g.moveTo(KEYW+e[0]*px-ox,ty2(e[1]));g.lineTo(x,y);g.stroke();g.fillStyle='#4fc3f7';g.fillRect(x-6,y-6,12,12)}g.setLineDash([])}
 g.font='9px -apple-system,sans-serif';g.textAlign='center';
 Z.forEach(q=>{const x=KEYW+q[0]*px-ox;if(x<KEYW-10||x>W+10)return;const y=ty2(q[1]),pr=q===tref;g.fillStyle=tset.has(q)?'#fff':'#ff9800';g.beginPath();g.arc(x,y,pr?9:7,0,7);g.fill();g.fillStyle='#111';g.fillText('JLC'[q[2]],x,y+.5)});
 g.textAlign='left';g.font='10px -apple-system,sans-serif';
 if(Z[tsel]){g.fillStyle='#fff';g.fillText(Z[tsel][1].toFixed(1)+' BPM, tick '+Z[tsel][0],KEYW+8,RULER+12)}
 if(tset.size>1){g.fillStyle='#fff';g.fillText(tset.size+' selected',KEYW+8,RULER+26)}
 g.fillStyle='#1e2128';g.fillRect(0,0,W,RULER);let lx=-99;
 for(const b of barsIn(ox/px,t1)){const x=KEYW+b[0]*px-ox,c=b[4];g.fillStyle=c?'#ffb74d':'#9aa0ad';g.fillRect(x,RULER-6,1,6);if(c||x-lx>=34){g.fillText(b[1]+(c?' '+b[2]+'/'+b[3]:''),x+3,RULER/2);lx=x}}
 const cx=KEYW+cur*px-ox;if(cx>=KEYW){g.fillStyle='#4fc3f7';g.fillRect(cx,0,2,H)}
 if(playing){const x=KEYW+pos*px-ox;if(x>=KEYW){g.fillStyle='#fff';g.fillRect(x,0,2,H)}}
 if(act&&act.k=='tbox'){g.strokeStyle='#fff';g.lineWidth=1;g.setLineDash([4,3]);g.strokeRect(act.x,act.y,act.x2-act.x,act.y2-act.y);g.setLineDash([])}
 if(T=='str'&&tset.size)drawStr();
 const sq=sb();g.fillStyle='#ffffff14';g.fillRect(KEYW,H-9,sq.vw,6);g.fillStyle='#ffffff77';g.fillRect(KEYW+sq.x,H-9,sq.L,6)}
function split(){if(!sel.size)return toast('Select notes first');
 const k=Math.max(1,Math.round(+prompt('Ticks per piece (1 = one note per tick)',splitK)||1));splitK=k;
 let tot=0;for(const n of sel)tot+=Math.ceil(n[1]/k);
 if(tot>3e5&&!confirm('This will create '+tot+' notes. Continue?'))return;
 push();const l=selA();S.notes=S.notes.filter(n=>!sel.has(n));sel.clear();
 for(const n of l)for(let o=0;o<n[1];o+=k){const c=[n[0]+o,Math.min(k,n[1]-o),n[2],n[3],n[4]];S.notes.push(c);sel.add(c)}
 draw();toast(tot+' notes')}
function strB(){let a=1e12,b=-1e12;for(const n of strItems()){if(n[0]<a)a=n[0];const e=TMODE?n[0]:n[0]+n[1];if(e>b)b=e}return[a,b]}
function strSync(){if(T!='str'||!strItems().length)return;
 if(isY()){const E=selV();$('#sS').value=+E.lo.toFixed(2);$('#sE').value=+E.hi.toFixed(2);return}
 const[a,b]=strB();$('#sS').value=a;$('#sE').value=b}
function drawStr(){const[a,b]=strB(),E=selV(),xa=KEYW+a*px-ox,xb=KEYW+b*px-ox,yt=vY(E.hi),yb=vY(E.lo),my=(H+RULER)/2,xm=(xa+xb)/2;
 g.fillStyle='rgba(79,195,247,.12)';g.fillRect(xa,Math.min(yt,yb),Math.max(1,xb-xa),Math.abs(yb-yt));
 g.fillStyle='#4fc3f7';
 if(isY()){
  g.fillRect(xa-16,yt-1.5,xb-xa+32,3);g.fillRect(xa-16,yb-1.5,xb-xa+32,3);
  g.font='bold 11px sans-serif';g.textBaseline='middle';g.textAlign='center';
  [yt,yb].forEach((y,i)=>{g.fillStyle='#4fc3f7';g.fillRect(xm-14,y-7,28,14);g.fillStyle='#111';g.beginPath();
   if(i){g.moveTo(xm-6,y-3);g.lineTo(xm+6,y-3);g.lineTo(xm,y+4)}else{g.moveTo(xm-6,y+3);g.lineTo(xm+6,y+3);g.lineTo(xm,y-4)}g.fill()});
 }else{
  g.fillRect(xa-1.5,RULER,3,H-RULER);g.fillRect(xb-1.5,RULER,3,H-RULER);
  g.font='bold 16px sans-serif';g.textBaseline='middle';g.textAlign='center';
  [xa,xb].forEach((x,i)=>{g.fillStyle='#4fc3f7';g.fillRect(x-12,my-24,24,48);g.fillStyle='#111';g.beginPath();
   if(i){g.moveTo(x-3,my-6);g.lineTo(x-3,my+6);g.lineTo(x+4,my)}else{g.moveTo(x+3,my-6);g.lineTo(x+3,my+6);g.lineTo(x-4,my)}g.fill()});
 }
 g.textAlign='left'}
function strBegin(ax){const l=strItems(),o=l.map(n=>n.slice()),Y=ax=='y';let os,oe;
 if(Y){const E=selV();os=E.lo;oe=E.hi}
 else{os=1e12;oe=-1e12;for(const n of o){if(n[0]<os)os=n[0];const e=TMODE?n[0]:n[0]+n[1];if(e>oe)oe=e}}
 const st=new Set(o.map(n=>Y?n[TMODE?1:2]:n[0]));
 return{l,o,os,oe,m:Math.max(2,st.size),ns:os,ne:oe,ax:Y?'y':'x'}}
function strApply(a){const R=STR.R,lam=STR.k&&R!=1?Math.log(R)/(1-1/a.m):0,den=1-Math.exp(-lam),span=Math.max(1e-9,a.oe-a.os),Y=a.ax=='y';
 const f=t=>{const u=clamp((t-a.os)/span,0,1);return a.ns+(a.ne-a.ns)*(lam?(1-Math.exp(-lam*u))/den:u)};
 a.l.forEach((n,i)=>{const o=a.o[i];
  if(Y){
   if(TMODE){const v=f(o[1]),k=(f(o[1]+.01)-v)/.01;n[1]=rb(v);if(o.length>4){n[4]=o[4]*k;n[6]=o[6]*k}}
   else{n[0]=o[0];n[1]=o[1];n[2]=clamp(Math.round(f(o[2])),0,127)}
   return}
  if(TMODE){n[0]=Math.max(0,Math.round(f(o[0])));n[1]=o[1];if(o.length>4){n[4]=o[4];n[6]=o[6]}}
  else{const x=f(o[0]),y=f(o[0]+o[1]);
   if(STR.scale){n[0]=Math.max(0,Math.round(Math.min(x,y)));n[1]=Math.max(1,Math.round(Math.max(x,y))-n[0])}
   else{n[0]=Math.max(0,Math.round(x));n[1]=o[1]}
   n[2]=o[2]}
 })}
function sfParse(ab){const dv=new DataView(ab),u8=new Uint8Array(ab),ck={};
 const tag=o=>String.fromCharCode(u8[o],u8[o+1],u8[o+2],u8[o+3]);
 (function walk(o,e){while(o+8<=e){const id=tag(o),n=dv.getUint32(o+4,true);if(id=='LIST')walk(o+12,o+8+n);else ck[id]=[o+8,n];o+=8+n+(n&1)}})(12,ab.byteLength);
 const rd=(id,sz,f)=>{const r=[];if(ck[id])for(let i=0;i<ck[id][1]/sz;i++)r.push(f(ck[id][0]+i*sz));return r};
 const nm=o=>{let s='';for(let i=0;i<20&&u8[o+i];i++)s+=String.fromCharCode(u8[o+i]);return s};
 const w=o=>dv.getUint16(o,true),gen=o=>[w(o),dv.getInt16(o+2,true),u8[o+2],u8[o+3]];
 if(!ck.smpl||!ck.phdr)throw new Error('bad sf2');
 SF={sm:new Int16Array(ab,ck.smpl[0],ck.smpl[1]>>1),zc:new Map(),
  ph:rd('phdr',38,o=>({n:nm(o),p:w(o+20),b:w(o+22),z:w(o+24)})),pb:rd('pbag',4,w),pg:rd('pgen',4,gen),
  ins:rd('inst',22,o=>w(o+20)),ib:rd('ibag',4,w),ig:rd('igen',4,gen),
  sh:rd('shdr',46,o=>({s:dv.getUint32(o+20,true),e:dv.getUint32(o+24,true),ls:dv.getUint32(o+28,true),le:dv.getUint32(o+32,true),r:dv.getUint32(o+36,true),k:u8[o+40],c:dv.getInt8(o+41)}))};
 sfBuf.clear()}
function sfZ(bank,num){if(!SF)return null;const key=bank*256+num;if(SF.zc.has(key))return SF.zc.get(key);
 const i=SF.ph.findIndex((x,j)=>j<SF.ph.length-1&&x.b==bank&&x.p==num);let out=null;
 if(i>=0){out=[];for(let b=SF.ph[i].z;b<SF.ph[i+1].z;b++){let inst=null;const r={lo:0,hi:127,vlo:0,vhi:127};
  for(let j=SF.pb[b];j<SF.pb[b+1];j++){const[op,v,lo,hi]=SF.pg[j];if(op==41)inst=v;else if(op==43){r.lo=lo;r.hi=hi}else if(op==44){r.vlo=lo;r.vhi=hi}}
  if(inst==null)continue;let glob={};
  for(let k=SF.ins[inst];k<SF.ins[inst+1];k++){const g={...glob};
   for(let j=SF.ib[k];j<SF.ib[k+1];j++){const[op,v,lo,hi]=SF.ig[j];if(op==43){g.lo=lo;g.hi=hi}else if(op==44){g.vlo=lo;g.vhi=hi}else g[op]=v}
   if(g[53]==null){glob=g;continue}
   out.push({lo:Math.max(r.lo,g.lo==null?0:g.lo),hi:Math.min(r.hi,g.hi==null?127:g.hi),vlo:Math.max(r.vlo,g.vlo==null?0:g.vlo),vhi:Math.min(r.vhi,g.vhi==null?127:g.vhi),s:g[53],root:g[58]>=0?g[58]:null,tune:(g[51]||0)*100+(g[52]||0),loop:((g[54]||0)&1)==1})}}}
 SF.zc.set(key,out);return out}
function sfPlay(p,v,c,t,d){const z=sfZ(c==9?128:0,S.ch[c].prog)||sfZ(0,S.ch[c].prog);if(!z)return null;
 const tt=Math.max(t,ac.currentTime);let first=null,n=0;
 for(const q of z){if(p<q.lo||p>q.hi||v<q.vlo||v>q.vhi||n>=2)continue;const h=SF.sh[q.s];let b=sfBuf.get(q.s);
  if(!b){const L=h.e-h.s;if(L<2)continue;b=ac.createBuffer(1,L,clamp(h.r,8000,96000));const D=b.getChannelData(0);for(let i=0;i<L;i++)D[i]=SF.sm[h.s+i]/32768;sfBuf.set(q.s,b);if(sfBuf.size>48)sfBuf.delete(sfBuf.keys().next().value)}
  n++;const s=ac.createBufferSource(),gn=ac.createGain();s.buffer=b;s.playbackRate.value=2**((p-(q.root!=null?q.root:h.k==255?60:h.k))/12+(q.tune+h.c)/1200);
  if(q.loop){s.loop=true;s.loopStart=(h.ls-h.s)/h.r;s.loopEnd=(h.le-h.s)/h.r}
  gn.gain.setValueAtTime(Math.max(v/127*.6*S.ch[c].vol/127,1e-4),tt);
  if(q.loop){gn.gain.setTargetAtTime(0,tt+d,.07);s.stop(tt+d+.5)}
  s.connect(gn);gn.connect(ac.destination);s.start(tt);first=first||s}
 return first}
const LONGD=7680;let IXDirty=1,IXLong=[],IXMax=0;
function reindex(){const N=S.notes;let ok=true;for(let i=1;i<N.length;i++)if(N[i][0]<N[i-1][0]){ok=false;break}
 if(!ok)N.sort((a,b)=>a[0]-b[0]);IXLong=[];IXMax=0;let me=0;
 for(const n of N){const e=n[0]+n[1];if(e>me)me=e;if(n[1]>LONGD)IXLong.push(n);else if(n[1]>IXMax)IXMax=n[1]}
 ME=me;IXDirty=0}
function vis(t0,t1,fn){const N=S.notes;
 if(IXDirty){for(const n of N)if(n[0]<=t1&&n[0]+n[1]>=t0)fn(n);return}
 let lo=0,hi=N.length;const k=t0-IXMax;while(lo<hi){const m=(lo+hi)>>1;if(N[m][0]<k)lo=m+1;else hi=m}
 for(let i=lo;i<N.length;i++){const n=N[i];if(n[0]>t1)break;if(n[1]<=LONGD&&n[0]+n[1]>=t0)fn(n)}
 for(const n of IXLong)if(n[0]<=t1&&n[0]+n[1]>=t0)fn(n)}
function visList(t0,t1){const a=[];vis(t0,t1,n=>a.push(n));return a}
function expBody(notes){const m=new TextEncoder().encode(JSON.stringify({bpm:S.bpm,ppq:PPQ,channels:S.ch,ts:TS(),tempo:TP(),tstep:tdet})),pad=(4-m.length%4)%4,h=new DataView(new ArrayBuffer(4));h.setUint32(0,m.length+pad);return new Blob([h,m,new Uint8Array(pad).fill(32),pk(notes)])}
/* binary project file: 'BMS' + version byte, meta JSON, delta-coded notes (legacy JSON still imports) */
const isBMS=ab=>{const d=new Uint8Array(ab,0,4);return d[0]==66&&d[1]==77&&d[2]==83&&d[3]==1};
function encProj(){if(IXDirty)reindex();
 const meta=new TextEncoder().encode(JSON.stringify({v:3,bpm:S.bpm,ts:TS(),tempo:TP(),lock:LK(),ch:S.ch}));
 let b=new Uint8Array(1<<16),n=0;
 const room=k=>{if(n+k>b.length){const c=new Uint8Array(Math.max(b.length*2,n+k));c.set(b.subarray(0,n));b=c}};
 const u8=v=>{room(1);b[n++]=v&255};
 const vi=v=>{room(10);v=Math.max(0,Math.floor(v));do{let x=v%128;v=Math.floor(v/128);if(v)x|=128;b[n++]=x}while(v)};
 const u32=v=>{room(4);b[n++]=v>>>24&255;b[n++]=v>>>16&255;b[n++]=v>>>8&255;b[n++]=v&255};
 room(3);b[n++]=66;b[n++]=77;b[n++]=83;u8(1);
 u32(meta.length);room(meta.length);b.set(meta,n);n+=meta.length;
 const N=S.notes;vi(N.length);let prev=0;
 for(const q of N){const s0=Math.max(0,Math.round(q[0]));vi(s0-prev);prev=s0;vi(Math.round(q[1]));u8(q[2]);u8(q[3]);u8(q[4])}
 return b.slice(0,n)}
function decProj(ab){const d=new Uint8Array(ab);let i=4;
 const u32=()=>{const v=(d[i]<<24|d[i+1]<<16|d[i+2]<<8|d[i+3])>>>0;i+=4;return v};
 const vi=()=>{let v=0,m=1,x;do{x=d[i++];if(x===undefined)throw new Error('truncated');v+=(x&127)*m;m*=128}while(x&128);return v};
 const ml=u32(),j=JSON.parse(new TextDecoder().decode(d.subarray(i,i+ml)));i+=ml;
 const cnt=vi(),notes=new Array(cnt);let s=0;
 for(let k=0;k<cnt;k++){s+=vi();const du=vi();if(i+3>d.length)throw new Error('truncated');notes[k]=[s,du,d[i],d[i+1],d[i+2]];i+=3}
 j.notes=notes;return j}

/* transform core: one code path for selected notes (sel) and selected tempo points (tset) */
const strItems=()=>TMODE?[...tset]:selA();
function P0(){if(TMODE)tpush();else push()}
function selV(){let lo=1e9,hi=-1e9;for(const n of strItems()){const v=TMODE?n[1]:n[2];if(v<lo)lo=v;if(v>hi)hi=v}return{lo:lo-.5,hi:hi+.5}}
const vY=v=>TMODE?ty2(v):RULER+(127.5-v)*rh-oy;
const yV=y=>TMODE?by(y):127.5-(y-RULER+oy)/rh;
const isY=()=>STR.ax=='y';
function applyAx(){document.body.classList.toggle('ay',isY());$('#sAx').textContent=isY()?'Y axis':'X axis';$('#sSl').textContent=isY()?'Lo':'S';$('#sEl').textContent=isY()?'Hi':'E';strSync();draw()}
function xfDown(p){
 if(T!='str'||!strItems().length)return false;
 const[a,b]=strB(),xa=KEYW+a*px-ox,xb=KEYW+b*px-ox,E=selV(),yt=vY(E.hi),yb=vY(E.lo);
 if(isY()){
  if(p.x<xa-16||p.x>xb+16||Math.min(Math.abs(p.y-yt),Math.abs(p.y-yb))>=16)return false;
  const top=Math.abs(p.y-yt)<=Math.abs(p.y-yb);
  P0();act={k:'str',h:!TMODE,ax:'y',side:top?1:0,a:strBegin('y')};return true}
 if(Math.min(Math.abs(p.x-xa),Math.abs(p.x-xb))>=24)return false;
 P0();act={k:'str',h:!TMODE,ax:'x',side:Math.abs(p.x-xa)<=Math.abs(p.x-xb)?0:1,a:strBegin('x')};return true}
function tsortKeep(){const Z=TP();Z.sort((x,y)=>x[0]-y[0]);tsel=Z.indexOf(tref)}
/* rotation unit: one semitone (notes) or one BPM (tempo) of height = 4*PPQ * N / D ticks, e.g. 1/16 = 120 ticks */
function unitT(){return 4*PPQ*(Math.max(1,Math.round(+$('#rN').value))||1)/(+$('#rD').value||16)}
function rotSel(cw){
 if(!strItems().length)return toast('Select first');
 if(TMODE)return rotT(cw);
 push();const L=selA(),A=unitT();let a0=1e12,b0=-1e12,lo=1e9,hi=-1e9;
 for(const n of L){if(n[0]<a0)a0=n[0];if(n[0]+n[1]>b0)b0=n[0]+n[1];if(n[2]<lo)lo=n[2];if(n[2]>hi)hi=n[2]}
 const tc=(a0+b0)/2,pc=(lo+hi)/2;let cl=0;
 for(const n of L){const t=n[0]+n[1]/2,p=n[2];let t2,p2;
  if(cw){t2=tc+A*(p-pc);p2=pc-(t-tc)/A}else{t2=tc-A*(p-pc);p2=pc+(t-tc)/A}
  n[0]=Math.max(0,Math.round(t2-n[1]/2));const pr=Math.round(p2);if(pr<0||pr>127)cl++;n[2]=clamp(pr,0,127)}
 IXDirty=1;draw();toast('Rotated, semitone = 1/'+$('#rD').value+'x'+$('#rN').value+(cl?' ('+cl+' clamped)':''))}
function rotT(cw){
 tpush();const L=[...tset],Z=TP(),A=unitT();let a0=1e12,b0=-1e12,lo=1e9,hi=-1e9;
 for(const q of L){if(q[0]<a0)a0=q[0];if(q[0]>b0)b0=q[0];if(q[1]<lo)lo=q[1];if(q[1]>hi)hi=q[1]}
 const tc=(a0+b0)/2,bc=(lo+hi)/2;
 for(const q of L){const t=q[0],b=q[1];let t2,b2;
  if(cw){t2=tc+A*(b-bc);b2=bc-(t-tc)/A}else{t2=tc-A*(b-bc);b2=bc+(t-tc)/A}
  q[0]=Math.max(0,Math.round(t2));q[1]=rb(b2);if(q[2]==2&&q.length>3)q.length=3}
 tsortKeep();syncB();draw();toast('Rotated')}
/* velocity lane */
let vl=null;
function setV(e){const x=e.offsetX,v=clamp(Math.round((VH-e.offsetY)/(VH-8)*127),1,127),lo=Math.min(vl.x,x)-5,hi=Math.max(vl.x,x)+5;vl.x=x;
 const a0=tx(lo),a1=tx(hi);vis(a0,a1,n=>{if(n[0]>=a0&&n[0]<=a1&&(!sel.size||sel.has(n))&&usable(n))n[3]=v});draw()}
vc.onpointerdown=e=>{vc.setPointerCapture(e.pointerId);const d0=IXDirty;push();IXDirty=d0;vl={x:e.offsetX};setV(e)};
vc.onpointermove=e=>{if(vl)setV(e)};vc.onpointerup=vc.onpointercancel=()=>{vl=null};
$('#vsl').onpointerdown=()=>{if(sel.size)push()};
$('#vsl').oninput=e=>{vel=+e.target.value;$('#vv').textContent=vel;if(sel.size)sel.forEach(n=>n[3]=vel);draw()};
/* audio */
function tone(p,v,c,t,d){if((S.ch[c].smp|0)==4&&SF){const r=sfPlay(p,v,c,t,d);if(r)return r}const sm=smp[(S.ch[c].smp|0)-1],o=sm?ac.createBufferSource():ac.createOscillator(),gn=ac.createGain(),tt=Math.max(t,ac.currentTime);
 if(sm){o.buffer=sm.buf;o.playbackRate.value=2**((p-sm.root)/12)}else{o.type=c==9?'square':'triangle';o.frequency.value=440*2**((p-69)/12)}
 gn.gain.setValueAtTime(Math.max(v/127*(sm?.5:.15)*S.ch[c].vol/127,1e-4),tt);gn.gain.exponentialRampToValueAtTime(1e-4,tt+d);
 o.connect(gn);gn.connect(ac.destination);o.start(tt);o.stop(tt+d+.02);return o}
const beep=(p,v,c)=>{if(ac)tone(p,v,c,ac.currentTime,.18)};
['touchend','click','pointerup'].forEach(k=>document.addEventListener(k,()=>{ac=ac||new(window.AudioContext||window.webkitAudioContext)();if(ac.state!='running')ac.resume()},{passive:true}));
function play(){ac=ac||new(window.AudioContext||window.webkitAudioContext)();ac.resume();
 if(IXDirty)reindex();sorted=S.ch.some((c,i)=>!eff(i))?S.notes.filter(n=>eff(n[4])):S.notes;if(!sorted.length)return toast('No notes to play');
 startTick=cur;idx=0;while(idx<sorted.length&&sorted[idx][0]<startTick)idx++;endT=sorted.reduce((a,n)=>Math.max(a,n[0]+n[1]),0);
 TA=null;if(TP().length)buildT(endT+4*PPQ);base=secAt(startTick);t0=ac.currentTime+.05;pos=cur;playing=1;$('#bPlay').innerHTML='&#10074;&#10074;';loop()}
function stop(){playing=0;$('#bPlay').innerHTML='&#9654;';draw()}
function loop(){if(!playing)return;const el=base+ac.currentTime-t0;pos=tickAt(el);const lim=tickAt(el+.2);
 const due=[];while(idx<sorted.length&&sorted[idx][0]<lim)due.push(sorted[idx++]);
 if(due.length>VOICES)due.sort((a,b)=>b[3]-a[3]).length=VOICES;
 for(const n of due)voice(n,t0+secAt(n[0])-base,clamp(secAt(n[0]+n[1])-secAt(n[0]),.06,1.5));
 const x=KEYW+pos*px-ox;if(x>W-30||x<KEYW)ox=Math.max(0,pos*px-30);
 if(pos>endT+PPQ/2){stop();return}
 draw();requestAnimationFrame(loop)}
/* channel chips + rack */
function chips(){$('#chips').innerHTML=S.ch.map((c,i)=>`<button class="chip${i==ach&&!TMODE?' on':''}${eff(i)?'':' m'}${LK()[i]?' lk':''}" style="--c:${COLORS[i]}" data-i=${i}>${i+1}</button>`).join('')+`<button class="chip${TMODE?' on':''}" style="--c:#ff9800" data-i=t>&#9833;</button>`}
$('#chips').onclick=e=>{const b=e.target.closest('.chip');if(!b)return;if(b.dataset.i=='t')return tmode(!TMODE);const ex=TMODE;if(ex)tmode(0);const i=+b.dataset.i;if(i==ach&&sel.size&&!ex)toCh();ach=i;chips();renderRack();draw()};
function renderRack(){$('#rl').innerHTML=S.ch.map((c,i)=>`<div class="rr${i==ach?' on':''}" data-i=${i}><b class=led data-a=m style="background:${c.mute?'#3a3e48':COLORS[i]}"></b><span class=nm data-a=s style="color:${COLORS[i]}">${i+1} ${c.name}</span><input type=number min=0 max=127 value="${c.prog}" data-a=p><input type=range min=0 max=127 value="${c.vol}" data-a=v><select data-a=sm>${['Synth','S1','S2','S3','SF2'].map((x,j)=>`<option value=${j}${(c.smp|0)==j?' selected':''}>${x}`).join('')}</select><button data-a=o class="${c.solo?'on':''}">S</button></div>`).join('')+`<div class="rr${TMODE?' on':''}" data-i=t><b class=led data-a=T style="background:#ff9800"></b><span class=nm data-a=T style="color:#ff9800">Tempo</span><span style="flex:1;font-size:11px;color:#9aa0ad">detail (ticks)</span><input type=number min=1 max=480 value=${tdet} data-a=td></div>`}
$('#rl').onclick=e=>{const t=e.target,row=t.closest('.rr');if(!row)return;const i=+row.dataset.i,a=t.dataset.a;
 if(a=='T')return tmode(!TMODE);if(a=='m')S.ch[i].mute^=1;else if(a=='o')S.ch[i].solo^=1;else if(a=='s')ach=i;else return;chips();renderRack();draw()};
$('#rl').oninput=e=>{const t=e.target,row=t.closest('.rr');if(t.dataset.a=='td')tdet=clamp(+t.value||15,1,480);else if(row)S.ch[+row.dataset.i][{p:'prog',v:'vol',sm:'smp'}[t.dataset.a]]=+t.value;autosave()};
$('#rkx').onclick=()=>$('#rk').classList.add('hide');
/* file ops */
async function exp(){toast('Building MIDI...');const notes=S.notes.filter(n=>eff(n[4]));
 try{const r=await fetch('/export',{method:'POST',body:expBody(notes)});if(!r.ok)throw new Error(await r.text());
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([await r.arrayBuffer()],{type:'application/octet-stream'}));a.download='blackmidi.mid';a.click();const te=+r.headers.get('X-Tempo-Events')||0,sp=+r.headers.get('X-Tempo-Step')||tdet;toast(notes.length+' notes'+(te?', '+te+' tempo events':'')+' exported');if(sp>tdet)alert('Tempo curves were very dense, so detail was raised to '+sp+' ticks per sample to keep the file small.')}
 catch(e){alert('Export failed: '+e.message)}}
async function saveP(){try{await fetch('/save',{method:'POST',body:JSON.stringify(S)});toast('Saved')}catch(e){toast('Save failed')}}
async function loadP(){try{const r=await fetch('/load');if(!r.ok)return toast('No saved project');S=await r.json();IXDirty=1;sel.clear();tset=new Set();tref=null;hist=[];redo=[];$('#bpm').value=S.bpm;chips();renderRack();draw();toast('Loaded')}catch(e){toast('Load failed')}}
$('#img').onchange=async e=>{const f=e.target.files[0];e.target.value='';if(!f)return;
 const cols=clamp(+prompt('Image width in note columns',96)||96,8,512),im=await createImageBitmap(f),h=clamp(Math.round(cols*im.height/im.width),1,128);
 const cn=document.createElement('canvas');cn.width=cols;cn.height=h;const c=cn.getContext('2d');c.drawImage(im,0,0,cols,h);const d=c.getImageData(0,0,cols,h).data;
 push();sel.clear();const s=snapT(),p0=Math.round((128-h)/2);
 for(let y=0;y<h;y++)for(let x=0;x<cols;x++){const i=(y*cols+x)*4,r=d[i],gr=d[i+1],b=d[i+2],l=(.3*r+.59*gr+.11*b)/255;if(d[i+3]<128||l<.2)continue;
  let best=0,bd=1e9;PAL.forEach((k,j)=>{if(LK()[j])return;const q=(k[0]-r)**2+(k[1]-gr)**2+(k[2]-b)**2;if(q<bd){bd=q;best=j}});
  if(LK()[best])continue;const n=[cur+Math.round(x*s),Math.max(1,Math.round(s)),127-p0-y,Math.round(30+97*l),best];S.notes.push(n);sel.add(n)}
 draw();toast(sel.size+' notes from image')};
/* wiring */
const M={exp,save:saveP,load:loadP,img:()=>$('#img').click(),all:()=>{sel=new Set(S.notes.filter(usable));draw()},
 clr:()=>{if(confirm('Delete ALL notes?')){push();S.notes=[];sel.clear();draw()}},o1:()=>tr(12),o2:()=>tr(-12),fh,fv,
 gh:()=>{ghost^=1;toast(ghost?'Only active channel is editable':'All channels editable');draw()}};
function dl(b,n){const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download=n;a.click()}
function load2(j){IXDirty=1;tset=new Set();tref=null;S={bpm:j.bpm||120,notes:j.notes,ch:j.ch&&j.ch.length==16?j.ch:mkch(),ts:j.ts||[[0,4,4]],tempo:j.tempo||[],lock:j.lock||Array(16).fill(0)};sel.clear();hist=[];redo=[];$('#bpm').value=S.bpm;chips();renderRack();draw()}
Object.assign(M,{mi:()=>$('#fm').click(),ji:()=>$('#fj').click(),sm:()=>$('#fa').click(),
 jx:()=>dl(new Blob([encProj()],{type:'application/octet-stream'}),'blackmidi_project.bms'),
 kp:()=>{keep^=1;toast(keep?'Paste keeps original channels':'Paste goes to the current channel')},
 vox:()=>{const v=+prompt('Max preview voices (0 = unlimited)',VOICES>=1e9?0:VOICES);VOICES=v>0?clamp(v,4,100000):1e9;toast(VOICES>=1e9?'Voice limit off':'Voice limit '+VOICES)},
 ts:()=>{const a=TS();let bar=[0,1];for(const b of barsIn(0,cur))bar=b;
  const r=prompt('Time signature from bar '+bar[1]+' on (e.g. 7/8). Numerator up to 255, denominator 1-128 (power of 2)','4/4');if(!r)return;
  const m=r.match(/^\s*(\d+)\s*\/\s*(\d+)\s*$/);if(!m)return toast('Use the form 7/8');
  let nu=+m[1],de=+m[2];if(nu<1||de<1||de>128||(de&(de-1)))return toast('Denominator must be 1, 2, 4, 8, 16, 32, 64 or 128');
  if(nu>255){nu=255;toast('Numerator capped at 255')}
  const t=bar[0],i=a.findIndex(x=>x[0]==t);if(i>=0)a[i]=[t,nu,de];else{a.push([t,nu,de]);a.sort((x,y)=>x[0]-y[0])}
  S.ts=a.filter((x,j)=>j==0||x[1]!=a[j-1][1]||x[2]!=a[j-1][2]);draw()}});
document.querySelectorAll('[data-z]').forEach(b=>b.onclick=()=>{const z=b.dataset.z,f=z[1]=='i'?1.4:1/1.4,cx=(W+KEYW)/2,cy=(H+RULER)/2;
 if(z[0]=='x'){const t=(cx-KEYW+ox)/px;px=clamp(px*f,.004,4);ox=Math.max(0,t*px-(cx-KEYW))}else if(TMODE){const m=(tv.hi+tv.lo)/2,s=(tv.hi-tv.lo)/2/f;tv={lo:Math.max(0,m-s),hi:m+s}}else{const r=(cy-RULER+oy)/rh;rh=clamp(rh*f,3,48);oy=clampY(r*rh-(cy-RULER))}draw()});
$('#vx').onclick=()=>{document.body.classList.toggle('xv');size()};
$('#fj').onchange=async e=>{const f=e.target.files[0];e.target.value='';if(!f)return;try{const ab=await f.arrayBuffer();const j=isBMS(ab)?decProj(ab):JSON.parse(new TextDecoder().decode(ab));if(!Array.isArray(j.notes))throw 0;load2(j);toast('Project loaded')}catch(x){toast('Not a Black MIDI project file')}};

$('#fm').onchange=async e=>{const f=e.target.files[0];e.target.value='';if(!f)return;toast('Reading MIDI...');
 try{const r=await fetch('/import',{method:'POST',body:f});if(!r.ok)throw new Error(await r.text());const ab=await r.arrayBuffer(),ml=new DataView(ab).getUint32(0),j=JSON.parse(new TextDecoder().decode(new Uint8Array(ab,4,ml))),A=new Int32Array(ab,4+ml),N=A.length/5;
  let kc=null;
  if(N>3e5){const cnt=Array(16).fill(0);for(let i=4;i<A.length;i+=5)cnt[A[i]]++;
   const q=prompt(N+' notes is heavy for a phone.\nPer channel: '+cnt.map((c,i)=>(i+1)+':'+c).join(' ')+'\nChannels to import (e.g. 1-4,10; blank = all)','');
   if(q===null)return;if(q.trim()){kc=new Set();for(const part of q.split(',')){const m=part.match(/^\s*(\d+)\s*(?:-\s*(\d+))?\s*$/);if(m)for(let c=+m[1];c<=+(m[2]||m[1]);c++)kc.add(c-1)}}}
  j.notes=[];for(let i=0;i<A.length;i+=5)if(!kc||kc.has(A[i+4]))j.notes.push([A[i],A[i+1],A[i+2],A[i+3],A[i+4]]);
  if(!j.notes.length)return toast('No notes to import');
  if(0){const q=prompt(j.notes.length+' notes is heavy for a phone. Channels to import (e.g. 1-4,10; blank = all)','');
  if(q===null)return;if(q.trim()){const kc=new Set();for(const part of q.split(',')){const m=part.match(/^\s*(\d+)\s*(?:-\s*(\d+))?\s*$/);if(m)for(let c=+m[1];c<=+(m[2]||m[1]);c++)kc.add(c-1)}
   j.notes=j.notes.filter(n=>kc.has(n[4]));if(!j.notes.length)return toast('No notes on those channels')}}
  push();S.notes=j.notes;S.bpm=j.bpm;S.ts=j.ts;S.tempo=j.tempo||[];tsel=-1;tset=new Set();tref=null;j.ch.forEach((c,i)=>{S.ch[i].prog=c.prog;S.ch[i].vol=c.vol});sel.clear();cur=0;ox=0;$('#bpm').value=Math.round(S.bpm);chips();renderRack();draw();toast(j.notes.length+' notes imported')}
 catch(x){alert('Import failed: '+x.message)}};
$('#fa').onchange=async e=>{const f=e.target.files[0];e.target.value='';if(!f)return;
 const sl=clamp(+prompt('Store in sample slot (1-3)',1)||1,1,3),root=clamp(+prompt('Root note as MIDI number (60 = C5)',60)||60,0,127);
 try{ac=ac||new(window.AudioContext||window.webkitAudioContext)();smp[sl-1]={buf:await ac.decodeAudioData(await f.arrayBuffer()),root};toast('Sample '+sl+' loaded: '+f.name);renderRack()}catch(x){toast('Could not decode that audio file')}};
document.querySelectorAll('[data-k]').forEach(b=>b.onclick=()=>{const k=+b.dataset.k;tdef=k;if(tset.size){tpush();tset.forEach(q=>q[2]=k)}draw()});
$('#tdel').onclick=()=>{if(!tset.size)return toast('Select tempo points first');const Z=TP();tpush();for(let i=Z.length-1;i>=0;i--)if(tset.has(Z[i]))Z.splice(i,1);tset=new Set();tref=null;tsel=-1;draw()};
$('#tall').onclick=()=>{const Z=TP();tset=new Set(Z);tref=Z[0]||null;tsel=Z.length?0:-1;syncB();draw()};
$('#tclr').onclick=()=>{const Z=TP();if(!Z.length)return toast('No tempo points');if(!confirm('Delete ALL tempo points?'))return;tpush();Z.length=0;tset=new Set();tref=null;tsel=-1;draw()};

$('#tfit').onclick=()=>{fitT();draw()};
$('#rCW').onclick=()=>rotSel(1);$('#rCCW').onclick=()=>rotSel(0);
$('#rD').innerHTML=[...$('#snap').options].map(o=>o.text.match(/^1\/(\d+)/)).filter(Boolean).map(m=>'<option value='+m[1]+'>/'+m[1]).join('');$('#rD').value=16;
$('#sAx').onclick=()=>{STR.ax=isY()?'x':'y';applyAx()};
M.split=split;M.sf=()=>$('#fs').click();
$('#sK').onclick=()=>{STR.k^=1;$('#sK').textContent=STR.k?'Funnel':'Linear';$('#sR').style.display=STR.k?'':'none'};
$('#sR').onchange=e=>{STR.R=clamp(+e.target.value||1,.01,1000);e.target.value=STR.R};
$('#sL').onclick=()=>{STR.scale^=1;$('#sL').textContent=STR.scale?'Len: scale':'Len: keep'};
$('#sA').onclick=()=>{if(!strItems().length)return toast('Select first');const Y=isY(),a=strBegin(Y?'y':'x');
 if(Y){a.ns=+$('#sS').value;a.ne=+$('#sE').value;if(!isFinite(a.ns)||!isFinite(a.ne)||a.ns==a.ne)return toast('Lo and Hi must differ')}
 else{a.ns=Math.max(0,Math.round(+$('#sS').value));a.ne=Math.max(0,Math.round(+$('#sE').value));if(a.ne==a.ns)a.ne++}
 P0();strApply(a);strSync();draw()};
$('#fs').onchange=async e=>{const f=e.target.files[0];e.target.value='';if(!f)return;toast('Reading SoundFont...');
 try{sfParse(await f.arrayBuffer());toast('SoundFont loaded: '+SF.ph.length+' presets');fetch('/sf2',{method:'POST',body:f}).catch(()=>{})}
 catch(x){toast('Could not read that SoundFont')}};
function renderEx(){$('#exl').innerHTML=S.ch.map((c,i)=>`<button class="chip${LK()[i]?' on lk':''}" style="--c:${COLORS[i]}" data-i=${i}>${i+1}</button>`).join('')}
function exDone(){sel=new Set([...sel].filter(usable));renderEx();chips();draw()}
$('#exl').onclick=e=>{const b=e.target.closest('.chip');if(!b)return;LK()[+b.dataset.i]^=1;exDone()};
$('#exn').onclick=()=>{LK().fill(0);exDone()};
$('#exi').onclick=()=>{S.lock=LK().map(x=>x?0:1);exDone()};
$('#exx').onclick=()=>$('#exs').classList.add('hide');
M.ex=()=>{$('#exs').classList.remove('hide');renderEx()};
$('#menu').onclick=e=>{const m=e.target.dataset.m;if(!m)return;if(M[m])M[m]();if(m!='gh')$('#menu').classList.add('hide')};
const E={copy,cut,paste,dup,del:delSel,u:()=>tr(1),d:()=>tr(-1),c:toCh};
document.querySelectorAll('[data-e]').forEach(b=>b.onclick=()=>E[b.dataset.e]());
document.querySelectorAll('[data-t]').forEach(b=>b.onclick=()=>{T=b.dataset.t;document.body.classList.toggle('stm',T=='str');setTimeout(strSync,0);document.querySelectorAll('[data-t]').forEach(x=>x.classList.toggle('on',x==b))});
$('#bPlay').onclick=()=>playing?stop():play();
$('#bStop').onclick=()=>{if(playing)stop();else{cur=0;ox=0;draw()}};
$('#bUndo').onclick=()=>TMODE?tUndo():undo();$('#bRedo').onclick=()=>TMODE?tRedo():redoF();
$('#bRack').onclick=()=>{$('#menu').classList.add('hide');$('#rk').classList.toggle('hide');renderRack()};
$('#bMenu').onclick=()=>{$('#rk').classList.add('hide');$('#menu').classList.toggle('hide')};
$('#bpm').onchange=e=>{let v=clamp(+e.target.value||120,1,999);
 if(TMODE&&tsel>=0){tpush();TP()[tsel][1]=v}else{v=clamp(v,20,999);S.bpm=v;if(TP().length)TP()[0][1]=v}
 e.target.value=v;draw()};
$('#snap').onchange=draw;
$('#bpm').value=S.bpm;chips();renderRack();new ResizeObserver(size).observe($('#wrap'));new ResizeObserver(size).observe($('#vw'));size();
fetch('/sf2').then(r=>r.ok?r.arrayBuffer():0).then(b=>b&&sfParse(b)).catch(()=>{});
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
