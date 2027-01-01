# MediaX Archive Backend (Render-ready starter)

This is a FastAPI backend starter for MediaX's authorized audio archive.

## Important scope / limitations

- This backend does not download or extract YouTube media. MediaX must only submit audio it is legally authorized to archive.
- The backend creates/reuses one private GitHub repository per channel and writes metadata/index files.
- `/api/archive/upload` uploads small files through GitHub Contents API, with a configurable 90 MiB default cap. It is NOT Git LFS. For larger audio files, add a proper Git LFS batch/API implementation or external object storage before production.
- Streaming is not implemented in this starter. For private audio playback, add authenticated byte-range streaming or short-lived signed object-storage URLs. Do not expose private GitHub tokens or permanent public URLs.
- The API uses one shared `MEDIAX_API_KEY` for a first deployment. For a multi-user public app, replace this with per-user authentication and per-user authorization before launch.
- `status` is stateless and must be backed by a database for cross-device job tracking.
- Delete is intentionally disabled.

## GitHub App setup

Create a GitHub App and grant only the required permissions:
- Repository administration: Read and write (to create repositories, if account-level creation is needed).
- Contents: Read and write.
- Metadata: Read-only.

Install the app on the target personal account or organization. Set:
- `GITHUB_APP_ID`
- `GITHUB_APP_PRIVATE_KEY`
- `GITHUB_APP_INSTALLATION_ID`
- `GITHUB_OWNER` (GitHub username or organization)

For a personal account, repository creation uses `/user/repos`. For an organization, set `GITHUB_OWNER_IS_ORG=true`; ensure the app has organization repository creation permission.

## Deploy to Render

1. Upload this folder to a new GitHub repository.
2. In Render, create a new Web Service from that repository.
3. Render detects `render.yaml`, or set:
   - Build: `pip install -r requirements.txt`
   - Start: `uvicorn app.main:APP --host 0.0.0.0 --port $PORT`
4. Add the environment variables in Render Dashboard.
5. Deploy and test `GET /health`.
6. Configure the resulting HTTPS URL in MediaX. Do not put `MEDIAX_API_KEY` in a public APK as a shared production secret.

## API authentication

Send `X-MediaX-Key` header for protected endpoints. This shared-key mechanism is suitable only for controlled private testing. A distributed production Android app needs user login / device enrollment and short-lived backend-issued tokens. A key embedded in an APK is extractable.

## API flow

1. `POST /api/archive/repository/ensure`
2. `POST /api/archive/upload` for each audio file and thumbnail.
3. `POST /api/archive/process` to write Markdown and JSON metadata.
4. `GET /api/archive/library`

The `rights_confirmed` flag is a client assertion, not legal verification. The app must only submit authorized media.

## Local run

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# Export env vars from .env using your shell / IDE.
uvicorn app.main:APP --reload --port 8000
```
