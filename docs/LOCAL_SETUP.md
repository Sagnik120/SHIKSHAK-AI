# Local setup, run and troubleshooting

Everything needed to run Shikshak AI on your own machine. The short version is in the [README](../README.md#run-it-locally).

## Setup

### 📋 Prerequisites

| Tool | Version | Required? | Why |
| :--- | :--- | :---: | :--- |
| 🐍 **Python** | 3.10 or newer (3.11 recommended) | ✅ | Backend and AI modules |
| 🟩 **Node.js** | 22.13 or newer (LTS) | ✅ | Next.js frontend (pnpm 11 needs it) |
| 📦 **pnpm** | 11 (pinned in `FRONTEND/package.json`; `corepack enable` picks it up) | ✅ | Frontend package manager |
| 🌿 **Git** | any | ✅ | Cloning the repo |
| 🎞️ **FFmpeg** | any recent | ➖ Optional | Faster video composition. A bundled copy is used if it's missing |
| 🔤 **FriBidi** | any | ➖ Optional | Correct Hindi text shaping on video boards (macOS / Linux) |
| 🔑 **Gemini API key** | — | ➖ Recommended | Live AI teaching. Free from [Google AI Studio](https://aistudio.google.com/app/apikey). Without it, a built-in offline teacher runs |

Pick your operating system and follow the steps **in order**. Each step ends with a ✅ check, so you know it worked before moving on.

<details open>
<summary><h3>🪟 Windows 10 / 11</h3></summary>

> Run these in **PowerShell**. Commands for the classic Command Prompt are given where they differ.

**1️⃣ Install the tools** (skip any you already have)
```powershell
winget install -e --id Python.Python.3.11
winget install -e --id OpenJS.NodeJS.LTS
winget install -e --id Git.Git
winget install -e --id Gyan.FFmpeg        # optional
```
Close and reopen PowerShell so the new tools are on your `PATH`, then:
```powershell
npm install -g pnpm
```
✅ Check: `py --version`, `node --version` and `pnpm --version` all print a version.

**2️⃣ Get the code**
```powershell
git clone https://github.com/Sagnik120/SHIKSHAK-AI.git
cd SHIKSHAK-AI
```

**3️⃣ Create and activate a Python virtual environment**
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
```
> If activation is blocked ("running scripts is disabled"), run once:
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then activate again.
> In **Command Prompt**, activate with `.venv\Scripts\activate.bat`.

✅ Check: your prompt now starts with `(.venv)`.

**4️⃣ Install the backend dependencies**
```powershell
python -m pip install --upgrade pip
pip install -r requirements.txt
```
> Low on memory or disk? Use `pip install -r requirements-lite.txt` instead.

**5️⃣ Create your environment file**
```powershell
Copy-Item .env.example .env        # Command Prompt: copy .env.example .env
```
Open `.env` in any editor and (optionally) set `GEMINI_API_KEY`. See [🔧 Environment variables](#-environment-variables).

**6️⃣ Install the frontend dependencies**
```powershell
cd FRONTEND
pnpm install
cd ..
```
✅ Done. Continue to [🚀 How to run](#run).

</details>

<details>
<summary><h3>🍎 macOS (Intel & Apple Silicon)</h3></summary>

**1️⃣ Install the tools** with [Homebrew](https://brew.sh) (skip any you already have)
```bash
brew install python@3.11 node git ffmpeg fribidi
npm install -g pnpm
```
> `fribidi` makes Hindi text on video boards join correctly. `scripts/run_server.py` finds it automatically.

✅ Check: `python3.11 --version`, `node --version` and `pnpm --version` all print a version.

**2️⃣ Get the code**
```bash
git clone https://github.com/Sagnik120/SHIKSHAK-AI.git
cd SHIKSHAK-AI
```

**3️⃣ Create and activate a Python virtual environment**
```bash
python3.11 -m venv .venv
source .venv/bin/activate
```
✅ Check: your prompt now starts with `(.venv)`.

**4️⃣ Install the backend dependencies**
```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```
> Low on memory or disk? Use `pip install -r requirements-lite.txt` instead.

**5️⃣ Create your environment file**
```bash
cp .env.example .env
```
Open `.env` and (optionally) set `GEMINI_API_KEY`. See [🔧 Environment variables](#-environment-variables).

**6️⃣ Install the frontend dependencies**
```bash
cd FRONTEND && pnpm install && cd ..
```
✅ Done. Continue to [🚀 How to run](#run).

</details>

<details>
<summary><h3>🐧 Linux (Ubuntu / Debian)</h3></summary>

**1️⃣ Install the tools** (skip any you already have)
```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git ffmpeg libfribidi0 libraqm0 curl
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt install -y nodejs
sudo npm install -g pnpm
```
> On **Fedora**, use `sudo dnf install python3 python3-pip git nodejs fribidi` (FFmpeg is optional: a bundled copy is used if it's missing).

✅ Check: `python3 --version` shows 3.10 or newer, and `node --version` and `pnpm --version` print a version.

**2️⃣ Get the code**
```bash
git clone https://github.com/Sagnik120/SHIKSHAK-AI.git
cd SHIKSHAK-AI
```

**3️⃣ Create and activate a Python virtual environment**
```bash
python3 -m venv .venv
source .venv/bin/activate
```
✅ Check: your prompt now starts with `(.venv)`.

**4️⃣ Install the backend dependencies**
```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```
> Low on memory or disk? Use `pip install -r requirements-lite.txt` instead.

**5️⃣ Create your environment file**
```bash
cp .env.example .env
```
Open `.env` and (optionally) set `GEMINI_API_KEY`. See [🔧 Environment variables](#-environment-variables).

**6️⃣ Install the frontend dependencies**
```bash
cd FRONTEND && pnpm install && cd ..
```
✅ Done. Continue to [🚀 How to run](#run).

</details>

### 🧰 Optional extras (all operating systems)

| What | Command | When to use it |
| :--- | :--- | :--- |
| ⬇️ Pre-download embedding & reranker models | `python scripts/setup_and_download_models.py` | Makes the first document lesson faster |
| 🩺 Check your setup | `python scripts/preflight_check.py` | Verifies keys, models and folders before a demo |
| 🔗 Point the frontend at another backend | create `FRONTEND/.env.local` with `NEXT_PUBLIC_BACKEND_URL=http://localhost:8000` | Backend on a different host or port |

### 🔧 Environment variables

Everything has a working default, so **the app runs with an untouched `.env`**. These are the ones worth knowing:

| Variable | Default | What it does |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | *(empty)* | 🔑 Live AI teaching. Empty = built-in offline teacher |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Which Gemini model to use |
| `SECRET_KEY` | *(auto-generated)* | Signs login tokens. If empty, one is generated and saved to `data/.secret_key` |
| `EMAIL_DEV_FALLBACK` | `true` | Shows OTP codes on screen instead of emailing them (local use) |
| `SMTP_*` / `RESEND_API_KEY` | *(empty)* | Real email delivery for OTPs |
| `DATABASE_URL` | `sqlite:///data/shikshak.db` | Database location |
| `CHROMA_PERSIST_DIR` | `chroma_db` | Vector store location |
| `CORS_ORIGINS` | *(local dev origins)* | Extra frontend origins allowed to call the API |
| `AVATAR_STYLE` | `illustrated` | Set to `classic` for the original simple avatar |

Generate a strong secret key (any OS):
```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

---

## Run

### 🅰️ Option A · Full stack (recommended)

Use **two terminals**, both opened in the `SHIKSHAK-AI` folder.

| | 🍎 macOS / 🐧 Linux | 🪟 Windows (PowerShell) |
| :--- | :--- | :--- |
| **Terminal 1: backend** | `source .venv/bin/activate`<br/>`python scripts/run_server.py` | `.\.venv\Scripts\Activate.ps1`<br/>`python scripts\run_server.py` |
| **Terminal 2: frontend** | `cd FRONTEND`<br/>`pnpm dev` | `cd FRONTEND`<br/>`pnpm dev` |

When both are up:

| | Address |
| :--- | :--- |
| 🖥️ **App** | **http://localhost:3000** |
| ⚙️ API | http://localhost:8000 |
| 📖 Interactive API docs | http://localhost:8000/api/docs |

> [!NOTE]
> The backend prints a short **preflight summary** on start (database, email, LLM, Hindi text shaping), so you can confirm everything at a glance.

### 🅱️ Option B · Backend with the legacy UI only
```bash
python scripts/run_server.py
```
➡️ Open **http://localhost:8000**: the backend also serves the original static frontend from `modules/frontend`.

### 🅲 Option C · Docker (any OS)
```bash
cp .env.example .env            # Windows: Copy-Item .env.example .env
docker compose up --build
```
➡️ Open **http://localhost:8000**. Accounts, lessons and the vector store persist in Docker volumes.

### 🏭 Production build of the frontend
```bash
cd FRONTEND
pnpm build
pnpm start
```

### 🔑 Demo accounts

These are created automatically on first start:

| Role | Email | Password |
| :--- | :--- | :--- |
| 👩‍🎓 Learner | `demo@shikshak.ai` | `DemoStudent@123` |
| 👨‍🏫 Mentor | `teacher@shikshak.ai` | `DemoStudent@123` |
| 🛡️ Admin | `admin@shikshak.ai` | `DemoStudent@123` |

> Change the shared password with `DEFAULT_DEMO_PASSWORD`, or turn seeding off with `SEED_DEFAULT_USERS=false`.

---

---

## Two-minute walkthrough

| # | Do this | What it shows |
| :---: | :--- | :--- |
| 1️⃣ | Log in as `demo@shikshak.ai` | The home page asks **"How do you want to learn?"** |
| 2️⃣ | Choose **🎓 Learn AI from zero**, or open **Learning path** and type a topic | A personal route with a reason for every step |
| 3️⃣ | Take the **📝 placement check** (≈6 questions) | Concepts you know are skipped; your starting level is set |
| 4️⃣ | Click **Continue** on the next step | The classroom: avatar video, visual boards, a **●●●○○ difficulty meter** |
| 5️⃣ | Answer a checkpoint **wrong on purpose** | The lesson re-explains more simply; open the **💡 Why?** tab to see the reason |
| 6️⃣ | Answer two **right in a row** | *"Stepping up"*: the next part goes deeper |
| 7️⃣ | Finish and open the **📊 Report** | Strengths, gaps, the Why? log, and **Continue** to the next step on your route |
| 8️⃣ | Open **🔬 Practice Lab** | Predict → run → see why: gradient descent, overfitting, attention |
| 9️⃣ | On a lesson's **Practice** page, click **Fresh practice** | New questions aimed at your weak spots, at your level |
| 🔟 | Type a brand-new AI topic in the skill-map search | The map **grows a new branch** under its prerequisites |

> [!TIP]
> **Show spaced review instantly.** Reviews are normally due 2 days after mastering a concept. To make them due now:
> ```bash
> python scripts/make_reviews_due.py demo@shikshak.ai
> ```
> Refresh the home page and a **🔄 Time to refresh** card appears.

📦 Want to test grounded lessons? Upload any PDF, DOCX, or text file via the **Upload Document** tab to generate a custom syllabus and grounded lesson.

---

## Testing

```bash
pytest modules/backend/tests modules/ai_agent_orchestration/tests   # backend + agents
pytest tests/unit                                                    # fast unit tests
pytest tests/integration                                             # cross-module tests
python scripts/e2e_full_pipeline.py                                  # full ingest → lesson → evaluation run
```
```bash
cd FRONTEND
pnpm exec tsc --noEmit        # type-check the frontend
pnpm lint                     # lint
```

---

## Troubleshooting

| Symptom | 🪟 Windows | 🍎 macOS | 🐧 Linux |
| :--- | :--- | :--- | :--- |
| `python` / `node` not found | Reopen PowerShell after installing; use `py` instead of `python` | Use `python3.11`; check `brew doctor` | Use `python3`; reopen the terminal |
| Can't activate `.venv` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` | `source .venv/bin/activate` | `source .venv/bin/activate` |
| Hindi on video boards looks jumbled | Usually fine with the standard Pillow wheel | `brew install fribidi`, start via `scripts/run_server.py` | `sudo apt install libfribidi0 libraqm0` |
| `ffmpeg not found` (warning) | `winget install Gyan.FFmpeg` (optional) | `brew install ffmpeg` (optional) | `sudo apt install ffmpeg` (optional) |

| Symptom (any OS) | Fix |
| :--- | :--- |
| 🔌 Frontend shows a network error | Make sure the backend is running on port 8000, or set `NEXT_PUBLIC_BACKEND_URL` |
| 🆕 New features don't appear after pulling | Restart the backend (new database columns are added on start), then hard-refresh the browser (`Ctrl/Cmd + Shift + R`) |
| 🐢 First document lesson is slow | Embedding models download on first use; run `python scripts/setup_and_download_models.py` beforehand |
| ✉️ No OTP email | Keep `EMAIL_DEV_FALLBACK=true`: the code is shown on screen |
| 💾 Low memory | Install with `requirements-lite.txt` |
| 🤖 Answers feel generic | Set `GEMINI_API_KEY`; without it the offline teacher is used |
