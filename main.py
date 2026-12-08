import os, re, json, uuid, shutil, subprocess, threading, time
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
import yt_dlp

BASE=Path(__file__).parent
DATA=BASE/"data"
DATA.mkdir(exist_ok=True)
JOBS={}
app=FastAPI(title="CLIPFORGE AI")
app.mount("/static",StaticFiles(directory=BASE/"static"),name="static")

def run(cmd):
    p=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    if p.returncode: raise RuntimeError(p.stderr[-1800:])
    return p.stdout

def probe(path):
    d=json.loads(run(["ffprobe","-v","quiet","-print_format","json","-show_format","-show_streams",str(path)]))
    v=next((s for s in d["streams"] if s["codec_type"]=="video"),None)
    if not v: raise RuntimeError("No video stream found.")
    return float(d["format"].get("duration",0)), int(v.get("width",1280)), int(v.get("height",720))

def download_url(url, out):
    opts={"outtmpl":str(out/"source.%(ext)s"),"format":"bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
          "merge_output_format":"mp4","noplaylist":True,"quiet":True,"no_warnings":True,
          "socket_timeout":25,"retries":2}
    with yt_dlp.YoutubeDL(opts) as ydl: ydl.download([url])
    candidates=list(out.glob("source.*"))
    candidates=[p for p in candidates if p.suffix.lower() not in [".part",".ytdl"]]
    if not candidates: raise RuntimeError("Could not download this link. It may be private, restricted, or unsupported; try an authorized local upload.")
    src=max(candidates,key=lambda p:p.stat().st_size)
    if src.suffix.lower()!=".mp4":
        dest=out/"source.mp4"
        run(["ffmpeg","-y","-i",str(src),"-c:v","libx264","-c:a","aac","-movflags","+faststart",str(dest)])
        src=dest
    return src

def transcribe(src):
    from faster_whisper import WhisperModel
    model=WhisperModel(os.getenv("WHISPER_MODEL","base"),device="cpu",compute_type="int8")
    segs,info=model.transcribe(str(src),word_timestamps=True,vad_filter=True)
    result=[]
    for s in segs:
        words=[]
        if s.words:
            words=[{"word":w.word,"start":float(w.start),"end":float(w.end)} for w in s.words]
        result.append({"start":float(s.start),"end":float(s.end),"text":s.text.strip(),"words":words})
    return result

