# CLIPFORGE AI

A self-hosted, mobile-friendly link-to-short-clips web app. It uses yt-dlp for supported public video URLs, FFmpeg for rendering/cropping/subtitle burn-in, faster-whisper for transcription, and optionally OpenAI for semantic highlight selection.

## Run locally

Requirements: Docker Desktop (recommended), or Python 3.11+ and FFmpeg installed.

```bash
cp .env.example .env
# Optional: add OPENAI_API_KEY to .env for stronger AI clip selection
docker compose up --build
```

Open http://localhost:8000

Without an OpenAI key, the app still transcribes and generates candidate moments using transcript heuristics. The first run downloads the selected Whisper model and can take several minutes. CPU processing is slower; use a GPU-enabled deployment for faster turnaround.

## Supported sources and honest limitations

`yt-dlp` supports many public video hosts, including YouTube and some TikTok, Instagram, Twitch and direct media URLs, but platform access changes frequently. No app can guarantee every URL will work. Private videos, DRM, paywalled content, geo-blocks, login walls and platform anti-bot restrictions may prevent retrieval. Use an authorized upload when permitted. Do not bypass access controls or download content without rights.

## Features

- Paste a supported video URL or upload a local video
- Speech transcription with word timestamps (faster-whisper)
- Candidate highlight detection; optional OpenAI semantic selection
- 9:16 vertical MP4 rendering with burned-in subtitles
- Edit clip in/out timestamps and re-render
- Download MP4 output
- Responsive dark creator dashboard

## Before public deployment

This is a functional self-hosted MVP, not a managed hosted SaaS. Before exposing it to the public, add authentication, per-user storage/quotas, job persistence (Redis/database/queue), upload size limits, rate limiting, URL/domain validation and SSRF protections, malware scanning, cleanup policies, HTTPS, monitoring and a proper worker queue. The included in-memory job state resets on restart. Configure storage and compute for your expected video sizes. Never expose an unauthenticated instance to the public internet.

## API

- `GET /health`
- `POST /api/jobs` multipart fields: `url` or `file`, `count` (1–10)
- `GET /api/jobs/{id}`
- `POST /api/jobs/{id}/clips/{clip_id}/render` multipart: `start`, `end`, `title`
- `GET /api/jobs/{id}/clips/{clip_id}/download`

The app does not promise virality; moment scores are heuristic estimates, not predictions of views or engagement.
