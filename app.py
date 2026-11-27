import hashlib
import json
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

APP_DIR = Path(__file__).parent
DB_PATH = APP_DIR / "handover_ledger.db"

st.set_page_config(
    page_title="Smart Trolley • Smart Bag",
    page_icon="🛒",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------- Persistence ----------
def db_connect():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS handovers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            transaction_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            source_delta REAL NOT NULL,
            destination_delta REAL NOT NULL,
            residual REAL NOT NULL,
            delta_seconds REAL NOT NULL,
            outcome TEXT NOT NULL,
            error_code TEXT,
            event_hash TEXT NOT NULL
        )
    """)
    conn.commit()
    return conn


def ledger_rows():
    with db_connect() as conn:
        return pd.read_sql_query(
            "SELECT transaction_id, item_id, created_at, source_delta, "
            "destination_delta, residual, delta_seconds, outcome, error_code, event_hash "
            "FROM handovers ORDER BY id DESC LIMIT 100", conn
        )


def persist_transaction(txn):
    payload = {
        "transaction_id": txn["transaction_id"],
        "item_id": txn["item_id"],
        "created_at": txn["created_at"],
        "source_delta": txn["source_delta"],
        "destination_delta": txn["destination_delta"],
        "residual": txn["residual"],
        "delta_seconds": txn["delta_seconds"],
        "outcome": txn["outcome"],
        "error_code": txn["error_code"],
    }
    previous = ""
    with db_connect() as conn:
        row = conn.execute("SELECT event_hash FROM handovers ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            previous = row[0]
        event_hash = hashlib.sha256(
            (json.dumps(payload, sort_keys=True) + previous).encode("utf-8")
        ).hexdigest()
        conn.execute(
            """INSERT INTO handovers
            (transaction_id, item_id, created_at, source_delta, destination_delta,
             residual, delta_seconds, outcome, error_code, event_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                txn["transaction_id"], txn["item_id"], txn["created_at"],
                txn["source_delta"], txn["destination_delta"], txn["residual"],
                txn["delta_seconds"], txn["outcome"], txn["error_code"], event_hash
            )
        )
        conn.commit()
    txn["event_hash"] = event_hash


# ---------- Simulation engine ----------
def new_event(step, actor, action, result, branch="Common"):
    return {
        "Step": step, "Actor": actor, "Action": action,
        "Result": result, "Branch": branch
    }