def choose_clips(transcript,duration,count):
    # Prefer energetic language / questions / punchy statements, while spacing picks apart.
    terms=["?", "!", "never", "secret", "mistake", "why", "how", "best", "worst", "important",
           "actually", "because", "imagine", "shocking", "truth", "first", "finally", "incredible"]
    chunks=[]
    for i,s in enumerate(transcript):
        start=max(0,s["start"]-2)
        end=min(duration,s["end"]+24)
        if end-start<12: continue
        text=s["text"]
        score=1+sum(1 for t in terms if t in text.lower())*0.7+min(len(text)/120,1)
        # widen a short moment with adjacent transcript context
        chunks.append((score,start,end,text))
    chunks.sort(reverse=True)
    picked=[]
    for score,start,end,text in chunks:
        if all(abs(start-p["start"])>22 for p in picked):
            picked.append({"start":round(start,2),"end":round(min(end,start+58),2),
                           "score":min(98,int(55+score*9)),"hook":text[:100] or "Key moment"})
        if len(picked)>=count: break
    if not picked:
        for i in range(min(count,max(1,int(duration//30)))):
            st=min(i*duration/max(1,count),max(0,duration-20))
            picked.append({"start":round(st,2),"end":round(min(duration,st+35),2),"score":60,"hook":"Highlighted moment"})
    return picked

def ai_enhance(transcript, clips):
    key=os.getenv("OPENAI_API_KEY")
    if not key: return clips
    try:
        from openai import OpenAI
        excerpt=" ".join(s["text"] for s in transcript)[:12000]
        client=OpenAI(api_key=key)
        r=client.chat.completions.create(model="gpt-4o-mini",temperature=0.3,
          response_format={"type":"json_object"},
          messages=[{"role":"system","content":"You are a short-form video editor. Given transcript and candidate timestamps, improve hooks and choose the strongest moments. Return JSON {clips:[{start:number,end:number,score:integer,hook:string,title:string}]} Keep timestamps within candidates, clips 15-60 seconds, non-overlapping."},
                    {"role":"user","content":json.dumps({"transcript":excerpt,"candidates":clips})}])
        data=json.loads(r.choices[0].message.content)
        return data.get("clips",clips)[:len(clips)]
    except Exception:
        return clips

def make_srt(transcript,start,end,path):
    lines=[]; idx=1
    for seg in transcript:
        for w in (seg.get("words") or []):
            if w["end"]<start or w["start"]>end: continue
            a=max(0,w["start"]-start); b=max(a+0.12,w["end"]-start)
            def ts(t):
                ms=int(t*1000); h=ms//3600000; m=(ms%3600000)//60000; s=(ms%60000)//1000; ms%=1000
                return f"{h:02}:{m:02}:{s:02},{ms:03}"
            lines += [str(idx),f"{ts(a)} --> {ts(b)}",w["word"].strip(),""]; idx+=1
    if not lines:
        for seg in transcript:
            if seg["end"]<start or seg["start"]>end: continue
            a=max(0,seg["start"]-start); b=max(a+.2,seg["end"]-start)
            def ts(t):
                ms=int(t*1000); return f"{ms//3600000:02}:{(ms%3600000)//60000:02}:{(ms%60000)//1000:02},{ms%1000:03}"
            lines += [str(idx),f"{ts(a)} --> {ts(b)}",seg["text"],""]; idx+=1
    path.write_text("\n".join(lines),encoding="utf-8")

def render(src, transcript, clip, out, style="bold"):
    start=max(0,float(clip["start"])); end=float(clip["end"])
    if end<=start or end-start>90: raise RuntimeError("Clip duration must be between 0 and 90 seconds.")
    srt=out.with_suffix(".srt"); make_srt(transcript,start,end,srt)
    # Scale/crop to 9:16; burn readable, animated-style ASS/SRT captions.
    force="FontName=Arial,FontSize=16,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=3,Shadow=1,Alignment=2,MarginV=110"
    vf=f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,subtitles='{str(srt).replace(chr(39),chr(92)+chr(39))}':force_style='{force}'"
    run(["ffmpeg","-y","-ss",str(start),"-i",str(src),"-t",str(end-start),"-vf",vf,
         "-c:v","libx264","-preset","veryfast","-crf","23","-c:a","aac","-b:a","128k",
         "-movflags","+faststart",str(out)])
    return out

def process(job_id, source, count):
    job=JOBS[job_id]; job["status"]="processing"; job["progress"]=10
    try:
        duration,_,_=probe(source); job["progress"]=25
        transcript=transcribe(source); job["progress"]=55
        clips=choose_clips(transcript,duration,count); clips=ai_enhance(transcript,clips)
        job["transcript"]=transcript; job["clips"]=[]
        for i,c in enumerate(clips):
            c.setdefault("title",f"Clip {i+1}")
            c["id"]=str(i); job["clips"].append(c)
        job["progress"]=70
        for i,c in enumerate(job["clips"]):
            target=DATA/job_id/f"clip_{i+1}.mp4"
            render(source,transcript,c,target)
            c["file"]=target.name; job["progress"]=70+int(30*(i+1)/len(clips))
        job["status"]="done"; job["progress"]=100; job["duration"]=duration
    except Exception as e:
        job["status"]="error"; job["error"]=str(e)

@app.get("/",response_class=HTMLResponse)
def home(): return (BASE/"static/index.html").read_text(encoding="utf-8")

@app.post("/api/jobs")
async def create_job(background:BackgroundTasks,url:Optional[str]=Form(None),file:Optional[UploadFile]=File(None),count:int=Form(5)):
    if not url and not file: raise HTTPException(400,"Paste a video link or upload a video.")
    jid=uuid.uuid4().hex[:12]; folder=DATA/jid; folder.mkdir()
    try:
        if file:
            if not file.content_type or not file.content_type.startswith("video/"): raise HTTPException(400,"Please upload a video file.")
            source=folder/("upload"+Path(file.filename or "video.mp4").suffix[:8])
            with source.open("wb") as f: shutil.copyfileobj(file.file,f)
        else:
            if not url.startswith(("https://","http://")): raise HTTPException(400,"Enter a valid http(s) video URL.")
            source=download_url(url,folder)
        probe(source)
    except HTTPException: raise
    except Exception as e: raise HTTPException(400,str(e))
    JOBS[jid]={"id":jid,"status":"queued","progress":0,"clips":[],"error":None}
    background.add_task(process,jid,source,max(1,min(10,count)))
    return {"id":jid,"status":"queued"}

@app.get("/api/jobs/{jid}")
def get_job(jid:str):
    if jid not in JOBS: raise HTTPException(404,"Job not found")
    j=JOBS[jid]
    return {k:v for k,v in j.items() if k not in ("transcript",)}

@app.post("/api/jobs/{jid}/clips/{cid}/render")
def rerender(jid:str,cid:str,start:float=Form(...),end:float=Form(...),title:str=Form("My clip")):
    if jid not in JOBS or JOBS[jid]["status"]!="done": raise HTTPException(404,"Finished job not found")
    job=JOBS[jid]; clip=next((c for c in job["clips"] if c["id"]==cid),None)
    if not clip: raise HTTPException(404,"Clip not found")
    clip.update({"start":start,"end":end,"title":title})
    src=next(p for p in (DATA/jid).glob("source.*") if p.suffix not in [".srt",".part"])
    target=DATA/jid/f"edited_{cid}.mp4"
    try: render(src,job["transcript"],clip,target)
    except Exception as e: raise HTTPException(400,str(e))
    clip["file"]=target.name
    return {"ok":True,"clip":clip}

@app.get("/api/jobs/{jid}/clips/{cid}/download")
def download_clip(jid:str,cid:str):
    if jid not in JOBS: raise HTTPException(404,"Job not found")
    c=next((x for x in JOBS[jid]["clips"] if x["id"]==cid),None)
    if not c or not c.get("file"): raise HTTPException(404,"Clip not ready")
    p=DATA/jid/c["file"]
    return FileResponse(p,media_type="video/mp4",filename=f"clipforge-{cid}.mp4")

@app.get("/health")
def health(): return {"ok":True}
