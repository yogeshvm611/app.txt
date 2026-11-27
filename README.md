# Smart Trolley–Smart Bag: Secure Handover Simulator

A Streamlit + Python interactive concept demonstration based on the supplied 15-step custody handover sequence.

## Features
- Smart Trolley (Container A) and Smart Bag (Container B) virtual sensor readings
- Configurable weight delta, tolerance, elapsed time and time window
- Item identity, authentication and replay test toggles
- Success, weight mismatch, timeout and security failure scenarios
- 15-step event timeline with conditional abort branch
- SQLite local ledger, hash-chain demonstration and CSV exports

## Run locally
Python 3.10 or newer is recommended.

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
streamlit run app.py
```

Open the local URL printed by Streamlit (usually http://localhost:8501).

## Deploy online (Streamlit Community Cloud)
1. Create a GitHub repository.
2. Upload `app.py`, `requirements.txt`, and `README.md`.
3. Go to https://share.streamlit.io/ and sign in.
4. Select **Create app**, choose your repository and branch, set the main file to `app.py`, then deploy.

## Persistence warning
The SQLite database is stored in the app directory. On hosted platforms, local files may be ephemeral and are not shared across multiple replicas. For durable production use, use managed PostgreSQL (or another managed database), configure credentials using Streamlit Secrets, and add backups/access controls.

## Important limitations
- All sensor values and trajectories are simulated.
- The authentication and nonce checks demonstrate protocol flow only; they are not production cryptography.
- Weight balance does not uniquely prove item identity.
- `LOCKED_A` after abort is a logical assignment only. Physical item location must be reconciled.
- This is not a safety-certified or production-ready custody system.
