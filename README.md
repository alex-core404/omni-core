# 🤖 Omni — Encrypted AI Messenger

Real-time messenger with AI assistant and AES-256 message encryption.


## ✨ Features

- 💬 **Real-time chat** via WebSocket
- 🔐 **AES-256-GCM** for messages, private attachments and Studio content
- 🤖 **AI assistant** — personal Omni AI conversations and shared `@ai` replies
- ✅ **Read receipts** (✓ / ✓✓)
- ↩️ **Reply/quotes** like Telegram
- 😂 **Reactions** on messages (6 emoji, long press)
- 📎 **Photo upload** with lightbox viewer
- 📝 **Markdown + syntax highlighting** (highlight.js)
- 🟢 **Online status** indicators in real time
- 🔔 **Unread counter** in browser tab
- 👤 **Profile** with username setup
- 📱 **Responsive design** for mobile

## 🛠 Tech Stack

**Backend:** Python 3.10, FastAPI, SQLAlchemy, Alembic, PostgreSQL, Redis

**Security:** AES-256-GCM, JWT

**AI:** RouterAI, GPT-6.1 Terra by default, optional Serper search

**Frontend:** Vanilla JS, HTML/CSS, marked.js, highlight.js

**Infrastructure:** Ubuntu 22.04, systemd

## 🚀 Getting Started

**Requirements:** Python 3.10+, PostgreSQL, Redis

```bash
git clone https://github.com/alex-core404/omni-core.git
cd omni-core
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Create `.env` file:

```env
DATABASE_URL=postgresql://omni_user:password@localhost/omni_db
SECRET_KEY=your_secret_key
ADMIN_KEY=your_admin_key
ROUTERAI_API_KEY=your_routerai_key
AI_MODEL=openai/gpt-6.1-terra
AI_REASONING_EFFORT=medium
AI_SHARED_EFFORT=medium
SERPER_API_KEY=
AI_SEARCH_READ_PAGES=1
ACCESS_TOKEN_EXPIRE_MINUTES=1440
ALGORITHM=HS256
```

Generate a separate storage key once per new environment. For production, inject
`OMNI_DATA_KEY` from a secret manager. For a fresh local installation only, run
the following once after creating the ignored .env file.

```bash
chmod 600 .env
grep -q '^OMNI_DATA_KEY=' .env || printf '\nOMNI_DATA_KEY=%s\n' "$(openssl rand -base64 32)" >> .env
```

Keep a recoverable copy of the key separate from database and media backups.
Changing it without re-encrypting data makes existing history unreadable.
Existing deployments must follow [the offline upgrade guide](STORAGE.md) first.

Run migrations and start:

```bash
alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## Omni AI

Restart the backend after changing the environment. `AI_MODEL` selects the model
for all requests. Personal and shared replies default to `medium`, including
photos and answers with web sources. Search planning and evidence review use `low`. No second model is configured.

- The requester sees a live text preview in the active conversation for
  ordinary and photo replies. Web answers wait for citation validation.
  Only the final response is stored and delivered to the conversation.
- Personal history grows to about 13,000 tokens. On overflow Omni keeps up to
  5,000 recent tokens at a turn boundary, allowing a longer last exchange.
  Messages remain in SQL. Redis 6.2+ stores a per-user starting ID. Clearing
  Redis rebuilds the window on the next request.
- In a conversation between two people, start a message with `@ai` to include
  up to 20 messages including the request. Use `@ai 50` for up to 50. The
  maximum count is 500 and the prior history budget is about 13,000 tokens.
  Both people see the reply. The personal AI conversation stays separate.
- The history estimate uses cl100k_base. The current question, the system
  prompt, photos and search data are extra. The output caps are 8,192
  tokens for personal conversations and 4,096 for shared replies.
- With `SERPER_API_KEY` configured, personal text messages and explicit shared
  `@ai` calls can trigger automatic search. Ordinary shared messages and photo
  requests do not start a search. Include “без интернета” to skip it for a turn.
  Simple messages bypass planning. For other questions a separate low-effort
  model call decides whether current information or sources are needed.
  An empty or invalid plan sends nothing to Serper. Public queries may use the
  topic of a quote or recent conversation. Common contact and secret patterns
  are filtered, but the filter cannot identify all personal information.
  Price comparisons and short replies specifying a month or duration can
  prompt the planner to look up missing prices for both options. The planner
  still has to produce safe public queries. Comparisons and evidence review
  allow up to 1,536 output tokens and 18 seconds per planning call.
- The first round uses up to five results and one page read for a single
  lookup, or up to four searches, 16 results and four reads for multi-part
  questions. For multi-part searches, price-related queries and empty results,
  a separate model call checks the public queries and evidence for gaps.
  At most one more round can run, with one new search for a single lookup or
  up to two for multi-part questions. Each can read one additional page.
  Page reads may use extra credits. Set `AI_SEARCH_READ_PAGES=0` to use only
  snippets. If a page read fails, Omni can still use the search results.
  New replies number cited sources in order of first mention.
- On HTTP 429 the worker pauses calls to the shared model key for 15 seconds
  by default (1–60 seconds for a numeric Retry-After). The SDK does not retry
  automatically. A personal `?` or shared `@ai ?` immediately after a limit
  or temporary unavailability notice can retry the same author's text question
  within the current history window.
- Check the server's `Omni AI` logs for model, latency, token usage,
  `cached_tokens`, `cache_write_tokens` and provider-reported `cost`.
  Missing values appear as `None`. Cache hits depend on the provider.
  Search planning and review are logged separately. Serper charges are excluded.

Run `python -m unittest discover -s tests -v` for the local AI checks.
The first run may download the tiktoken vocabulary.

## 📁 Project Structure
omni-core/
├── app/
│   ├── main.py          # Entry point
│   ├── database.py      # DB connection
│   ├── crypto.py        # AES-256 encryption
│   ├── models/          # SQLAlchemy models
│   ├── routers/         # API endpoints
│   ├── utils/           # Utilities
│   └── static/          # Frontend (HTML/CSS/JS)
├── migrations/          # Alembic migrations
├── scripts/             # Helper scripts
└── requirements.txt

## 🗺 Roadmap

- [x] JWT authentication
- [x] WebSocket + Redis
- [x] AES-256 encryption
- [x] Photo upload + lightbox
- [x] Read receipts
- [x] Message reactions
- [x] Reply/quotes
- [x] AI integration
- [ ] Docker Compose
- [ ] CI/CD (GitHub Actions)
- [ ] HTTPS + custom domain

## 👨‍💻 Author

**Aleksandr Sotnikov** — [GitHub](https://github.com/alex-core404)

Deployment scripts read the SSH destination (user@host) from a local .omni-host file in the project root. Keep it outside version control.
