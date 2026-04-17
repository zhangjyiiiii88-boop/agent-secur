# Agent Security Scout

A lightweight Python-based scouting tool for discovering and ranking Agent Security investment targets.

## Features

- Multi-source free discovery pipeline:
  - DuckDuckGo
  - Reddit (public JSON search)
  - arXiv (official Atom API)
- AI analysis with DeepSeek (OpenAI-compatible API)
- Explainable scoring dimensions:
  - team_score
  - business_score
  - product_score
  - market_score
  - risk_score
  - confidence
  - evidence
- Local SQLite storage and top-company ranking output
- Streamlit web UI for:
  - manual run
  - top table view
  - logs
  - Windows task-scheduler controls

## Requirements

- Python 3.10+
- Environment variable:
  - `DEEPSEEK_API_KEY`

## Install

```bash
python -m pip install -U ddgs openai pandas streamlit
```

## Run CLI Scan

```bash
python run_scan.py
```

## Run Web App

```bash
python -m streamlit run app.py --server.port 8502
```

Open:

- <http://localhost:8502>

## Notes

- `scout_agent.db` and `scan.log` are intentionally ignored by git.
- For external sharing demos, use Cloudflare Tunnel on top of Streamlit.
