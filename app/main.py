import os, io, re, json, time, base64, hashlib, mimetypes
from datetime import datetime, timezone
from typing import Optional
import jwt
import httpx
from fastapi import FastAPI, HTTPException, Header, Depends, UploadFile, File, Form, Query
from fastapi.responses import StreamingResponse, JSONResponse
from pydantic import BaseModel, Field

APP = FastAPI(title="MediaX Archive Backend", version="1.0.0")
GITHUB_API = "https://api.github.com"
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(90 * 1024 * 1024)))
APP_ID = os.getenv("GITHUB_APP_ID", "")
INSTALLATION_ID = os.getenv("GITHUB_APP_INSTALLATION_ID", "")
PRIVATE_KEY = os.getenv("GITHUB_APP_PRIVATE_KEY", "").replace("\\n", "\n")
OWNER = os.getenv("GITHUB_OWNER", "")
CLIENT_API_KEY = os.getenv("MEDIAX_API_KEY", "")
DEFAULT_PRIVATE = os.getenv("DEFAULT_PRIVATE_REPOS", "true").lower() == "true"

class ArchiveRequest(BaseModel):
    channel_id: str = Field(min_length=1, max_length=200)
    channel_name: str = Field(min_length=1, max_length=200)
    video_id: str = Field(min_length=1, max_length=100)
    video_title: str = Field(min_length=1, max_length=500)
    video_url: Optional[str] = None
    channel_url: Optional[str] = None
    thumbnail_url: Optional[str] = None
    duration_seconds: Optional[int] = None
    upload_date: Optional[str] = None
    audio_files: list[dict] = []
    rights_confirmed: bool = False

def auth(x_mediax_key: Optional[str] = Header(default=None)):
    if not CLIENT_API_KEY:
        raise HTTPException(503, "Backend is not configured: MEDIAX_API_KEY is missing")
    if not x_mediax_key or not hashlib.sha256(x_mediax_key.encode()).digest() == hashlib.sha256(CLIENT_API_KEY.encode()).digest():
        raise HTTPException(401, "Invalid client credentials")

def require_config():
    missing = [k for k,v in {
        "GITHUB_APP_ID": APP_ID, "GITHUB_APP_INSTALLATION_ID": INSTALLATION_ID,
        "GITHUB_APP_PRIVATE_KEY": PRIVATE_KEY, "GITHUB_OWNER": OWNER
    }.items() if not v]
    if missing:
        raise HTTPException(503, "GitHub integration is not configured: " + ", ".join(missing))

async def gh_token():
    require_config()
    now = int(time.time())
    assertion = jwt.encode({"iat": now-60, "exp": now+540, "iss": APP_ID}, PRIVATE_KEY, algorithm="RS256")
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{GITHUB_API}/app/installations/{INSTALLATION_ID}/access_tokens",
                         headers={"Authorization": f"Bearer {assertion}", "Accept":"application/vnd.github+json",
                                  "X-GitHub-Api-Version":"2022-11-28"})
    if r.status_code >= 300:
        raise HTTPException(502, "GitHub App token exchange failed: " + r.text[:500])
    return r.json()["token"]

def slugify(s):
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s.lower()).strip("-")
    return (s[:65].rstrip("-") or "youtube-channel")

async def gh_request(method, path, token, **kwargs):
    headers = kwargs.pop("headers", {})
    headers.update({"Authorization": f"Bearer {token}", "Accept":"application/vnd.github+json",
                    "X-GitHub-Api-Version":"2022-11-28"})
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.request(method, GITHUB_API + path, headers=headers, **kwargs)
    return r