def run_handover(source_delta, destination_delta, seconds, tolerance,
                 time_window, item_match=True, auth_valid=True,
                 replay_nonce=False, ledger_write=True, item_id="ITEM-001"):
    txn_id = "TXN-" + secrets.token_hex(4).upper()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    residual = abs(source_delta + destination_delta)
    dt = float(seconds)
    events = []

    events.append(new_event(1, "Shopper → Container A",
        f"Lifts {item_id} from trolley.", "Removal action initiated."))
    events.append(new_event(2, "Container A",
        f"Detects ΔW_A = {source_delta:+.3f} kg and exit trajectory.",
        "Source removal event captured."))
    events.append(new_event(3, "Container A",
        "Sets state to HANDOVER_PENDING (Phase 1 Prepare).",
        "Custody remains assigned to A."))
    events.append(new_event(4, "A → B",
        "Broadcasts token, expected weight, timestamp and visual reference.",
        f"Intent packet sent for {txn_id}."))
    events.append(new_event(5, "Shopper → Container B",
        f"Places {item_id} into smart bag.", "Insertion action initiated."))
    events.append(new_event(6, "Container B",
        f"Detects ΔW_B = {destination_delta:+.3f} kg and entry trajectory.",
        "Destination entry event captured."))

    checks = []
    checks.append(("Weight balance", residual <= tolerance,
                   f"Residual {residual:.3f} kg; tolerance {tolerance:.3f} kg"))
    checks.append(("Time window", 0 <= dt <= time_window,
                   f"Elapsed {dt:.1f} s; allowed 0–{time_window:.1f} s"))
    checks.append(("Item identity", item_match,
                   "Item reference matches." if item_match else "Item reference mismatch."))
    failed = next((name for name, passed, _ in checks if not passed), None)

    events.append(new_event(7, "Container B",
        "Validates weight, time window and item reference.",
        "PASS." if failed is None else f"FAIL: {failed}."))
    error_code = None
    outcome = "COMPLETED"

    if failed is None:
        nonce = secrets.token_hex(16)
        events.append(new_event(8, "B → A",
            "Sends Prepare-Ack with one-time nonce and simulated authentication tag.",
            "Prepare acknowledgement received."))
        events.append(new_event(9, "Container A",
            "Verifies nonce freshness and authentication.",
            "Verification passed." if auth_valid and not replay_nonce else "Verification rejected."))
        if not auth_valid or replay_nonce:
            error_code = "AUTHENTICATION_FAILURE" if not auth_valid else "REPLAY_DETECTED"
            events.append(new_event(10, "A → B",
                "Commit packet withheld; abort condition raised.",
                f"No custody commit: {error_code}.", "Abort"))
            events.append(new_event(11, "Container B",
                "Does not transition to LOCKED_B.",
                "Destination custody not accepted.", "Abort"))
            events.append(new_event(12, "B → Ledger",
                "Records failed authentication/replay attempt.",
                "Failure event queued for ledger.", "Abort"))
            outcome = "ABORTED / UNRESOLVED"
        else:
            events.append(new_event(10, "A → B",
                "Sends Handover Commit Packet / release token.",
                "Commit authorization delivered."))
            events.append(new_event(11, "Container B",
                "Transitions custody state to LOCKED_B.",
                "Logical custody transferred to B."))
            events.append(new_event(12, "B → Ledger",
                "Synchronizes signed-event hash-chain record.",
                "Ledger event prepared." if ledger_write else "Ledger unavailable; sync queued."))
            if not ledger_write:
                outcome = "COMMITTED / SYNC PENDING"
    else:
        error_code = {
            "Weight balance": "WEIGHT_MISMATCH",
            "Time window": "TIME_WINDOW_VIOLATION",
            "Item identity": "ITEM_ID_MISMATCH",
        }[failed]
        events.append(new_event(8, "Container B",
            "Prepare-Ack withheld because validation failed.",
            f"Abort reason: {error_code}.", "Abort"))
        events.append(new_event(9, "Container A",
            "No release authorization is issued.",
            "Custody commit blocked.", "Abort"))
        events.append(new_event(10, "A → B",
            "No Handover Commit Packet is sent.",
            "Transfer remains uncommitted.", "Abort"))
        events.append(new_event(11, "Container B",
            "Does not transition to LOCKED_B.",
            "Destination custody not accepted.", "Abort"))
        events.append(new_event(12, "B → Ledger",
            "Records failed validation attempt.",
            "Failure event prepared.", "Abort"))
        outcome = "ABORTED / UNRESOLVED"

    if outcome.startswith("ABORTED"):
        events.append(new_event(13, "B → A",
            f"Sends Handover Abort Packet ({error_code}).",
            "Abort received.", "Abort"))
        events.append(new_event(14, "Container A",
            "Returns protocol state to LOCKED_A; flags item unresolved.",
            "Logical source assignment retained; physical location needs reconciliation.", "Abort"))
        events.append(new_event(15, "A → Shopper",
            "Displays audio/visual 'Transfer Unverified' alert.",
            "Shopper notified.", "Abort"))
    else:
        # The supplied sequence has steps 13–15 only in the mismatch branch.
        # Show them as not executed, so the 15-step view remains explicit.
        events.extend([
            new_event(13, "—", "Abort branch not entered.", "Not applicable.", "Not executed"),
            new_event(14, "—", "Rollback not required.", "Not applicable.", "Not executed"),
            new_event(15, "—", "Failure alert not required.", "Not applicable.", "Not executed"),
        ])

    txn = {
        "transaction_id": txn_id, "item_id": item_id, "created_at": now,
        "source_delta": float(source_delta), "destination_delta": float(destination_delta),
        "residual": float(residual), "delta_seconds": dt, "outcome": outcome,
        "error_code": error_code, "events": events, "checks": checks,
        "nonce": nonce if failed is None else None,
    }
    if ledger_write:
        persist_transaction(txn)
    return txn


# ---------- Session state ----------
if "last_txn" not in st.session_state:
    st.session_state.last_txn = None
if "run_count" not in st.session_state:
    st.session_state.run_count = 0

# ---------- Sidebar controls ----------
st.sidebar.title("Simulation controls")
st.sidebar.caption("Configure the virtual sensor readings and protocol checks.")
item_id = st.sidebar.text_input("Item reference", "ITEM-001")
source_delta = st.sidebar.number_input("Trolley ΔW_A (kg)", value=-0.500, min_value=-10.0, max_value=10.0, step=0.005, format="%.3f")
destination_delta = st.sidebar.number_input("Smart bag ΔW_B (kg)", value=0.495, min_value=-10.0, max_value=10.0, step=0.005, format="%.3f")
elapsed = st.sidebar.number_input("Exit-to-entry time (seconds)", value=2.0, min_value=0.0, max_value=120.0, step=0.5)
tolerance = st.sidebar.number_input("Weight tolerance ε_W (kg)", value=0.020, min_value=0.001, max_value=1.0, step=0.001, format="%.3f")
time_window = st.sidebar.number_input("Time window τ (seconds)", value=5.0, min_value=0.5, max_value=120.0, step=0.5)
st.sidebar.markdown("---")
identity_ok = st.sidebar.checkbox("Item identity matches", value=True)
auth_ok = st.sidebar.checkbox("Simulated authentication valid", value=True)
replay = st.sidebar.checkbox("Simulate reused nonce / replay", value=False)
ledger_available = st.sidebar.checkbox("Ledger available", value=True)

