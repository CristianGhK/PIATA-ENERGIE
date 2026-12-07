# ⚡ SEN Monitor — Platformă Automată de Analiză Piață Energie & Impact de Mediu (România)

Platformă locală (Python + SQLite + Streamlit/Plotly) care actualizează automat **la fiecare oră** baza de date cu:
- **Prețul energiei electrice pe PZU (OPCOM)** — intervale oficiale de 15 minute (PT15M) + medii orare în `RON/MWh` și `EUR/MWh`, volume tranzacționate și prețuri regionale (`HU`, `BG`, `DE-LU`);
- **Structura producției de energie în SEN (Transelectrica)** — Nuclear, Hidro, Eolian, Fotovoltaic, Biomasă, Stocare, Hidrocarburi, Cărbune (inclusiv defalcare Lignit/Huilă din ENTSO-E);
- **Rata de Import / Export la nivelul SEN** — Sold net (`+` Import / `-` Export, în MW și `%` din consum) + fluxuri fizice transfrontaliere (`HU`, `BG`, `RS`, `UA`, `MD`);
- **Emisii de $\text{CO}_2$ echivalent specifice ($\text{g CO}_2\text{e}/\text{kWh}$)** calculate automat pe ambele metodologii:
  - **Direct / Operare (Scope 2 / ANRE)** — atât pe producție internă, cât și ajustat cu importurile pe granițe;
  - **Lifecycle Assessment (IPCC AR5/AR6 LCA)** — amprenta completă pe ciclul de viață;
  - **Factor de Emisie Marginal (MEF)** + estimarea componentei **EU ETS** în prețul PZU.

---

## Pornire rapidă

### 1. Publicare online gratuită (24/7 pe orice device)
Urmează ghidul de 3 minute din [`DEPLOY_CLOUD.md`](DEPLOY_CLOUD.md) pentru a urca proiectul pe **GitHub** (colectare automată orară 24/7 prin GitHub Actions) și a-l publica pe **Streamlit Community Cloud** (`streamlit_app.py`).

### 2. Rulare locală (opțional)
Poți da dublu-click pe `Porneste_Dashboard.command` sau din Terminal:
```bash
./control.sh dashboard
```
Aplicația se va deschide în browser la `http://localhost:8501`.

### 2. Control automatizare orară din Terminal
```bash
# Pornește colectarea automată orară (rulează la minutul :05 din fiecare oră + colectare imediată)
./control.sh start

# Verifică starea automatizării și numărul de ore din baza de date
./control.sh status

# Oprește automatizarea orară
./control.sh stop

# Colectare manuală imediată (fără a lăsa daemonul pornit)
./control.sh collect

# Backfill istoric (ex. ultimele 90 sau 365 de zile)
./control.sh backfill --days 90

# Export rapid Excel multi-sheet (.xlsx) sau CSV
./control.sh export --format xlsx
./control.sh export --format csv
```

---

## Structura proiectului

- `data/sen_energie.db` — Baza de date SQLite (tabelele `hourly_sen_data`, `pzu_15min_data`, `collector_runs`, view `v_daily_summary`).
- `config/emission_factors.json` — Factorii de emisie $\text{CO}_2\text{e}$ configurabili (Direct ANRE/Scope 2 + IPCC LCA + intensități țări vecine + parametri EU ETS și BESS).
- `src/sen_monitor/` — Colectoarele (OPCOM, Transelectrica, Energy-Charts/ENTSO-E, curs EUR/RON BCE), motorul de emisii, analizele de piață (Capture Price, BESS, Client 24/7), exportatorul Excel și daemonul orar.
- `dashboard/app.py` — Dashboard-ul web interactiv cu 6 secțiuni analitice.
- `exports/` — Rapoartele Excel/CSV exportate.
- `logs/scheduler.log` — Jurnalul rulărilor automate orare.
