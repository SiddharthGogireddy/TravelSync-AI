# TravelSync AI

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.128+-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![React 19](https://img.shields.io/badge/React-19.2-61DAFB.svg?logo=react&logoColor=white)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.9-3178C6.svg?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![Tests](https://img.shields.io/badge/Tests-402%20Passing-brightgreen.svg)]()
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**TravelSync AI** is an intelligent, full-stack collaborative travel planning and execution platform powered by Google Gemini and FastAPI. It designs personalized, multi-traveler, day-by-day itineraries, dynamically adapts schedules against live weather forecasts, tracks group budgets with multi-currency conversion, supports real-time group collaboration, and exports publication-ready travel PDF journals.

---

## Key Features

### 1. AI-Powered Itinerary Engine
- **Multimodal Planning with Gemini**: Generates comprehensive, balanced day schedules tailored to traveler preferences (pace, budget, interests, dietary needs).
- **Graceful Deterministic Fallback**: Maintains robust offline itinerary synthesis if external AI services are unreachable or throttled.
- **Natural Language Conversational Editing**: Update trips in plain English (e.g., *"Make Day 2 more relaxed and add historic landmarks"*).
- **Automatic Constraint Repair**: When a plan breaks your limits (daily distance, budget, minimum attractions, must-visit or avoided places), the planner fixes it with plain rules, without the AI: it reorders, moves or swaps stops, adds missing must-visits, and steps hotel, food or activity tiers down to cheaper options. Must-visits are never removed and opening hours are kept. Every change, and anything it couldn't fix, is listed in the trip's constraints card. *Single-destination trips only for now: multi-destination trips are not checked against planning constraints or repaired yet.*

### 2. Multi-Destination & Smart Date Selection
- **Multi-City Routing**: Organizes complex multi-destination trips with segmented day allocations, transport time calculations, and stopover recommendations.
- **Flexible Date Suggester**: Uses Open-Meteo forecasts (up to 16 days) and seasonal historical climate normals to find ideal travel windows based on weather and weekend alignment.

### 3. Weather-Aware Realtime Replanning
- **Live Disruption Alerts**: Flags outdoor activities affected by rain, heatwaves, or high winds.
- **Active Day Replanning**: Allows mid-trip recalculation based on current GPS location, remaining daylight, and already-visited attractions.

### 4. Group Collaboration & Social Travel
- **Role-Based Access Control**: Secure trip sharing with granular permissions (`owner`, `editor`, `viewer`).
- **Cryptographic Invitations**: Time-limited invite links with secure token claims.
- **Live Group Chat & Attraction Comments**: Chat with traveling companions and leave threaded notes on specific itinerary spots.

### 5. Multi-Currency Budgeting & Expenses
- **Live & Cached Exchange Rates**: Cross-rate calculations across major global currencies with offline baseline rate fallbacks.
- **Collaborative Expense Tracker**: Split bills, categorize spends, and monitor real-time remaining budget.

### 6. Archival, Export & Offline Access
- **Vector PDF Travel Journals**: Generates branded, print-ready travel brochures using ReportLab.
- **Calendar Synchronization**: One-click `.ics` export for Google Calendar, Apple Calendar, and Outlook.
- **PWA & Offline Resilience**: Progressive Web App capabilities for travelers on the move.

---

## Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **Backend** | FastAPI, Python 3.12, Uvicorn, Gunicorn, Pydantic v2, PyJWT, Cryptography, ReportLab |
| **Frontend** | React 19, TypeScript 5.9, Vite 8, Tailwind CSS, React-Leaflet / OpenStreetMap, Lucide Icons, Recharts |
| **AI / LLM** | Google Gemini (`gemini-3.8-flash` / `google-genai` SDK) |
| **External APIs** | Open-Meteo (Weather), OpenStreetMap Nominatim / OSRM (Geocoding & Routing), OpenTripMap |
| **Storage** | SQLite with WAL mode, JSON fallback storage |
| **Testing** | Pytest, AnyIO, Starlette TestClient (402 automated tests) |
| **Deployment** | Docker (Multi-stage), Docker Compose, Render Blueprint, Railway |

---

## Getting Started

### Prerequisites
- Python 3.12+
- Node.js 20+ and npm
- (Optional) Docker and Docker Compose

### 1. Clone & Setup Environment

```bash
git clone https://github.com/your-username/TravelSync-AI.git
cd "TravelSync AI"

# Copy environment template
cp .env.example .env
```

Edit `.env` and provide your credentials:
```env
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.8-flash
JWT_SECRET_KEY=your-secure-random-32-byte-secret-key-here
AUTH_DEV_MODE=true
ALLOWED_ORIGINS=http://localhost:5173,http://localhost:8000
```

### 2. Run Backend

```bash
# Create and activate virtual environment
python -m venv venv
# On Windows:
.\venv\Scripts\activate
# On Linux/macOS:
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Start FastAPI server
uvicorn backend.app:app --reload --port 8000
```
Interactive API documentation will be available at: `http://localhost:8000/docs`

### 3. Run Frontend

In a separate terminal:
```bash
cd frontend
npm install
npm run dev
```
Open your browser at: `http://localhost:5173`

---

## Running with Docker

### Docker Compose (Recommended for Local Full-Stack)

Run both backend and compiled frontend in a single container with persistent volume storage:

```bash
docker compose up -d --build
```
Access the application at: `http://localhost:8000`

---

## Automated Test Suite

TravelSync AI includes a rigorous test suite of 443 unit and integration tests covering security, rate-limiting, external service resilience, and travel algorithms:

```bash
# Run all backend tests
pytest

# Run tests with short traceback
pytest -q

# Run frontend build and type-checking
cd frontend
npm run build
npm run lint
```

## Constraint Repair Benchmark

The real planner (`build_trip`) was run offline on simulated trips. The places, hotels, routes and weather are **made up**; only the city centre coordinates are real. Each trip was labelled possible or impossible, with a reason, before any run, and checked by an independent checker. Full results, every failure and the first (before-fixes) results are in [benchmarks/results.md](benchmarks/results.md).

| Trips passed | Original planner (43e881d) | Fixed planner, repair off | Fixed planner, repair on |
|---|---|---|---|
| **50 new simulated trips** (main result) | 40% (20/50) | 52% (26/50) | **80% (40/50)** |
| ...possible only | 50% (20/40) | 65% (26/40) | **100% (40/40)** |
| 50 simulated trips (used to find the bugs) | 36% (18/50) | 48% (24/50) | 80% (40/50) |
| ...possible only | 45% (18/40) | 60% (24/40) | 100% (40/40) |

The 10 impossible trips in each set fail or stay unverified, as labelled. With repair on, 8 of the 40 new trips passed only after a hotel, food or activity tier was lowered. Rerun with `python -m benchmarks.run_benchmark`.

---

## Production Deployment Options

### Option 1: Render (Single-Service Full-Stack)
TravelSync AI includes a preconfigured [render.yaml](render.yaml):
1. Connect your GitHub repository to [Render](https://render.com).
2. Create a new **Blueprint** service pointing to the repo.
3. Configure your `GEMINI_API_KEY` and set `AUTH_DEV_MODE=false`.
4. Attach a persistent disk mounted at `/app/backend/data`.

### Option 2: Decoupled (Vercel Frontend + Render/Railway Backend)
- **Frontend**: Deploy `frontend/` to Vercel. Set `VITE_API_URL` to your backend domain.
- **Backend**: Deploy the root repository to Railway, Render, or Fly.io using `uvicorn backend.app:app --host 0.0.0.0 --port $PORT`.
- **CORS**: Set `ALLOWED_ORIGINS=https://your-frontend.vercel.app` on the backend.

### Option 3: VPS Self-Hosted (Docker + Caddy/NGINX)
Deploy the included [Dockerfile](Dockerfile) behind Caddy for automated HTTPS:
```bash
docker compose up -d --build
```

---

## Project Structure

```
TravelSync AI/
├── backend/
│   ├── api/            # API endpoints & AI routing
│   ├── models/         # Pydantic schemas and request/response models
│   ├── routes/         # Modular FastAPI routers (planner, auth, chat, pdf, etc.)
│   ├── services/       # Core business logic (auth, external, planner, storage, pdf)
│   ├── data/           # SQLite databases & persistent user storage
│   └── app.py          # FastAPI application entrypoint & static SPA mounting
├── frontend/
│   ├── src/
│   │   ├── components/ # Reusable UI components & modals
│   │   ├── context/    # React state & theme providers
│   │   ├── pages/      # Application views (Home, Results, TripView, History)
│   │   ├── services/   # Frontend API clients (auth, currency, weather)
│   │   └── types/      # TypeScript interfaces
│   ├── package.json
│   └── vite.config.ts
├── tests/              # 402 Pytest test suites & fixtures
├── docs/               # Architecture, database schema, and product documentation
├── Dockerfile          # Multi-stage production container build
├── docker-compose.yml  # Container orchestration with volumes
├── render.yaml         # Render cloud deployment blueprint
├── requirements.txt    # Python dependencies
└── README.md           # Project documentation
```

---

## License

This project is licensed under the [MIT License](LICENSE).
