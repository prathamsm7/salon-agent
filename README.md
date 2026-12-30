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
- **Book and change.** A booking is saved only after a clear yes and the quoted amount is charged from the customer's salon wallet. An upcoming visit can be rescheduled or given another service. Those changes are allowed only more than 12 hours before the start. Cancelling a wallet-paid upcoming appointment returns the full charge to the salon wallet.
- **Agent handoff.** An Orchestrator routes requests to the Booking Agent or Refund Agent by updating Deepgram's think settings on the live voice session. The Refund Agent uses backend tools to cancel bookings and check wallet refund status.
- **Google Calendar.** A confirmed appointment is written to that staff member’s calendar.
- **Your appointments.** The sidebar lists active and past visits. An upcoming chat can be reopened. A past chat is read-only.
- **Saved chats.** Messages stay on the account, so a reconnect continues from the earlier conversation.
- **Ending the call.** Tara asks before hanging up. A call with no reply closes on its own.
- **Voice.** The listener accepts English and Hindi; Deepgram speaks English.

## AI flow

See the [current AI flow chart](docs/current-ai-flow.md) for the voice session, agent handoffs, tool execution, and backend actions.

## Stack

- **Backend:** FastAPI + Deepgram Voice Agent + PostgreSQL
- **Frontend:** Next.js chat UI with live mic and text input
- **Catalog search:** Upstash Vector
- **Sign-in email:** Gmail SMTP when `SMTP_HOST` is set. Development prints the code when SMTP is not configured.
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

Fill in `DATABASE_URL`, `DEEPGRAM_API_KEY`, `JWT_SECRET`, `WALLET_ADMIN_TOKEN`, `UPSTASH_VECTOR_REST_URL`, and `UPSTASH_VECTOR_REST_TOKEN`. Policy questions also require `AWS_BEDROCK_KNOWLEDGE_BASE_ID`, `AWS_BEDROCK_POLICY_MODEL_ID`, and `AWS_REGION`, plus AWS credentials with `bedrock:Retrieve` and model invocation permissions. Use a separate long random secret for `WALLET_ADMIN_TOKEN`. For sign-in mail, set the `SMTP_*` values. Leave `SMTP_HOST` empty to print codes locally in development.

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
| `GET /api/wallet` | Stored salon-wallet balance for the signed-in user |
| `POST /api/wallet/credit` | Admin-token-only wallet credit; requires `user_id`, `amount_inr`, and a unique `reference` |
| `GET /api/conversations/{id}/messages` | Saved messages for one of that user’s chats |
| `WS /api/voice` | Deepgram-backed voice session. The caller must be signed in. |

## Production

The live API runs on a small EC2 instance in `us-east-1`:

[https://23-21-96-234.sslip.io](https://23-21-96-234.sslip.io)

The database is Supabase, using its IPv4 pooler hostname. Set the deployed frontend’s `NEXT_PUBLIC_API_URL` to that HTTPS address and redeploy the site. A page served over HTTPS cannot call an `http://` API.

Gmail SMTP works from that instance. Render’s free web service blocks outbound ports 25, 465, and 587, so the same Gmail settings fail there.

## Notes

- Policy source files: [booking](backend/policies/booking.md), [cancellation](backend/policies/cancellation.md), and [wallet refund](backend/policies/refund.md). Upload them and their `.metadata.json` sidecar files to the S3 data source, then sync the Bedrock Knowledge Base.
- Policy answers use `langchain-aws`: `AmazonKnowledgeBasesRetriever` filters by `topic` and `policy_version`, retrieves the policy chunks first, and `ChatBedrockConverse` generates a grounded answer. `POLICY_VERSION` must match the version in each metadata sidecar.
- Do not commit `.env` or `.env.local`. Use the `.env.example` files.
- `render.yaml` describes the older Render service. It no longer injects a Render Postgres URL.
- Wallet funds are provisioned outside this voice flow; wallet top-ups and external payment processing are not implemented. Cancellations refund only bookings charged through this wallet flow. New bookings require enough wallet balance before confirmation.

Manually credit a wallet by setting `WALLET_ADMIN_TOKEN` on the backend, then calling:

```bash
curl -X POST http://localhost:8000/api/wallet/credit \
  -H "Content-Type: application/json" \
  -H "X-Wallet-Admin-Token: YOUR_WALLET_ADMIN_TOKEN" \
  -d '{"user_id": 1, "amount_inr": 500, "reference": "manual-credit-001"}'
```

Use the customer's database `user_id` and a new `reference` for each credit. Repeating the same reference with the same user and amount returns the original credit instead of adding it twice.

To manually credit a wallet, set `WALLET_ADMIN_TOKEN` on the backend, then send:

```bash
curl -X POST http://localhost:8000/api/wallet/credit \
  -H "Content-Type: application/json" \
  -H "X-Wallet-Admin-Token: YOUR_WALLET_ADMIN_TOKEN" \
  -d '{"user_id": 1, "amount_inr": 500, "reference": "manual-credit-001"}'
```

Use the customer's database `user_id`. Keep each `reference` unique; retrying the same reference with the same user and amount returns the original credit instead of crediting again. Reusing it for different details returns `409 Conflict`.
