# Omni

A self-hosted messenger with an AI assistant, document processing and an image studio. The web interface is in Russian and adapts to desktop and mobile screens.

[Getting started](#local-development) · [File handling](FILES.md) · [Storage migration](STORAGE.md) · [Administration](ADMIN.md)

## What you can do

| Area | Features |
| --- | --- |
| Messenger | One-to-one WebSocket conversations, replies, edits, reactions, read receipts, presence, photo albums and optional web push |
| Omni AI | Personal chat, photo questions, Markdown, code highlighting and optional web search with source links |
| Shared AI replies | Start a message with `@ai` to ask about the current conversation. Both participants see the reply. |
| Documents | Read text, tables, saved web pages, PDFs, photos and Office files. Generate spreadsheets, reports, charts and PowerPoint decks. |
| Omni Studio | Generate images, edit reference photos, revisit previous work and keep favorites in a private gallery |
| Owner dashboard | Manage AI access, personal limits and text model selection. Review reported costs by user and model. |

### Files and follow-up questions

Attach a file in the personal AI chat. Sending it without a caption saves the attachment without requesting an AI response. Open **Ответить на файл** to ask a question later. Each follow-up processes the selected file again and can incur a new charge. Ordinary chat messages do not automatically include past file tasks.

- **Input** — JPEG, PNG, GIF, WebP, HEIC/HEIF, TXT, Markdown, CSV, HTML/HTM, PDF, DOCX, XLSX, PPTX and ZIP. HTML extraction reads static text and tables without running page scripts.
- **Output** — XLSX, CSV, DOCX, PDF, PPTX, TXT and ZIP. Public presentations can use available CC0 or public-domain photos from Wikimedia Commons. Check photo matches, facts and citations before sharing.
- **Limits** — up to 10 attachments and 100 MiB per upload, up to 50 files after extraction. See [file limits and examples](FILES.md) for additional processing limits.

### Models and context

Omni uses RouterAI. Set `AI_MODEL` for standard text conversations and `AI_FILE_MODEL` for file tasks and personal photos. Studio uses separate planning and image models. Model availability and pricing depend on the provider.

Personal chat history has an approximate 13,000-token input budget. When it overflows, Omni keeps roughly 5,000 recent tokens at a turn boundary. The current question, instructions, images and search results are additional. Shared requests use up to 20 messages by default. For example, `@ai 50` requests a wider window within the token budget.

With `SERPER_API_KEY`, public queries can use web search. Include “без интернета” to skip search. Search planning, page reads and model responses may be charged separately.

## Privacy and data storage

Omni encrypts message bodies, private attachments and Studio content on the server with AES-256-GCM. Separate keys are derived with HKDF. The server can decrypt data. Omni does **not** provide end-to-end encryption. Accounts, contact relationships, timestamps, reactions and usage metadata remain readable to the service.

AI requests send relevant content to external providers. Search queries can include topics from the conversation. There is no automatic anonymization. Use test data when evaluating the service.

PostgreSQL stores accounts and messages. Redis tracks transient state. Local files and SQLite databases under `instance/` and `uploads/` hold attachments, Studio data and administrative settings. Use persistent storage on a single host. Keep a separate protected copy of `OMNI_DATA_KEY`. Losing it makes encrypted data unreadable.

## Local development

Use Python 3.11 or 3.12 on Linux or macOS, PostgreSQL and Redis 6.2+. PDF export requires DejaVu Sans. The Compose file starts PostgreSQL and Redis only. Its development credentials are unsuitable for production.

```bash
git clone https://github.com/alex-core404/omni-core.git
cd omni-core
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
docker compose up -d db redis
```

For a **new local database only**, create a private environment file once. Existing installations must keep their original encryption key and follow the [storage guide](STORAGE.md).

```bash
(
  set -eu
  umask 077
  set -C
  cat > .env <<ENV
DATABASE_URL=postgresql://omni_user:omni_password@localhost:5432/omni_db
SECRET_KEY=$(openssl rand -hex 32)
OMNI_DATA_KEY=$(openssl rand -base64 32)
ACCESS_TOKEN_EXPIRE_MINUTES=1440
ALGORITHM=HS256
ROUTERAI_API_KEY=
SERPER_API_KEY=
ENV
)
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [Omni locally](http://127.0.0.1:8000/static/app.html). Add provider credentials to enable AI features. Web push requires `VAPID_PUBLIC_KEY` and `VAPID_PRIVATE_KEY`. Restart the service after changing environment variables.

## Testing and operations

```bash
python -m unittest discover -s tests -v
```

The test suite uses isolated data and mocked model calls. The tokenizer may download its vocabulary on first use. Scripts for comparing live models can incur charges.

Deployment helpers target a single Linux host with systemd. Store the SSH destination as a single `user@host` line in a local `.omni-host` file. Review paths, proxy settings and service names before deployment. See [administration and backups](ADMIN.md) for operational checks. Git contains source code only. Back up the database, private files and configuration separately.

## Project layout

| Path | Purpose |
| --- | --- |
| `app/routers/` | HTTP and WebSocket endpoints, authentication, Studio and administration |
| `app/file_tasks/` | Document extraction, AI jobs, encrypted storage and export |
| `app/static/` | Web client, profile, Studio, administration and service workers |
| `app/crypto.py` | Encryption and key derivation |
| `migrations/` | PostgreSQL schema migrations |
| `scripts/` | Diagnostics, deployment, backup and migration tools |
| `tests/` | Regression tests |

**Author** — [Aleksandr Sotnikov](https://github.com/alex-core404) · [License](LICENSE)
