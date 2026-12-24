# VidyaAI — Academic Study & Teaching Agent

A multilingual (**English · తెలుగు · हिन्दी**), mobile-ready (**Web + Installable PWA**) AI chatbot built for **Teachers** and **Students**. Anyone with the link can use it immediately, grounded directly in a configurable **Google Drive course folder**, powered by free-tier **Groq** and **OpenRouter** AI models.

## Features

- **Student Mode**
  - Strictly grounded **Q&A chat** answered from the teacher's synced Google Drive course materials, with inline filename citations and clickable source links.
  - **Unit / file filter** to focus questions on a specific document.
  - **Interactive Quiz Practice** (MCQs, True/False, Fill-in-the-Blank, Short Answer, Long Essay, Match Pairs) with instant grading, optional timer, explanations, and score summary.
  - **Voice input & Read aloud** in English (`en-IN`), Telugu (`te-IN`), and Hindi (`hi-IN`).
- **Teacher Mode**
  - **Configurable Google Drive Course Source** in Settings — paste any *"Anyone with the link → Viewer"* Drive folder URL or ID and sync directly (**no Google OAuth login needed**; optional Drive API v3 key supported too). Supports up to `250` files / depth `4` by default (configurable via `MAX_DRIVE_FILES` and `MAX_DRIVE_DEPTH`). Also supports direct file uploads (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.csv`, `.txt`, `.md`).
  - **Quiz & Question Paper Builder** — multi-format, difficulty, marks per question, Bloom's taxonomy level, print Question Paper (without answers) or print Answer Key.
  - **Teacher Academic Studio** — generic academic document agent for:
    - **Teaching Notes**
    - **Q&A Banks** (Short & Long answers)
    - **Teaching Diaries / Lesson Logs**
    - **Curricular / Lesson Plans** (COs, weekly schedule, pedagogy)
    - **Assignments & Evaluation Rubrics**
    - **Custom Academic Documents** (Viva questions, Lab manuals, Revision sheets, Case studies, etc.)
  - **Saved Library** — reopen, copy, download as `.md`, or print/save as PDF.
  - **Optional Teacher Settings PIN** (disabled by default so anyone with the link has zero friction).
- **Free AI Models (Automatic Fallback)**
  - **Groq (Free Tier)**: `openai/gpt-oss-120b` (recommended, 500 tok/s), `openai/gpt-oss-20b`, `qwen/qwen3.8-27b` (great for Telugu & Hindi)
  - **OpenRouter (Free Models)**: `google/gemma-4-31b-it:free`, `openrouter/free` (auto-router), `google/gemma-4-26b-a4b-it:free`, `nvidia/nemotron-3-ultra-550b-a55b:free`, `nvidia/nemotron-3.5-lightning:free`, `z-ai/glm-5.3:free`
  - If both API keys are configured, VidyaAI automatically falls back if one provider hits a rate limit.
- **Web + Mobile App (PWA)**
  - Fully responsive desktop sidebar & mobile bottom navigation, light/dark themes, and installable on **Android, iOS, Windows, and macOS** straight from the browser (`Add to Home Screen`).

## Free API Keys

1. **Groq (recommended, very fast free tier):** [console.groq.com](https://console.groq.com) → API Keys → Create Key.
2. **OpenRouter (backup free models):** [openrouter.ai](https://openrouter.ai) → Keys → Create Key.

You can set `GROQ_API_KEY` / `OPENROUTER_API_KEY` as server environment variables (recommended for public deployments so students & teachers don't need to enter keys) **or** paste them in **Teacher Mode → Drive & Settings**.

## Local Development

```bash
git clone https://github.com/RKMEDURI/agentic_ai_free.git
cd agentic_ai_free
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # add GROQ_API_KEY or OPENROUTER_API_KEY (optional)
uvicorn backend.main:app --reload --port 8000
```

Open `http://localhost:8000`.

## Free Internet Hosting Options

### Option 1: Render (Free Web Service — One-Click Blueprint)
1. Click to deploy: [Deploy on Render](https://render.com/deploy?repo=https://github.com/RKMEDURI/agentic_ai_free) — or go to [render.com](https://render.com) → **New → Blueprint** → select `RKMEDURI/agentic_ai_free` (Render detects `render.yaml`).
2. Add `GROQ_API_KEY` and/or `OPENROUTER_API_KEY` (and optionally `DEFAULT_DRIVE_FOLDER_ID`).
3. Deploy — you get a live HTTPS URL that works on Web and Mobile!

### Option 2: Hugging Face Spaces (Free Docker Space)
1. Create a new **Space** → SDK: **Docker** (Blank).
2. Connect/push this repo to the Space.
3. In Space **Settings → Variables and secrets**, set `PORT=7860`, `GROQ_API_KEY`, and optionally `OPENROUTER_API_KEY` / `DEFAULT_DRIVE_FOLDER_ID`.

### Option 3: Google Cloud Run / Railway
Both work directly with the included `Dockerfile` (and `railway.json`). Set `GROQ_API_KEY` / `OPENROUTER_API_KEY` in service variables and deploy.

## Mobile App Installation (PWA)

1. Open your deployed HTTPS URL in Chrome (Android) or Safari (iOS).
2. Tap **Install App** (or browser menu → **Add to Home Screen**).
3. VidyaAI opens full-screen like a native mobile app with bottom tab navigation and offline shell support.

## Project Structure

```
vidya-ai/
├── backend/
│   ├── main.py          # FastAPI REST API + static PWA server
│   ├── drive_sync.py    # Google Drive API v3 + zero-key public folder syncer
│   ├── extractor.py     # PDF, DOCX, PPTX, XLSX, CSV, TXT, MD, HTML extraction & chunking
│   ├── rag.py           # Pure-Python BM25 + unit/filename boost retriever
│   ├── llm.py           # Groq & OpenRouter client, multilingual prompts, quiz JSON parser
│   └── storage.py       # SQLite persistence (settings, sources, chunks, artifacts)
├── frontend/
│   ├── index.html       # Responsive Web + Mobile PWA shell
│   ├── styles.css       # Editorial light/dark theme + print stylesheets
│   ├── i18n.js          # English, Telugu (తెలుగు) & Hindi (हिन्दी) translations
│   ├── app.js           # Chat, voice I/O, Quiz Player, Teacher Studio, Settings
│   ├── manifest.webmanifest
│   ├── sw.js
│   └── icons/
├── tests/
│   └── test_app.py      # Unit & API tests
├── Dockerfile
├── render.yaml
├── railway.json
└── .github/workflows/ci.yml
```

## Running Tests

```bash
pytest -v
```