async def ensure_repo(channel_id, channel_name, token):
    # Stable ID suffix avoids collisions between identically named channels.
    suffix = hashlib.sha256(channel_id.encode()).hexdigest()[:8]
    repo = f"{slugify(channel_name)}-{suffix}-audio-library"
    r = await gh_request("GET", f"/repos/{OWNER}/{repo}", token)
    if r.status_code == 200:
        return r.json()
    if r.status_code != 404:
        raise HTTPException(502, "Repository lookup failed: " + r.text[:400])
    r = await gh_request("POST", f"/orgs/{OWNER}/repos" if os.getenv("GITHUB_OWNER_IS_ORG","false").lower()=="true" else "/user/repos",
                         token, json={"name":repo,"private":DEFAULT_PRIVATE,
                                      "description":f"MediaX audio archive for YouTube channel {channel_name}",
                                      "auto_init":True})
    if r.status_code >= 300:
        raise HTTPException(502, "Repository creation failed: " + r.text[:500])
    return r.json()

async def put_file(repo, path, content: bytes, message: str, token, content_type="application/octet-stream"):
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"{path} exceeds configured upload limit ({MAX_UPLOAD_BYTES} bytes). Use external object storage or Git LFS integration.")
    encoded = base64.b64encode(content).decode()
    existing = await gh_request("GET", f"/repos/{OWNER}/{repo}/contents/{path}", token)
    payload = {"message":message, "content":encoded}
    if existing.status_code == 200:
        payload["sha"] = existing.json()["sha"]
    elif existing.status_code != 404:
        raise HTTPException(502, "GitHub file lookup failed: " + existing.text[:300])
    r = await gh_request("PUT", f"/repos/{OWNER}/{repo}/contents/{path}", token, json=payload)
    if r.status_code >= 300:
        raise HTTPException(502, "GitHub file upload failed: " + r.text[:500])
    return r.json()

@APP.get("/health")
async def health():
    return {"status":"ok","service":"mediax-archive-backend","version":"1.0.0"}

@APP.get("/api/archive/config", dependencies=[Depends(auth)])
async def config():
    return {"configured": bool(APP_ID and INSTALLATION_ID and PRIVATE_KEY and OWNER),
            "owner":OWNER, "default_visibility":"private" if DEFAULT_PRIVATE else "public",
            "max_upload_bytes":MAX_UPLOAD_BYTES}

@APP.post("/api/archive/repository/ensure", dependencies=[Depends(auth)])
async def repository_ensure(body: ArchiveRequest):
    if not body.rights_confirmed:
        raise HTTPException(403, "Rights confirmation is required")
    token = await gh_token()
    repo = await ensure_repo(body.channel_id, body.channel_name, token)
    return {"repository":repo["full_name"],"html_url":repo["html_url"],"private":repo["private"]}

@APP.post("/api/archive/process", dependencies=[Depends(auth)])
async def archive_process(body: ArchiveRequest):
    if not body.rights_confirmed:
        raise HTTPException(403, "Confirm that you own or are authorized to archive and redistribute this audio.")
    token = await gh_token()
    repo_data = await ensure_repo(body.channel_id, body.channel_name, token)
    repo = repo_data["name"]
    meta = {
        "archive_id": hashlib.sha256(f"{body.channel_id}:{body.video_id}".encode()).hexdigest(),
        "channel_id":body.channel_id,"channel_name":body.channel_name,"channel_url":body.channel_url,
        "video_id":body.video_id,"video_title":body.video_title,"video_url":body.video_url,
        "thumbnail_url":body.thumbnail_url,"duration_seconds":body.duration_seconds,
        "upload_date":body.upload_date,"archive_date":datetime.now(timezone.utc).isoformat(),
        "audio_files":body.audio_files,"repository":f"{OWNER}/{repo}"
    }
    md = f"""# {body.video_title}

## Channel
- Name: {body.channel_name}
- Channel ID: `{body.channel_id}`
- Channel URL: {body.channel_url or 'Not available'}

## Video
- Video ID: `{body.video_id}`
- Video URL: {body.video_url or 'Not available'}
- Duration (seconds): {body.duration_seconds if body.duration_seconds is not None else 'Not available'}
- Upload date: {body.upload_date or 'Not available'}
- Archive date: {meta['archive_date']}

## Thumbnail
![Thumbnail](../thumbnails/{body.video_id}.jpg)

## Audio files
| Format | Bitrate | Size (bytes) | Repository path |
|---|---:|---:|---|
"""
    for item in body.audio_files:
        md += f"| {item.get('format','Unknown')} | {item.get('bitrate','Unknown')} | {item.get('size_bytes','Unknown')} | `{item.get('path','')}` |\n"
    md += "\n## Rights\nUploaded only after client-side confirmation of authorization.\n"
    await put_file(repo, "metadata/"+body.video_id+".md", md.encode(), "Add video metadata", token, "text/markdown")
    await put_file(repo, "index/"+body.video_id+".json", json.dumps(meta,ensure_ascii=False,indent=2).encode(), "Update archive index", token, "application/json")
    readme = f"# {body.channel_name} — MediaX Audio Archive\n\nChannel ID: `{body.channel_id}`\n\nArchived video metadata is in `metadata/` and audio files are in `audio/`.\n"
    await put_file(repo, "README.md", readme.encode(), "Update channel archive README", token, "text/markdown")
    return {"status":"metadata_created","repository":f"{OWNER}/{repo}",
            "metadata_path":f"metadata/{body.video_id}.md",
            "note":"Upload audio and thumbnail using /api/archive/upload"}

