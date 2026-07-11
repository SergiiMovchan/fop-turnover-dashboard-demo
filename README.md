# FOP Turnover Dashboard

A Streamlit dashboard that tracks the yearly turnover of a group of sole proprietors
(**FOP** — *fizychna osoba-pidpryiemets*, the Ukrainian single-tax sole-proprietor
status) against the annual single-tax threshold, and forecasts when each one will
reach it. Income data is pulled from the [FinMap](https://finmap.online) accounting
API; the dashboard adds grouping, forecasting, and a multi-tenant deployment layer.

> **Why it matters:** a group-3 single-tax FOP that crosses the yearly turnover limit
> must switch to the general tax system or route new revenue through another FOP.
> Catching this weeks in advance — not after the fact — is the whole point.

> **This is an anonymized demo.** All names, accounts, and figures are synthetic.
> A built-in **demo mode** runs the full dashboard with generated data and no API key.

---

## Screenshots

*Demo mode, synthetic data.*

*FOP turnover table (with per-FOP forecasts) and the cumulative income chart:*

![Dashboard — table, forecasts and cumulative chart](docs/dashboard.png)

*Monthly and per-category breakdowns:*

![Dashboard — monthly and category breakdown](docs/breakdown.png)

---

## Quick start (demo mode)

No API key required — the app serves synthetic data:

```bash
pip3 install -r requirements.txt
DEMO_MODE=1 python3 -m streamlit run app.py --server.port 8501
```

Open http://localhost:8501.

### Real mode

```bash
python3 -m streamlit run app.py --server.port 8501
```

On first open you enter a FinMap API key. It is encrypted and stored server-side under
`.keys/`; the browser only keeps a random token in the URL (`?t=<token>`) — bookmark it.
Data refreshes **only** on demand (🔄 in the sidebar) or on process restart.

---

## What it does

| Feature | Notes |
|---------|-------|
| **Turnover vs. limit** | Per-FOP YTD income, % of the yearly limit, remaining headroom |
| **Forecasting** | Linear projection from a 7-day rolling average → estimated date each FOP hits the soft/hard limit; rows within 30 days are bolded |
| **Charts** | Cumulative income with a dotted forecast tail and threshold lines; daily stacked bars |
| **Breakdowns** | Monthly pivot (per FOP) and category pivot (per month), with net-of-refunds |
| **Account auto-sync** | New FinMap accounts are auto-attached to a FOP by name prefix, or spawn a new FOP |
| **Statuses** | `exclude` (e.g. cash-only), `inactive` (greyed out), `exclude_years` (skip a given year) |

---

## Architecture

```mermaid
flowchart LR
    A[FinMap API v2.2] -->|accounts + income ops| B[finmap_client.py]
    D[demo_data.py<br/>synthetic] -.DEMO_MODE.-> C
    B --> C[app.py<br/>Streamlit UI]
    C --> E[forecast.py<br/>FOPStats · pivots · projection]
    E --> C
    C --> F[(.keys/<br/>Fernet-encrypted API key)]
```

| File | Responsibility |
|------|----------------|
| `app.py` | Streamlit UI: rendering, sidebar, charts, tables, auth flow |
| `finmap_client.py` | HTTP client for the FinMap API v2.2 (paged, retried) |
| `forecast.py` | Business logic: `FOPStats`, rolling averages, forecast dates, pivots |
| `demo_data.py` | Synthetic accounts/operations/config for `DEMO_MODE` |
| `fop_config.json` | FOP groups + per-year thresholds |
| `manage_clients.py` | CLI to add/remove/list multi-tenant clients |
| `run_local.sh` | Launch all clients locally |
| `deploy/` | nginx (HTTPS + Basic Auth), systemd unit template, one-command Ubuntu deploy |

---

## Security model

- The FinMap API key is **never** committed and never written to `.env`.
- On first open, the user submits the key; it is encrypted with **Fernet (AES-128)**
  and stored as `.keys/<sha256(token)>`.
- The browser holds only a random URL token (`?t=`); the server maps it to the
  encrypted key. `COOKIE_SECRET` (the Fernet seed) is generated on first run and stored
  per client in `clients/<name>/.env`.
- Deleting `.keys/` or rotating `COOKIE_SECRET` invalidates all tokens — users simply
  re-enter their key.

---

## Multi-tenant

Each client is a separate Streamlit process on its own port, with its own
`fop_config.json` and its own `COOKIE_SECRET` (so tokens never cross clients).

```bash
python3 manage_clients.py add client2            # auto-assigns a port
python3 manage_clients.py list
python3 manage_clients.py ports
./run_local.sh start                             # run all clients
```

### Deploy (Ubuntu 24.04)

Edit `REPO_URL` and `DOMAIN` in `deploy/deploy.sh`, then:

```bash
bash deploy/deploy.sh
```

It installs dependencies, configures nginx + HTTPS (Let's Encrypt), creates a systemd
service per client, and generates Basic Auth passwords.

---

## FinMap API notes (v2.2)

| | |
|---|---|
| Base URL | `https://api.finmap.online` |
| Auth header | `apiKey: <key>` (not Bearer) |
| Accounts | `GET /v2.2/accounts?withBalances=true` |
| Operations | `POST /v2.2/operations/list`, `{"types": ["income"]}` |
| Dates | Unix milliseconds |
| Paging | offset-based, max 100 per page |

Response quirks handled in `finmap_client.py`: the receiving account is `accountToId`
(not `accountId`), the amount field is `sum` (not `amount`), and `categoryName` can be
`null`.

---

## Tech stack

Python 3.13 · Streamlit · pandas · Plotly · httpx · cryptography (Fernet) · nginx · systemd