def execute(values):
    st.session_state.last_txn = run_handover(**values)
    st.session_state.run_count += 1

st.sidebar.markdown("### Run a scenario")
if st.sidebar.button("▶ Run configured handover", use_container_width=True, type="primary"):
    execute(dict(source_delta=source_delta, destination_delta=destination_delta,
                 seconds=elapsed, tolerance=tolerance, time_window=time_window,
                 item_match=identity_ok, auth_valid=auth_ok,
                 replay_nonce=replay, ledger_write=ledger_available, item_id=item_id))
if st.sidebar.button("✓ Load successful example", use_container_width=True):
    execute(dict(source_delta=-0.500, destination_delta=0.495, seconds=2.0,
                 tolerance=0.020, time_window=5.0, item_match=True,
                 auth_valid=True, replay_nonce=False, ledger_write=True))
if st.sidebar.button("⚠ Load weight mismatch", use_container_width=True):
    execute(dict(source_delta=-0.500, destination_delta=0.300, seconds=2.0,
                 tolerance=0.020, time_window=5.0, item_match=True,
                 auth_valid=True, replay_nonce=False, ledger_write=True))
if st.sidebar.button("⏱ Load timeout scenario", use_container_width=True):
    execute(dict(source_delta=-0.500, destination_delta=0.495, seconds=12.0,
                 tolerance=0.020, time_window=5.0, item_match=True,
                 auth_valid=True, replay_nonce=False, ledger_write=True))
if st.sidebar.button("↻ Reset current view", use_container_width=True):
    st.session_state.last_txn = None
    st.rerun()

# ---------- Main dashboard ----------
st.title("🛒 Smart Trolley – Smart Bag")
st.subheader("Secure item handover & custody verification simulator")
st.markdown(
    "A simulation-first demonstration of the 15-step protocol: paired container "
    "observations, sensor-fusion checks, prepare/commit authorization, abort handling "
    "and transaction logging."
)

top = st.columns(4)
top[0].metric("Protocol steps", "15")
top[1].metric("Simulations run", st.session_state.run_count)
top[2].metric("Containers", "2")
top[3].metric("Mode", "SIMULATION")

tab_overview, tab_sequence, tab_validation, tab_ledger, tab_about = st.tabs(
    ["Live overview", "15-step sequence", "Validation & security", "Ledger", "About / deployment"]
)

with tab_overview:
    left, right = st.columns(2)
    with left:
        st.markdown("#### Container A · Smart Trolley")
        st.metric("Simulated weight change", f"{source_delta:+.3f} kg")
        st.caption("Negative ΔW_A indicates item removal.")
        st.progress(min(abs(source_delta) / 2.0, 1.0))
    with right:
        st.markdown("#### Container B · Smart Bag")
        st.metric("Simulated weight change", f"{destination_delta:+.3f} kg")
        st.caption("Positive ΔW_B indicates item insertion.")
        st.progress(min(abs(destination_delta) / 2.0, 1.0))

    st.markdown("#### Handover status")
    txn = st.session_state.last_txn
    if txn is None:
        st.info("No transaction has been run. Choose a scenario from the left panel.")
    else:
        if txn["outcome"] == "COMPLETED":
            st.success("TRANSFER COMPLETED — logical custody is now assigned to Container B.")
        elif txn["outcome"] == "COMMITTED / SYNC PENDING":
            st.warning("COMMITTED LOCALLY — ledger synchronization is pending.")
        else:
            st.error(f"TRANSFER NOT VERIFIED — {txn['error_code']}. Item remains unresolved.")
        m = st.columns(4)
        m[0].metric("Transaction", txn["transaction_id"])
        m[1].metric("Weight residual", f'{txn["residual"]:.3f} kg')
        m[2].metric("Elapsed time", f'{txn["delta_seconds"]:.1f} s')
        m[3].metric("Outcome", txn["outcome"])
        st.caption(f'Created: {txn["created_at"]} · Item: {txn["item_id"]}')

    st.markdown("#### Current configured validation inputs")
    st.write({
        "Weight residual (kg)": round(abs(source_delta + destination_delta), 3),
        "Weight tolerance (kg)": tolerance,
        "Elapsed time (s)": elapsed,
        "Allowed time window (s)": time_window,
        "Item identity match": identity_ok,
        "Authentication simulation": auth_ok,
        "Replay simulation": replay,
    })

