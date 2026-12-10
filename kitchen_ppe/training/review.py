"""Review auto-labelled frames in the browser before fine-tuning (plan §5, step 2).

    python -m kitchen_ppe.training.review --session 2026-12-09      # http://127.0.0.1:8310

Shows each frame autolabel.py kept, with its boxes. Click a box to remove it (click again to bring
it back), D drops the whole frame, Enter or the right arrow keeps it and moves on, the left arrow
goes back. Every decision is saved at once to site/labelled/<session>/review.json, so the review
can stop and resume; the label files themselves are never changed - the dataset builder applies
the review.
"""
from __future__ import annotations

import argparse
import json
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
SITE = HERE / "site" / "labelled"


class Decision(BaseModel):
    clip: str
    name: str
    keep: bool
    removed: list[int] = []


def load_frames(root: Path) -> tuple[list[str], list[dict]]:
    names: list[str] = []
    frames: list[dict] = []
    for clip_dir in sorted(p for p in root.iterdir() if (p / "boxes.json").exists()):
        meta = json.loads((clip_dir / "boxes.json").read_text(encoding="utf-8"))
        names = meta["names"]
        for name in sorted(meta["frames"]):
            frames.append({"clip": clip_dir.name, "name": name, "boxes": meta["frames"][name]})
    return names, frames


def make_app(root: Path) -> FastAPI:
    names, frames = load_frames(root)
    if not frames:
        raise SystemExit(f"nothing to review in {root} - run autolabel.py first")
    review_path = root / "review.json"
    review: dict[str, dict] = json.loads(review_path.read_text(encoding="utf-8")) if review_path.exists() else {}
    lock = threading.Lock()
    app = FastAPI(title="Kitchen PPE - label review")

    @app.get("/", response_class=HTMLResponse)
    def page() -> str:
        return PAGE

    @app.get("/api/frames")
    def api_frames() -> dict:
        return {"names": names, "frames": frames, "review": review}

    @app.get("/img/{clip}/{name}")
    def img(clip: str, name: str):
        p = (root / clip / "images" / name).resolve()
        if root.resolve() not in p.parents or not p.is_file():
            raise HTTPException(404)
        return FileResponse(p, media_type="image/jpeg")

    @app.post("/api/decision")
    def decide(d: Decision) -> dict:
        with lock:
            review[f"{d.clip}/{d.name}"] = {"keep": d.keep, "removed": sorted(set(d.removed))}
            tmp = review_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(review, indent=1), encoding="utf-8")
            tmp.replace(review_path)
            return {"done": len(review), "total": len(frames)}

    return app


PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Label review</title>
<style>
 body{margin:0;font:15px system-ui,sans-serif;background:#f5f4f0;color:#222}
 header{display:flex;gap:18px;align-items:center;padding:10px 16px;background:#fff;border-bottom:1px solid #ddd}
 header b{font-size:16px} .pill{padding:3px 10px;border-radius:12px;background:#eee}
 .keep{background:#e5f4e4}.drop{background:#fbebeb}
 main{display:flex;gap:16px;padding:12px 16px} #wrap{position:relative;flex:1}
 canvas{width:100%;border-radius:8px;cursor:pointer;background:#000}
 aside{width:280px;line-height:1.5} kbd{background:#fff;border:1px solid #bbb;border-radius:4px;padding:0 5px}
 button{font:inherit;padding:8px 14px;margin:4px 4px 4px 0;border-radius:8px;border:1px solid #bbb;background:#fff;cursor:pointer}
 button.primary{background:#1f6feb;color:#fff;border-color:#1f6feb}
</style></head><body>
<header><b>Label review</b><span id="pos" class="pill"></span><span id="clip" class="pill"></span>
<span id="state" class="pill"></span><span id="done" class="pill"></span></header>
<main><div id="wrap"><canvas id="c"></canvas></div>
<aside>
 <p><b>Is every box on a real hand (or head) with the right label?</b></p>
 <p>Click a wrong box to remove it (it turns red and dashed). Click again to bring it back.</p>
 <p><kbd>Enter</kbd> or <kbd>&rarr;</kbd> keep and next<br><kbd>D</kbd> drop the whole photo<br><kbd>&larr;</kbd> back</p>
 <button class="primary" onclick="decide(true)">Keep &amp; next</button><button onclick="decide(false)">Drop photo</button><button onclick="go(-1)">Back</button>
 <p id="legend"></p>
 <p style="color:#666">Drop a photo when it is blurred, the person is mostly out of view, or a hand
 that should have a box has none and you can't tell what it wears.</p>
</aside></main>
<script>
let names=[],frames=[],review={},i=0,removed=new Set(),img=new Image();
const c=document.getElementById('c'),ctx=c.getContext('2d');
const col=n=>n.startsWith('no_')?'#e5484d':'#30a46c';
async function load(){const r=await (await fetch('/api/frames')).json();names=r.names;frames=r.frames;review=r.review;
 i=frames.findIndex(f=>!review[f.clip+'/'+f.name]);if(i<0)i=frames.length-1;show();}
function key(f){return f.clip+'/'+f.name}
function show(){const f=frames[i],r=review[key(f)];removed=new Set(r?r.removed:[]);
 img=new Image();img.onload=draw;img.src='/img/'+f.clip+'/'+f.name;
 document.getElementById('pos').textContent=(i+1)+' / '+frames.length;
 document.getElementById('clip').textContent='clip '+f.clip;
 const s=document.getElementById('state');s.textContent=r?(r.keep?'kept':'dropped'):'not reviewed';s.className='pill '+(r?(r.keep?'keep':'drop'):'');
 document.getElementById('done').textContent=Object.keys(review).length+' reviewed';
 document.getElementById('legend').innerHTML=[...new Set(f.boxes.map(b=>names[b.cls]))].map(n=>'<span style="color:'+col(n)+'">&#9632;</span> '+n).join('<br>');}
function draw(){c.width=img.width;c.height=img.height;ctx.drawImage(img,0,0);
 frames[i].boxes.forEach((b,k)=>{const [x1,y1,x2,y2]=b.box,off=removed.has(k);ctx.lineWidth=4;
  ctx.setLineDash(off?[10,8]:[]);ctx.strokeStyle=off?'#e5484d':col(names[b.cls]);ctx.strokeRect(x1,y1,x2-x1,y2-y1);
  ctx.setLineDash([]);ctx.fillStyle=ctx.strokeStyle;ctx.font='bold 22px system-ui';ctx.fillText((off?'REMOVED ':'')+names[b.cls],x1,Math.max(22,y1-6));});}
c.onclick=e=>{const r=c.getBoundingClientRect(),x=(e.clientX-r.left)*c.width/r.width,y=(e.clientY-r.top)*c.height/r.height;
 let best=-1,area=1e12;frames[i].boxes.forEach((b,k)=>{const [x1,y1,x2,y2]=b.box,a=(x2-x1)*(y2-y1);
  if(x>=x1&&x<=x2&&y>=y1&&y<=y2&&a<area){best=k;area=a;}});
 if(best>=0){removed.has(best)?removed.delete(best):removed.add(best);draw();}};
async function decide(keep){const f=frames[i];const body={clip:f.clip,name:f.name,keep:keep,removed:[...removed]};
 await fetch('/api/decision',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 review[key(f)]={keep:keep,removed:[...removed]};go(1);}
function go(d){i=Math.min(frames.length-1,Math.max(0,i+d));show();}
document.onkeydown=e=>{if(e.key==='Enter'||e.key==='ArrowRight'){e.preventDefault();decide(true);}
 else if(e.key==='d'||e.key==='D')decide(false);else if(e.key==='ArrowLeft')go(-1);};
load();
</script></body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--port", type=int, default=8310)
    args = ap.parse_args()
    import uvicorn
    uvicorn.run(make_app(SITE / args.session), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