@APP.post("/api/archive/upload", dependencies=[Depends(auth)])
async def upload_file(channel_id: str=Form(...), channel_name: str=Form(...),
                      video_id: str=Form(...), path: str=Form(...),
                      rights_confirmed: bool=Form(...), file: UploadFile=File(...)):
    if not rights_confirmed:
        raise HTTPException(403, "Rights confirmation is required")
    if path.startswith("/") or ".." in path.split("/") or not re.fullmatch(r"[A-Za-z0-9._/-]{1,400}",path):
        raise HTTPException(400, "Invalid repository path")
    content = await file.read(MAX_UPLOAD_BYTES+1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File exceeds configured upload limit; configure object storage/Git LFS for large media.")
    token = await gh_token()
    repo_data = await ensure_repo(channel_id, channel_name, token)
    result = await put_file(repo_data["name"], path, content, f"Archive {video_id}: {path}", token, file.content_type or "application/octet-stream")
    return {"status":"uploaded","repository":repo_data["full_name"],"path":path,
            "html_url":result.get("content",{}).get("html_url")}

@APP.get("/api/archive/library", dependencies=[Depends(auth)])
async def library():
    token = await gh_token()
    r = await gh_request("GET", f"/users/{OWNER}/repos?per_page=100&sort=updated", token)
    if r.status_code >= 300:
        raise HTTPException(502, "Could not list repositories: "+r.text[:400])
    repos = [x for x in r.json() if x.get("name","").endswith("-audio-library")]
    return {"repositories":[{"name":x["name"],"full_name":x["full_name"],"html_url":x["html_url"],"private":x["private"]} for x in repos]}

@APP.get("/api/archive/status/{job_id}", dependencies=[Depends(auth)])
async def status(job_id: str):
    return {"job_id":job_id,"status":"backend_stateless","note":"Persist job state in the Android Room/WorkManager queue or add a shared database for multi-device job tracking."}

@APP.get("/api/archive/video/{video_id}", dependencies=[Depends(auth)])
async def video_metadata(video_id: str, repo: str=Query(...)):
    token = await gh_token()
    r = await gh_request("GET", f"/repos/{OWNER}/{repo}/contents/metadata/{video_id}.md", token,
                         headers={"Accept":"application/vnd.github.raw+json"})
    if r.status_code >= 300:
        raise HTTPException(404, "Metadata not found")
    return {"video_id":video_id,"metadata":r.text}

@APP.delete("/api/archive/item/{archive_id}", dependencies=[Depends(auth)])
async def delete_item(archive_id: str):
    raise HTTPException(501, "Deletion is intentionally disabled in this starter. Implement ownership checks and explicit user confirmation before enabling destructive operations.")