with tab_sequence:
    st.markdown("#### Supplied 15-step handover sequence")
    st.caption("Steps 1–12 cover the normal protocol flow; steps 13–15 describe the abort branch. The inactive branch is explicitly marked.")
    if st.session_state.last_txn is None:
        st.info("Run a scenario to populate the event-by-event sequence.")
    else:
        df = pd.DataFrame(st.session_state.last_txn["events"])
        st.dataframe(df, use_container_width=True, hide_index=True,
                     column_config={
                         "Step": st.column_config.NumberColumn("Step", format="%02d", width="small"),
                         "Branch": st.column_config.TextColumn("Branch", width="small"),
                         "Action": st.column_config.TextColumn("Action", width="large"),
                         "Result": st.column_config.TextColumn("Result", width="large"),
                     })
        st.download_button("Download this sequence as CSV", df.to_csv(index=False).encode("utf-8"),
                           file_name=f'{st.session_state.last_txn["transaction_id"]}_sequence.csv',
                           mime="text/csv")

with tab_validation:
    st.markdown("#### Sensor-fusion equations")
    st.latex(r"\left|\Delta W_A + \Delta W_B\right| \leq \epsilon_W")
    st.latex(r"\Delta t = t_{entry} - t_{exit}, \quad 0 \leq \Delta t \leq \tau_{window}")
    st.caption("Illustrative defaults only. A physical prototype requires sensor calibration and experimentally established tolerances.")
    txn = st.session_state.last_txn
    if txn:
        check_df = pd.DataFrame([
            {"Check": name, "Result": "PASS" if passed else "FAIL", "Details": detail}
            for name, passed, detail in txn["checks"]
        ])
        st.dataframe(check_df, use_container_width=True, hide_index=True)
        st.markdown("#### Protocol security demonstration")
        st.write({
            "Nonce generated": "Yes" if txn["nonce"] else "Not reached",
            "Authentication configured": "Valid" if auth_ok else "Invalid",
            "Replay simulation configured": replay,
            "Important": "Authentication is mocked for teaching/demo purposes; this is not production cryptography."
        })
    else:
        st.info("Run a transaction to inspect validation results.")

with tab_ledger:
    st.markdown("#### Local transaction ledger")
    st.caption("SQLite database stored beside the app. Some hosted platforms use ephemeral filesystems; see deployment notes.")
    ledger = ledger_rows()
    if ledger.empty:
        st.info("No ledger entries yet.")
    else:
        st.dataframe(ledger, use_container_width=True, hide_index=True)
        st.download_button("Download ledger CSV", ledger.to_csv(index=False).encode("utf-8"),
                           file_name="smart_handover_ledger.csv", mime="text/csv")
    st.markdown("**Hash-chain note:** each event hash includes the previous event hash. This makes modifications detectable if the chain is independently verified; it does not by itself make SQLite immutable.")

with tab_about:
    st.markdown("""
### What this application demonstrates
- Virtual shopper, Smart Trolley (Container A), Smart Bag (Container B), and ledger.
- All 15 sequence positions, including the conditional mismatch/abort branch.
- Paired weight changes, time-window validation, and item-reference check.
- Prepare acknowledgement, nonce freshness/replay demonstration, commit or abort.
- SQLite transaction log and CSV export.

### Run locally
```bash
pip install -r requirements.txt
streamlit run app.py
```

### Deploy online with Streamlit Community Cloud
1. Create a GitHub repository and upload `app.py`, `requirements.txt`, and this README.
2. Sign in to [Streamlit Community Cloud](https://share.streamlit.io/).
3. Choose **Create app**, select your repository, branch, and `app.py`.
4. Deploy. Streamlit will install the packages from `requirements.txt`.

### Important deployment note
The included SQLite ledger is suitable for a local demo and a single-instance test. A hosted app may lose local database contents on rebuild/restart, and multiple replicas do not share one SQLite file. For durable online records, replace SQLite with a managed PostgreSQL database and store credentials in Streamlit **Secrets**.

### Scope and safety
This is a software concept simulator. It does not connect to load cells, RFID, cameras, motors, or a real cloud ledger. Authentication and nonce checks are demonstrative stubs, not production cryptography. A failed protocol returns a logical state to `LOCKED_A`, but this does not prove the item physically returned to the trolley; the item remains marked unresolved for reconciliation.
""")

st.markdown("---")
st.caption("Smart Trolley–Smart Bag • Concept demonstration build • Sensor and security values are simulated.")
