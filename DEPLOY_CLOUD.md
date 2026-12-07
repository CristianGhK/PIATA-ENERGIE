# Publicare gratuită online (Streamlit Community Cloud + GitHub Actions 24/7)

Această configurație îți oferă:
- **Un site web accesibil de pe orice device** (Mac, Windows, iPhone, Android) fără nicio instalare;
- **Colectare automată 24/7 la fiecare oră** (la minutul `:05`) pe serverele GitHub — baza de date `data/sen_energie.db` se actualizează continuu chiar și când laptopul este închis;
- **Cost: 0 €/lună** (planurile gratuite GitHub + Streamlit Community Cloud).

> Fișierul `.gitignore` este deja configurat astfel încât să încarce doar codul, tema `.streamlit/config.toml`, automatizarea `.github/workflows/hourly_collect.yml` și baza de date curată `data/sen_energie.db` (~1,6 MB, pre-populată cu 90 de zile de date reale), ignorând automat `.venv/`, `logs/` și `exports/`.

---

## Pasul 1 — Încarcă proiectul pe GitHub

### Varianta A (Recomandată pe Mac — fără Terminal și fără Xcode): GitHub Desktop
1. Creează un cont gratuit pe [github.com](https://github.com) (dacă nu ai deja) și instalează aplicația gratuită [GitHub Desktop](https://desktop.github.com).
2. Autentifică-te în **GitHub Desktop** cu contul tău GitHub.
3. Din meniul **File → Add Local Repository...** alege folderul acestui proiect (`PIATA ENERGIE`).
4. Când îți spune că nu este încă un repository Git, apasă **create a repository** → păstrează numele (ex. `sen-monitor-ro`) și apasă **Create Repository**.
5. Apasă butonul **Publish repository** din bara de sus:
   - Debifează **Keep this code private** dacă vrei minute nelimitate în GitHub Actions (sau lasă-l **Private** — GitHub oferă 2.000 minute/lună gratuite, suficiente pentru rulare orară 24/7, iar Streamlit Cloud permite 1 aplicație privată gratuită).
   - Apasă **Publish Repository**.

### Varianta B (Din Terminal, dacă ai `git` instalat)
1. Creează un repository gol pe [github.com/new](https://github.com/new) (ex. `sen-monitor-ro`, **fără** README/`.gitignore`).
2. Rulează în Terminal (înlocuind `USERUL-TAU` cu username-ul tău GitHub):
   ```bash
   cd "/Users/cristiangheorghiu/Desktop/CONSULTANTA/PFA/PIATA ENERGIE"
   git init -b main
   git add .
   git commit -m "Initial commit: SEN Monitor Romania"
   git remote add origin https://github.com/USERUL-TAU/sen-monitor-ro.git
   git push -u origin main
   ```
   *(Notă: dacă macOS îți cere instalarea Command Line Tools la prima rulare `git`, apasă Install sau folosește Varianta A cu GitHub Desktop.)*

---

## Pasul 2 — Verifică automatizarea orară 24/7 în GitHub Actions

1. Deschide repository-ul tău pe `github.com` și intră în tab-ul **Actions**.
2. Dacă apare butonul verde **I understand my workflows, go ahead and enable them**, apasă-l.
3. Din stânga selectează **Colectare orara SEN & OPCOM PZU (24/7)** → apasă **Run workflow** → **Run workflow** pentru prima verificare instant.
4. De acum înainte, GitHub va rula colectorul automat **în fiecare oră la minutul `:05`**, va prelua OPCOM PZU + Transelectrica SEN + piețele regionale, va calcula emisiile $\text{CO}_2\text{e}$ și va salva noua versiune a `data/sen_energie.db`.
   - *Sfat:* Din același buton **Run workflow** poți alege oricând `mode = backfill` (ex. `180` sau `365` zile) ca să extinzi istoricul bazei de date.

---

## Pasul 3 — Publică site-ul pe Streamlit Community Cloud

1. Intră pe [share.streamlit.io](https://share.streamlit.io) și autentifică-te cu contul tău **GitHub**.
2. Apasă **Create app** → **Deploy a public app from GitHub** (sau **Deploy a private app**).
3. Completează:
   - **Repository:** `USERUL-TAU/sen-monitor-ro`
   - **Branch:** `main`
   - **Main file path:** `streamlit_app.py`
   - **App URL:** ex. `sen-monitor-ro.streamlit.app`
4. Apasă **Deploy!**

În 1–2 minute platforma este online și o poți deschide de pe **telefon, tabletă, Mac sau Windows**. De fiecare dată când GitHub Actions actualizează baza de date din oră în oră, aplicația preia automat ultimele cifre!

---

## Acces privat (opțional)
Dacă vrei ca site-ul să fie vizibil doar pentru tine sau anumiți clienți: în **Streamlit Community Cloud** deschide **Manage app → Settings → Sharing**, alege **Private** și adaugă adresele de email autorizate.
