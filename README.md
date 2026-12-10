# Salon Agent (Deepgram Voice)

Voice receptionist for salon bookings. Customers talk or type with Tara over a WebSocket; Deepgram handles listen / think / speak, and the FastAPI backend runs the booking tools.

## Demo

[Watch the demo](https://docs.google.com/videos/d/1M-kz1Qu5Spl1r4o-nNyfu7l7ts6u1ju17gSya5cEaxQ/play?usp=sharing)

## Features

- **Voice and text.** The customer can use the microphone or type. Service and slot choices stay on screen so Tara does not have to read every list aloud.
- **Service search.** Plain language finds hair, skin, and grooming services, including a description of a problem. Matches respect the customer’s gender when it is known.
- **Service details.** Tara can explain what a shown service includes and walk through the stored steps.
- **Build a visit.** The customer adds or removes services, then hears a summary before anything is booked.
- **Open times.** Tara checks slots that have not already started, in Asia/Kolkata, and names the staff member with the time.
- **Book, change, or cancel.** A booking is saved only after a clear yes. An upcoming visit can be rescheduled, cancelled, or given another service. Those changes are allowed only more than 12 hours before the start.
- **Google Calendar.** A confirmed appointment is written to that staff member’s calendar.
- **Your appointments.** The sidebar lists active and past visits. An upcoming chat can be reopened. A past chat is read-only.
- **Saved chats.** Messages stay on the account, so a reconnect continues from the earlier conversation.
- **Ending the call.** Tara asks before hanging up. A call with no reply closes on its own.
- **Voice.** Deepgram speaks English. With ElevenLabs turned on, Tara can answer in Hindi when the customer speaks Hindi.

## Stack

- **Backend:** FastAPI + Deepgram Voice Agent + PostgreSQL
- **Frontend:** Next.js chat UI with live mic and text input
- **Catalog search:** Upstash Vector
- **Sign-in email:** Gmail SMTP when `SMTP_HOST` is set. Resend is the fallback and can mail customers only after a domain is verified.
- **Tracing:** Langfuse records each tool call when its keys are set.

## Project layout

```
backend/
  app/api/voice.py          # WebSocket /api/voice
  app/api/auth.py           # email sign-in code
  app/voice/                # Deepgram session + salon tools
  app/db/                   # Postgres models, sessions, bookings
  data/                     # services, staff, and the slot seed file
frontend/
  app/                      # Next.js pages
  components/chat/          # reception UI
  lib/voice.ts              # browser mic + websocket client
```

## Setup

### Backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `DATABASE_URL`, `DEEPGRAM_API_KEY`, `JWT_SECRET`, `UPSTASH_VECTOR_REST_URL`, and `UPSTASH_VECTOR_REST_TOKEN`. For sign-in mail, set the `SMTP_*` values. Leave `SMTP_HOST` empty only if Resend should send the code.

`backend/data/slots.json` is the seed file. The API copies staff and slots into Postgres on startup and does not replace rows that are already there.

```bash
uvicorn app.main:app --reload --port 8000
```

`GET /health` returns `{"status":"ok","database":"ready"}` after Postgres accepts a connection. Other routes answer `503` until then.

### Frontend

```bash
cd frontend
npm install
cp .env.example .env.local
npm run dev
```

`frontend/.env.local` should contain `NEXT_PUBLIC_API_URL=http://localhost:8000`.

Open [http://localhost:3000](http://localhost:3000).

## API

| Endpoint | Description |
| --- | --- |
| `GET /health` | Process is up. `database` is `starting` or `ready`. |
| `POST /api/auth/otp/request` | Email a sign-in code |
| `POST /api/auth/otp/verify` | Exchange the code for a session token |
| `GET /api/auth/me` | The signed-in account |
| `GET /api/bookings` | Active and past bookings for the signed-in user |
| `GET /api/conversations/{id}/messages` | Saved messages for one of that user’s chats |
| `WS /api/voice` | Deepgram-backed voice session. The caller must be signed in. |

## Production

The live API runs on a small EC2 instance in `us-east-1`:

[https://23-21-96-234.sslip.io](https://23-21-96-234.sslip.io)

The database is Supabase, using its IPv4 pooler hostname. Set the deployed frontend’s `NEXT_PUBLIC_API_URL` to that HTTPS address and redeploy the site. A page served over HTTPS cannot call an `http://` API.

Gmail SMTP works from that instance. Render’s free web service blocks outbound ports 25, 465, and 587, so the same Gmail settings fail there.

## Notes

- Do not commit `.env` or `.env.local`. Use the `.env.example` files.
- `render.yaml` describes the older Render service. It no longer injects a Render Postgres URL.
